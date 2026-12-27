"""Staff case management, secure photo lookup, review, and override service (Stage 5).

All functions operate on a caller-owned psycopg.Connection and never commit or
close it. Staff approvals delegate execution exclusively to the existing Stage 4
`execute_recovery_action()` service inside the same transaction.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from backend.app.config import settings
from backend.app.services.action_executor import (
    ALLOWED_ACTION_TYPES,
    ActionExecutionError,
    execute_recovery_action,
)
from backend.app.services.complaints import ALLOWED_COMPLAINT_TYPES

ALLOWED_COMPLAINT_STATUSES = frozenset(
    {"open", "awaiting_human", "awaiting_customer", "resolved", "reopened"}
)
ELIGIBLE_OVERRIDE_STATUSES = frozenset({"awaiting_human", "reopened"})
_MEDIA_TYPE_BY_EXT: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_AMOUNT_REQUIRED_ACTIONS = frozenset({"refund", "coupon"})
_MAX_NUMERIC_10_2 = Decimal("99999999.99")


class StaffNotFoundError(Exception):
    """Raised when a complaint, photo, or complaint-scoped action does not exist."""


class StaffConflictError(Exception):
    """Raised when a transition or override conflicts with current row state."""


class StaffValidationError(ValueError):
    """Raised when staff input fails validation against domain/schema rules."""


def _now_app_utc() -> datetime:
    return datetime.combine(
        settings.app_today,
        datetime.now(timezone.utc).time(),
        tzinfo=timezone.utc,
    )


def _format_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _clean_reason(reason: str) -> str:
    cleaned = reason.strip()
    if len(cleaned) < 3:
        raise StaffValidationError("Reason must be at least 3 non-whitespace characters.")
    if len(cleaned) > 1000:
        raise StaffValidationError("Reason must not exceed 1000 characters.")
    return cleaned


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


def _lock_order_and_item(
    conn: psycopg.Connection,
    *,
    customer_id: int,
    order_id: int,
    order_item_id: int | None,
) -> None:
    """Acquire FOR UPDATE locks in canonical order (orders -> order_items)."""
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
            raise StaffNotFoundError("Order not found for this complaint.")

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
                raise StaffNotFoundError("Order item not found for this complaint.")


def list_staff_cases(
    conn: psycopg.Connection,
    *,
    status_filter: str | None = None,
    complaint_type_filter: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Return paginated staff case queue with customer, order, item, and actions."""
    clauses: list[str] = []
    params: list[Any] = []

    if status_filter is not None:
        normalized_status = status_filter.strip().lower()
        if normalized_status not in ALLOWED_COMPLAINT_STATUSES:
            raise StaffValidationError(
                "status must be one of: open, awaiting_human, awaiting_customer, resolved, reopened."
            )
        clauses.append("c.status = %s")
        params.append(normalized_status)

    if complaint_type_filter is not None:
        normalized_type = complaint_type_filter.strip().lower()
        if normalized_type not in ALLOWED_COMPLAINT_TYPES:
            raise StaffValidationError(
                "complaint_type must be one of: delayed, damaged, missing_item, wrong_item, refund_delay, unclear."
            )
        clauses.append("c.complaint_type = %s")
        params.append(normalized_type)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with conn.cursor() as cur:
        cur.execute(
            f"SELECT COUNT(*) FROM complaints c {where_sql};",
            tuple(params),
        )
        total = cur.fetchone()[0]

        cur.execute(
            f"""
            SELECT
                c.id,
                c.status,
                c.complaint_type,
                c.sentiment,
                c.urgency,
                c.message,
                c.photo_path IS NOT NULL AS has_photo,
                c.created_at,
                cu.id AS customer_id,
                cu.name AS customer_name,
                cu.email AS customer_email,
                o.id AS order_id,
                o.status AS order_status,
                o.ordered_at,
                o.promised_date,
                o.delivered_at,
                oi.id AS item_id,
                oi.product_id,
                p.name AS product_name,
                p.stock AS product_stock,
                oi.quantity AS item_quantity,
                oi.unit_price AS item_unit_price
            FROM complaints c
            JOIN customers cu ON cu.id = c.customer_id
            JOIN orders o ON o.id = c.order_id
            LEFT JOIN order_items oi ON oi.id = c.order_item_id AND oi.order_id = c.order_id
            LEFT JOIN products p ON p.id = oi.product_id
            {where_sql}
            ORDER BY c.created_at DESC, c.id DESC
            LIMIT %s OFFSET %s;
            """,
            tuple(params) + (limit, offset),
        )
        case_rows = cur.fetchall()

        complaint_ids = [row[0] for row in case_rows]
        actions_by_complaint: dict[int, list[dict[str, Any]]] = {cid: [] for cid in complaint_ids}
        if complaint_ids:
            cur.execute(
                """
                SELECT
                    id,
                    complaint_id,
                    action_type,
                    policy_rule_id,
                    amount,
                    reason,
                    status,
                    reviewed_by,
                    created_at
                FROM recovery_actions
                WHERE complaint_id = ANY(%s)
                ORDER BY id ASC;
                """,
                (complaint_ids,),
            )
            for (
                aid,
                cid,
                action_type,
                policy_rule_id,
                amount,
                reason,
                action_status,
                reviewed_by,
                action_created_at,
            ) in cur.fetchall():
                actions_by_complaint[cid].append(
                    {
                        "id": aid,
                        "action_type": action_type,
                        "policy_rule_id": policy_rule_id,
                        "amount": _format_decimal(amount),
                        "reason": reason,
                        "status": action_status,
                        "reviewed_by": reviewed_by,
                        "created_at": action_created_at,
                    }
                )

    items: list[dict[str, Any]] = []
    for row in case_rows:
        (
            cid,
            c_status,
            c_type,
            sentiment,
            urgency,
            message,
            has_photo,
            c_created_at,
            cust_id,
            cust_name,
            cust_email,
            order_id,
            order_status,
            ordered_at,
            promised_date,
            delivered_at,
            item_id,
            product_id,
            product_name,
            product_stock,
            item_qty,
            item_unit_price,
        ) = row

        item_obj = None
        if item_id is not None:
            item_obj = {
                "id": item_id,
                "product_id": product_id,
                "product_name": product_name,
                "product_stock": product_stock,
                "quantity": item_qty,
                "unit_price": _format_decimal(item_unit_price),
            }

        items.append(
            {
                "id": cid,
                "status": c_status,
                "complaint_type": c_type,
                "sentiment": sentiment,
                "urgency": urgency,
                "message": message,
                "has_photo": bool(has_photo),
                "created_at": c_created_at,
                "customer": {
                    "id": cust_id,
                    "name": cust_name,
                    "email": cust_email,
                },
                "order": {
                    "id": order_id,
                    "status": order_status,
                    "ordered_at": ordered_at,
                    "promised_date": promised_date,
                    "delivered_at": delivered_at,
                },
                "item": item_obj,
                "recovery_actions": actions_by_complaint.get(cid, []),
            }
        )

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items,
    }


