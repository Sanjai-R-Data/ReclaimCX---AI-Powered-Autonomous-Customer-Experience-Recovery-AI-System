"""Stage 4 simulated recovery-action executor tests.

Connects exclusively to TEST_DATABASE_URL (asserting
current_database() == 'customer_recovery_test') and leaves all 12 tables at
0 rows after fixture teardown.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr

from backend.app.ai.classifier import ClassificationOutcome, ClassificationResult
from backend.app.ai.reply_writer import (
    VERIFICATION_PHRASE,
    ReplyContext,
    ReplyOutcome,
    build_template_reply,
)
from backend.app.api.customer import get_classifier, get_reply_writer
from backend.app.auth import create_access_token, hash_password
from backend.app.config import settings
from backend.app.db import get_db, get_db_factory
from backend.app.main import app
from backend.app.services import action_executor as executor_module
from backend.app.services.action_executor import ActionExecutionError, execute_recovery_action

EXEC_TIME = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


def _make_valid_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(20, 180, 90)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping Stage 4 tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping Stage 4 tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run Stage 4 tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def exec_env(
    test_db_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict]:
    secret = secrets.token_urlsafe(32)
    upload_dir = tmp_path / "complaints"
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr(secret))
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    monkeypatch.setattr(settings, "upload_dir", upload_dir)
    monkeypatch.setattr(settings, "app_today_override", "2026-12-01")

    def override_get_db() -> Iterator[psycopg.Connection]:
        conn = psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False)
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def override_conn_ctx() -> Iterator[psycopg.Connection]:
        conn = psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False)
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def override_get_db_factory():
        return override_conn_ctx

    classifier_state = {"type": "wrong_item"}

    def stub_classifier(message: str) -> ClassificationOutcome:
        return ClassificationOutcome(
            result=ClassificationResult(
                complaint_type=classifier_state["type"],
                sentiment="negative",
                urgency="medium",
            ),
            classification_source="ollama",
            fallback_used=False,
        )

    def stub_reply_writer(ctx: ReplyContext) -> ReplyOutcome:
        text = build_template_reply(ctx)
        return ReplyOutcome(
            reply=text,
            reply_source="template",
            fallback_used=False,
            fallback_reason=None,
            verification_prompt_included=(VERIFICATION_PHRASE in text),
            complaint_status=ctx.complaint_status,
            action_refs=tuple(
                {"action_type": a.action_type, "status": a.status} for a in ctx.actions
            ),
        )

    with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            pw_hash = hash_password("TestPass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES (940001, 'Stage4 Customer', 's4_cust@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES
                    (940001, 'Noise-Canceling Headphones', 1500.00, 5),
                    (940002, 'Out-Of-Stock Cable', 750.00, 0),
                    (940003, 'Low-Stock Charger', 600.00, 1);
                """
            )
            cur.execute(
                """
                INSERT INTO policy_rules
                    (id, complaint_type, min_days, max_days, action, coupon_amount, needs_photo, needs_human)
                VALUES
                    (1, 'delayed',      1,    3,    'apology',         NULL,   FALSE, FALSE),
                    (2, 'delayed',      1,    3,    'priority_ticket', NULL,   FALSE, FALSE),
                    (3, 'delayed',      4,    NULL, 'coupon',          100.00, FALSE, FALSE),
                    (4, 'delayed',      4,    NULL, 'priority_ticket', NULL,   FALSE, FALSE),
                    (5, 'damaged',      0,    7,    'replacement',     NULL,   TRUE,  TRUE),
                    (6, 'missing_item', 0,    3,    'reship',          NULL,   FALSE, TRUE),
                    (7, 'wrong_item',   0,    7,    'replacement',     NULL,   FALSE, FALSE),
                    (8, 'refund_delay', 8,    NULL, 'priority_ticket', NULL,   FALSE, FALSE);
                """
            )
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (940001, 940001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (940002, 940001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-28', '2026-11-29T10:00:00+00:00'),
                    (940003, 940001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-28', '2026-11-29T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES
                    (940001, 940001, 940001, 2, 1500.00),
                    (940002, 940002, 940002, 1, 750.00),
                    (940003, 940003, 940003, 2, 600.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES
                    (940001, 940001, 3000.00, 'paid', '2026-11-20T10:05:00+00:00'),
                    (940002, 940002, 750.00,  'paid', '2026-11-20T10:05:00+00:00'),
                    (940003, 940003, 1200.00, 'paid', '2026-11-20T10:05:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (940001, 940001, 940001, 940001, 'Test complaint 1', 'wrong_item', 'open', '2026-12-01T09:00:00+00:00'),
                    (940002, 940001, 940003, 940003, 'Low stock complaint', 'wrong_item', 'open', '2026-12-01T09:00:00+00:00');
                """
            )
        conn.commit()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_db_factory] = override_get_db_factory
    app.dependency_overrides[get_classifier] = lambda: stub_classifier
    app.dependency_overrides[get_reply_writer] = lambda: stub_reply_writer
    try:
        yield {
            "client": TestClient(app),
            "dsn": test_db_dsn,
            "upload_dir": upload_dir,
            "cust_token": create_access_token(940001, "customer", "s4_cust@example.invalid"),
            "set_complaint_type": lambda t: classifier_state.__setitem__("type", t),
        }
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_db_factory, None)
        app.dependency_overrides.pop(get_classifier, None)
        app.dependency_overrides.pop(get_reply_writer, None)
        with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM audit_log;")
                cur.execute("DELETE FROM feedback;")
                cur.execute("DELETE FROM refunds;")
                cur.execute("DELETE FROM recovery_actions;")
                cur.execute("DELETE FROM complaints;")
                cur.execute("DELETE FROM payments;")
                cur.execute("DELETE FROM order_items;")
                cur.execute("DELETE FROM orders;")
                cur.execute("DELETE FROM policy_rules;")
                cur.execute("DELETE FROM products;")
                cur.execute("DELETE FROM customers;")
                cur.execute("DELETE FROM staff;")
                for tbl in (
                    "customers",
                    "staff",
                    "products",
                    "orders",
                    "order_items",
                    "payments",
                    "refunds",
                    "policy_rules",
                    "complaints",
                    "recovery_actions",
                    "feedback",
                    "audit_log",
                ):
                    cur.execute("SELECT pg_get_serial_sequence(%s, 'id');", (tbl,))
                    seq = cur.fetchone()[0]
                    cur.execute(f"SELECT setval('{seq}', 1, false);")
            conn.commit()


def _seed_action(
    dsn: str,
    *,
    action_id: int,
    complaint_id: int = 940001,
    action_type: str,
    status: str = "approved",
    amount: Decimal | None = None,
    rule_id: int | None = None,
) -> int:
    with psycopg.connect(dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO recovery_actions
                    (id, complaint_id, policy_rule_id, action_type, amount, reason, status)
                VALUES
                    (%s, %s, %s, %s, %s, 'Stage 4 test action', %s);
                """,
                (action_id, complaint_id, rule_id, action_type, amount, status),
            )
        conn.commit()
    return action_id


# --- 1-6: Each of the six action types ---


def test_approved_refund_creates_refund_row_and_audit(exec_env: dict) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941001, action_type="refund", amount=Decimal("1500.00")
    )
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "done"
    assert result.executed is True
    assert result.refund_id is not None

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT payment_id, amount, status, completed_at FROM refunds WHERE id = %s;", (result.refund_id,))
            payment_id, amount, status, completed_at = cur.fetchone()
            assert payment_id == 940001
            assert amount == Decimal("1500.00")
            assert status == "completed"
            assert completed_at is not None

            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "done"

            cur.execute("SELECT status FROM complaints WHERE id = 940001;")
            assert cur.fetchone()[0] != "resolved"

            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 940001;")
            step, details = cur.fetchone()
            assert step == "action_executed"
            assert details["action_id"] == action_id
            assert details["refund_id"] == result.refund_id
            assert details["simulated"] is True


def test_approved_replacement_decrements_stock_once(exec_env: dict) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941002, action_type="replacement", rule_id=7
    )
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "done"
    assert result.executed is True
    assert result.product_id == 940001
    assert result.quantity_deducted == 2
    assert result.remaining_stock == 3

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 940001;")
            assert cur.fetchone()[0] == 3
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "done"


def test_approved_reship_decrements_stock_once(exec_env: dict) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941003, action_type="reship", rule_id=6
    )
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "done"
    assert result.quantity_deducted == 2
    assert result.remaining_stock == 3

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 940001;")
            assert cur.fetchone()[0] == 3


@pytest.mark.parametrize(
    ("action_id", "action_type", "amount", "rule_id"),
    [
        (941004, "coupon", Decimal("100.00"), 3),
        (941005, "apology", None, 1),
        (941006, "priority_ticket", None, 2),
    ],
)
def test_record_only_actions_execute_and_audit(
    exec_env: dict,
    action_id: int,
    action_type: str,
    amount: Decimal | None,
    rule_id: int,
) -> None:
    _seed_action(
        exec_env["dsn"],
        action_id=action_id,
        action_type=action_type,
        amount=amount,
        rule_id=rule_id,
    )
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "done"
    assert result.executed is True
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "done"
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 940001;")
            step, details = cur.fetchone()
            assert step == "action_executed"
            assert details["action_id"] == action_id
            assert details["action_type"] == action_type
            assert details["simulated"] is True


# --- 7-10: Strict status gating ---


@pytest.mark.parametrize(
    ("action_id", "bad_status"),
    [
        (941007, "pending_approval"),
        (941008, "rejected"),
        (941009, "done"),
        (941010, "failed"),
    ],
)
def test_non_approved_actions_cannot_execute(
    exec_env: dict,
    action_id: int,
    bad_status: str,
) -> None:
    _seed_action(exec_env["dsn"], action_id=action_id, action_type="refund", status=bad_status, amount=Decimal("100.00"))
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with pytest.raises(ActionExecutionError):
            execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.rollback()

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == bad_status


# --- 11-12: Duplicate refund & insufficient stock ---


def test_duplicate_refund_prevented_both_by_status_and_audit_guard(exec_env: dict) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941011, action_type="refund", amount=Decimal("500.00")
    )
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        first = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()
    assert first.status == "done"

    # Re-execution blocked by status='done'
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with pytest.raises(ActionExecutionError):
            execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.rollback()

    # Even if status were tampered back to 'approved', audit_log refund_id guard blocks a second refund row
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE recovery_actions SET status = 'approved' WHERE id = %s;", (action_id,))
        conn.commit()

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        second = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert second.status == "failed"
    assert second.executed is False
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 1


