"""Database service functions for customer orders and complaints (Stage 2).

All functions accept a caller-owned psycopg.Connection and never commit or close it.
All SQL queries are strictly parameterized and scoped to the authenticated customer.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from backend.app.config import settings

ALLOWED_COMPLAINT_TYPES = frozenset(
    {"delayed", "damaged", "missing_item", "wrong_item", "refund_delay", "unclear"}
)
ALLOWED_SENTIMENTS = frozenset({"positive", "neutral", "negative"})
ALLOWED_URGENCIES = frozenset({"low", "medium", "high"})
ALLOWED_CONFIRMATION_OUTCOMES = frozenset({"confirmed", "not_resolved"})


class OwnershipError(Exception):
    """Raised when an order, item, or complaint does not belong to the customer."""


class ValidationServiceError(ValueError):
    """Raised when complaint input violates schema or domain constraints."""


class ConflictServiceError(Exception):
    """Raised when a complaint state transition conflicts with current status."""


def list_customer_orders(conn: psycopg.Connection, customer_id: int) -> list[dict[str, Any]]:
    """Return orders and their items/products belonging strictly to customer_id."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                o.id,
                o.status,
                o.ordered_at,
                o.promised_date,
                o.delivered_at,
                oi.id AS item_id,
                oi.product_id,
                p.name AS product_name,
                oi.quantity,
                oi.unit_price
            FROM orders o
            LEFT JOIN order_items oi ON oi.order_id = o.id
            LEFT JOIN products p ON p.id = oi.product_id
            WHERE o.customer_id = %s
            ORDER BY o.ordered_at DESC, o.id DESC, oi.id ASC;
            """,
            (customer_id,),
        )
        rows = cur.fetchall()

    orders_by_id: dict[int, dict[str, Any]] = {}
    for (
        order_id,
        status,
        ordered_at,
        promised_date,
        delivered_at,
        item_id,
        product_id,
        product_name,
        quantity,
        unit_price,
    ) in rows:
        order = orders_by_id.get(order_id)
        if order is None:
            order = {
                "id": order_id,
                "status": status,
                "ordered_at": ordered_at,
                "promised_date": promised_date,
                "delivered_at": delivered_at,
                "items": [],
            }
            orders_by_id[order_id] = order

        if item_id is not None:
            price_val: Decimal | None = unit_price
            order["items"].append(
                {
                    "id": item_id,
                    "product_id": product_id,
                    "product_name": product_name,
                    "quantity": quantity,
                    "unit_price": f"{price_val:.2f}" if isinstance(price_val, Decimal) else None,
                }
            )

    return list(orders_by_id.values())


def list_customer_complaints(conn: psycopg.Connection, customer_id: int) -> list[dict[str, Any]]:
    """Return complaints belonging strictly to customer_id with latest saved reply."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                c.id,
                c.order_id,
                c.order_item_id,
                c.message,
                c.photo_path,
                c.complaint_type,
                c.sentiment,
                c.urgency,
                c.status,
                c.created_at,
                rg.reply,
                rg.reply_source
            FROM complaints c
            LEFT JOIN LATERAL (
                SELECT
                    a.details->>'reply' AS reply,
                    a.details->>'reply_source' AS reply_source
                FROM audit_log a
                WHERE a.complaint_id = c.id
                  AND a.step = 'reply_generated'
                ORDER BY a.created_at DESC, a.id DESC
                LIMIT 1
            ) rg ON TRUE
            WHERE c.customer_id = %s
            ORDER BY c.created_at DESC, c.id DESC;
            """,
            (customer_id,),
        )
        rows = cur.fetchall()

    return [
        {
            "id": cid,
            "order_id": order_id,
            "order_item_id": order_item_id,
            "message": message,
            "has_photo": photo_path is not None,
            "complaint_type": complaint_type,
            "sentiment": sentiment,
            "urgency": urgency,
            "status": status,
            "created_at": created_at,
            "reply": reply,
            "reply_source": reply_source,
        }
        for (
            cid,
            order_id,
            order_item_id,
            message,
            photo_path,
            complaint_type,
            sentiment,
            urgency,
            status,
            created_at,
            reply,
            reply_source,
        ) in rows
    ]


def verify_customer_order_and_item(
    conn: psycopg.Connection,
    *,
    customer_id: int,
    order_id: int,
    order_item_id: int | None,
) -> None:
    """Ensure order belongs to customer and optional order_item belongs to order."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id FROM orders
            WHERE id = %s AND customer_id = %s;
            """,
            (order_id, customer_id),
        )
        if cur.fetchone() is None:
            raise OwnershipError("Order not found.")

        if order_item_id is not None:
            cur.execute(
                """
                SELECT id FROM order_items
                WHERE id = %s AND order_id = %s;
                """,
                (order_item_id, order_id),
            )
            if cur.fetchone() is None:
                raise OwnershipError("Order item does not belong to this order.")


def create_complaint(
    conn: psycopg.Connection,
    *,
    customer_id: int,
    order_id: int,
    order_item_id: int | None,
    message: str,
    complaint_type: str,
    photo_path: str | None,
    sentiment: str | None = None,
    urgency: str | None = None,
) -> dict[str, Any]:
    """Insert a new complaint row with initial status 'open' (no policy decision yet).

    Uses settings.app_today for the complaint's UTC business date.
    Does not commit; caller owns the transaction boundary.
    """
    cleaned_message = message.strip()
    if not cleaned_message:
        raise ValidationServiceError("Complaint message must not be empty.")
    if len(cleaned_message) > 2000:
        raise ValidationServiceError("Complaint message must not exceed 2000 characters.")

    normalized_type = complaint_type.strip().lower()
    if normalized_type not in ALLOWED_COMPLAINT_TYPES:
        raise ValidationServiceError(
            "complaint_type must be one of: delayed, damaged, missing_item, wrong_item, refund_delay, unclear."
        )

    normalized_sentiment: str | None = None
    if sentiment is not None:
        normalized_sentiment = sentiment.strip().lower()
        if normalized_sentiment not in ALLOWED_SENTIMENTS:
            raise ValidationServiceError("sentiment must be one of: positive, neutral, negative.")

    normalized_urgency: str | None = None
    if urgency is not None:
        normalized_urgency = urgency.strip().lower()
        if normalized_urgency not in ALLOWED_URGENCIES:
            raise ValidationServiceError("urgency must be one of: low, medium, high.")

    verify_customer_order_and_item(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        order_item_id=order_item_id,
    )

    now_time = datetime.now(timezone.utc).time()
    created_at = datetime.combine(settings.app_today, now_time, tzinfo=timezone.utc)

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO complaints (
                customer_id,
                order_id,
                order_item_id,
                message,
                photo_path,
                complaint_type,
                sentiment,
                urgency,
                status,
                created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open', %s)
            RETURNING
                id,
                order_id,
                order_item_id,
                message,
                photo_path,
                complaint_type,
                sentiment,
                urgency,
                status,
                created_at;
            """,
            (
                customer_id,
                order_id,
                order_item_id,
                cleaned_message,
                photo_path,
                normalized_type,
                normalized_sentiment,
                normalized_urgency,
                created_at,
            ),
        )
        row = cur.fetchone()

    (
        cid,
        ret_order_id,
        ret_order_item_id,
        ret_message,
        ret_photo_path,
        ret_complaint_type,
        ret_sentiment,
        ret_urgency,
        ret_status,
        ret_created_at,
    ) = row
    return {
        "id": cid,
        "order_id": ret_order_id,
        "order_item_id": ret_order_item_id,
        "message": ret_message,
        "has_photo": ret_photo_path is not None,
        "complaint_type": ret_complaint_type,
        "sentiment": ret_sentiment,
        "urgency": ret_urgency,
        "status": ret_status,
        "created_at": ret_created_at,
    }


