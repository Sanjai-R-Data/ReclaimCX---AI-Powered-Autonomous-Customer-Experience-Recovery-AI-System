"""Safe, idempotent simulated recovery-action executor (Stage 4).

Executes only recovery actions whose status is currently 'approved'.
Designed to be shared by:
- Automatically policy-approved actions (Stage 3 integration)
- Staff-approved actions (Stage 5)

Never commits or closes the caller-owned psycopg.Connection.
Never connects to real payment gateways or shipping providers.
Never marks a complaint 'resolved' (verification belongs to Stage 6).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

ALLOWED_ACTION_TYPES = frozenset(
    {"apology", "priority_ticket", "coupon", "refund", "replacement", "reship"}
)


class ActionExecutionError(Exception):
    """Raised when a recovery action is missing or not in 'approved' state."""


@dataclass(frozen=True)
class ExecutionResult:
    action_id: int
    complaint_id: int
    action_type: str
    status: str  # 'done' | 'failed'
    executed: bool
    message: str
    refund_id: int | None = None
    product_id: int | None = None
    quantity_deducted: int | None = None
    remaining_stock: int | None = None


def _format_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _write_audit(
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


def _mark_action_status(
    conn: psycopg.Connection,
    *,
    action_id: int,
    new_status: str,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE recovery_actions
            SET status = %s
            WHERE id = %s
              AND status = 'approved'
            RETURNING id;
            """,
            (new_status, action_id),
        )
        if cur.fetchone() is None:
            raise ActionExecutionError(
                f"Recovery action {action_id} could not transition from 'approved' to '{new_status}'."
            )


def _fail_business_precondition(
    conn: psycopg.Connection,
    *,
    action_id: int,
    complaint_id: int,
    action_type: str,
    message: str,
    created_at: datetime,
    extra_details: dict[str, Any] | None = None,
) -> ExecutionResult:
    _mark_action_status(conn, action_id=action_id, new_status="failed")
    details: dict[str, Any] = {
        "action_id": action_id,
        "action_type": action_type,
        "status": "failed",
        "reason": message,
        "simulated": True,
    }
    if extra_details:
        details.update(extra_details)
    _write_audit(
        conn,
        complaint_id=complaint_id,
        step="action_execution_failed",
        details=details,
        created_at=created_at,
    )
    return ExecutionResult(
        action_id=action_id,
        complaint_id=complaint_id,
        action_type=action_type,
        status="failed",
        executed=False,
        message=message,
    )