def test_insufficient_stock_marks_action_failed_without_negative_stock(exec_env: dict) -> None:
    # Complaint 940002 orders qty 2 of product 940003 (stock=1)
    action_id = _seed_action(
        exec_env["dsn"],
        action_id=941012,
        complaint_id=940002,
        action_type="replacement",
        rule_id=7,
    )
    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "failed"
    assert result.executed is False
    assert "insufficient stock" in result.message.lower()

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 940003;")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "failed"
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 940002;")
            step, details = cur.fetchone()
            assert step == "action_execution_failed"
            assert details["action_id"] == action_id


# --- 13-14: Concurrent execution safety ---


def test_concurrent_execution_cannot_double_decrement_stock(exec_env: dict) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941013, action_type="replacement", rule_id=7
    )
    barrier = threading.Barrier(2)

    def worker() -> str:
        with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
            barrier.wait(timeout=5)
            try:
                res = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
                conn.commit()
                return f"ok:{res.status}"
            except ActionExecutionError:
                conn.rollback()
                return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        outcomes = sorted([f1.result(timeout=15), f2.result(timeout=15)])

    assert outcomes == ["blocked", "ok:done"]
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 940001;")
            assert cur.fetchone()[0] == 3  # 5 - 2 once only


def test_concurrent_execution_cannot_create_duplicate_refunds(exec_env: dict) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941014, action_type="refund", amount=Decimal("750.00")
    )
    barrier = threading.Barrier(2)

    def worker() -> str:
        with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
            barrier.wait(timeout=5)
            try:
                res = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
                conn.commit()
                return f"ok:{res.status}"
            except ActionExecutionError:
                conn.rollback()
                return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        outcomes = sorted([f1.result(timeout=15), f2.result(timeout=15)])

    assert outcomes == ["blocked", "ok:done"]
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 1


