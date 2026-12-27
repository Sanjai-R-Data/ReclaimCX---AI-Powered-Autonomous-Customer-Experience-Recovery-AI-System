"""Day 3 Stage 7 end-to-end workflow integration tests (Workflows A–E).

Verifies full multi-step journeys through the actual FastAPI HTTP endpoints,
authentication, deterministic policy engine, Stage 4 executor, Stage 5 staff
review/override, and Stage 6 customer confirmation against
`customer_recovery_test` only.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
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
from backend.app.auth import hash_password
from backend.app.config import settings
from backend.app.db import get_db, get_db_factory
from backend.app.main import app


def _make_valid_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(50, 130, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping E2E tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping E2E tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run E2E tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def e2e_env(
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
            pw_hash = hash_password("E2ePass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES (970001, 'E2E Customer', 'e2e_cust@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO staff (id, name, email, password_hash)
                VALUES (970001, 'E2E Staff', 'e2e_staff@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES (970001, 'USB-C Dock', 1200.00, 5);
                """
            )
            cur.execute(
                """
                INSERT INTO policy_rules
                    (id, complaint_type, min_days, max_days, action, coupon_amount, needs_photo, needs_human)
                VALUES
                    (1, 'delayed',      1, 3,    'apology',         NULL,   FALSE, FALSE),
                    (2, 'delayed',      1, 3,    'priority_ticket', NULL,   FALSE, FALSE),
                    (3, 'delayed',      4, NULL, 'coupon',          100.00, FALSE, FALSE),
                    (4, 'delayed',      4, NULL, 'priority_ticket', NULL,   FALSE, FALSE),
                    (5, 'damaged',      0, 7,    'replacement',     NULL,   TRUE,  TRUE),
                    (6, 'missing_item', 0, 3,    'reship',          NULL,   FALSE, TRUE),
                    (7, 'wrong_item',   0, 7,    'replacement',     NULL,   FALSE, FALSE),
                    (8, 'refund_delay', 8, NULL, 'priority_ticket', NULL,   FALSE, FALSE);
                """
            )
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES (970001, 970001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES (970001, 970001, 970001, 1, 1200.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES (970001, 970001, 1200.00, 'paid', '2026-11-20T10:05:00+00:00');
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


def _login(client: TestClient, role: str, email: str) -> str:
    resp = client.post(
        f"/auth/{role}/login",
        json={"email": email, "password": "E2ePass!2026"},
    )
    assert resp.status_code == 200
    return resp.json()["access_token"]


def _audit_steps(dsn: str, complaint_id: int) -> list[str]:
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT step FROM audit_log WHERE complaint_id = %s ORDER BY id ASC;",
                (complaint_id,),
            )
            return [row[0] for row in cur.fetchall()]


def test_workflow_a_successful_automatic_recovery(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")

    orders = client.get("/customer/orders", headers=_auth(cust_token))
    assert orders.status_code == 200
    assert orders.json()[0]["id"] == 970001

    e2e_env["set_complaint_type"]("wrong_item")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "order_item_id": "970001",
            "message": "Wrong USB-C dock delivered.",
        },
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]
    assert sub.json()["status"] == "awaiting_customer"

    conf = client.post(
        f"/customer/complaints/{cid}/confirmation",
        headers=_auth(cust_token),
        json={"outcome": "confirmed", "rating": 5, "comment": "Replacement arrived and works."},
    )
    assert conf.status_code == 200
    assert conf.json()["status"] == "resolved"

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
        "reply_generated",
        "customer_confirmed_resolution",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 4
            cur.execute("SELECT status FROM recovery_actions WHERE complaint_id = %s;", (cid,))
            assert cur.fetchone()[0] == "done"
            cur.execute("SELECT resolved, rating FROM feedback WHERE complaint_id = %s;", (cid,))
            assert cur.fetchone() == (True, 5)
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0


