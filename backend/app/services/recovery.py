"""Deterministic policy integration, locking, persistence, and auditing (Stage 3).

Coordinates:
    Lock -> Check live duplicates -> Load facts -> Decide -> Persist -> Audit

All functions operate on a caller-owned psycopg.Connection and never commit or
close it. The pure policy engine (`decide`) and read-only fact loader
(`load_facts`) remain completely unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from backend.app.policy.engine import decide
from backend.app.policy.facts import load_facts
from backend.app.policy.models import ComplaintFacts, Decision
from backend.app.services.action_executor import ExecutionResult, execute_recovery_action
from backend.app.services.complaints import OwnershipError

LIVE_COMPLAINT_STATUSES = ("open", "awaiting_human", "awaiting_customer", "reopened")
LIVE_ACTION_STATUSES = ("pending_approval", "approved", "done")
GUARDED_ITEM_ACTION_TYPES = ("refund", "replacement", "reship")


@dataclass(frozen=True)
class DuplicateItemGuardResult:
    live_complaint_ids: tuple[int, ...]
    live_item_action_types: tuple[str, ...]
    live_order_type_complaint_ids: tuple[int, ...] = ()
    live_order_coupon_action_ids: tuple[int, ...] = ()

    @property
    def blocked(self) -> bool:
        return bool(
            self.live_complaint_ids
            or self.live_item_action_types
            or self.live_order_type_complaint_ids
            or self.live_order_coupon_action_ids
        )


def lock_order_and_item(
    conn: psycopg.Connection,
    *,
    customer_id: int,
    order_id: int,
    order_item_id: int | None,
) -> None:
    """Acquire FOR UPDATE locks on order (and optional item) in consistent order.

    Acquiring orders before order_items avoids deadlocks between concurrent
    complaint submissions targeting the same order/item.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id
            FROM orders
            WHERE id = %s AND customer_id = %s
            FOR UPDATE;
            """,
            (order_id, customer_id),
        )
        if cur.fetchone() is None:
            raise OwnershipError("Order not found.")

        if order_item_id is not None:
            cur.execute(
                """
                SELECT id
                FROM order_items
                WHERE id = %s AND order_id = %s
                FOR UPDATE;
                """,
                (order_item_id, order_id),
            )
            if cur.fetchone() is None:
                raise OwnershipError("Order item does not belong to this order.")


def check_live_item_duplicates(
    conn: psycopg.Connection,
    *,
    order_id: int,
    order_item_id: int | None,
    complaint_type: str,
    exclude_complaint_id: int,
) -> DuplicateItemGuardResult:
    """Detect existing live same-item and order-level duplicate complaints/actions.

    Checks (all under the held orders/order_items FOR UPDATE locks):
    - Same-item live complaints and live refund/replacement/reship actions
      (when order_item_id is provided).
    - Order-level live complaint of the same complaint_type.
    - Order-level live coupon action (pending_approval, approved, or done).
    """
    live_complaint_ids: tuple[int, ...] = ()
    live_item_action_types: tuple[str, ...] = ()

    with conn.cursor() as cur:
        if order_item_id is not None:
            cur.execute(
                """
                SELECT id
                FROM complaints
                WHERE order_id = %s
                  AND order_item_id = %s
                  AND id <> %s
                  AND status = ANY(%s)
                ORDER BY id ASC;
                """,
                (order_id, order_item_id, exclude_complaint_id, list(LIVE_COMPLAINT_STATUSES)),
            )
            live_complaint_ids = tuple(row[0] for row in cur.fetchall())

            cur.execute(
                """
                SELECT DISTINCT ra.action_type
                FROM recovery_actions ra
                JOIN complaints c ON c.id = ra.complaint_id
                WHERE c.order_id = %s
                  AND c.order_item_id = %s
                  AND c.id <> %s
                  AND ra.action_type = ANY(%s)
                  AND ra.status = ANY(%s)
                ORDER BY ra.action_type ASC;
                """,
                (
                    order_id,
                    order_item_id,
                    exclude_complaint_id,
                    list(GUARDED_ITEM_ACTION_TYPES),
                    list(LIVE_ACTION_STATUSES),
                ),
            )
            live_item_action_types = tuple(row[0] for row in cur.fetchall())

        # Order-level guard A: existing live complaint of the same complaint_type on this order
        cur.execute(
            """
            SELECT id
            FROM complaints
            WHERE order_id = %s
              AND complaint_type = %s
              AND id <> %s
              AND status = ANY(%s)
            ORDER BY id ASC;
            """,
            (order_id, complaint_type, exclude_complaint_id, list(LIVE_COMPLAINT_STATUSES)),
        )
        live_order_type_complaint_ids = tuple(row[0] for row in cur.fetchall())

        # Order-level guard B: existing live coupon action on this order
        cur.execute(
            """
            SELECT ra.id
            FROM recovery_actions ra
            JOIN complaints c ON c.id = ra.complaint_id
            WHERE c.order_id = %s
              AND c.id <> %s
              AND ra.action_type = 'coupon'
              AND ra.status = ANY(%s)
            ORDER BY ra.id ASC;
            """,
            (order_id, exclude_complaint_id, list(LIVE_ACTION_STATUSES)),
        )
        live_order_coupon_action_ids = tuple(row[0] for row in cur.fetchall())

    return DuplicateItemGuardResult(
        live_complaint_ids=live_complaint_ids,
        live_item_action_types=live_item_action_types,
        live_order_type_complaint_ids=live_order_type_complaint_ids,
        live_order_coupon_action_ids=live_order_coupon_action_ids,
    )


def _format_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _write_audit_log(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    step: str,
    details: dict[str, Any],
    created_at: datetime,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audit_log (complaint_id, step, details, created_at)
            VALUES (%s, %s, %s, %s);
            """,
            (complaint_id, step, Jsonb(details), created_at),
        )


