"""Pure deterministic policy rules engine implementing POLICY.md.

Contains zero database, network, AI, or evaluation-label dependencies.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from backend.app.policy.models import (
    ComplaintFacts,
    Decision,
    OutcomeKind,
    ProposedAction,
)

VALID_COMPLAINT_TYPES = frozenset(
    {"delayed", "damaged", "missing_item", "wrong_item", "refund_delay", "unclear"}
)

COUPON_4_PLUS_DAYS = Decimal("100.00")
REFUND_HUMAN_THRESHOLD = Decimal("2000.00")
THIRD_REFUND_MIN_OTHER = 2

# Matches policy_rules.id values in data/seed/policy_rules.csv
RULE_DELAYED_1_3_APOLOGY = 1
RULE_DELAYED_1_3_PRIORITY = 2
RULE_DELAYED_4_PLUS_COUPON = 3
RULE_DELAYED_4_PLUS_PRIORITY = 4
RULE_DAMAGED_REPLACEMENT = 5
RULE_MISSING_ITEM_RESHIP = 6
RULE_WRONG_ITEM_REPLACEMENT = 7
RULE_REFUND_DELAY_PRIORITY = 8


def _is_plain_date(value: object) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _is_valid_decimal(value: object, *, allow_zero: bool) -> bool:
    if not isinstance(value, Decimal):
        return False
    if not value.is_finite():
        return False
    return value >= Decimal("0") if allow_zero else value > Decimal("0")


def _escalate(outcome: OutcomeKind, reason: str) -> Decision:
    return Decision(actions=(), needs_human=True, reason=reason, outcome=outcome)


def _validate_item_and_product(facts: ComplaintFacts) -> str | None:
    """Return an error reason if item/product facts are missing or invalid."""
    if facts.order_item_found is None:
        return "Order item is required to evaluate this complaint, but no item was provided."
    if facts.order_item_found is False:
        return "Order item record is missing or does not belong to this order."
    if facts.product_found is None or facts.product_found is False:
        return "Product record for the complained order item is missing."
    if facts.item_quantity is None or isinstance(facts.item_quantity, bool) or facts.item_quantity <= 0:
        return "Order item quantity is missing or invalid."
    if not _is_valid_decimal(facts.item_unit_price, allow_zero=True):
        return "Order item unit price is missing or invalid."
    if facts.product_stock is None or isinstance(facts.product_stock, bool) or facts.product_stock < 0:
        return "Product stock count is missing or invalid."
    return None


def _apply_duplicate_filter(
    decision: Decision,
    existing_live_actions: frozenset[str],
) -> Decision:
    if not decision.actions or not existing_live_actions:
        return decision

    remaining: list[ProposedAction] = []
    skipped: list[str] = []
    for action in decision.actions:
        if action.action_type in existing_live_actions:
            skipped.append(action.action_type)
        else:
            remaining.append(action)

    if not skipped:
        return decision

    skipped_tuple = tuple(skipped)
    skipped_list = ", ".join(skipped_tuple)
    if not remaining:
        return Decision(
            actions=(),
            needs_human=True,
            reason=(
                f"Proposed action(s) already exist as pending, approved, or completed "
                f"({skipped_list}); duplicate action skipped and sent to human review."
            ),
            outcome=OutcomeKind.DUPLICATE_ACTION,
            skipped_duplicates=skipped_tuple,
        )

    return Decision(
        actions=tuple(remaining),
        needs_human=decision.needs_human,
        reason=(
            f"{decision.reason} Skipped duplicate live/completed action(s): {skipped_list}."
        ),
        outcome=decision.outcome,
        skipped_duplicates=skipped_tuple,
    )


def _human_flags_for_refund(
    refund_amount: Decimal,
    other_refunds_in_90d: int,
) -> list[str]:
    reasons: list[str] = []
    if refund_amount > REFUND_HUMAN_THRESHOLD:
        reasons.append(f"refund amount (₹{refund_amount:.2f}) exceeds ₹2,000.00")
    if other_refunds_in_90d >= THIRD_REFUND_MIN_OTHER:
        reasons.append(
            f"customer has {other_refunds_in_90d} other refund request(s) in the prior 90 days"
        )
    return reasons


def decide(facts: ComplaintFacts) -> Decision:
    """Evaluate a single complaint against POLICY.md without any I/O or AI calls."""

    # 1. Input validation
    if facts.complaint_type not in VALID_COMPLAINT_TYPES:
        return _escalate(
            OutcomeKind.INVALID_INPUT,
            f"Unsupported complaint type '{facts.complaint_type}'; human review is required.",
        )
    if not _is_plain_date(facts.complaint_date):
        return _escalate(
            OutcomeKind.INVALID_INPUT,
            "Invalid complaint date; human review is required.",
        )
    if not isinstance(facts.has_photo, bool):
        return _escalate(
            OutcomeKind.INVALID_INPUT,
            "Invalid photo flag; human review is required.",
        )
    if (
        facts.payment_count < 0
        or facts.pending_refund_count < 0
        or facts.other_refunds_in_90d < 0
    ):
        return _escalate(
            OutcomeKind.INVALID_INPUT,
            "Negative count value in complaint facts; human review is required.",
        )

    # 2. Order existence, ownership, and required base records
    if not facts.order_found:
        return _escalate(
            OutcomeKind.MISSING_RECORD,
            "Order record was not found; no automated action taken.",
        )
    if not facts.ownership_valid:
        return _escalate(
            OutcomeKind.MISSING_RECORD,
            "Order does not belong to this customer; no automated action taken.",
        )
    if facts.order_status is None or facts.promised_date is None:
        return _escalate(
            OutcomeKind.MISSING_RECORD,
            "Required order status or promised date is missing; no automated action taken.",
        )
    if not _is_plain_date(facts.promised_date):
        return _escalate(
            OutcomeKind.INVALID_INPUT,
            "Promised date is invalid; human review is required.",
        )
    if facts.payment_count == 0 or facts.has_failed_payment is None:
        return _escalate(
            OutcomeKind.MISSING_RECORD,
            "Payment record for this order is missing; no automated action taken.",
        )

    # 3. Conflicting records — MUST run before any rule reads quantity, price, or stock
    if facts.order_status == "delivered" and facts.delivered_date is None:
        return _escalate(
            OutcomeKind.CONFLICTING_RECORD,
            "Conflicting record: order status is 'delivered' with no delivery date; human review is required.",
        )
    if facts.has_failed_payment and facts.order_status in ("shipped", "delivered"):
        return _escalate(
            OutcomeKind.CONFLICTING_RECORD,
            f"Conflicting record: failed payment on a '{facts.order_status}' order; human review is required.",
        )
    if facts.pending_refund_count > 1:
        return _escalate(
            OutcomeKind.CONFLICTING_RECORD,
            f"Conflicting record: {facts.pending_refund_count} pending refunds exist on this order; human review is required.",
        )

    # 4. Cancelled orders have no defined automated policy rule — escalate without inventing behavior
    if facts.order_status == "cancelled":
        return _escalate(
            OutcomeKind.INELIGIBLE,
            "Order status is 'cancelled'; POLICY.md defines no automated recovery rule for cancelled orders, so human review is required.",
        )

    # 5. Unclear complaint
    if facts.complaint_type == "unclear":
        return _escalate(
            OutcomeKind.UNCLEAR,
            "Complaint intent is unclear; human review is required.",
        )

    # 6. Complaint-type rules (inclusive calendar days)
    if facts.complaint_type == "delayed":
        effective_date = (
            facts.delivered_date if facts.delivered_date is not None else facts.complaint_date
        )
        days_late = (effective_date - facts.promised_date).days
        if days_late <= 0:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                f"Order is not late ({days_late} calendar day(s) vs promised date); human review is required.",
            )
        if days_late <= 3:
            decision = Decision(
                actions=(
                    ProposedAction("apology", policy_rule_id=RULE_DELAYED_1_3_APOLOGY),
                    ProposedAction("priority_ticket", policy_rule_id=RULE_DELAYED_1_3_PRIORITY),
                ),
                needs_human=False,
                reason=f"Delivery is {days_late} calendar day(s) late; the 1-3 day policy applies.",
                outcome=OutcomeKind.AUTO_ELIGIBLE,
            )
        else:
            decision = Decision(
                actions=(
                    ProposedAction(
                        "coupon",
                        amount=COUPON_4_PLUS_DAYS,
                        policy_rule_id=RULE_DELAYED_4_PLUS_COUPON,
                    ),
                    ProposedAction("priority_ticket", policy_rule_id=RULE_DELAYED_4_PLUS_PRIORITY),
                ),
                needs_human=False,
                reason=f"Delivery is {days_late} calendar day(s) late; the 4+ day policy applies with a ₹100 coupon.",
                outcome=OutcomeKind.AUTO_ELIGIBLE,
            )
        return _apply_duplicate_filter(decision, facts.existing_live_actions)

    if facts.complaint_type == "damaged":
        if facts.delivered_date is None:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                "Order has not been delivered yet; damage claim requires human review.",
            )
        days_since = (facts.complaint_date - facts.delivered_date).days
        if days_since < 0 or days_since > 7:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                f"Damage claim ({days_since} calendar day(s) since delivery) is outside the inclusive 7-day window; human review is required.",
            )
        if not facts.has_photo:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                "Damage claim is within 7 days but has no photo; human review is required.",
            )
        item_error = _validate_item_and_product(facts)
        if item_error is not None:
            return _escalate(OutcomeKind.MISSING_RECORD, item_error)

        if facts.product_stock > 0:
            decision = Decision(
                actions=(ProposedAction("replacement", policy_rule_id=RULE_DAMAGED_REPLACEMENT),),
                needs_human=True,
                reason=(
                    f"Damage claim is within 7 days ({days_since} day(s)) with photo and item is in stock; "
                    "human approval is required before replacement."
                ),
                outcome=OutcomeKind.HUMAN_APPROVAL,
            )
        else:
            refund_amount = (facts.item_unit_price * facts.item_quantity).quantize(Decimal("0.01"))
            extra = _human_flags_for_refund(refund_amount, facts.other_refunds_in_90d)
            extra_text = f" Also flagged because {' and '.join(extra)}." if extra else ""
            decision = Decision(
                actions=(ProposedAction("refund", amount=refund_amount, policy_rule_id=None),),
                needs_human=True,
                reason=(
                    f"Damage claim is within 7 days ({days_since} day(s)) with photo and item is out of stock; "
                    f"refund of ₹{refund_amount:.2f} proposed and requires human approval.{extra_text}"
                ),
                outcome=OutcomeKind.HUMAN_APPROVAL,
            )
        return _apply_duplicate_filter(decision, facts.existing_live_actions)

    if facts.complaint_type == "missing_item":
        if facts.delivered_date is None:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                "Order has not been delivered yet; missing-item claim requires human review.",
            )
        days_since = (facts.complaint_date - facts.delivered_date).days
        if days_since < 0 or days_since > 3:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                f"Missing-item claim ({days_since} calendar day(s) since delivery) is outside the inclusive 3-day window; human review is required.",
            )
        decision = Decision(
            actions=(ProposedAction("reship", policy_rule_id=RULE_MISSING_ITEM_RESHIP),),
            needs_human=True,
            reason=(
                f"Missing-item claim is within 3 days ({days_since} day(s)); "
                "reship is proposed and requires human approval."
            ),
            outcome=OutcomeKind.HUMAN_APPROVAL,
        )
        return _apply_duplicate_filter(decision, facts.existing_live_actions)

    if facts.complaint_type == "wrong_item":
        if facts.delivered_date is None:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                "Order has not been delivered yet; wrong-item claim requires human review.",
            )
        days_since = (facts.complaint_date - facts.delivered_date).days
        if days_since < 0 or days_since > 7:
            return _escalate(
                OutcomeKind.INELIGIBLE,
                f"Wrong-item claim ({days_since} calendar day(s) since delivery) is outside the inclusive 7-day window; human review is required.",
            )
        item_error = _validate_item_and_product(facts)
        if item_error is not None:
            return _escalate(OutcomeKind.MISSING_RECORD, item_error)

        if facts.product_stock > 0:
            decision = Decision(
                actions=(ProposedAction("replacement", policy_rule_id=RULE_WRONG_ITEM_REPLACEMENT),),
                needs_human=False,
                reason=(
                    f"Wrong-item claim is within 7 days ({days_since} day(s)) and item is in stock; "
                    "replacement is eligible."
                ),
                outcome=OutcomeKind.AUTO_ELIGIBLE,
            )
        else:
            refund_amount = (facts.item_unit_price * facts.item_quantity).quantize(Decimal("0.01"))
            flags = _human_flags_for_refund(refund_amount, facts.other_refunds_in_90d)
            if flags:
                decision = Decision(
                    actions=(ProposedAction("refund", amount=refund_amount, policy_rule_id=None),),
                    needs_human=True,
                    reason=(
                        f"Wrong-item claim is within 7 days ({days_since} day(s)) and item is out of stock; "
                        f"refund of ₹{refund_amount:.2f} requires human approval because {' and '.join(flags)}."
                    ),
                    outcome=OutcomeKind.HUMAN_APPROVAL,
                )
            else:
                decision = Decision(
                    actions=(ProposedAction("refund", amount=refund_amount, policy_rule_id=None),),
                    needs_human=False,
                    reason=(
                        f"Wrong-item claim is within 7 days ({days_since} day(s)) and item is out of stock; "
                        f"refund of ₹{refund_amount:.2f} is eligible."
                    ),
                    outcome=OutcomeKind.AUTO_ELIGIBLE,
                )
        return _apply_duplicate_filter(decision, facts.existing_live_actions)

    # facts.complaint_type == "refund_delay"
    if (
        facts.pending_refund_count == 0
        or facts.pending_refund_requested_date is None
        or facts.pending_refund_amount is None
    ):
        return _escalate(
            OutcomeKind.MISSING_RECORD,
            "No pending refund record was found for this order; human review is required.",
        )

    if not _is_valid_decimal(facts.pending_refund_amount, allow_zero=False):
        return _escalate(
            OutcomeKind.INVALID_INPUT,
            "Pending refund amount is invalid; human review is required.",
        )

    days_pending = (facts.complaint_date - facts.pending_refund_requested_date).days
    if days_pending <= 7:
        return _escalate(
            OutcomeKind.INELIGIBLE,
            f"Refund has been pending for {days_pending} calendar day(s), which is 7 days or less; human review is required.",
        )

    flags = _human_flags_for_refund(facts.pending_refund_amount, facts.other_refunds_in_90d)
    if flags:
        decision = Decision(
            actions=(ProposedAction("priority_ticket", policy_rule_id=RULE_REFUND_DELAY_PRIORITY),),
            needs_human=True,
            reason=(
                f"Refund has been pending for {days_pending} calendar day(s) (8+ days); "
                f"priority ticket proposed and requires human approval because {' and '.join(flags)}."
            ),
            outcome=OutcomeKind.HUMAN_APPROVAL,
        )
    else:
        decision = Decision(
            actions=(ProposedAction("priority_ticket", policy_rule_id=RULE_REFUND_DELAY_PRIORITY),),
            needs_human=False,
            reason=(
                f"Refund has been pending for {days_pending} calendar day(s) (8+ days); "
                "priority ticket to finance is eligible."
            ),
            outcome=OutcomeKind.AUTO_ELIGIBLE,
        )
    return _apply_duplicate_filter(decision, facts.existing_live_actions)