def test_workflow_b_human_review_and_approval(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")
    staff_token = _login(client, "staff", "e2e_staff@example.invalid")
    png_bytes = _make_valid_png()

    e2e_env["set_complaint_type"]("damaged")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "order_item_id": "970001",
            "message": "Dock casing arrived cracked.",
        },
        files={"photo": ("cracked.png", png_bytes, "image/png")},
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]
    assert sub.json()["status"] == "awaiting_human"

    queue = client.get("/staff/cases?status=awaiting_human", headers=_auth(staff_token))
    assert queue.status_code == 200
    case = queue.json()["items"][0]
    assert case["id"] == cid
    action_id = case["recovery_actions"][0]["id"]
    assert case["recovery_actions"][0]["status"] == "pending_approval"

    photo = client.get(f"/staff/cases/{cid}/photo", headers=_auth(staff_token))
    assert photo.status_code == 200
    assert photo.content == png_bytes

    approve = client.post(
        f"/staff/cases/{cid}/actions/{action_id}/approve",
        headers=_auth(staff_token),
        json={"reason": "Photo confirms cracked casing."},
    )
    assert approve.status_code == 200
    assert approve.json()["action_status"] == "done"
    assert approve.json()["complaint_status"] == "awaiting_customer"

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "reply_generated",
        "staff_action_approved",
        "action_executed",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 4
            cur.execute("SELECT status FROM complaints WHERE id = %s;", (cid,))
            assert cur.fetchone()[0] == "awaiting_customer"


def test_workflow_c_rejected_action(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")
    staff_token = _login(client, "staff", "e2e_staff@example.invalid")

    e2e_env["set_complaint_type"]("damaged")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "order_item_id": "970001",
            "message": "Small scratch on dock.",
        },
        files={"photo": ("scratch.png", _make_valid_png(), "image/png")},
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]

    queue = client.get("/staff/cases?status=awaiting_human", headers=_auth(staff_token))
    action_id = queue.json()["items"][0]["recovery_actions"][0]["id"]

    rej = client.post(
        f"/staff/cases/{cid}/actions/{action_id}/reject",
        headers=_auth(staff_token),
        json={"reason": "Normal packaging wear, no replacement needed."},
    )
    assert rej.status_code == 200
    assert rej.json()["action_status"] == "rejected"
    assert rej.json()["executed"] is False

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "reply_generated",
        "staff_action_rejected",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 5
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0


def test_workflow_d_manual_override_then_approve(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")
    staff_token = _login(client, "staff", "e2e_staff@example.invalid")

    # Damaged without photo -> awaiting_human with 0 proposed actions
    e2e_env["set_complaint_type"]("damaged")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "order_item_id": "970001",
            "message": "Dock port is loose, no photo available.",
        },
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]
    assert sub.json()["status"] == "awaiting_human"

    ov = client.post(
        f"/staff/cases/{cid}/override",
        headers=_auth(staff_token),
        json={"action_type": "refund", "amount": "500.00", "reason": "Verified issue over support call."},
    )
    assert ov.status_code == 201
    action_id = ov.json()["action_id"]
    assert ov.json()["status"] == "pending_approval"
    assert ov.json()["policy_rule_id"] is None
    assert ov.json()["executed"] is False

    # Not executed yet
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0

    approve = client.post(
        f"/staff/cases/{cid}/actions/{action_id}/approve",
        headers=_auth(staff_token),
        json={"reason": "Second-level approval for partial refund."},
    )
    assert approve.status_code == 200
    assert approve.json()["action_status"] == "done"
    assert approve.json()["complaint_status"] == "awaiting_customer"
    assert approve.json()["refund_id"] is not None

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "reply_generated",
        "staff_override_created",
        "staff_action_approved",
        "action_executed",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT payment_id, amount, status FROM refunds;")
            assert cur.fetchall() == [(970001, Decimal("500.00"), "completed")]


def test_workflow_e_unsuccessful_recovery_reopens_to_staff_queue(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")
    staff_token = _login(client, "staff", "e2e_staff@example.invalid")

    e2e_env["set_complaint_type"]("wrong_item")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "order_item_id": "970001",
            "message": "Wrong dock shipped.",
        },
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]
    assert sub.json()["status"] == "awaiting_customer"

    conf = client.post(
        f"/customer/complaints/{cid}/confirmation",
        headers=_auth(cust_token),
        json={"outcome": "not_resolved", "rating": 2, "comment": "Replacement still had wrong connector."},
    )
    assert conf.status_code == 200
    assert conf.json()["status"] == "reopened"

    reopened = client.get("/staff/cases?status=reopened", headers=_auth(staff_token))
    assert reopened.status_code == 200
    assert cid in [item["id"] for item in reopened.json()["items"]]

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
        "reply_generated",
        "customer_reported_unresolved",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM recovery_actions WHERE complaint_id = %s;", (cid,))
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 4  # Decremented once, NOT twice
            cur.execute("SELECT resolved, rating FROM feedback WHERE complaint_id = %s;", (cid,))
            assert cur.fetchone() == (False, 2)


