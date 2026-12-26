"""Unit tests for the deterministic policy rules engine and fact loader."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.app.policy import (
    ComplaintFacts,
    OutcomeKind,
    decide,
    load_facts,
)

TODAY = date(2026, 12, 1)


def _facts(**overrides) -> ComplaintFacts:
    base = {
        "complaint_type": "delayed",
        "complaint_date": TODAY,
        "has_photo": False,
        "order_found": True,
        "ownership_valid": True,
        "order_status": "delivered",
        "promised_date": TODAY - timedelta(days=5),
        "delivered_date": TODAY - timedelta(days=2),
        "order_item_found": True,
        "product_found": True,
        "item_quantity": 1,
        "item_unit_price": Decimal("500.00"),
        "product_stock": 10,
        "payment_count": 1,
        "has_failed_payment": False,
        "pending_refund_count": 0,
        "pending_refund_amount": None,
        "pending_refund_requested_date": None,
        "other_refunds_in_90d": 0,
        "existing_live_actions": frozenset(),
    }
    base.update(overrides)
    return ComplaintFacts(**base)


def _action_types(decision) -> list[str]:
    return [a.action_type for a in decision.actions]


# --- Delayed delivery boundaries ---


@pytest.mark.parametrize("days_late", [-2, 0])
def test_delayed_not_late_escalates(days_late: int) -> None:
    d = decide(
        _facts(
            complaint_type="delayed",
            promised_date=TODAY - timedelta(days=2),
            delivered_date=TODAY - timedelta(days=2) + timedelta(days=days_late),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE
    assert d.reason


@pytest.mark.parametrize("days_late", [1, 3])
def test_delayed_1_to_3_days_auto_apology_and_priority(days_late: int) -> None:
    d = decide(
        _facts(
            complaint_type="delayed",
            promised_date=TODAY - timedelta(days=5),
            delivered_date=TODAY - timedelta(days=5 - days_late),
        )
    )
    assert _action_types(d) == ["apology", "priority_ticket"]
    assert [a.policy_rule_id for a in d.actions] == [1, 2]
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE
    assert str(days_late) in d.reason


def test_delayed_4_days_auto_coupon_and_priority() -> None:
    d = decide(
        _facts(
            complaint_type="delayed",
            promised_date=TODAY - timedelta(days=6),
            delivered_date=TODAY - timedelta(days=2),
        )
    )
    assert _action_types(d) == ["coupon", "priority_ticket"]
    assert d.actions[0].amount == Decimal("100.00")
    assert [a.policy_rule_id for a in d.actions] == [3, 4]
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE


def test_shipped_without_delivery_date_is_not_a_conflict() -> None:
    d = decide(
        _facts(
            complaint_type="delayed",
            order_status="shipped",
            promised_date=TODAY - timedelta(days=4),
            delivered_date=None,
        )
    )
    assert _action_types(d) == ["coupon", "priority_ticket"]
    assert d.actions[0].amount == Decimal("100.00")
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE


# --- Damaged item boundaries ---


def test_damaged_day_7_with_photo_in_stock_proposes_replacement_with_human() -> None:
    d = decide(
        _facts(
            complaint_type="damaged",
            has_photo=True,
            delivered_date=TODAY - timedelta(days=7),
            product_stock=3,
        )
    )
    assert _action_types(d) == ["replacement"]
    assert d.actions[0].policy_rule_id == 5
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL


def test_damaged_day_7_with_photo_out_of_stock_proposes_refund_no_rule_id() -> None:
    d = decide(
        _facts(
            complaint_type="damaged",
            has_photo=True,
            delivered_date=TODAY - timedelta(days=7),
            item_quantity=2,
            item_unit_price=Decimal("750.00"),
            product_stock=0,
        )
    )
    assert _action_types(d) == ["refund"]
    assert d.actions[0].amount == Decimal("1500.00")
    assert d.actions[0].policy_rule_id is None
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL


def test_damaged_day_8_outside_window_escalates() -> None:
    d = decide(
        _facts(
            complaint_type="damaged",
            has_photo=True,
            delivered_date=TODAY - timedelta(days=8),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE


def test_damaged_missing_photo_in_window_escalates() -> None:
    d = decide(
        _facts(
            complaint_type="damaged",
            has_photo=False,
            delivered_date=TODAY - timedelta(days=2),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE
    assert "photo" in d.reason.lower()


# --- Missing item boundaries ---


def test_missing_item_day_3_proposes_reship_with_human() -> None:
    d = decide(
        _facts(
            complaint_type="missing_item",
            delivered_date=TODAY - timedelta(days=3),
        )
    )
    assert _action_types(d) == ["reship"]
    assert d.actions[0].policy_rule_id == 6
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL


def test_missing_item_day_4_outside_window_escalates() -> None:
    d = decide(
        _facts(
            complaint_type="missing_item",
            delivered_date=TODAY - timedelta(days=4),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE


# --- Wrong item boundaries & refund thresholds ---


def test_wrong_item_day_7_in_stock_auto_replacement() -> None:
    d = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=7),
            product_stock=1,
        )
    )
    assert _action_types(d) == ["replacement"]
    assert d.actions[0].policy_rule_id == 7
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE


def test_wrong_item_day_8_outside_window_escalates() -> None:
    d = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=8),
            product_stock=5,
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE


def test_wrong_item_out_of_stock_exactly_2000_auto_refund() -> None:
    d = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=2),
            item_quantity=2,
            item_unit_price=Decimal("1000.00"),
            product_stock=0,
            other_refunds_in_90d=1,
        )
    )
    assert _action_types(d) == ["refund"]
    assert d.actions[0].amount == Decimal("2000.00")
    assert d.actions[0].policy_rule_id is None
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE


def test_wrong_item_out_of_stock_above_2000_requires_human() -> None:
    d = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=2),
            item_quantity=1,
            item_unit_price=Decimal("2000.01"),
            product_stock=0,
            other_refunds_in_90d=0,
        )
    )
    assert _action_types(d) == ["refund"]
    assert d.actions[0].amount == Decimal("2000.01")
    assert d.actions[0].policy_rule_id is None
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL


def test_wrong_item_out_of_stock_two_other_refunds_requires_human() -> None:
    d = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=2),
            item_quantity=1,
            item_unit_price=Decimal("500.00"),
            product_stock=0,
            other_refunds_in_90d=2,
        )
    )
    assert _action_types(d) == ["refund"]
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL
    assert "90 days" in d.reason


# --- Refund delay boundaries & ₹2,000 / 90-day rules ---


def test_refund_delay_pending_7_days_escalates_no_action() -> None:
    d = decide(
        _facts(
            complaint_type="refund_delay",
            pending_refund_count=1,
            pending_refund_amount=Decimal("500.00"),
            pending_refund_requested_date=TODAY - timedelta(days=7),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE


def test_refund_delay_pending_8_days_exact_2000_and_1_other_refund_auto() -> None:
    d = decide(
        _facts(
            complaint_type="refund_delay",
            pending_refund_count=1,
            pending_refund_amount=Decimal("2000.00"),
            pending_refund_requested_date=TODAY - timedelta(days=8),
            other_refunds_in_90d=1,
        )
    )
    assert _action_types(d) == ["priority_ticket"]
    assert d.actions[0].policy_rule_id == 8
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE


def test_refund_delay_pending_8_days_above_2000_requires_human() -> None:
    d = decide(
        _facts(
            complaint_type="refund_delay",
            pending_refund_count=1,
            pending_refund_amount=Decimal("2000.01"),
            pending_refund_requested_date=TODAY - timedelta(days=8),
            other_refunds_in_90d=0,
        )
    )
    assert _action_types(d) == ["priority_ticket"]
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL


def test_refund_delay_pending_8_days_two_other_refunds_requires_human() -> None:
    d = decide(
        _facts(
            complaint_type="refund_delay",
            pending_refund_count=1,
            pending_refund_amount=Decimal("300.00"),
            pending_refund_requested_date=TODAY - timedelta(days=8),
            other_refunds_in_90d=2,
        )
    )
    assert _action_types(d) == ["priority_ticket"]
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.HUMAN_APPROVAL


def test_refund_delay_uses_pending_refund_amount_not_item_price() -> None:
    # Item is > ₹2,000, but pending refund is exactly ₹2,000 -> no human trigger
    d = decide(
        _facts(
            complaint_type="refund_delay",
            item_quantity=1,
            item_unit_price=Decimal("5000.00"),
            pending_refund_count=1,
            pending_refund_amount=Decimal("2000.00"),
            pending_refund_requested_date=TODAY - timedelta(days=10),
            other_refunds_in_90d=0,
        )
    )
    assert _action_types(d) == ["priority_ticket"]
    assert d.needs_human is False
    assert d.outcome == OutcomeKind.AUTO_ELIGIBLE


# --- Conflicting records, missing records, cancelled, unclear ---


def test_delivered_without_delivery_date_is_conflict() -> None:
    d = decide(
        _facts(
            complaint_type="damaged",
            has_photo=True,
            order_status="delivered",
            delivered_date=None,
            item_quantity=None,
            item_unit_price=None,
            product_stock=None,
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.CONFLICTING_RECORD


@pytest.mark.parametrize("status", ["shipped", "delivered"])
def test_failed_payment_on_shipped_or_delivered_is_conflict(status: str) -> None:
    d = decide(
        _facts(
            complaint_type="delayed",
            order_status=status,
            has_failed_payment=True,
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.CONFLICTING_RECORD


def test_multiple_pending_refunds_is_conflict() -> None:
    d = decide(
        _facts(
            complaint_type="refund_delay",
            pending_refund_count=2,
            pending_refund_amount=None,
            pending_refund_requested_date=None,
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.CONFLICTING_RECORD


def test_cancelled_order_escalates_without_invented_rule() -> None:
    d = decide(
        _facts(
            complaint_type="delayed",
            order_status="cancelled",
            delivered_date=None,
            promised_date=TODAY - timedelta(days=10),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INELIGIBLE
    assert "cancelled" in d.reason.lower()


def test_missing_order_item_and_missing_product_distinguished() -> None:
    d_item = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=1),
            order_item_found=False,
            product_found=None,
            item_quantity=None,
            item_unit_price=None,
            product_stock=None,
        )
    )
    assert d_item.outcome == OutcomeKind.MISSING_RECORD
    assert d_item.needs_human is True
    assert "order item" in d_item.reason.lower()

    d_prod = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=1),
            order_item_found=True,
            product_found=False,
            product_stock=None,
        )
    )
    assert d_prod.outcome == OutcomeKind.MISSING_RECORD
    assert d_prod.needs_human is True
    assert "product record" in d_prod.reason.lower()


def test_missing_ownership_and_missing_order_escalate() -> None:
    d_missing = decide(_facts(order_found=False, ownership_valid=False))
    assert d_missing.outcome == OutcomeKind.MISSING_RECORD
    assert d_missing.actions == ()
    assert d_missing.needs_human is True

    d_owner = decide(_facts(order_found=True, ownership_valid=False))
    assert d_owner.outcome == OutcomeKind.MISSING_RECORD
    assert d_owner.actions == ()
    assert d_owner.needs_human is True


def test_unclear_and_invalid_complaint_types() -> None:
    d_unclear = decide(_facts(complaint_type="unclear"))
    assert d_unclear.outcome == OutcomeKind.UNCLEAR
    assert d_unclear.actions == ()
    assert d_unclear.needs_human is True

    d_bad = decide(_facts(complaint_type="billing_error"))
    assert d_bad.outcome == OutcomeKind.INVALID_INPUT
    assert d_bad.actions == ()
    assert d_bad.needs_human is True


# --- Duplicate action awareness ---


def test_duplicate_actions_partial_and_full_skip() -> None:
    d_partial = decide(
        _facts(
            complaint_type="delayed",
            promised_date=TODAY - timedelta(days=4),
            delivered_date=TODAY - timedelta(days=2),
            existing_live_actions=frozenset({"apology"}),
        )
    )
    assert _action_types(d_partial) == ["priority_ticket"]
    assert d_partial.skipped_duplicates == ("apology",)
    assert d_partial.needs_human is False
    assert d_partial.outcome == OutcomeKind.AUTO_ELIGIBLE

    d_full = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=1),
            product_stock=5,
            existing_live_actions=frozenset({"replacement"}),
        )
    )
    assert d_full.actions == ()
    assert d_full.skipped_duplicates == ("replacement",)
    assert d_full.needs_human is True
    assert d_full.outcome == OutcomeKind.DUPLICATE_ACTION


# --- Fact loader isolation & SQL contract tests (no DB required) ---


class _FakeCursor:
    def __init__(self, responses: list) -> None:
        self._responses = list(responses)
        self.queries: list[tuple[str, tuple]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, sql: str, params: tuple) -> None:
        self.queries.append((sql, params))

    def fetchone(self):
        return self._responses.pop(0)

    def fetchall(self):
        return self._responses.pop(0)


class _FakeConn:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def cursor(self) -> _FakeCursor:
        return self._cursor


def test_load_facts_stops_immediately_on_ownership_mismatch() -> None:
    cur = _FakeCursor(
        responses=[
            (100, 999, "delivered", TODAY - timedelta(days=5), datetime(2026, 11, 28, tzinfo=timezone.utc)),
        ]
    )
    facts = load_facts(
        _FakeConn(cur),  # type: ignore[arg-type]
        customer_id=123,
        order_id=100,
        order_item_id=50,
        complaint_type="damaged",
        complaint_date=TODAY,
        has_photo=True,
        complaint_id=7,
    )
    assert facts.order_found is True
    assert facts.ownership_valid is False
    assert facts.item_quantity is None
    assert len(cur.queries) == 1  # Never queries child tables for another customer's order


def test_load_facts_uses_inclusive_90_day_window_and_left_join() -> None:
    cur = _FakeCursor(
        responses=[
            # Order
            (100, 123, "delivered", TODAY - timedelta(days=5), datetime(2026, 11, 29, 23, 30, tzinfo=timezone.utc)),
            # LEFT JOIN item with MISSING product (product_id=None)
            (50, 2, Decimal("400.00"), None, None),
            # Payments
            (1, False),
            # Pending refunds
            [],
            # 90-day refund count
            (2,),
            # Live actions
            [("replacement",)],
        ]
    )
    facts = load_facts(
        _FakeConn(cur),  # type: ignore[arg-type]
        customer_id=123,
        order_id=100,
        order_item_id=50,
        complaint_type="wrong_item",
        complaint_date=TODAY,
        has_photo=False,
        complaint_id=7,
    )
    assert facts.order_item_found is True
    assert facts.product_found is False
    assert facts.product_stock is None
    assert facts.delivered_date == date(2026, 11, 29)
    assert facts.other_refunds_in_90d == 2
    assert facts.existing_live_actions == frozenset({"replacement"})

    # Verify LEFT JOIN and exact 90-day inclusive window excluding current order
    item_sql = cur.queries[1][0]
    assert "LEFT JOIN products" in item_sql

    refund_sql, refund_params = cur.queries[4]
    assert "o.id <> %s" in refund_sql
    assert ">=" in refund_sql and "<=" in refund_sql
    assert "AT TIME ZONE 'UTC'" in refund_sql
    assert refund_params == (123, 100, TODAY - timedelta(days=90), TODAY)


# --- Monetary validation hardening ---


@pytest.mark.parametrize(
    "bad_price",
    [
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("-1.00"),
        500.0,
        "500.00",
    ],
)
def test_invalid_item_unit_price_escalates_no_action(bad_price: object) -> None:
    d = decide(
        _facts(
            complaint_type="wrong_item",
            delivered_date=TODAY - timedelta(days=2),
            item_quantity=1,
            item_unit_price=bad_price,  # type: ignore[arg-type]
            product_stock=0,
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.MISSING_RECORD
    assert "unit price" in d.reason.lower()


@pytest.mark.parametrize(
    "bad_amount",
    [
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("0.00"),
        Decimal("-10.00"),
        2500.0,
        "2500.00",
    ],
)
def test_invalid_pending_refund_amount_escalates_no_action(bad_amount: object) -> None:
    d = decide(
        _facts(
            complaint_type="refund_delay",
            pending_refund_count=1,
            pending_refund_amount=bad_amount,  # type: ignore[arg-type]
            pending_refund_requested_date=TODAY - timedelta(days=10),
        )
    )
    assert d.actions == ()
    assert d.needs_human is True
    assert d.outcome == OutcomeKind.INVALID_INPUT
    assert "pending refund amount" in d.reason.lower()