def load_complaint_photo_bytes(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    base_dir: Path | None = None,
) -> tuple[bytes, str]:
    """Safely load a complaint photo strictly from inside the private upload directory."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT photo_path
            FROM complaints
            WHERE id = %s;
            """,
            (complaint_id,),
        )
        row = cur.fetchone()

    if row is None:
        raise StaffNotFoundError("Complaint not found.")

    stored_rel: str | None = row[0]
    if not stored_rel:
        raise StaffNotFoundError("No photo attached to this complaint.")

    if "\x00" in stored_rel or "\\" in stored_rel or ".." in stored_rel:
        raise StaffNotFoundError("Photo is unavailable.")

    parts = stored_rel.split("/")
    if len(parts) != 2 or parts[0] != "complaints" or not parts[1]:
        raise StaffNotFoundError("Photo is unavailable.")

    filename = parts[1]
    ext = Path(filename).suffix.lower()
    media_type = _MEDIA_TYPE_BY_EXT.get(ext)
    if media_type is None:
        raise StaffNotFoundError("Photo is unavailable.")

    target_dir = (base_dir or settings.upload_dir).resolve()
    candidate_raw = target_dir / filename
    if candidate_raw.is_symlink():
        raise StaffNotFoundError("Photo is unavailable.")

    candidate = candidate_raw.resolve()
    try:
        candidate.relative_to(target_dir)
    except ValueError as exc:
        raise StaffNotFoundError("Photo is unavailable.") from exc

    if not candidate.is_file():
        raise StaffNotFoundError("Photo is unavailable.")

    return candidate.read_bytes(), media_type