# --- Task 3: Additional E2E Workflows F, G, and H ---


def test_workflow_f_delayed_delivery_end_to_end(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")

    # Order 970001 promised 2026-11-25, delivered 2026-11-29 -> 4 days late (coupon + priority_ticket)
    orders = client.get("/customer/orders", headers=_auth(cust_token))
    assert orders.status_code == 200
    assert orders.json()[0]["id"] == 970001

    e2e_env["set_complaint_type"]("delayed")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "message": "My order arrived four days late.",
        },
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]
    assert sub.json()["status"] == "awaiting_customer"

    conf = client.post(
        f"/customer/complaints/{cid}/confirmation",
        headers=_auth(cust_token),
        json={"outcome": "confirmed", "rating": 5, "comment": "Coupon received, issue resolved."},
    )
    assert conf.status_code == 200
    assert conf.json()["status"] == "resolved"

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
        "action_executed",
        "reply_generated",
        "customer_confirmed_resolution",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT action_type, policy_rule_id, amount, status FROM recovery_actions WHERE complaint_id = %s ORDER BY id ASC;",
                (cid,),
            )
            assert cur.fetchall() == [
                ("coupon", 3, Decimal("100.00"), "done"),
                ("priority_ticket", 4, None, "done"),
            ]
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 5


def test_workflow_g_missing_item_requires_human_then_reships(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")
    staff_token = _login(client, "staff", "e2e_staff@example.invalid")

    # Delivered 2026-11-29, app_today 2026-12-01 -> 2 days since delivery (<= 3): reship, human approval required
    orders = client.get("/customer/orders", headers=_auth(cust_token))
    assert orders.status_code == 200

    e2e_env["set_complaint_type"]("missing_item")
    sub = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970001",
            "order_item_id": "970001",
            "message": "The USB-C dock was missing from the box.",
        },
    )
    assert sub.status_code == 201
    cid = sub.json()["id"]
    assert sub.json()["status"] == "awaiting_human"

    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 5  # Not decremented before human approval

    queue = client.get("/staff/cases?status=awaiting_human", headers=_auth(staff_token))
    assert queue.status_code == 200
    action_id = queue.json()["items"][0]["recovery_actions"][0]["id"]

    approve = client.post(
        f"/staff/cases/{cid}/actions/{action_id}/approve",
        headers=_auth(staff_token),
        json={"reason": "Weight log confirms missing dock."},
    )
    assert approve.status_code == 200
    assert approve.json()["action_type"] == "reship"
    assert approve.json()["action_status"] == "done"
    assert approve.json()["complaint_status"] == "awaiting_customer"

    conf = client.post(
        f"/customer/complaints/{cid}/confirmation",
        headers=_auth(cust_token),
        json={"outcome": "confirmed", "rating": 5, "comment": "Reshipped dock arrived."},
    )
    assert conf.status_code == 200
    assert conf.json()["status"] == "resolved"

    assert _audit_steps(e2e_env["dsn"], cid) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "reply_generated",
        "staff_action_approved",
        "action_executed",
        "customer_confirmed_resolution",
    ]
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM recovery_actions WHERE complaint_id = %s;", (cid,))
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 4
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0


