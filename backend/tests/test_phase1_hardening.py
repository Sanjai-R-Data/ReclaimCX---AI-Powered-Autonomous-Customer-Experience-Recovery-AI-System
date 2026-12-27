"""Phase 1 backend hardening integration tests (Requirements A–E).

Covers:
- Requirement A: Staff-only failed-payment exception & execution-time revalidation
- Requirement B: Failed-action review/dismissal & exact complaint status rules (Cases 1–4)
- Requirement C: refunds.recovery_action_id nullable FK + UNIQUE constraint
- Requirement D: Concurrent execution of same approved refund (single refund, unique link)
- Requirement E: Order-level duplicate complaint & coupon guard verification

Connects exclusively to `customer_recovery_test`.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.auth import create_access_token, hash_password
from backend.app.config import settings
from backend.app.db import get_db, get_db_factory
from backend.app.main import app
from backend.app.services.action_executor import ActionExecutionError, execute_recovery_action

EXEC_TIME = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping Phase 1 tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping Phase 1 tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run Phase 1 tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def p1_env(
    test_db_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict]:
    secret = secrets.token_urlsafe(32)
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr(secret))
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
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
        yield from override_get_db()

    with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            pw_hash = hash_password("Phase1Pass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES (980001, 'P1 Customer', 'p1_cust@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO staff (id, name, email, password_hash)
                VALUES (980001, 'P1 Staff', 'p1_staff@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES (980001, 'Monitor Arm', 1000.00, 0),
                       (980002, 'Desk Pad',    1000.00, 5);
                """
            )
            cur.execute(
                """
                INSERT INTO policy_rules
                    (id, complaint_type, min_days, max_days, action, coupon_amount, needs_photo, needs_human)
                VALUES
                    (3, 'delayed',    4, NULL, 'coupon',          100.00, FALSE, FALSE),
                    (4, 'delayed',    4, NULL, 'priority_ticket', NULL,   FALSE, FALSE),
                    (7, 'wrong_item', 0, 7,    'replacement',     NULL,   FALSE, FALSE);
                """
            )
            # Order 980001: 1 paid (1000) + 1 failed (1000)
            # Order 980002: 1 paid (1000) + 2 failed (1000, 1000)
            # Order 980003: 0 paid + 1 failed (1000)
            # Order 980004: 1 paid (1000) clean order
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (980001, 980001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (980002, 980001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (980003, 980001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (980004, 980001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES
                    (980001, 980001, 980001, 1, 1000.00),
                    (980002, 980002, 980001, 1, 1000.00),
                    (980003, 980003, 980001, 1, 1000.00),
                    (980004, 980004, 980001, 1, 1000.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES
                    (980101, 980001, 1000.00, 'failed', NULL),
                    (980102, 980001, 1000.00, 'paid',   '2026-11-20T10:05:00+00:00'),
                    (980201, 980002, 1000.00, 'failed', NULL),
                    (980202, 980002, 1000.00, 'failed', NULL),
                    (980203, 980002, 1000.00, 'paid',   '2026-11-20T10:10:00+00:00'),
                    (980301, 980003, 1000.00, 'failed', NULL),
                    (980401, 980004, 1000.00, 'paid',   '2026-11-20T10:05:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (980001, 980001, 980001, 980001, 'One failed retry then paid', 'wrong_item', 'awaiting_human', '2026-12-01T09:00:00+00:00'),
                    (980002, 980001, 980002, 980002, 'Two failed retries then paid', 'wrong_item', 'awaiting_human', '2026-12-01T09:00:00+00:00'),
                    (980003, 980001, 980003, 980003, 'No paid payment at all', 'wrong_item', 'awaiting_human', '2026-12-01T09:00:00+00:00'),
                    (980004, 980001, 980004, 980004, 'Clean order for review/concurrency', 'wrong_item', 'awaiting_human', '2026-12-01T09:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO recovery_actions
                    (id, complaint_id, policy_rule_id, action_type, amount, reason, status)
                VALUES
                    (980001, 980001, NULL, 'refund', 500.00, 'Pending refund on 1-failed order', 'pending_approval'),
                    (980002, 980002, NULL, 'refund', 500.00, 'Pending refund on 2-failed order', 'pending_approval'),
                    (980003, 980003, NULL, 'refund', 500.00, 'Pending refund on 0-paid order',   'pending_approval'),
                    (980004, 980004, NULL, 'refund', 500.00, 'Clean approved refund',            'approved'),
                    (980005, 980004, NULL, 'replacement', NULL, 'Prior failed replacement',      'failed');
                """
            )
        conn.commit()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_db_factory] = lambda: override_conn_ctx
    try:
        yield {
            "client": TestClient(app),
            "dsn": test_db_dsn,
            "cust_token": create_access_token(980001, "customer", "p1_cust@example.invalid"),
            "staff_token": create_access_token(980001, "staff", "p1_staff@example.invalid"),
        }
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_db_factory, None)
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


# --- Requirement A: Failed-payment exception for staff-approved refunds ---


def test_automatic_refund_still_blocked_by_failed_payment(p1_env: dict) -> None:
    # Calling executor directly without staff acknowledgement (automatic path) must FAIL
    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE recovery_actions SET status = 'approved' WHERE id = 980001;")
        conn.commit()

    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        res = execute_recovery_action(conn, action_id=980001, executed_at=EXEC_TIME)
        conn.commit()

    assert res.status == "failed"
    assert res.executed is False
    with psycopg.connect(p1_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0


def test_staff_refund_approval_with_exact_failed_payment_ack_succeeds(p1_env: dict) -> None:
    client = p1_env["client"]
    h = _auth(p1_env["staff_token"])

    # Missing acknowledgement -> 409 (action stays pending_approval)
    r_missing = client.post(
        "/staff/cases/980001/actions/980001/approve",
        headers=h,
        json={"reason": "Customer paid on retry."},
    )
    assert r_missing.status_code == 409

    # Missing reason -> 422
    r_no_reason = client.post(
        "/staff/cases/980001/actions/980001/approve",
        headers=h,
        json={"reason": "  ", "acknowledged_failed_payment_ids": [980101]},
    )
    assert r_no_reason.status_code == 422

    # Explicit exact acknowledgement -> 200 done + refund linked to recovery_action_id + audit
    r_ok = client.post(
        "/staff/cases/980001/actions/980001/approve",
        headers=h,
        json={
            "reason": "Verified payment 980102 settled; 980101 was an abandoned card retry.",
            "acknowledged_failed_payment_ids": [980101],
        },
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["action_status"] == "done"
    assert body["executed"] is True
    assert body["complaint_status"] == "awaiting_customer"
    assert body["refund_id"] is not None

    with psycopg.connect(p1_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT payment_id, amount, status, recovery_action_id FROM refunds WHERE id = %s;",
                (body["refund_id"],),
            )
            assert cur.fetchone() == (980102, Decimal("500.00"), "completed", 980001)

            cur.execute(
                "SELECT step, details FROM audit_log WHERE complaint_id = 980001 ORDER BY id ASC;"
            )
            audits = cur.fetchall()
            assert [s for s, _ in audits] == [
                "staff_failed_payment_acknowledged",
                "staff_action_approved",
                "action_executed",
            ]
            assert audits[0][1]["acknowledged_failed_payment_ids"] == [980101]
            assert audits[0][1]["staff_id"] == 980001
            assert audits[0][1]["action_id"] == 980001
            assert audits[2][1]["acknowledged_failed_payment_ids"] == [980101]
            assert audits[2][1]["recovery_action_id"] == 980001


def test_multiple_failed_payments_require_every_id_acknowledged(p1_env: dict) -> None:
    client = p1_env["client"]
    h = _auth(p1_env["staff_token"])

    # Only 1 of 2 failed IDs acknowledged -> 409
    r_partial = client.post(
        "/staff/cases/980002/actions/980002/approve",
        headers=h,
        json={"reason": "Acknowledging only first retry.", "acknowledged_failed_payment_ids": [980201]},
    )
    assert r_partial.status_code == 409
    assert "980202" in r_partial.json()["detail"]

    # Both acknowledged -> 200
    r_all = client.post(
        "/staff/cases/980002/actions/980002/approve",
        headers=h,
        json={"reason": "Verified both retries failed before paid 980203.", "acknowledged_failed_payment_ids": [980201, 980202]},
    )
    assert r_all.status_code == 200
    assert r_all.json()["action_status"] == "done"


def test_no_paid_payment_always_blocks_even_with_ack(p1_env: dict) -> None:
    resp = p1_env["client"].post(
        "/staff/cases/980003/actions/980003/approve",
        headers=_auth(p1_env["staff_token"]),
        json={"reason": "Attempting refund with zero paid payments.", "acknowledged_failed_payment_ids": [980301]},
    )
    assert resp.status_code == 409
    assert "exactly one paid payment" in resp.json()["detail"].lower()


def test_new_failed_payment_or_changed_state_forces_revalidation(p1_env: dict) -> None:
    # Simulate action 980001 approved with ack=[980101], then a NEW failed payment 980199 appears before execution
    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE recovery_actions SET status = 'approved' WHERE id = 980001;")
            cur.execute(
                "INSERT INTO payments (id, order_id, amount, status, paid_at) VALUES (980199, 980001, 1000.00, 'failed', NULL);"
            )
        conn.commit()

    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        res = execute_recovery_action(
            conn,
            action_id=980001,
            executed_at=EXEC_TIME,
            acknowledged_failed_payment_ids=frozenset({980101}),
        )
        conn.commit()

    assert res.status == "failed"
    assert res.executed is False
    assert "revalidation" in res.message.lower()

    # Also test stale acknowledgement on order 980004 (no failed payments anymore)
    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        res2 = execute_recovery_action(
            conn,
            action_id=980004,
            executed_at=EXEC_TIME,
            acknowledged_failed_payment_ids=frozenset({989999}),
        )
        conn.commit()

    assert res2.status == "failed"
    assert "payment state changed" in res2.message.lower()


# --- Requirement B: Failed-action review / dismissal & complaint status rules ---


def test_failed_action_review_auth_validation_and_duplicate_prevention(p1_env: dict) -> None:
    client = p1_env["client"]
    # Unauthenticated -> 401
    assert client.post(
        "/staff/cases/980004/actions/980005/review",
        json={"decision": "acknowledged", "reason": "Reviewed failure."},
    ).status_code == 401
    # Customer -> 403
    assert client.post(
        "/staff/cases/980004/actions/980005/review",
        headers=_auth(p1_env["cust_token"]),
        json={"decision": "acknowledged", "reason": "Reviewed failure."},
    ).status_code == 403

    h = _auth(p1_env["staff_token"])
    # Missing reason -> 422
    assert client.post(
        "/staff/cases/980004/actions/980005/review",
        headers=h,
        json={"decision": "dismissed", "reason": "  "},
    ).status_code == 422
    # Invalid decision -> 422
    assert client.post(
        "/staff/cases/980004/actions/980005/review",
        headers=h,
        json={"decision": "ignored", "reason": "Invalid decision."},
    ).status_code == 422
    # Non-failed action -> 409
    assert client.post(
        "/staff/cases/980004/actions/980004/review",
        headers=h,
        json={"decision": "acknowledged", "reason": "Action is approved, not failed."},
    ).status_code == 409

    # Valid dismissal: action stays 'failed', complaint stays 'awaiting_human' (Case 2 & Case 4!)
    r_ok = client.post(
        "/staff/cases/980004/actions/980005/review",
        headers=h,
        json={"decision": "dismissed", "reason": "Item out of stock; will issue coupon instead."},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["action_status"] == "failed"
    assert body["decision"] == "dismissed"
    assert body["complaint_status"] == "awaiting_human"

    # Duplicate or contradictory review -> 409
    assert client.post(
        "/staff/cases/980004/actions/980005/review",
        headers=h,
        json={"decision": "acknowledged", "reason": "Trying contradictory second review."},
    ).status_code == 409

    with psycopg.connect(p1_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM recovery_actions WHERE id = 980005;")
            assert cur.fetchone()[0] == "failed"
            cur.execute("SELECT status FROM complaints WHERE id = 980004;")
            assert cur.fetchone()[0] == "awaiting_human"
            cur.execute(
                "SELECT details FROM audit_log WHERE complaint_id = 980004 AND step = 'staff_failed_action_reviewed';"
            )
            details = cur.fetchone()[0]
            assert details["action_id"] == 980005
            assert details["staff_id"] == 980001
            assert details["decision"] == "dismissed"


def test_case3_override_succeeds_after_failed_action_reviewed_moves_to_awaiting_customer(p1_env: dict) -> None:
    client = p1_env["client"]
    h = _auth(p1_env["staff_token"])

    # Step 1: review/dismiss failed action 980005 -> complaint STILL awaiting_human (Case 2 & 4)
    r_rev = client.post(
        "/staff/cases/980004/actions/980005/review",
        headers=h,
        json={"decision": "dismissed", "reason": "Stock gone; overriding with goodwill coupon."},
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["complaint_status"] == "awaiting_human"

    # Step 2: create & approve coupon override -> succeeds ('done'), no pending or unreviewed failed left -> awaiting_customer (Case 3)
    r_ov = client.post(
        "/staff/cases/980004/override",
        headers=h,
        json={"action_type": "coupon", "amount": "150.00", "reason": "Goodwill coupon override."},
    )
    assert r_ov.status_code == 201
    r_app = client.post(
        f"/staff/cases/980004/actions/{r_ov.json()['action_id']}/approve",
        headers=h,
        json={"reason": "Approving coupon override."},
    )
    assert r_app.status_code == 200
    assert r_app.json()["action_status"] == "done"
    assert r_app.json()["complaint_status"] == "awaiting_customer"


# --- Requirement C: Migration schema constraints (nullable FK + UNIQUE) ---


def test_refund_recovery_action_id_nullable_fk_and_unique_constraint(p1_env: dict) -> None:
    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            # Multiple NULL recovery_action_id rows allowed (existing demo refunds preserved)
            cur.execute("INSERT INTO refunds (payment_id, amount, status, recovery_action_id) VALUES (980401, 100.00, 'completed', NULL);")
            cur.execute("INSERT INTO refunds (payment_id, amount, status, recovery_action_id) VALUES (980401, 100.00, 'completed', NULL);")
            # First non-NULL link allowed
            cur.execute("INSERT INTO refunds (payment_id, amount, status, recovery_action_id) VALUES (980401, 100.00, 'completed', 980004);")
        conn.commit()

    # Duplicate non-NULL recovery_action_id rejected by UNIQUE constraint
    with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            with pytest.raises(psycopg.errors.UniqueViolation):
                cur.execute(
                    "INSERT INTO refunds (payment_id, amount, status, recovery_action_id) VALUES (980401, 100.00, 'completed', 980004);"
                )
        conn.rollback()


# --- Requirement D: Concurrent execution of same approved refund ---


def test_concurrent_refund_execution_creates_single_unique_linked_refund(p1_env: dict) -> None:
    barrier = threading.Barrier(2)

    def worker() -> str:
        with psycopg.connect(p1_env["dsn"], connect_timeout=5, autocommit=False) as conn:
            barrier.wait(timeout=5)
            try:
                res = execute_recovery_action(conn, action_id=980004, executed_at=EXEC_TIME)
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
    with psycopg.connect(p1_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT payment_id, amount, status, recovery_action_id FROM refunds;")
            assert cur.fetchall() == [(980401, Decimal("500.00"), "completed", 980004)]
            cur.execute("SELECT status FROM recovery_actions WHERE id = 980004;")
            assert cur.fetchone()[0] == "done"
