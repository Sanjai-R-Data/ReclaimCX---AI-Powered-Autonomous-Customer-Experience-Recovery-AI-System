"""Real PostgreSQL integration tests for backend.app.policy.facts.load_facts().

Safety guarantees:
- Every test executes inside a single uncommitted transaction (autocommit=False).
- Every transaction is always rolled back in fixture teardown (finally block).
- All inserted rows use explicit, unused high IDs (900001..900099) so SERIAL
  sequences are never called or modified.
- Zero existing rows are updated or deleted.
- Run sequentially against the dev database (no pytest-xdist concurrency).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Iterator

import psycopg
import pytest

from backend.app.config import settings
from backend.app.policy import OutcomeKind, decide, load_facts

TODAY = date(2026, 12, 1)


@pytest.fixture
def db_tx() -> Iterator[psycopg.Connection]:
    dsn = settings.database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("DATABASE_URL still uses CHANGE_ME; configure .env for DB integration tests.")

    conn = psycopg.connect(dsn, connect_timeout=5, autocommit=False)
    try:
        # Guard against colliding with any real rows before inserting explicit IDs
        with conn.cursor() as cur:
            for table in (
                "customers",
                "products",
                "orders",
                "order_items",
                "payments",
                "refunds",
                "complaints",
                "recovery_actions",
            ):
                cur.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE id BETWEEN 900000 AND 900099;"
                )
                assert cur.fetchone()[0] == 0, f"Test ID range occupied in {table}"
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _seed_customer(cur: psycopg.Cursor, cid: int) -> None:
    cur.execute(
        """
        INSERT INTO customers (id, name, email, password_hash)
        VALUES (%s, %s, %s, %s);
        """,
        (cid, f"Test Customer {cid}", f"tx_test_{cid}@example.invalid", "FAKE_TEST_HASH"),
    )


def _seed_product(cur: psycopg.Cursor, pid: int, price: Decimal, stock: int) -> None:
    cur.execute(
        """
        INSERT INTO products (id, name, price, stock)
        VALUES (%s, %s, %s, %s);
        """,
        (pid, f"Test Product {pid}", price, stock),
    )


def _seed_order(
    cur: psycopg.Cursor,
    oid: int,
    cid: int,
    status: str,
    ordered_at: str,
    promised_date: date,
    delivered_at: str | None,
) -> None:
    cur.execute(
        """
        INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
        VALUES (%s, %s, %s, %s, %s, %s);
        """,
        (oid, cid, status, ordered_at, promised_date, delivered_at),
    )


def _seed_item(
    cur: psycopg.Cursor,
    oiid: int,
    oid: int,
    pid: int,
    qty: int,
    unit_price: Decimal,
) -> None:
    cur.execute(
        """
        INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
        VALUES (%s, %s, %s, %s, %s);
        """,
        (oiid, oid, pid, qty, unit_price),
    )


def _seed_payment(
    cur: psycopg.Cursor,
    pay_id: int,
    oid: int,
    amount: Decimal,
    status: str,
    paid_at: str | None,
) -> None:
    cur.execute(
        """
        INSERT INTO payments (id, order_id, amount, status, paid_at)
        VALUES (%s, %s, %s, %s, %s);
        """,
        (pay_id, oid, amount, status, paid_at),
    )


def _seed_refund(
    cur: psycopg.Cursor,
    rid: int,
    pay_id: int,
    amount: Decimal,
    status: str,
    requested_at: str,
) -> None:
    cur.execute(
        """
        INSERT INTO refunds (id, payment_id, amount, status, requested_at)
        VALUES (%s, %s, %s, %s, %s);
        """,
        (rid, pay_id, amount, status, requested_at),
    )


def _seed_complaint(
    cur: psycopg.Cursor,
    comp_id: int,
    cid: int,
    oid: int,
    oiid: int | None,
    ctype: str,
    created_at: str,
) -> None:
    cur.execute(
        """
        INSERT INTO complaints (
            id, customer_id, order_id, order_item_id, message,
            complaint_type, sentiment, urgency, status, created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, 'negative', 'medium', 'open', %s);
        """,
        (comp_id, cid, oid, oiid, "Integration test complaint", ctype, created_at),
    )


def _seed_action(
    cur: psycopg.Cursor,
    aid: int,
    comp_id: int,
    action_type: str,
    status: str,
) -> None:
    cur.execute(
        """
        INSERT INTO recovery_actions (
            id, complaint_id, policy_rule_id, action_type, reason, status
        )
        VALUES (%s, %s, NULL, %s, 'Integration test action', %s);
        """,
        (aid, comp_id, action_type, status),
    )


def _seed_basic_delivered_order(
    cur: psycopg.Cursor,
    *,
    cid: int = 900001,
    pid: int = 900001,
    oid: int = 900001,
    oiid: int = 900001,
    pay_id: int = 900001,
    price: Decimal = Decimal("500.00"),
    qty: int = 1,
    stock: int = 5,
    promised_date: date = date(2026, 11, 25),
    delivered_at: str = "2026-11-28T10:00:00+00:00",
) -> None:
    _seed_customer(cur, cid)
    _seed_product(cur, pid, price, stock)
    _seed_order(cur, oid, cid, "delivered", "2026-11-20T10:00:00+00:00", promised_date, delivered_at)
    _seed_item(cur, oiid, oid, pid, qty, price)
    _seed_payment(cur, pay_id, oid, price * qty, "paid", "2026-11-20T10:05:00+00:00")


def test_nonexistent_order(db_tx: psycopg.Connection) -> None:
    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900099,
        order_item_id=900099,
        complaint_type="delayed",
        complaint_date=TODAY,
        has_photo=False,
    )
    decision = decide(facts)

    assert facts.order_found is False
    assert facts.ownership_valid is False
    assert decision.actions == ()
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.MISSING_RECORD


def test_ownership_mismatch_hides_child_records(db_tx: psycopg.Connection) -> None:
    with db_tx.cursor() as cur:
        _seed_basic_delivered_order(cur, cid=900001, oid=900001, oiid=900001, pay_id=900001)
        _seed_customer(cur, 900002)
        _seed_refund(cur, 900001, 900001, Decimal("500.00"), "pending", "2026-11-20T10:00:00+00:00")
        _seed_complaint(cur, 900001, 900001, 900001, 900001, "delayed", "2026-12-01T10:00:00+00:00")
        _seed_action(cur, 900001, 900001, "apology", "done")

    facts = load_facts(
        db_tx,
        customer_id=900002,
        order_id=900001,
        order_item_id=900001,
        complaint_type="damaged",
        complaint_date=TODAY,
        has_photo=True,
        complaint_id=900001,
    )
    decision = decide(facts)

    assert facts.order_found is True
    assert facts.ownership_valid is False
    assert facts.order_status is None
    assert facts.item_quantity is None
    assert facts.item_unit_price is None
    assert facts.product_stock is None
    assert facts.payment_count == 0
    assert facts.pending_refund_count == 0
    assert facts.existing_live_actions == frozenset()
    assert decision.actions == ()
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.MISSING_RECORD


def test_missing_order_item_on_valid_order(db_tx: psycopg.Connection) -> None:
    with db_tx.cursor() as cur:
        _seed_basic_delivered_order(cur, cid=900001, oid=900001, oiid=900001, pay_id=900001)

    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900098,
        complaint_type="wrong_item",
        complaint_date=TODAY,
        has_photo=False,
    )
    decision = decide(facts)

    assert facts.order_found is True
    assert facts.ownership_valid is True
    assert facts.order_item_found is False
    assert facts.product_found is None
    assert facts.item_quantity is None
    assert decision.actions == ()
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.MISSING_RECORD
    assert "order item" in decision.reason.lower()


def test_inclusive_90_day_refund_history_boundaries(db_tx: psycopg.Connection) -> None:
    with db_tx.cursor() as cur:
        # Current order (900001)
        _seed_basic_delivered_order(cur, cid=900001, pid=900001, oid=900001, oiid=900001, pay_id=900001)
        # Other order belonging to same customer (900002)
        _seed_product(cur, 900002, Decimal("300.00"), 5)
        _seed_order(
            cur, 900002, 900001, "delivered",
            "2026-08-01T10:00:00+00:00", date(2026, 8, 5), "2026-08-05T10:00:00+00:00",
        )
        _seed_item(cur, 900002, 900002, 900002, 1, Decimal("300.00"))
        _seed_payment(cur, 900002, 900002, Decimal("300.00"), "paid", "2026-08-01T10:05:00+00:00")

        # Current-order refund inside window -> MUST be excluded
        _seed_refund(cur, 900001, 900001, Decimal("500.00"), "pending", "2026-11-20T10:00:00+00:00")

        # Other-order refunds around exact boundaries for complaint_date = 2026-12-01
        # (complaint_date - 90 days = 2026-09-02)
        _seed_refund(cur, 900002, 900002, Decimal("100.00"), "completed", "2026-09-01T23:59:59+00:00")  # day -91: excluded
        _seed_refund(cur, 900003, 900002, Decimal("100.00"), "completed", "2026-09-02T00:00:00+00:00")  # day -90: INCLUDED
        _seed_refund(cur, 900004, 900002, Decimal("100.00"), "failed", "2026-12-01T23:59:59+00:00")     # day 0: INCLUDED
        _seed_refund(cur, 900005, 900002, Decimal("100.00"), "pending", "2026-12-02T00:00:00+00:00")    # day +1: excluded

    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900001,
        complaint_type="refund_delay",
        complaint_date=TODAY,
        has_photo=False,
    )
    decision = decide(facts)

    assert facts.other_refunds_in_90d == 2
    assert [a.action_type for a in decision.actions] == ["priority_ticket"]
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.HUMAN_APPROVAL


def test_utc_timezone_conversion_equivalent_instants(db_tx: psycopg.Connection) -> None:
    utc_ts = "2026-11-29T23:30:00+00:00"
    ist_ts = "2026-11-30T05:00:00+05:30"  # Exact same instant as 2026-11-29 23:30:00+00

    with db_tx.cursor() as cur:
        cur.execute("SELECT %s::timestamptz = %s::timestamptz;", (utc_ts, ist_ts))
        assert cur.fetchone()[0] is True

        # Order 900001 uses UTC string for delivered_at and IST equivalent for pending refund
        _seed_basic_delivered_order(
            cur, cid=900001, pid=900001, oid=900001, oiid=900001, pay_id=900001,
            delivered_at=utc_ts,
        )
        _seed_refund(cur, 900001, 900001, Decimal("400.00"), "pending", ist_ts)

        # Other order 900002 with boundary IST timestamp that is STILL 2026-09-01 in UTC (-91d -> excluded)
        _seed_product(cur, 900002, Decimal("200.00"), 5)
        _seed_order(
            cur, 900002, 900001, "delivered",
            "2026-08-01T10:00:00+00:00", date(2026, 8, 5), ist_ts,
        )
        _seed_payment(cur, 900002, 900002, Decimal("200.00"), "paid", "2026-08-01T10:05:00+00:00")
        _seed_refund(cur, 900002, 900002, Decimal("200.00"), "completed", "2026-09-02T05:00:00+05:30")  # 2026-09-01 23:30 UTC

    facts_utc = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900001,
        complaint_type="refund_delay",
        complaint_date=TODAY,
        has_photo=False,
    )
    facts_ist = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900002,
        order_item_id=None,
        complaint_type="damaged",
        complaint_date=TODAY,
        has_photo=True,
    )

    assert facts_utc.delivered_date == date(2026, 11, 29)
    assert facts_utc.pending_refund_requested_date == date(2026, 11, 29)
    assert facts_ist.delivered_date == date(2026, 11, 29)
    assert facts_utc.other_refunds_in_90d == 0


def test_multiple_payments_paid_and_failed_is_conflict(db_tx: psycopg.Connection) -> None:
    with db_tx.cursor() as cur:
        _seed_basic_delivered_order(cur, cid=900001, oid=900001, oiid=900001, pay_id=900001)
        _seed_payment(cur, 900002, 900001, Decimal("500.00"), "failed", None)

    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900001,
        complaint_type="delayed",
        complaint_date=TODAY,
        has_photo=False,
    )
    decision = decide(facts)

    assert facts.payment_count == 2
    assert facts.has_failed_payment is True
    assert decision.actions == ()
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.CONFLICTING_RECORD


def test_multiple_pending_refunds_is_conflict(db_tx: psycopg.Connection) -> None:
    with db_tx.cursor() as cur:
        _seed_basic_delivered_order(cur, cid=900001, oid=900001, oiid=900001, pay_id=900001)
        _seed_refund(cur, 900001, 900001, Decimal("250.00"), "pending", "2026-11-10T10:00:00+00:00")
        _seed_refund(cur, 900002, 900001, Decimal("250.00"), "pending", "2026-11-15T10:00:00+00:00")

    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900001,
        complaint_type="refund_delay",
        complaint_date=TODAY,
        has_photo=False,
    )
    decision = decide(facts)

    assert facts.pending_refund_count == 2
    assert facts.pending_refund_amount is None
    assert facts.pending_refund_requested_date is None
    assert decision.actions == ()
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.CONFLICTING_RECORD


@pytest.mark.parametrize(
    ("status", "is_blocking"),
    [
        ("pending_approval", True),
        ("approved", True),
        ("done", True),
        ("rejected", False),
        ("failed", False),
    ],
)
def test_duplicate_action_filtering_by_status(
    db_tx: psycopg.Connection,
    status: str,
    is_blocking: bool,
) -> None:
    with db_tx.cursor() as cur:
        # 2 days late -> delayed rule proposes apology + priority_ticket
        _seed_basic_delivered_order(
            cur,
            cid=900001,
            oid=900001,
            oiid=900001,
            pay_id=900001,
            promised_date=date(2026, 11, 26),
            delivered_at="2026-11-28T10:00:00+00:00",
        )
        _seed_complaint(cur, 900001, 900001, 900001, 900001, "delayed", "2026-12-01T10:00:00+00:00")
        _seed_action(cur, 900001, 900001, "apology", status)

    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900001,
        complaint_type="delayed",
        complaint_date=TODAY,
        has_photo=False,
        complaint_id=900001,
    )
    decision = decide(facts)

    if is_blocking:
        assert facts.existing_live_actions == frozenset({"apology"})
        assert [a.action_type for a in decision.actions] == ["priority_ticket"]
        assert decision.skipped_duplicates == ("apology",)
        assert decision.needs_human is False
    else:
        assert facts.existing_live_actions == frozenset()
        assert [a.action_type for a in decision.actions] == ["apology", "priority_ticket"]
        assert decision.skipped_duplicates == ()
        assert decision.needs_human is False


def test_exact_decimal_round_trip(db_tx: psycopg.Connection) -> None:
    unit_price = Decimal("1234.56")
    pending_amount = Decimal("2000.01")

    with db_tx.cursor() as cur:
        _seed_basic_delivered_order(
            cur,
            cid=900001,
            oid=900001,
            oiid=900001,
            pay_id=900001,
            price=unit_price,
            qty=2,
            stock=0,
        )
        _seed_refund(cur, 900001, 900001, pending_amount, "pending", "2026-11-20T10:00:00+00:00")

    facts = load_facts(
        db_tx,
        customer_id=900001,
        order_id=900001,
        order_item_id=900001,
        complaint_type="refund_delay",
        complaint_date=TODAY,
        has_photo=False,
    )
    decision = decide(facts)

    assert type(facts.item_unit_price) is Decimal
    assert facts.item_unit_price == unit_price
    assert type(facts.pending_refund_amount) is Decimal
    assert facts.pending_refund_amount == pending_amount
    assert [a.action_type for a in decision.actions] == ["priority_ticket"]
    assert decision.needs_human is True
    assert decision.outcome == OutcomeKind.HUMAN_APPROVAL
