"""Stage 6 customer verification & resolution tests.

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

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.auth import create_access_token, hash_password
from backend.app.config import settings
from backend.app.db import get_db, get_db_factory
from backend.app.main import app
from backend.app.services import complaints as complaints_service


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping Stage 6 tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping Stage 6 tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run Stage 6 tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def confirm_env(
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
            pw_hash = hash_password("TestPass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES
                    (960001, 'Customer One', 's6_c1@example.invalid', %s),
                    (960002, 'Customer Two', 's6_c2@example.invalid', %s);
                """,
                (pw_hash, pw_hash),
            )
            cur.execute(
                """
                INSERT INTO staff (id, name, email, password_hash)
                VALUES (960001, 'Staff Reviewer', 's6_staff@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES (960001, 'Desk Lamp', 1200.00, 5);
                """
            )
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (960001, 960001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (960002, 960002, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES
                    (960001, 960001, 960001, 1, 1200.00),
                    (960002, 960002, 960001, 1, 1200.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES
                    (960001, 960001, 1200.00, 'paid', '2026-11-20T10:05:00+00:00'),
                    (960002, 960002, 1200.00, 'paid', '2026-11-20T10:05:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (960001, 960001, 960001, 960001, 'Wrong lamp sent', 'wrong_item', 'awaiting_customer', '2026-12-01T09:00:00+00:00'),
                    (960002, 960002, 960002, 960002, 'Other customer case', 'wrong_item', 'awaiting_customer', '2026-12-01T09:00:00+00:00'),
                    (960003, 960001, 960001, NULL,   'Still open case', 'delayed', 'open', '2026-12-01T08:00:00+00:00'),
                    (960004, 960001, 960001, NULL,   'With human review', 'unclear', 'awaiting_human', '2026-12-01T08:00:00+00:00'),
                    (960005, 960001, 960001, NULL,   'Already resolved', 'delayed', 'resolved', '2026-11-30T08:00:00+00:00'),
                    (960006, 960001, 960001, NULL,   'Already reopened', 'delayed', 'reopened', '2026-11-30T08:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO recovery_actions
                    (id, complaint_id, policy_rule_id, action_type, amount, reason, status)
                VALUES
                    (960001, 960001, NULL, 'replacement', NULL, 'Replacement executed', 'done');
                """
            )
        conn.commit()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_db_factory] = lambda: override_conn_ctx
    try:
        yield {
            "client": TestClient(app),
            "dsn": test_db_dsn,
            "cust1_token": create_access_token(960001, "customer", "s6_c1@example.invalid"),
            "cust2_token": create_access_token(960002, "customer", "s6_c2@example.invalid"),
            "staff_token": create_access_token(960001, "staff", "s6_staff@example.invalid"),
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


# --- 1-2: Auth & ownership ---


def test_unauthenticated_and_staff_cannot_confirm(confirm_env: dict) -> None:
    client = confirm_env["client"]
    assert client.post(
        "/customer/complaints/960001/confirmation",
        json={"outcome": "confirmed"},
    ).status_code == 401
    assert client.post(
        "/customer/complaints/960001/confirmation",
        headers=_auth(confirm_env["staff_token"]),
        json={"outcome": "confirmed"},
    ).status_code == 403


def test_customer_cannot_confirm_another_customers_complaint_or_override_id(confirm_env: dict) -> None:
    client = confirm_env["client"]
    r_other = client.post(
        "/customer/complaints/960002/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "confirmed"},
    )
    assert r_other.status_code == 404

    r_spoof = client.post(
        "/customer/complaints/960001/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "confirmed", "customer_id": 960002},
    )
    assert r_spoof.status_code == 422


# --- 3-6: Confirmed resolution, feedback, and audit ---


def test_confirm_resolution_sets_resolved_stores_feedback_and_audits(confirm_env: dict) -> None:
    resp = confirm_env["client"].post(
        "/customer/complaints/960001/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "confirmed", "rating": 5, "comment": "Replacement lamp works great!"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["complaint_id"] == 960001
    assert body["status"] == "resolved"
    assert body["outcome"] == "confirmed"
    assert body["feedback_id"] > 0

    with psycopg.connect(confirm_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM complaints WHERE id = 960001;")
            assert cur.fetchone()[0] == "resolved"

            cur.execute(
                "SELECT resolved, rating, comment FROM feedback WHERE id = %s;",
                (body["feedback_id"],),
            )
            assert cur.fetchone() == (True, 5, "Replacement lamp works great!")

            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 960001;")
            step, details = cur.fetchone()
            assert step == "customer_confirmed_resolution"
            assert details["previous_status"] == "awaiting_customer"
            assert details["new_status"] == "resolved"
            assert details["resolved"] is True
            assert details["feedback_id"] == body["feedback_id"]


# --- 7-10: Unresolved reopens, appears in staff queue, zero new actions ---


def test_not_resolved_reopens_appears_in_staff_queue_and_creates_no_new_action(confirm_env: dict) -> None:
    client = confirm_env["client"]
    resp = client.post(
        "/customer/complaints/960001/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "not_resolved", "rating": 2, "comment": "Replacement lamp still flickers."},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "reopened"
    assert body["outcome"] == "not_resolved"

    # Reopened case appears in staff queue under status=reopened
    r_queue = client.get(
        "/staff/cases?status=reopened",
        headers=_auth(confirm_env["staff_token"]),
    )
    assert r_queue.status_code == 200
    assert 960001 in [item["id"] for item in r_queue.json()["items"]]

    with psycopg.connect(confirm_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM recovery_actions WHERE complaint_id = 960001;")
            assert cur.fetchone()[0] == 1  # Still only the original action
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT stock FROM products WHERE id = 960001;")
            assert cur.fetchone()[0] == 5
            cur.execute("SELECT resolved, rating, comment FROM feedback WHERE complaint_id = 960001;")
            assert cur.fetchone() == (False, 2, "Replacement lamp still flickers.")
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 960001;")
            step, details = cur.fetchone()
            assert step == "customer_reported_unresolved"
            assert details["new_status"] == "reopened"
            assert details["comment"] == "Replacement lamp still flickers."


def test_not_resolved_requires_meaningful_comment_and_valid_outcome(confirm_env: dict) -> None:
    client = confirm_env["client"]
    h = _auth(confirm_env["cust1_token"])
    assert client.post(
        "/customer/complaints/960001/confirmation",
        headers=h,
        json={"outcome": "not_resolved"},
    ).status_code == 422
    assert client.post(
        "/customer/complaints/960001/confirmation",
        headers=h,
        json={"outcome": "not_resolved", "comment": "  "},
    ).status_code == 422
    assert client.post(
        "/customer/complaints/960001/confirmation",
        headers=h,
        json={"outcome": "maybe"},
    ).status_code == 422


# --- 11: Invalid complaint statuses ---


@pytest.mark.parametrize("complaint_id", [960003, 960004, 960005, 960006])
def test_invalid_complaint_statuses_cannot_be_confirmed(confirm_env: dict, complaint_id: int) -> None:
    resp = confirm_env["client"].post(
        f"/customer/complaints/{complaint_id}/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "confirmed"},
    )
    assert resp.status_code == 409


# --- 12: Duplicate & concurrent confirmations ---


def test_duplicate_and_concurrent_confirmations_handled_safely(confirm_env: dict) -> None:
    barrier = threading.Barrier(2)

    def submit(outcome: str, comment: str | None) -> int:
        with TestClient(app) as local_client:
            barrier.wait(timeout=5)
            payload = {"outcome": outcome}
            if comment:
                payload["comment"] = comment
            return local_client.post(
                "/customer/complaints/960001/confirmation",
                headers=_auth(confirm_env["cust1_token"]),
                json=payload,
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(submit, "confirmed", "All fixed")
        f2 = pool.submit(submit, "not_resolved", "Still broken")
        codes = sorted([f1.result(timeout=15), f2.result(timeout=15)])

    assert codes == [200, 409]
    with psycopg.connect(confirm_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM feedback WHERE complaint_id = 960001;")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT COUNT(*) FROM audit_log WHERE complaint_id = 960001;")
            assert cur.fetchone()[0] == 1

    # Sequential duplicate confirmation after transition also returns 409
    assert confirm_env["client"].post(
        "/customer/complaints/960001/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "confirmed"},
    ).status_code == 409


# --- 13: Transaction rollback on failure ---


def test_confirmation_failure_rolls_back_status_feedback_and_audit(
    confirm_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args, **kwargs):
        raise psycopg.OperationalError("simulated audit write failure")

    monkeypatch.setattr(complaints_service, "_write_confirmation_audit", boom)

    resp = confirm_env["client"].post(
        "/customer/complaints/960001/confirmation",
        headers=_auth(confirm_env["cust1_token"]),
        json={"outcome": "confirmed", "rating": 5, "comment": "Great"},
    )
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not save confirmation."

    with psycopg.connect(confirm_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM complaints WHERE id = 960001;")
            assert cur.fetchone()[0] == "awaiting_customer"
            cur.execute("SELECT COUNT(*) FROM feedback;")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT COUNT(*) FROM audit_log;")
            assert cur.fetchone()[0] == 0