def _load_complaint_action_meta(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    action_id: int,
) -> tuple[int, int, int | None]:
    """Return (customer_id, order_id, order_item_id) after verifying action belongs to complaint."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT customer_id, order_id, order_item_id
            FROM complaints
            WHERE id = %s;
            """,
            (complaint_id,),
        )
        comp = cur.fetchone()
        if comp is None:
            raise StaffNotFoundError("Complaint not found.")

        cur.execute(
            """
            SELECT id
            FROM recovery_actions
            WHERE id = %s AND complaint_id = %s;
            """,
            (action_id, complaint_id),
        )
        if cur.fetchone() is None:
            raise StaffNotFoundError("Recovery action not found for this complaint.")

    return comp[0], comp[1], comp[2]


ALLOWED_FAILED_ACTION_REVIEWS = frozenset({"acknowledged", "dismissed"})


def _validate_acknowledged_failed_payment_ids(
    raw_ids: list[int] | None,
) -> frozenset[int] | None:
    if raw_ids is None:
        return None
    seen: set[int] = set()
    for pid in raw_ids:
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise StaffValidationError(
                "acknowledged_failed_payment_ids must contain positive integer payment IDs."
            )
        if pid in seen:
            raise StaffValidationError(
                f"Duplicate payment ID {pid} in acknowledged_failed_payment_ids."
            )
        seen.add(pid)
    return frozenset(seen)


def approve_recovery_action(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    action_id: int,
    staff_id: int,
    staff_email: str,
    reason: str,
    acknowledged_failed_payment_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Approve one 'pending_approval' action and execute it via Stage 4 executor.

    Lock order: orders -> order_items -> recovery_actions (-> payments/products).
    For refund actions on orders with failed payment records, requires explicit
    staff acknowledgement of every exact failed payment ID.
    Never duplicates refund or inventory logic.
    Does not commit or close conn.
    """
    cleaned_reason = _clean_reason(reason)
    ack_ids = _validate_acknowledged_failed_payment_ids(acknowledged_failed_payment_ids)
    ts = _now_app_utc()

    customer_id, order_id, order_item_id = _load_complaint_action_meta(
        conn, complaint_id=complaint_id, action_id=action_id
    )
    _lock_order_and_item(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT action_type, amount, status
            FROM recovery_actions
            WHERE id = %s AND complaint_id = %s
            FOR UPDATE;
            """,
            (action_id, complaint_id),
        )
        row = cur.fetchone()
        if row is None:
            raise StaffNotFoundError("Recovery action not found for this complaint.")

        action_type, amount, current_status = row
        if current_status != "pending_approval":
            raise StaffConflictError(
                f"Only 'pending_approval' actions can be approved (current status='{current_status}')."
            )

        # Requirement A: lock and inspect current payments for refund actions
        # before transitioning status so unacknowledged/stale acknowledgements
        # keep the action safely in 'pending_approval'.
        exec_ack_ids: frozenset[int] | None = None
        if action_type == "refund":
            cur.execute(
                """
                SELECT id, status
                FROM payments
                WHERE order_id = %s
                ORDER BY id ASC
                FOR UPDATE;
                """,
                (order_id,),
            )
            payment_rows = cur.fetchall()
            paid_count = sum(1 for _, p_status in payment_rows if p_status == "paid")
            current_failed_ids = frozenset(
                pid for pid, p_status in payment_rows if p_status == "failed"
            )

            if paid_count != 1:
                raise StaffConflictError(
                    "Refund approval requires exactly one paid payment on the order "
                    f"(found {paid_count})."
                )

            if current_failed_ids:
                if ack_ids is None:
                    raise StaffConflictError(
                        "Order has failed payment record(s); staff must explicitly acknowledge "
                        f"all failed payment IDs: {sorted(current_failed_ids)}."
                    )
                if ack_ids != current_failed_ids:
                    missing = sorted(current_failed_ids - ack_ids)
                    unexpected = sorted(ack_ids - current_failed_ids)
                    raise StaffConflictError(
                        "Acknowledged failed payment IDs do not match current failed payments "
                        f"(missing={missing}, stale_or_invalid={unexpected})."
                    )
                exec_ack_ids = ack_ids
            elif ack_ids:
                raise StaffConflictError(
                    "Payment state has changed; acknowledged failed payment IDs "
                    f"{sorted(ack_ids)} are no longer failed. Please revalidate."
                )
        elif ack_ids is not None:
            raise StaffValidationError(
                "acknowledged_failed_payment_ids is only valid for 'refund' actions."
            )

        cur.execute(
            """
            UPDATE recovery_actions
            SET status = 'approved', reviewed_by = %s
            WHERE id = %s
              AND complaint_id = %s
              AND status = 'pending_approval'
            RETURNING id;
            """,
            (staff_id, action_id, complaint_id),
        )
        if cur.fetchone() is None:
            raise StaffConflictError("Recovery action is no longer pending approval.")

    if exec_ack_ids:
        _write_audit_log(
            conn,
            complaint_id=complaint_id,
            step="staff_failed_payment_acknowledged",
            details={
                "action_id": action_id,
                "acknowledged_failed_payment_ids": sorted(exec_ack_ids),
                "staff_id": staff_id,
                "staff_email": staff_email,
                "reason": cleaned_reason,
                "acknowledged_at": ts.isoformat(),
            },
            created_at=ts,
        )

    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="staff_action_approved",
        details={
            "action_id": action_id,
            "action_type": action_type,
            "amount": _format_decimal(amount),
            "staff_id": staff_id,
            "staff_email": staff_email,
            "reason": cleaned_reason,
            "approved_at": ts.isoformat(),
        },
        created_at=ts,
    )

    try:
        exec_result = execute_recovery_action(
            conn,
            action_id=action_id,
            executed_at=ts,
            acknowledged_failed_payment_ids=exec_ack_ids,
        )
    except ActionExecutionError as exc:
        raise StaffConflictError(str(exc)) from exc

    # Exact complaint status rules:
    # - Case 1: unreviewed failed or pending actions remain -> awaiting_human
    # - Case 2: all failed actions dismissed, no action succeeded -> awaiting_human
    # - Case 3: >= 1 succeeded ('done'), no pending or unreviewed failed -> awaiting_customer
    # - Never mark 'resolved' here (customer confirmation belongs to Stage 6).
    with conn.cursor() as cur:
        if exec_result.status == "done":
            cur.execute(
                """
                SELECT COUNT(*)
                FROM recovery_actions
                WHERE complaint_id = %s
                  AND status = 'pending_approval';
                """,
                (complaint_id,),
            )
            remaining_pending = cur.fetchone()[0]

            cur.execute(
                """
                SELECT COUNT(*)
                FROM recovery_actions ra
                WHERE ra.complaint_id = %s
                  AND ra.status = 'failed'
                  AND NOT EXISTS (
                    SELECT 1
                    FROM audit_log al
                    WHERE al.complaint_id = ra.complaint_id
                      AND al.step = 'staff_failed_action_reviewed'
                      AND al.details->>'action_id' = ra.id::text
                  );
                """,
                (complaint_id,),
            )
            unreviewed_failed = cur.fetchone()[0]

            new_complaint_status = (
                "awaiting_human"
                if (remaining_pending > 0 or unreviewed_failed > 0)
                else "awaiting_customer"
            )
        else:
            new_complaint_status = "awaiting_human"

        cur.execute(
            """
            UPDATE complaints
            SET status = %s
            WHERE id = %s
            RETURNING status;
            """,
            (new_complaint_status, complaint_id),
        )
        final_complaint_status = cur.fetchone()[0]

    return {
        "complaint_id": complaint_id,
        "complaint_status": final_complaint_status,
        "action_id": action_id,
        "action_type": action_type,
        "action_status": exec_result.status,
        "reviewed_by": staff_id,
        "executed": exec_result.executed,
        "execution_message": exec_result.message,
        "refund_id": exec_result.refund_id,
        "product_id": exec_result.product_id,
        "quantity_deducted": exec_result.quantity_deducted,
        "remaining_stock": exec_result.remaining_stock,
    }