def _execute_refund(
    conn: psycopg.Connection,
    *,
    action_id: int,
    complaint_id: int,
    order_id: int,
    amount: Decimal | None,
    created_at: datetime,
    acknowledged_failed_payment_ids: frozenset[int] | None = None,
) -> ExecutionResult:
    if amount is None or not isinstance(amount, Decimal) or not amount.is_finite() or amount <= Decimal("0"):
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message="Refund amount is missing or invalid.",
            created_at=created_at,
        )

    # Guard against duplicate refund creation for this recovery action (column + audit)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id
            FROM refunds
            WHERE recovery_action_id = %s
            LIMIT 1;
            """,
            (action_id,),
        )
        if cur.fetchone() is not None:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type="refund",
                message="A refund is already linked to this recovery action.",
                created_at=created_at,
            )

        cur.execute(
            """
            SELECT details->>'refund_id'
            FROM audit_log
            WHERE complaint_id = %s
              AND step = 'action_executed'
              AND details->>'action_id' = %s
              AND details ? 'refund_id'
            LIMIT 1;
            """,
            (complaint_id, str(action_id)),
        )
        if cur.fetchone() is not None:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type="refund",
                message="A refund has already been recorded for this recovery action.",
                created_at=created_at,
            )

        # Lock order payments in deterministic order (after orders -> order_items -> recovery_actions)
        cur.execute(
            """
            SELECT id, amount, status
            FROM payments
            WHERE order_id = %s
            ORDER BY id ASC
            FOR UPDATE;
            """,
            (order_id,),
        )
        payments = cur.fetchall()

    if not payments:
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message="No payment record found for this order.",
            created_at=created_at,
        )

    current_failed_ids = frozenset(pid for pid, _, p_status in payments if p_status == "failed")
    if current_failed_ids:
        if acknowledged_failed_payment_ids is None:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type="refund",
                message="Order has a failed payment record; cannot execute simulated refund.",
                created_at=created_at,
                extra_details={"current_failed_payment_ids": sorted(current_failed_ids)},
            )
        if acknowledged_failed_payment_ids != current_failed_ids:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type="refund",
                message=(
                    "Failed payment records do not match staff acknowledgement; "
                    "fresh staff revalidation is required."
                ),
                created_at=created_at,
                extra_details={
                    "current_failed_payment_ids": sorted(current_failed_ids),
                    "acknowledged_failed_payment_ids": sorted(acknowledged_failed_payment_ids),
                },
            )
    elif acknowledged_failed_payment_ids:
        # Staff acknowledged failed payment(s) that are no longer failed/present
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message=(
                "Payment state changed since staff acknowledgement; "
                "fresh staff revalidation is required."
            ),
            created_at=created_at,
            extra_details={
                "current_failed_payment_ids": [],
                "acknowledged_failed_payment_ids": sorted(acknowledged_failed_payment_ids),
            },
        )
    paid_payments = [(pid, p_amt) for pid, p_amt, p_status in payments if p_status == "paid"]
    if len(paid_payments) != 1:
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message="Expected exactly one paid payment record for simulated refund.",
            created_at=created_at,
            extra_details={"paid_payment_count": len(paid_payments)},
        )

    payment_id, payment_amount = paid_payments[0]
    if amount > payment_amount:
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message="Refund amount exceeds the original payment amount.",
            created_at=created_at,
            extra_details={
                "refund_amount": _format_decimal(amount),
                "payment_amount": _format_decimal(payment_amount),
            },
        )

    # Under the held payments FOR UPDATE lock, verify cumulative non-failed refunds
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(amount), 0)
            FROM refunds
            WHERE payment_id = %s
              AND status IN ('pending', 'completed');
            """,
            (payment_id,),
        )
        existing_refund_total: Decimal = cur.fetchone()[0]

    if existing_refund_total + amount > payment_amount:
        remaining_refundable = payment_amount - existing_refund_total
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message=(
                f"Cumulative refunds (₹{existing_refund_total + amount:.2f}) would exceed "
                f"the original payment amount (₹{payment_amount:.2f})."
            ),
            created_at=created_at,
            extra_details={
                "payment_id": payment_id,
                "existing_refund_total": _format_decimal(existing_refund_total),
                "refund_amount": _format_decimal(amount),
                "payment_amount": _format_decimal(payment_amount),
                "remaining_refundable": _format_decimal(remaining_refundable),
            },
        )

    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO refunds (
                        payment_id,
                        amount,
                        status,
                        requested_at,
                        completed_at,
                        recovery_action_id
                    )
                    VALUES (%s, %s, 'completed', %s, %s, %s)
                    RETURNING id;
                    """,
                    (payment_id, amount, created_at, created_at, action_id),
                )
                refund_id = cur.fetchone()[0]
    except psycopg.errors.UniqueViolation:
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type="refund",
            message="A refund is already linked to this recovery action.",
            created_at=created_at,
        )

    _mark_action_status(conn, action_id=action_id, new_status="done")
    message = f"Simulated refund #{refund_id} of ₹{amount:.2f} completed."
    audit_details: dict[str, Any] = {
        "action_id": action_id,
        "action_type": "refund",
        "status": "done",
        "simulated": True,
        "payment_id": payment_id,
        "refund_id": refund_id,
        "recovery_action_id": action_id,
        "amount": _format_decimal(amount),
    }
    if current_failed_ids:
        audit_details["acknowledged_failed_payment_ids"] = sorted(current_failed_ids)
    _write_audit(
        conn,
        complaint_id=complaint_id,
        step="action_executed",
        details=audit_details,
        created_at=created_at,
    )
    return ExecutionResult(
        action_id=action_id,
        complaint_id=complaint_id,
        action_type="refund",
        status="done",
        executed=True,
        message=message,
        refund_id=refund_id,
    )


def _execute_inventory_action(
    conn: psycopg.Connection,
    *,
    action_id: int,
    complaint_id: int,
    order_id: int,
    order_item_id: int | None,
    action_type: str,
    created_at: datetime,
) -> ExecutionResult:
    if order_item_id is None:
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type=action_type,
            message=f"Order item is required to execute {action_type}.",
            created_at=created_at,
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT oi.product_id, oi.quantity
            FROM order_items oi
            WHERE oi.id = %s AND oi.order_id = %s;
            """,
            (order_item_id, order_id),
        )
        item_row = cur.fetchone()
        if item_row is None:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type=action_type,
                message="Order item record not found for this order.",
                created_at=created_at,
            )

        product_id, quantity = item_row
        if quantity is None or quantity <= 0:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type=action_type,
                message="Order item quantity is invalid.",
                created_at=created_at,
            )

        # Lock product row in canonical order (last in lock hierarchy)
        cur.execute(
            """
            SELECT stock
            FROM products
            WHERE id = %s
            FOR UPDATE;
            """,
            (product_id,),
        )
        prod_row = cur.fetchone()
        if prod_row is None:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type=action_type,
                message="Product record not found.",
                created_at=created_at,
            )
        available_stock = prod_row[0]

        # Conditional stock decrement guarantees stock never drops below zero
        cur.execute(
            """
            UPDATE products
            SET stock = stock - %s
            WHERE id = %s
              AND stock >= %s
            RETURNING stock;
            """,
            (quantity, product_id, quantity),
        )
        updated_row = cur.fetchone()
        if updated_row is None:
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type=action_type,
                message=(
                    f"Insufficient stock for simulated {action_type}: "
                    f"required {quantity}, available {available_stock}."
                ),
                created_at=created_at,
                extra_details={
                    "product_id": product_id,
                    "required_quantity": quantity,
                    "available_stock": available_stock,
                },
            )
        remaining_stock = updated_row[0]

    _mark_action_status(conn, action_id=action_id, new_status="done")
    message = (
        f"Simulated {action_type} completed: reserved {quantity} unit(s) "
        f"of product #{product_id} (remaining stock: {remaining_stock})."
    )
    _write_audit(
        conn,
        complaint_id=complaint_id,
        step="action_executed",
        details={
            "action_id": action_id,
            "action_type": action_type,
            "status": "done",
            "simulated": True,
            "product_id": product_id,
            "quantity_deducted": quantity,
            "remaining_stock": remaining_stock,
        },
        created_at=created_at,
    )
    return ExecutionResult(
        action_id=action_id,
        complaint_id=complaint_id,
        action_type=action_type,
        status="done",
        executed=True,
        message=message,
        product_id=product_id,
        quantity_deducted=quantity,
        remaining_stock=remaining_stock,
    )