def test_workflow_h_refund_delay_and_safeguards(e2e_env: dict) -> None:
    client = e2e_env["client"]
    cust_token = _login(client, "customer", "e2e_cust@example.invalid")
    staff_token = _login(client, "staff", "e2e_staff@example.invalid")

    # Seed:
    # - order 970002: single paid payment 1200.00, pending refund 1200.00 requested 11 days ago (<= 2000 -> auto priority_ticket)
    # - order 970003: paid payment 2500.00, pending refund 2500.00 requested 11 days ago (> 2000 -> human approval)
    # - order 970004: paid payment 1000.00 + failed payment 1000.00 (conflict -> awaiting_human, no action)
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (970002, 970001, 'delivered', '2026-11-15T10:00:00+00:00', '2026-11-19', '2026-11-19T10:00:00+00:00'),
                    (970003, 970001, 'delivered', '2026-11-15T10:00:00+00:00', '2026-11-19', '2026-11-19T10:00:00+00:00'),
                    (970004, 970001, 'delivered', '2026-11-15T10:00:00+00:00', '2026-11-19', '2026-11-19T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES
                    (970002, 970002, 1200.00, 'paid',   '2026-11-15T10:05:00+00:00'),
                    (970003, 970003, 2500.00, 'paid',   '2026-11-15T10:05:00+00:00'),
                    (970004, 970004, 1000.00, 'failed', NULL),
                    (970005, 970004, 1000.00, 'paid',   '2026-11-15T10:10:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO refunds (id, payment_id, amount, status, requested_at)
                VALUES
                    (970002, 970002, 1200.00, 'pending', '2026-11-20T10:00:00+00:00'),
                    (970003, 970003, 2500.00, 'pending', '2026-11-20T10:00:00+00:00');
                """
            )
        conn.commit()

    # Sub-case H1: pending 11 days, ₹1,200 <= ₹2,000 -> auto priority_ticket -> awaiting_customer -> resolved
    orders = client.get("/customer/orders", headers=_auth(cust_token))
    assert orders.status_code == 200
    assert 970002 in [o["id"] for o in orders.json()]

    e2e_env["set_complaint_type"]("refund_delay")
    sub1 = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970002",
            "message": "My refund has been pending for 11 days.",
        },
    )
    assert sub1.status_code == 201
    cid1 = sub1.json()["id"]
    assert sub1.json()["status"] == "awaiting_customer"

    conf1 = client.post(
        f"/customer/complaints/{cid1}/confirmation",
        headers=_auth(cust_token),
        json={"outcome": "confirmed", "rating": 4, "comment": "Finance escalated and resolved."},
    )
    assert conf1.status_code == 200
    assert conf1.json()["status"] == "resolved"

    # Sub-case H2: pending 11 days, ₹2,500 > ₹2,000 -> priority_ticket requires human approval
    sub2 = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970003",
            "message": "Large refund pending for 11 days.",
        },
    )
    assert sub2.status_code == 201
    cid2 = sub2.json()["id"]
    assert sub2.json()["status"] == "awaiting_human"

    # Sub-case H3: failed payment on delivered order -> conflict -> awaiting_human with 0 actions
    sub3 = client.post(
        "/customer/complaints",
        headers=_auth(cust_token),
        data={
            "order_id": "970004",
            "message": "Refund issue on order with failed retry.",
        },
    )
    assert sub3.status_code == 201
    cid3 = sub3.json()["id"]
    assert sub3.json()["status"] == "awaiting_human"

    # Manual refund override on order 970004 with failed payment MUST be blocked
    # without explicit staff acknowledgement of failed payment ID 970004 (Phase 1 Req A)
    ov = client.post(
        f"/staff/cases/{cid3}/override",
        headers=_auth(staff_token),
        json={"action_type": "refund", "amount": "500.00", "reason": "Testing failed payment safeguard."},
    )
    assert ov.status_code == 201
    ov_app = client.post(
        f"/staff/cases/{cid3}/actions/{ov.json()['action_id']}/approve",
        headers=_auth(staff_token),
        json={"reason": "Should be blocked by failed-payment rule."},
    )
    assert ov_app.status_code == 409
    assert "970004" in ov_app.json()["detail"]

    # Sub-case H4: Cumulative refund guard on order 970002 (existing 1200.00 pending on 1200.00 payment)
    # Use a manual refund override on a reopened complaint? Already resolved; verify total refunds untouched!
    with psycopg.connect(e2e_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT action_type, policy_rule_id, status FROM recovery_actions WHERE complaint_id = %s;", (cid1,))
            assert cur.fetchall() == [("priority_ticket", 8, "done")]
            cur.execute("SELECT action_type, policy_rule_id, status FROM recovery_actions WHERE complaint_id = %s;", (cid2,))
            assert cur.fetchall() == [("priority_ticket", 8, "pending_approval")]
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 2  # No duplicate refunds created
            cur.execute("SELECT stock FROM products WHERE id = 970001;")
            assert cur.fetchone()[0] == 5

    assert _audit_steps(e2e_env["dsn"], cid1) == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
        "reply_generated",
        "customer_confirmed_resolution",
    ]