def _build_facts_summary(
    facts: ComplaintFacts,
    dup_guard: DuplicateItemGuardResult,
) -> dict[str, Any]:
    return {
        "complaint_type": facts.complaint_type,
        "complaint_date": facts.complaint_date.isoformat(),
        "has_photo": facts.has_photo,
        "order_found": facts.order_found,
        "ownership_valid": facts.ownership_valid,
        "order_status": facts.order_status,
        "promised_date": facts.promised_date.isoformat() if facts.promised_date else None,
        "delivered_date": facts.delivered_date.isoformat() if facts.delivered_date else None,
        "order_item_found": facts.order_item_found,
        "product_found": facts.product_found,
        "item_quantity": facts.item_quantity,
        "item_unit_price": _format_decimal(facts.item_unit_price),
        "product_stock": facts.product_stock,
        "payment_count": facts.payment_count,
        "has_failed_payment": facts.has_failed_payment,
        "pending_refund_count": facts.pending_refund_count,
        "pending_refund_amount": _format_decimal(facts.pending_refund_amount),
        "pending_refund_requested_date": (
            facts.pending_refund_requested_date.isoformat()
            if facts.pending_refund_requested_date
            else None
        ),
        "other_refunds_in_90d": facts.other_refunds_in_90d,
        "existing_live_actions": sorted(facts.existing_live_actions),
        "duplicate_live_complaint_ids": list(dup_guard.live_complaint_ids),
        "duplicate_live_item_action_types": list(dup_guard.live_item_action_types),
        "duplicate_order_type_complaint_ids": list(dup_guard.live_order_type_complaint_ids),
        "duplicate_order_coupon_action_ids": list(dup_guard.live_order_coupon_action_ids),
    }