# --- 15: Rollback reverts all business effects on DB/audit failure ---


def test_execution_failure_rolls_back_business_effects(
    exec_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    action_id = _seed_action(
        exec_env["dsn"], action_id=941015, action_type="refund", amount=Decimal("500.00")
    )

    def boom_audit(*args, **kwargs):
        raise psycopg.OperationalError("simulated audit db failure")

    monkeypatch.setattr(executor_module, "_write_audit", boom_audit)

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with pytest.raises(psycopg.OperationalError):
            execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.rollback()

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "approved"
            cur.execute("SELECT COUNT(*) FROM audit_log;")
            assert cur.fetchone()[0] == 0


# --- 17-19: End-to-end Stage 3 + Stage 4 integration ---


def test_stage3_auto_out_of_stock_refund_executes_and_awaits_customer(exec_env: dict) -> None:
    # Order 940002 has out-of-stock product 940002 (qty 1, ₹750 <= ₹2000, paid) -> auto refund
    exec_env["set_complaint_type"]("wrong_item")
    resp = exec_env["client"].post(
        "/customer/complaints",
        headers={"Authorization": f"Bearer {exec_env['cust_token']}"},
        data={
            "order_id": "940002",
            "order_item_id": "940002",
            "message": "Wrong cable arrived.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_customer"
    assert body["status"] != "resolved"

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT action_type, amount, status FROM recovery_actions WHERE complaint_id = %s;",
                (body["id"],),
            )
            assert cur.fetchall() == [("refund", Decimal("750.00"), "done")]
            cur.execute("SELECT payment_id, amount, status FROM refunds;")
            assert cur.fetchall() == [(940002, Decimal("750.00"), "completed")]


def test_stage3_human_approval_damaged_remains_pending_not_executed(exec_env: dict) -> None:
    exec_env["set_complaint_type"]("damaged")
    resp = exec_env["client"].post(
        "/customer/complaints",
        headers={"Authorization": f"Bearer {exec_env['cust_token']}"},
        data={
            "order_id": "940002",
            "order_item_id": "940002",
            "message": "Cable jacket is torn.",
        },
        files={"photo": ("damage.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_human"

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT action_type, status FROM recovery_actions WHERE complaint_id = %s;",
                (body["id"],),
            )
            assert cur.fetchall() == [("refund", "pending_approval")]
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0
            cur.execute(
                "SELECT COUNT(*) FROM audit_log WHERE complaint_id = %s AND step = 'action_executed';",
                (body["id"],),
            )
            assert cur.fetchone()[0] == 0


# --- Cumulative refund safety hardening ---


def _seed_refund(
    dsn: str,
    *,
    payment_id: int,
    amount: Decimal,
    status: str,
) -> None:
    with psycopg.connect(dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO refunds (payment_id, amount, status, requested_at, completed_at)
                VALUES (%s, %s, %s, %s, %s);
                """,
                (
                    payment_id,
                    amount,
                    status,
                    EXEC_TIME,
                    EXEC_TIME if status == "completed" else None,
                ),
            )
        conn.commit()


def test_cumulative_refund_exact_remaining_completed_succeeds(exec_env: dict) -> None:
    # Payment 940001 is 3000.00; existing completed refund is 2000.00; proposed 1000.00 hits exact limit
    _seed_refund(exec_env["dsn"], payment_id=940001, amount=Decimal("2000.00"), status="completed")
    action_id = _seed_action(
        exec_env["dsn"], action_id=941020, action_type="refund", amount=Decimal("1000.00")
    )

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "done"
    assert result.executed is True
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(amount), 0), COUNT(*) FROM refunds WHERE payment_id = 940001 AND status = 'completed';"
            )
            total, count = cur.fetchone()
            assert total == Decimal("3000.00")
            assert count == 2


def test_cumulative_refund_exceeding_with_completed_refund_fails_safely(exec_env: dict) -> None:
    # Payment 940001 is 3000.00; existing completed refund is 2000.00; proposed 1000.01 exceeds by 0.01
    _seed_refund(exec_env["dsn"], payment_id=940001, amount=Decimal("2000.00"), status="completed")
    action_id = _seed_action(
        exec_env["dsn"], action_id=941021, action_type="refund", amount=Decimal("1000.01")
    )

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "failed"
    assert result.executed is False
    assert "cumulative refunds" in result.message.lower()

    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds WHERE payment_id = 940001;")
            assert cur.fetchone()[0] == 1  # No new refund inserted
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "failed"
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 940001;")
            step, details = cur.fetchone()
            assert step == "action_execution_failed"
            assert details["existing_refund_total"] == "2000.00"
            assert details["refund_amount"] == "1000.01"
            assert details["payment_amount"] == "3000.00"
            assert details["remaining_refundable"] == "1000.00"


def test_cumulative_refund_exceeding_with_pending_refund_fails_safely(exec_env: dict) -> None:
    # Payment 940001 is 3000.00; existing pending refund is 2500.00; proposed 600.00 exceeds 3000.00
    _seed_refund(exec_env["dsn"], payment_id=940001, amount=Decimal("2500.00"), status="pending")
    action_id = _seed_action(
        exec_env["dsn"], action_id=941022, action_type="refund", amount=Decimal("600.00")
    )

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "failed"
    assert result.executed is False
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds WHERE payment_id = 940001;")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "failed"
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 940001;")
            step, details = cur.fetchone()
            assert step == "action_execution_failed"
            assert details["existing_refund_total"] == "2500.00"


def test_cumulative_refund_with_existing_refunds_rejects_invalid_amount(exec_env: dict) -> None:
    _seed_refund(exec_env["dsn"], payment_id=940001, amount=Decimal("500.00"), status="completed")
    action_id = _seed_action(
        exec_env["dsn"], action_id=941023, action_type="refund", amount=Decimal("0.00")
    )

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "failed"
    assert result.executed is False
    assert "missing or invalid" in result.message.lower()
    with psycopg.connect(exec_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds WHERE payment_id = 940001;")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (action_id,))
            assert cur.fetchone()[0] == "failed"


def test_failed_refund_does_not_count_against_cumulative_limit(exec_env: dict) -> None:
    # A prior failed refund should not block a valid refund up to full payment amount
    _seed_refund(exec_env["dsn"], payment_id=940001, amount=Decimal("2000.00"), status="failed")
    action_id = _seed_action(
        exec_env["dsn"], action_id=941024, action_type="refund", amount=Decimal("3000.00")
    )

    with psycopg.connect(exec_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        result = execute_recovery_action(conn, action_id=action_id, executed_at=EXEC_TIME)
        conn.commit()

    assert result.status == "done"
    assert result.executed is True