def reject_recovery_action(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    action_id: int,
    staff_id: int,
    staff_email: str,
    reason: str,
) -> dict[str, Any]:
    """Reject one 'pending_approval' action without executing it.

    Lock order: orders -> order_items -> recovery_actions.
    Does not commit or close conn.
    """
    cleaned_reason = _clean_reason(reason)
    ts = _now_app_utc()

    customer_id, order_id, order_item_id = _load_complaint_action_meta(
        conn, complaint_id=complaint_id, action_id=action_id
    )
    _lock_order_and_item(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT action_type, amount, status
            FROM recovery_actions
            WHERE id = %s AND complaint_id = %s
            FOR UPDATE;
            """,
            (action_id, complaint_id),
        )
        row = cur.fetchone()
        if row is None:
            raise StaffNotFoundError("Recovery action not found for this complaint.")

        action_type, amount, current_status = row
        if current_status != "pending_approval":
            raise StaffConflictError(
                f"Only 'pending_approval' actions can be rejected (current status='{current_status}')."
            )

        cur.execute(
            """
            UPDATE recovery_actions
            SET status = 'rejected', reviewed_by = %s
            WHERE id = %s
              AND complaint_id = %s
              AND status = 'pending_approval'
            RETURNING id;
            """,
            (staff_id, action_id, complaint_id),
        )
        if cur.fetchone() is None:
            raise StaffConflictError("Recovery action is no longer pending approval.")

        cur.execute("SELECT status FROM complaints WHERE id = %s;", (complaint_id,))
        complaint_status = cur.fetchone()[0]

    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="staff_action_rejected",
        details={
            "action_id": action_id,
            "action_type": action_type,
            "amount": _format_decimal(amount),
            "staff_id": staff_id,
            "staff_email": staff_email,
            "reason": cleaned_reason,
            "rejected_at": ts.isoformat(),
        },
        created_at=ts,
    )

    return {
        "complaint_id": complaint_id,
        "complaint_status": complaint_status,
        "action_id": action_id,
        "action_type": action_type,
        "action_status": "rejected",
        "reviewed_by": staff_id,
        "executed": False,
        "reason": cleaned_reason,
    }


def _validate_override_amount(action_type: str, amount: Decimal | None) -> Decimal | None:
    if action_type in _AMOUNT_REQUIRED_ACTIONS:
        if amount is None:
            raise StaffValidationError(f"amount is required for '{action_type}' override.")
        try:
            dec = Decimal(str(amount)) if not isinstance(amount, Decimal) else amount
        except InvalidOperation as exc:
            raise StaffValidationError("Invalid amount value.") from exc
        if not dec.is_finite() or dec <= Decimal("0"):
            raise StaffValidationError("amount must be a positive finite decimal.")
        if dec > _MAX_NUMERIC_10_2:
            raise StaffValidationError("amount exceeds maximum allowed NUMERIC(10,2) value.")
        exponent = dec.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -2:
            raise StaffValidationError("amount must have at most 2 decimal places.")
        return dec.quantize(Decimal("0.01"))

    if amount is not None:
        raise StaffValidationError(f"amount must be null for '{action_type}' override.")
    return None


def create_manual_override(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    action_type: str,
    amount: Decimal | None,
    reason: str,
    staff_id: int,
    staff_email: str,
) -> dict[str, Any]:
    """Create a manual staff override recovery action in 'pending_approval' state.

    Never executes the override immediately and never alters prior policy records.
    Respects the schema's `one_live_action` partial unique index.
    Does not commit or close conn.
    """
    normalized_type = action_type.strip().lower()
    if normalized_type not in ALLOWED_ACTION_TYPES:
        raise StaffValidationError(
            "action_type must be one of: apology, priority_ticket, coupon, refund, replacement, reship."
        )
    validated_amount = _validate_override_amount(normalized_type, amount)
    cleaned_reason = _clean_reason(reason)
    ts = _now_app_utc()

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT customer_id, order_id, order_item_id
            FROM complaints
            WHERE id = %s;
            """,
            (complaint_id,),
        )
        meta = cur.fetchone()
    if meta is None:
        raise StaffNotFoundError("Complaint not found.")

    customer_id, order_id, order_item_id = meta
    if normalized_type in ("replacement", "reship") and order_item_id is None:
        raise StaffValidationError(
            f"Complaint must reference an order item for '{normalized_type}' override."
        )

    _lock_order_and_item(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT status
            FROM complaints
            WHERE id = %s
            FOR UPDATE;
            """,
            (complaint_id,),
        )
        current_status = cur.fetchone()[0]
        if current_status not in ELIGIBLE_OVERRIDE_STATUSES:
            raise StaffConflictError(
                f"Complaint status '{current_status}' is not eligible for manual override "
                "(must be 'awaiting_human' or 'reopened')."
            )

        # Pre-check live action uniqueness matching `one_live_action` index
        cur.execute(
            """
            SELECT id, status
            FROM recovery_actions
            WHERE complaint_id = %s
              AND action_type = %s
              AND status IN ('pending_approval', 'approved', 'done');
            """,
            (complaint_id, normalized_type),
        )
        existing = cur.fetchone()
        if existing is not None:
            raise StaffConflictError(
                f"A live '{normalized_type}' action already exists for this complaint "
                f"(action_id={existing[0]}, status='{existing[1]}')."
            )

        try:
            with conn.transaction():
                cur.execute(
                    """
                    INSERT INTO recovery_actions (
                        complaint_id,
                        policy_rule_id,
                        action_type,
                        amount,
                        reason,
                        status,
                        reviewed_by,
                        created_at
                    )
                    VALUES (%s, NULL, %s, %s, %s, 'pending_approval', %s, %s)
                    RETURNING id;
                    """,
                    (
                        complaint_id,
                        normalized_type,
                        validated_amount,
                        cleaned_reason,
                        staff_id,
                        ts,
                    ),
                )
                action_id = cur.fetchone()[0]
        except psycopg.errors.UniqueViolation as exc:
            raise StaffConflictError(
                f"A live '{normalized_type}' action already exists for this complaint."
            ) from exc

        if current_status != "awaiting_human":
            cur.execute(
                """
                UPDATE complaints
                SET status = 'awaiting_human'
                WHERE id = %s;
                """,
                (complaint_id,),
            )

    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="staff_override_created",
        details={
            "action_id": action_id,
            "action_type": normalized_type,
            "amount": _format_decimal(validated_amount),
            "status": "pending_approval",
            "policy_rule_id": None,
            "staff_id": staff_id,
            "staff_email": staff_email,
            "reason": cleaned_reason,
            "previous_complaint_status": current_status,
            "created_at": ts.isoformat(),
        },
        created_at=ts,
    )

    return {
        "complaint_id": complaint_id,
        "complaint_status": "awaiting_human",
        "action_id": action_id,
        "action_type": normalized_type,
        "policy_rule_id": None,
        "amount": _format_decimal(validated_amount),
        "reason": cleaned_reason,
        "status": "pending_approval",
        "reviewed_by": staff_id,
        "executed": False,
        "created_at": ts,
    }


def review_failed_action(
    conn: psycopg.Connection,
    *,
    complaint_id: int,
    action_id: int,
    staff_id: int,
    staff_email: str,
    decision: str,
    reason: str,
) -> dict[str, Any]:
    """Explicitly acknowledge or dismiss a 'failed' recovery action with audit trail.

    Rules enforced:
    - recovery_actions.status remains 'failed' (never silently modified).
    - Never re-executes the failed action.
    - Prevents duplicate or contradictory repeated reviews (409 Conflict).
    - Dismissal/acknowledgement alone NEVER transitions the complaint to
      'awaiting_customer' or 'resolved' (complaint stays in its current status).
    Does not commit or close conn.
    """
    normalized_decision = decision.strip().lower()
    if normalized_decision not in ALLOWED_FAILED_ACTION_REVIEWS:
        raise StaffValidationError("decision must be either 'acknowledged' or 'dismissed'.")
    cleaned_reason = _clean_reason(reason)
    ts = _now_app_utc()

    customer_id, order_id, order_item_id = _load_complaint_action_meta(
        conn, complaint_id=complaint_id, action_id=action_id
    )
    _lock_order_and_item(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT action_type, status
            FROM recovery_actions
            WHERE id = %s AND complaint_id = %s
            FOR UPDATE;
            """,
            (action_id, complaint_id),
        )
        row = cur.fetchone()
        if row is None:
            raise StaffNotFoundError("Recovery action not found for this complaint.")

        action_type, current_status = row
        if current_status != "failed":
            raise StaffConflictError(
                f"Only 'failed' recovery actions can be reviewed/dismissed "
                f"(current status='{current_status}')."
            )

        # Prevent duplicate or contradictory repeated reviews of the same failed action
        cur.execute(
            """
            SELECT details->>'decision'
            FROM audit_log
            WHERE complaint_id = %s
              AND step = 'staff_failed_action_reviewed'
              AND details->>'action_id' = %s
            LIMIT 1;
            """,
            (complaint_id, str(action_id)),
        )
        existing = cur.fetchone()
        if existing is not None:
            raise StaffConflictError(
                f"Failed action {action_id} has already been reviewed "
                f"(decision='{existing[0]}')."
            )

        cur.execute("SELECT status FROM complaints WHERE id = %s;", (complaint_id,))
        complaint_status = cur.fetchone()[0]

    _write_audit_log(
        conn,
        complaint_id=complaint_id,
        step="staff_failed_action_reviewed",
        details={
            "action_id": action_id,
            "action_type": action_type,
            "decision": normalized_decision,
            "staff_id": staff_id,
            "staff_email": staff_email,
            "reason": cleaned_reason,
            "reviewed_at": ts.isoformat(),
        },
        created_at=ts,
    )

    return {
        "complaint_id": complaint_id,
        "complaint_status": complaint_status,
        "action_id": action_id,
        "action_type": action_type,
        "action_status": "failed",
        "decision": normalized_decision,
        "reviewed_by": staff_id,
        "reason": cleaned_reason,
        "reviewed_at": ts,
    }
