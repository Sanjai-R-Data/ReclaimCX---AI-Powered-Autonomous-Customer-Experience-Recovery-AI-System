"""Pure data models for the deterministic policy rules engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum


class OutcomeKind(str, Enum):
    INVALID_INPUT = "invalid_input"
    MISSING_RECORD = "missing_record"
    CONFLICTING_RECORD = "conflicting_record"
    INELIGIBLE = "ineligible"
    UNCLEAR = "unclear"
    DUPLICATE_ACTION = "duplicate_action"
    HUMAN_APPROVAL = "human_approval"
    AUTO_ELIGIBLE = "auto_eligible"


@dataclass(frozen=True)
class ProposedAction:
    action_type: str
    amount: Decimal | None = None
    policy_rule_id: int | None = None


@dataclass(frozen=True)
class ComplaintFacts:
    complaint_type: str
    complaint_date: date
    has_photo: bool

    # Order existence, ownership, and status (None = missing; never silently defaulted)
    order_found: bool
    ownership_valid: bool
    order_status: str | None
    promised_date: date | None
    delivered_date: date | None

    # Order item and product facts (None = not requested or unavailable)
    order_item_found: bool | None
    product_found: bool | None
    item_quantity: int | None
    item_unit_price: Decimal | None
    product_stock: int | None

    # Payment facts
    payment_count: int
    has_failed_payment: bool | None

    # Refund facts
    pending_refund_count: int
    pending_refund_amount: Decimal | None
    pending_refund_requested_date: date | None
    other_refunds_in_90d: int

    # Existing live/completed recovery actions for duplicate prevention
    existing_live_actions: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Decision:
    actions: tuple[ProposedAction, ...]
    needs_human: bool
    reason: str
    outcome: OutcomeKind
    skipped_duplicates: tuple[str, ...] = ()