def _persist_recovery_actions(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    decision: Decision,
    action_status: str,
    created_at: datetime,
) -> list[dict[str, Any]]:
    persisted: list[dict[str, Any]] = []
    with conn.cursor() as cur:
        for action in decision.actions:
            cur.execute(
                """
                INSERT INTO recovery_actions (
                    complaint_id,
                    policy_rule_id,
                    action_type,
                    amount,
                    reason,
                    status,
                    created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (
                    complaint_id,
                    action.policy_rule_id,
                    action.action_type,
                    action.amount,
                    decision.reason,
                    action_status,
                    created_at,
                ),
            )
            action_id = cur.fetchone()[0]
            persisted.append(
                {
                    "id": action_id,
                    "action_type": action.action_type,
                    "amount": _format_decimal(action.amount),
                    "policy_rule_id": action.policy_rule_id,
                    "status": action_status,
                }
            )
    return persisted


def evaluate_and_persist_complaint(
    conn: psycopg.Connection,
    *,
    complaint: dict[str, Any],
    customer_id: int,
    classification_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run duplicate guard, load_facts(), decide(), persist decision, and audit.

    Assumes lock_order_and_item() has already been called and the complaint row
    has already been inserted inside the same open transaction.
    Does not commit or close conn.
    """
    complaint_id: int = complaint["id"]
    order_id: int = complaint["order_id"]
    order_item_id: int | None = complaint["order_item_id"]
    complaint_type: str = complaint["complaint_type"]
    has_photo: bool = complaint["has_photo"]
    created_at: datetime = complaint["created_at"]
    complaint_date = created_at.astimezone(timezone.utc).date()

    # Audit 1: complaint_submitted
    submitted_details: dict[str, Any] = {
        "order_id": order_id,
        "order_item_id": order_item_id,
        "complaint_type": complaint_type,
        "has_photo": has_photo,
        "complaint_date": complaint_date.isoformat(),
    }
    if classification_meta:
        submitted_details.update(classification_meta)
    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="complaint_submitted",
        details=submitted_details,
        created_at=created_at,
    )

    # Check existing live same-item and order-level duplicate complaints/actions
    dup_guard = check_live_item_duplicates(
        conn,
        order_id=order_id,
        order_item_id=order_item_id,
        complaint_type=complaint_type,
        exclude_complaint_id=complaint_id,
    )

    # Load facts strictly within the same locked transaction
    facts = load_facts(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
        complaint_type=complaint_type,
        complaint_date=complaint_date,
        has_photo=has_photo,
        complaint_id=complaint_id,
    )

    # Audit 2: policy_facts_loaded
    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="policy_facts_loaded",
        details=_build_facts_summary(facts, dup_guard),
        created_at=created_at,
    )

    # Pure deterministic evaluation
    decision = decide(facts)

    # Determine status & persisted actions (never automatically reject; execute only policy-'approved')
    actions_to_execute: list[dict[str, Any]] = []
    if dup_guard.blocked:
        final_status = "awaiting_human"
        persisted_actions: list[dict[str, Any]] = []
        guard_parts: list[str] = []
        if dup_guard.live_complaint_ids:
            ids_str = ", ".join(str(i) for i in dup_guard.live_complaint_ids)
            guard_parts.append(f"existing live complaint(s) [{ids_str}] for this item")
        if dup_guard.live_item_action_types:
            types_str = ", ".join(dup_guard.live_item_action_types)
            guard_parts.append(f"existing live action(s) [{types_str}] for this item")
        if dup_guard.live_order_type_complaint_ids:
            ids_str = ", ".join(str(i) for i in dup_guard.live_order_type_complaint_ids)
            guard_parts.append(
                f"existing live '{complaint_type}' complaint(s) [{ids_str}] for this order"
            )
        if dup_guard.live_order_coupon_action_ids:
            ids_str = ", ".join(str(i) for i in dup_guard.live_order_coupon_action_ids)
            guard_parts.append(f"existing live coupon action(s) [{ids_str}] for this order")
        effective_reason = (
            f"Routed to human review due to {' and '.join(guard_parts)}; "
            "no automatic recovery action created."
        )
    elif decision.needs_human:
        final_status = "awaiting_human"
        effective_reason = decision.reason
        persisted_actions = _persist_recovery_actions(
            conn,
            complaint_id=complaint_id,
            decision=decision,
            action_status="pending_approval",
            created_at=created_at,
        )
    else:
        # Auto-eligible actions are persisted as policy-'approved', then executed
        # inside this same transaction via action_executor. Complaints are never
        # marked 'resolved' here — customer confirmation belongs to Stage 6.
        final_status = "open"
        effective_reason = decision.reason
        persisted_actions = _persist_recovery_actions(
            conn,
            complaint_id=complaint_id,
            decision=decision,
            action_status="approved",
            created_at=created_at,
        )
        actions_to_execute = persisted_actions

    # Audit 3: policy_decided
    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="policy_decided",
        details={
            "outcome": decision.outcome.value,
            "needs_human": True if dup_guard.blocked else decision.needs_human,
            "policy_needs_human": decision.needs_human,
            "reason": effective_reason,
            "policy_reason": decision.reason,
            "proposed_actions": [
                {
                    "action_type": a.action_type,
                    "amount": _format_decimal(a.amount),
                    "policy_rule_id": a.policy_rule_id,
                }
                for a in decision.actions
            ],
            "skipped_duplicates": list(decision.skipped_duplicates),
            "blocked_by_duplicate_guard": dup_guard.blocked,
            "initial_complaint_status": final_status,
        },
        created_at=created_at,
    )

    # Audit 4: recovery_actions_persisted
    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="recovery_actions_persisted",
        details={
            "persisted_count": len(persisted_actions),
            "actions": persisted_actions,
        },
        created_at=created_at,
    )

    # Execute policy-'approved' actions only (pending_approval actions are NEVER executed)
    if actions_to_execute:
        execution_results: list[ExecutionResult] = [
            execute_recovery_action(
                conn,
                action_id=item["id"],
                executed_at=created_at,
            )
            for item in actions_to_execute
        ]
        all_succeeded = all(res.status == "done" for res in execution_results)
        final_status = "awaiting_customer" if all_succeeded else "awaiting_human"

    if final_status != complaint["status"]:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE complaints
                SET status = %s
                WHERE id = %s;
                """,
                (final_status, complaint_id),
            )

    updated = dict(complaint)
    updated["status"] = final_status
    return updated
