"""PostgreSQL fact loader for the deterministic policy rules engine.

All queries are parameterized and read-only. Child records are never loaded
when customer/order ownership validation fails.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import psycopg

from backend.app.policy.models import ComplaintFacts


def _to_utc_date(ts: datetime | None) -> date | None:
    if ts is None:
        return None
    if ts.tzinfo is None:
        return ts.date()
    return ts.astimezone(timezone.utc).date()


def load_facts(
    conn: psycopg.Connection,
    *,
    customer_id: int,
    order_id: int,
    order_item_id: int | None,
    complaint_type: str,
    complaint_date: date,
    has_photo: bool,
    complaint_id: int | None = None,
) -> ComplaintFacts:
    """Load factual context for one complaint from PostgreSQL."""
    with conn.cursor() as cur:
        # 1. Load order and verify ownership BEFORE loading any child records
        cur.execute(
            """
            SELECT id, customer_id, status, promised_date, delivered_at
            FROM orders
            WHERE id = %s;
            """,
            (order_id,),
        )
        order_row = cur.fetchone()

        if order_row is None:
            return ComplaintFacts(
                complaint_type=complaint_type,
                complaint_date=complaint_date,
                has_photo=has_photo,
                order_found=False,
                ownership_valid=False,
                order_status=None,
                promised_date=None,
                delivered_date=None,
                order_item_found=None,
                product_found=None,
                item_quantity=None,
                item_unit_price=None,
                product_stock=None,
                payment_count=0,
                has_failed_payment=None,
                pending_refund_count=0,
                pending_refund_amount=None,
                pending_refund_requested_date=None,
                other_refunds_in_90d=0,
                existing_live_actions=frozenset(),
            )

        _found_order_id, order_customer_id, order_status, promised_date, delivered_at = order_row
        if order_customer_id != customer_id:
            # Never load another customer's item, payment, refund, or action records
            return ComplaintFacts(
                complaint_type=complaint_type,
                complaint_date=complaint_date,
                has_photo=has_photo,
                order_found=True,
                ownership_valid=False,
                order_status=None,
                promised_date=None,
                delivered_date=None,
                order_item_found=None,
                product_found=None,
                item_quantity=None,
                item_unit_price=None,
                product_stock=None,
                payment_count=0,
                has_failed_payment=None,
                pending_refund_count=0,
                pending_refund_amount=None,
                pending_refund_requested_date=None,
                other_refunds_in_90d=0,
                existing_live_actions=frozenset(),
            )

        delivered_date = _to_utc_date(delivered_at)

        # 2. Load order item and product (LEFT JOIN distinguishes missing item vs missing product)
        order_item_found: bool | None = None
        product_found: bool | None = None
        item_quantity: int | None = None
        item_unit_price: Decimal | None = None
        product_stock: int | None = None

        if order_item_id is not None:
            cur.execute(
                """
                SELECT oi.id, oi.quantity, oi.unit_price, p.id, p.stock
                FROM order_items oi
                LEFT JOIN products p ON p.id = oi.product_id
                WHERE oi.id = %s AND oi.order_id = %s;
                """,
                (order_item_id, order_id),
            )
            item_row = cur.fetchone()
            if item_row is None:
                order_item_found = False
                product_found = None
            else:
                _oi_id, qty, unit_price, product_id, stock = item_row
                order_item_found = True
                item_quantity = qty
                item_unit_price = unit_price
                if product_id is None:
                    product_found = False
                    product_stock = None
                else:
                    product_found = True
                    product_stock = stock

        # 3. Payment summary across ALL payment rows on the order
        cur.execute(
            """
            SELECT COUNT(*), BOOL_OR(status = 'failed')
            FROM payments
            WHERE order_id = %s;
            """,
            (order_id,),
        )
        payment_count, has_failed_payment = cur.fetchone()

        # 4. Pending refunds on this order
        cur.execute(
            """
            SELECT r.amount, r.requested_at
            FROM refunds r
            JOIN payments p ON p.id = r.payment_id
            WHERE p.order_id = %s
              AND r.status = 'pending'
            ORDER BY r.requested_at ASC, r.id ASC;
            """,
            (order_id,),
        )
        pending_rows = cur.fetchall()
        pending_refund_count = len(pending_rows)
        if pending_refund_count == 1:
            pending_refund_amount, pending_requested_at = pending_rows[0]
            pending_refund_requested_date = _to_utc_date(pending_requested_at)
        else:
            pending_refund_amount = None
            pending_refund_requested_date = None

        # 5. All qualifying refund requests on OTHER orders in [complaint_date - 90d, complaint_date]
        window_start = complaint_date - timedelta(days=90)
        window_end = complaint_date
        cur.execute(
            """
            SELECT COUNT(*)
            FROM refunds r
            JOIN payments p ON p.id = r.payment_id
            JOIN orders o ON o.id = p.order_id
            WHERE o.customer_id = %s
              AND o.id <> %s
              AND (r.requested_at AT TIME ZONE 'UTC')::date >= %s
              AND (r.requested_at AT TIME ZONE 'UTC')::date <= %s;
            """,
            (customer_id, order_id, window_start, window_end),
        )
        other_refunds_in_90d = cur.fetchone()[0]

        # 6. Existing live/completed recovery actions (matches one_live_action partial unique index)
        existing_live_actions: frozenset[str] = frozenset()
        if complaint_id is not None:
            cur.execute(
                """
                SELECT action_type
                FROM recovery_actions
                WHERE complaint_id = %s
                  AND status IN ('pending_approval', 'approved', 'done');
                """,
                (complaint_id,),
            )
            existing_live_actions = frozenset(row[0] for row in cur.fetchall())

    return ComplaintFacts(
        complaint_type=complaint_type,
        complaint_date=complaint_date,
        has_photo=has_photo,
        order_found=True,
        ownership_valid=True,
        order_status=order_status,
        promised_date=promised_date,
        delivered_date=delivered_date,
        order_item_found=order_item_found,
        product_found=product_found,
        item_quantity=item_quantity,
        item_unit_price=item_unit_price,
        product_stock=product_stock,
        payment_count=payment_count,
        has_failed_payment=has_failed_payment,
        pending_refund_count=pending_refund_count,
        pending_refund_amount=pending_refund_amount,
        pending_refund_requested_date=pending_refund_requested_date,
        other_refunds_in_90d=other_refunds_in_90d,
        existing_live_actions=existing_live_actions,
    )