def _execute_record_only_action(
    conn: psycopg.Connection,
    *,
    action_id: int,
    complaint_id: int,
    action_type: str,
    amount: Decimal | None,
    created_at: datetime,
) -> ExecutionResult:
    if action_type == "coupon":
        if amount is None or not isinstance(amount, Decimal) or not amount.is_finite() or amount <= Decimal("0"):
            return _fail_business_precondition(
                conn,
                action_id=action_id,
                complaint_id=complaint_id,
                action_type="coupon",
                message="Coupon amount is missing or invalid.",
                created_at=created_at,
            )

    _mark_action_status(conn, action_id=action_id, new_status="done")
    if action_type == "coupon":
        message = f"Simulated coupon of ₹{amount:.2f} recorded."
    elif action_type == "apology":
        message = "Simulated apology recorded."
    else:
        message = "Simulated priority ticket recorded."

    _write_audit(
        conn,
        complaint_id=complaint_id,
        step="action_executed",
        details={
            "action_id": action_id,
            "action_type": action_type,
            "status": "done",
            "simulated": True,
            "amount": _format_decimal(amount),
        },
        created_at=created_at,
    )
    return ExecutionResult(
        action_id=action_id,
        complaint_id=complaint_id,
        action_type=action_type,
        status="done",
        executed=True,
        message=message,
    )