def _write_confirmation_audit(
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


def confirm_complaint_resolution(
    conn: psycopg.Connection,
    *,
    customer_id: int,
    complaint_id: int,
    outcome: str,
    rating: int | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """Record explicit customer verification for an 'awaiting_customer' complaint.

    Only 'confirmed' transitions a complaint to 'resolved'. 'not_resolved'
    transitions it to 'reopened' without executing any recovery actions.

    Lock order (consistent with Stages 3, 4, and 5):
        orders -> order_items -> complaints
    Does not commit or close conn.
    """
    normalized_outcome = outcome.strip().lower()
    if normalized_outcome not in ALLOWED_CONFIRMATION_OUTCOMES:
        raise ValidationServiceError("outcome must be either 'confirmed' or 'not_resolved'.")

    if rating is not None and (isinstance(rating, bool) or rating < 1 or rating > 5):
        raise ValidationServiceError("rating must be an integer between 1 and 5.")

    cleaned_comment: str | None = None
    if comment is not None:
        stripped = comment.strip()
        if len(stripped) > 1000:
            raise ValidationServiceError("comment must not exceed 1000 characters.")
        cleaned_comment = stripped if stripped else None

    if normalized_outcome == "not_resolved":
        if cleaned_comment is None or len(cleaned_comment) < 3:
            raise ValidationServiceError(
                "A meaningful comment (at least 3 characters) is required when reporting a complaint as not_resolved."
            )

    # 1. Pre-check complaint ownership before locking (404 hides cross-customer existence)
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
    if meta is None or meta[0] != customer_id:
        raise OwnershipError("Complaint not found.")

    _owner_id, order_id, order_item_id = meta

    # 2. Acquire locks in canonical order: orders -> order_items -> complaints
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
            raise OwnershipError("Complaint not found.")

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
                raise OwnershipError("Complaint not found.")

        cur.execute(
            """
            SELECT status
            FROM complaints
            WHERE id = %s AND customer_id = %s
            FOR UPDATE;
            """,
            (complaint_id, customer_id),
        )
        comp_row = cur.fetchone()
        if comp_row is None:
            raise OwnershipError("Complaint not found.")

        current_status = comp_row[0]
        if current_status != "awaiting_customer":
            raise ConflictServiceError(
                f"Only complaints in 'awaiting_customer' status can be confirmed "
                f"(current status='{current_status}')."
            )

        is_resolved = normalized_outcome == "confirmed"
        new_status = "resolved" if is_resolved else "reopened"

        cur.execute(
            """
            UPDATE complaints
            SET status = %s
            WHERE id = %s
              AND customer_id = %s
              AND status = 'awaiting_customer'
            RETURNING id;
            """,
            (new_status, complaint_id, customer_id),
        )
        if cur.fetchone() is None:
            raise ConflictServiceError("Complaint is no longer awaiting customer confirmation.")

        ts = datetime.combine(
            settings.app_today,
            datetime.now(timezone.utc).time(),
            tzinfo=timezone.utc,
        )

        cur.execute(
            """
            INSERT INTO feedback (complaint_id, resolved, rating, comment, created_at)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id;
            """,
            (complaint_id, is_resolved, rating, cleaned_comment, ts),
        )
        feedback_id = cur.fetchone()[0]

    step = (
        "customer_confirmed_resolution"
        if is_resolved
        else "customer_reported_unresolved"
    )
    _write_confirmation_audit(
        conn,
        complaint_id=complaint_id,
        step=step,
        details={
            "outcome": normalized_outcome,
            "previous_status": current_status,
            "new_status": new_status,
            "feedback_id": feedback_id,
            "resolved": is_resolved,
            "rating": rating,
            "comment": cleaned_comment,
            "confirmed_at": ts.isoformat(),
        },
        created_at=ts,
    )

    message = (
        "Thank you for confirming. Your complaint has been marked resolved."
        if is_resolved
        else "We have reopened your complaint and returned it for staff review."
    )
    return {
        "complaint_id": complaint_id,
        "status": new_status,
        "outcome": normalized_outcome,
        "message": message,
        "feedback_id": feedback_id,
        "confirmed_at": ts,
    }