def execute_recovery_action(
    conn: psycopg.Connection,
    *,
    action_id: int,
    executed_at: datetime | None = None,
    acknowledged_failed_payment_ids: frozenset[int] | None = None,
) -> ExecutionResult:
    """Execute one 'approved' recovery action safely inside caller's transaction.

    Lock order (consistent with Stage 3 to prevent deadlocks):
        orders -> order_items -> recovery_actions -> payments / products

    Raises:
        ActionExecutionError: if the action does not exist, references invalid
            complaint/order/item relationships, or is not in 'approved' status.
        psycopg.Error: propagated to caller for full atomic transaction rollback.
    """
    ts = executed_at or datetime.now(timezone.utc)

    # 1. Read identifiers without lock so we can acquire locks in canonical order
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT ra.complaint_id, c.customer_id, c.order_id, c.order_item_id
            FROM recovery_actions ra
            JOIN complaints c ON c.id = ra.complaint_id
            WHERE ra.id = %s;
            """,
            (action_id,),
        )
        meta = cur.fetchone()
    if meta is None:
        raise ActionExecutionError(f"Recovery action {action_id} not found.")

    complaint_id, customer_id, order_id, order_item_id = meta

    # 2. Acquire locks in canonical order: orders -> order_items -> recovery_actions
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
            raise ActionExecutionError(
                f"Order {order_id} for recovery action {action_id} was not found or ownership mismatch."
            )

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
                raise ActionExecutionError(
                    f"Order item {order_item_id} does not belong to order {order_id}."
                )

        # Re-read action state under row lock (READ COMMITTED sees latest committed status)
        cur.execute(
            """
            SELECT action_type, amount, status
            FROM recovery_actions
            WHERE id = %s AND complaint_id = %s
            FOR UPDATE;
            """,
            (action_id, complaint_id),
        )
        action_row = cur.fetchone()

    if action_row is None:
        raise ActionExecutionError(f"Recovery action {action_id} not found.")

    action_type, amount, current_status = action_row

    # 3. Strict human-approval & idempotency boundary
    if current_status != "approved":
        raise ActionExecutionError(
            f"Recovery action {action_id} cannot be executed (status='{current_status}')."
        )
    if action_type not in ALLOWED_ACTION_TYPES:
        return _fail_business_precondition(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            action_type=str(action_type),
            message=f"Unsupported recovery action type '{action_type}'.",
            created_at=ts,
        )

    # 4. Dispatch simulated execution by action type
    if action_type == "refund":
        return _execute_refund(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            order_id=order_id,
            amount=amount,
            created_at=ts,
            acknowledged_failed_payment_ids=acknowledged_failed_payment_ids,
        )
    if action_type in ("replacement", "reship"):
        return _execute_inventory_action(
            conn,
            action_id=action_id,
            complaint_id=complaint_id,
            order_id=order_id,
            order_item_id=order_item_id,
            action_type=action_type,
            created_at=ts,
        )
    return _execute_record_only_action(
        conn,
        action_id=action_id,
        complaint_id=complaint_id,
        action_type=action_type,
        amount=amount,
        created_at=ts,
    )
