"""Stage 5 staff case management, photo access, review, and override tests.

Connects exclusively to TEST_DATABASE_URL (asserting
current_database() == 'customer_recovery_test') and leaves all 12 tables at
0 rows after fixture teardown. All photo files live inside pytest's tmp_path.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr

from backend.app.auth import create_access_token, hash_password
from backend.app.config import settings
from backend.app.db import get_db, get_db_factory
from backend.app.main import app
from backend.app.services import staff as staff_service


def _make_valid_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(10, 90, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping Stage 5 tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping Stage 5 tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run Stage 5 tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def staff_env(
    test_db_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict]:
    secret = secrets.token_urlsafe(32)
    upload_dir = tmp_path / "complaints"
    upload_dir.mkdir(parents=True, exist_ok=True)
    secret_outside = tmp_path / "outside_secret.png"
    secret_outside.write_bytes(_make_valid_png())

    valid_photo_name = "valid_damage_test.png"
    valid_photo_bytes = _make_valid_png()
    (upload_dir / valid_photo_name).write_bytes(valid_photo_bytes)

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
        yield from override_get_db()

    with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            pw_hash = hash_password("TestPass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES (950001, 'Alice Customer', 's5_alice@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO staff (id, name, email, password_hash)
                VALUES
                    (950001, 'Priya Reviewer', 's5_priya@example.invalid', %s),
                    (950002, 'Ravi Reviewer',  's5_ravi@example.invalid',  %s);
                """,
                (pw_hash, pw_hash),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES
                    (950001, 'Standing Desk Mat', 2500.00, 4),
                    (950002, 'HDMI Cable',        500.00,  0);
                """
            )
            cur.execute(
                """
                INSERT INTO policy_rules
                    (id, complaint_type, min_days, max_days, action, coupon_amount, needs_photo, needs_human)
                VALUES
                    (5, 'damaged',    0, 7, 'replacement', NULL, TRUE,  TRUE),
                    (6, 'missing_item', 0, 3, 'reship',    NULL, FALSE, TRUE),
                    (7, 'wrong_item', 0, 7, 'replacement', NULL, FALSE, FALSE);
                """
            )
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (950001, 950001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (950002, 950001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES
                    (950001, 950001, 950001, 1, 2500.00),
                    (950002, 950002, 950002, 1, 500.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES
                    (950001, 950001, 2500.00, 'paid', '2026-11-20T10:05:00+00:00'),
                    (950002, 950002, 500.00,  'paid', '2026-11-20T10:05:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, photo_path, complaint_type, status, created_at)
                VALUES
                    (950001, 950001, 950001, 950001, 'Mat arrived torn', %s, 'damaged', 'awaiting_human', '2026-12-01T09:00:00+00:00'),
                    (950002, 950001, 950002, 950002, 'Cable out of stock refund', NULL, 'damaged', 'awaiting_human', '2026-12-01T08:00:00+00:00'),
                    (950003, 950001, 950001, NULL,   'Order delayed note', NULL, 'delayed', 'resolved', '2026-11-30T08:00:00+00:00');
                """,
                (f"complaints/{valid_photo_name}",),
            )
            cur.execute(
                """
                INSERT INTO recovery_actions
                    (id, complaint_id, policy_rule_id, action_type, amount, reason, status)
                VALUES
                    (950001, 950001, 5,    'replacement', NULL,   'Policy requires human approval', 'pending_approval'),
                    (950002, 950002, NULL, 'refund',      500.00, 'Out of stock refund review',     'pending_approval');
                """
            )
        conn.commit()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_db_factory] = lambda: override_conn_ctx
    try:
        yield {
            "client": TestClient(app),
            "dsn": test_db_dsn,
            "upload_dir": upload_dir,
            "valid_photo_bytes": valid_photo_bytes,
            "cust_token": create_access_token(950001, "customer", "s5_alice@example.invalid"),
            "staff1_token": create_access_token(950001, "staff", "s5_priya@example.invalid"),
            "staff2_token": create_access_token(950002, "staff", "s5_ravi@example.invalid"),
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


# --- 1-2: Authorization ---


def test_unauthenticated_and_customer_denied_all_staff_endpoints(staff_env: dict) -> None:
    client = staff_env["client"]
    cust_h = _auth(staff_env["cust_token"])

    calls = [
        ("GET", "/staff/cases", None),
        ("GET", "/staff/cases/950001/photo", None),
        ("POST", "/staff/cases/950001/actions/950001/approve", {"reason": "Looks good"}),
        ("POST", "/staff/cases/950001/actions/950001/reject", {"reason": "Not eligible"}),
        ("POST", "/staff/cases/950001/override", {"action_type": "coupon", "amount": "100.00", "reason": "Goodwill"}),
    ]
    for method, url, payload in calls:
        r_unauth = client.request(method, url, json=payload)
        assert r_unauth.status_code == 401, f"{method} {url} unauth returned {r_unauth.status_code}"
        r_cust = client.request(method, url, headers=cust_h, json=payload)
        assert r_cust.status_code == 403, f"{method} {url} customer returned {r_cust.status_code}"


# --- 3-4: Queue, filtering, pagination ---


def test_staff_queue_filtering_pagination_and_no_sensitive_fields(staff_env: dict) -> None:
    client = staff_env["client"]
    h = _auth(staff_env["staff1_token"])

    # Unfiltered queue
    r_all = client.get("/staff/cases", headers=h)
    assert r_all.status_code == 200
    body = r_all.json()
    assert body["total"] == 3
    assert [c["id"] for c in body["items"]] == [950001, 950002, 950003]

    first = body["items"][0]
    assert first["customer"] == {"id": 950001, "name": "Alice Customer", "email": "s5_alice@example.invalid"}
    assert first["order"]["id"] == 950001
    assert first["item"]["product_name"] == "Standing Desk Mat"
    assert first["has_photo"] is True
    assert first["recovery_actions"][0]["id"] == 950001
    assert "password_hash" not in str(body)
    assert "photo_path" not in str(body)

    # Filter by status + complaint_type
    r_filt = client.get("/staff/cases?status=awaiting_human&complaint_type=damaged", headers=h)
    assert r_filt.status_code == 200
    assert r_filt.json()["total"] == 2

    # Pagination
    r_page = client.get("/staff/cases?status=awaiting_human&limit=1&offset=1", headers=h)
    assert r_page.status_code == 200
    page = r_page.json()
    assert page["total"] == 2
    assert page["limit"] == 1
    assert page["offset"] == 1
    assert [c["id"] for c in page["items"]] == [950002]

    # Invalid filter rejected
    assert client.get("/staff/cases?status=closed", headers=h).status_code == 422
    assert client.get("/staff/cases?complaint_type=billing", headers=h).status_code == 422


# --- 5-6: Secure photo access ---


def test_staff_photo_access_valid_missing_and_traversal_blocked(staff_env: dict) -> None:
    client = staff_env["client"]
    h = _auth(staff_env["staff1_token"])

    # Valid photo
    r_ok = client.get("/staff/cases/950001/photo", headers=h)
    assert r_ok.status_code == 200
    assert r_ok.headers["content-type"] == "image/png"
    assert r_ok.headers["x-content-type-options"] == "nosniff"
    assert r_ok.content == staff_env["valid_photo_bytes"]

    # Missing photo on existing complaint
    r_no_photo = client.get("/staff/cases/950002/photo", headers=h)
    assert r_no_photo.status_code == 404

    # Missing complaint
    r_missing = client.get("/staff/cases/999999/photo", headers=h)
    assert r_missing.status_code == 404

    # Path traversal in DB photo_path must be blocked with 404 and no filesystem leak
    for bad_path in (
        "complaints/../outside_secret.png",
        "../outside_secret.png",
        "complaints/..\\outside_secret.png",
        str(staff_env["upload_dir"] / "valid_damage_test.png"),
    ):
        with psycopg.connect(staff_env["dsn"], connect_timeout=5, autocommit=False) as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE complaints SET photo_path = %s WHERE id = 950002;", (bad_path,))
            conn.commit()
        r_bad = client.get("/staff/cases/950002/photo", headers=h)
        assert r_bad.status_code == 404
        assert str(staff_env["upload_dir"]) not in r_bad.text


# --- 7-8, 13: Approve uses Stage 4 executor & records staff identity ---


def test_approve_validates_complaint_action_association(staff_env: dict) -> None:
    resp = staff_env["client"].post(
        "/staff/cases/950001/actions/950002/approve",
        headers=_auth(staff_env["staff1_token"]),
        json={"reason": "Mismatched action test"},
    )
    assert resp.status_code == 404


def test_approve_replacement_executes_via_stage4_executor_and_audits(staff_env: dict) -> None:
    resp = staff_env["client"].post(
        "/staff/cases/950001/actions/950001/approve",
        headers=_auth(staff_env["staff1_token"]),
        json={"reason": "Photo clearly shows torn desk mat."},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action_status"] == "done"
    assert body["executed"] is True
    assert body["reviewed_by"] == 950001
    assert body["complaint_status"] == "awaiting_customer"
    assert body["remaining_stock"] == 3

    with psycopg.connect(staff_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 950001;")
            assert cur.fetchone()[0] == 3
            cur.execute("SELECT status, reviewed_by FROM recovery_actions WHERE id = 950001;")
            assert cur.fetchone() == ("done", 950001)
            cur.execute("SELECT status FROM complaints WHERE id = 950001;")
            assert cur.fetchone()[0] == "awaiting_customer"
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 950001 ORDER BY id ASC;")
            audits = cur.fetchall()
            assert [s for s, _ in audits] == ["staff_action_approved", "action_executed"]
            assert audits[0][1]["staff_id"] == 950001
            assert audits[0][1]["staff_email"] == "s5_priya@example.invalid"
            assert audits[0][1]["reason"] == "Photo clearly shows torn desk mat."


def test_approve_refund_respects_cumulative_refund_guard(staff_env: dict) -> None:
    # Existing completed refund of 400.00 on payment 950002 (500.00) -> approved 500.00 refund must fail safely
    with psycopg.connect(staff_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO refunds (payment_id, amount, status, requested_at, completed_at)
                VALUES (950002, 400.00, 'completed', '2026-11-30T10:00:00+00:00', '2026-11-30T10:00:00+00:00');
                """
            )
        conn.commit()

    resp = staff_env["client"].post(
        "/staff/cases/950002/actions/950002/approve",
        headers=_auth(staff_env["staff1_token"]),
        json={"reason": "Approving out-of-stock refund."},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action_status"] == "failed"
    assert body["executed"] is False
    assert body["complaint_status"] == "awaiting_human"

    with psycopg.connect(staff_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds WHERE payment_id = 950002;")
            assert cur.fetchone()[0] == 1


# --- 9-10: Rejection & mandatory reason ---


def test_reject_action_never_executes_and_audits(staff_env: dict) -> None:
    resp = staff_env["client"].post(
        "/staff/cases/950002/actions/950002/reject",
        headers=_auth(staff_env["staff2_token"]),
        json={"reason": "Customer withdrew refund request."},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action_status"] == "rejected"
    assert body["executed"] is False
    assert body["reviewed_by"] == 950002
    assert body["complaint_status"] == "awaiting_human"

    with psycopg.connect(staff_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM refunds;")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT step, details FROM audit_log WHERE complaint_id = 950002;")
            step, details = cur.fetchone()
            assert step == "staff_action_rejected"
            assert details["staff_id"] == 950002
            assert details["reason"] == "Customer withdrew refund request."


@pytest.mark.parametrize("bad_reason", ["", "   ", "ok"])
def test_approve_reject_override_require_meaningful_reason(staff_env: dict, bad_reason: str) -> None:
    client = staff_env["client"]
    h = _auth(staff_env["staff1_token"])
    assert client.post("/staff/cases/950001/actions/950001/approve", headers=h, json={"reason": bad_reason}).status_code == 422
    assert client.post("/staff/cases/950001/actions/950001/reject", headers=h, json={"reason": bad_reason}).status_code == 422
    assert client.post(
        "/staff/cases/950001/override",
        headers=h,
        json={"action_type": "coupon", "amount": "100.00", "reason": bad_reason},
    ).status_code == 422


# --- 11: Manual override ---


def test_override_creates_pending_action_never_executes_and_enforces_rules(staff_env: dict) -> None:
    client = staff_env["client"]
    h = _auth(staff_env["staff1_token"])

    # Valid goodwill coupon override on awaiting_human complaint 950001
    r_ok = client.post(
        "/staff/cases/950001/override",
        headers=h,
        json={"action_type": "coupon", "amount": "150.00", "reason": "Goodwill credit for inconvenience."},
    )
    assert r_ok.status_code == 201
    body = r_ok.json()
    assert body["status"] == "pending_approval"
    assert body["policy_rule_id"] is None
    assert body["amount"] == "150.00"
    assert body["executed"] is False
    assert body["reviewed_by"] == 950001

    # Duplicate live override of same action_type rejected (409)
    r_dup = client.post(
        "/staff/cases/950001/override",
        headers=h,
        json={"action_type": "coupon", "amount": "150.00", "reason": "Duplicate coupon attempt."},
    )
    assert r_dup.status_code == 409

    # Non-human-review complaint rejected (409)
    r_resolved = client.post(
        "/staff/cases/950003/override",
        headers=h,
        json={"action_type": "apology", "reason": "Should not override resolved case."},
    )
    assert r_resolved.status_code == 409

    # Schema/domain parameter validation (422)
    assert client.post(
        "/staff/cases/950001/override",
        headers=h,
        json={"action_type": "refund", "reason": "Missing required refund amount."},
    ).status_code == 422
    assert client.post(
        "/staff/cases/950001/override",
        headers=h,
        json={"action_type": "apology", "amount": "50.00", "reason": "Apology takes no amount."},
    ).status_code == 422

    with psycopg.connect(staff_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT step, details FROM audit_log WHERE complaint_id = 950001 ORDER BY id ASC;"
            )
            step, details = cur.fetchall()[0]
            assert step == "staff_override_created"
            assert details["staff_id"] == 950001
            assert details["status"] == "pending_approval"
            assert details["policy_rule_id"] is None


# --- 12: Duplicate & concurrent transitions ---


def test_double_and_concurrent_approve_reject_blocked(staff_env: dict) -> None:
    client = staff_env["client"]
    h1 = _auth(staff_env["staff1_token"])
    h2 = _auth(staff_env["staff2_token"])

    # Sequential double approve/reject on action 950002
    assert client.post("/staff/cases/950002/actions/950002/reject", headers=h1, json={"reason": "First reject wins."}).status_code == 200
    assert client.post("/staff/cases/950002/actions/950002/reject", headers=h2, json={"reason": "Second reject blocked."}).status_code == 409
    assert client.post("/staff/cases/950002/actions/950002/approve", headers=h2, json={"reason": "Approve after reject blocked."}).status_code == 409

    # Concurrent approve vs reject on action 950001
    barrier = threading.Barrier(2)

    def call_endpoint(kind: str, token: str) -> int:
        with TestClient(app) as local_client:
            barrier.wait(timeout=5)
            resp = local_client.post(
                f"/staff/cases/950001/actions/950001/{kind}",
                headers=_auth(token),
                json={"reason": f"Concurrent {kind} attempt."},
            )
            return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(call_endpoint, "approve", staff_env["staff1_token"])
        f2 = pool.submit(call_endpoint, "reject", staff_env["staff2_token"])
        codes = sorted([f1.result(timeout=15), f2.result(timeout=15)])

    assert codes == [200, 409]


# --- 14: Transaction rollback on failure ---


def test_approve_failure_rolls_back_status_and_audit(
    staff_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args, **kwargs):
        raise psycopg.OperationalError("simulated execution failure")

    monkeypatch.setattr(staff_service, "execute_recovery_action", boom)

    resp = staff_env["client"].post(
        "/staff/cases/950001/actions/950001/approve",
        headers=_auth(staff_env["staff1_token"]),
        json={"reason": "Should roll back on db error."},
    )
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not approve recovery action."

    with psycopg.connect(staff_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status, reviewed_by FROM recovery_actions WHERE id = 950001;")
            assert cur.fetchone() == ("pending_approval", None)
            cur.execute("SELECT stock FROM products WHERE id = 950001;")
            assert cur.fetchone()[0] == 4
            cur.execute("SELECT COUNT(*) FROM audit_log WHERE complaint_id = 950001;")
            assert cur.fetchone()[0] == 0


# --- Task 2: Unreviewed failed action keeps complaint awaiting_human ---


def test_failed_action_keeps_complaint_awaiting_human_after_override_succeeds(staff_env: dict) -> None:
    client = staff_env["client"]
    h = _auth(staff_env["staff1_token"])

    # Trigger a business-precondition failure on action 950002 (existing 400.00 refund on 500.00 payment)
    with psycopg.connect(staff_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO refunds (payment_id, amount, status, requested_at, completed_at)
                VALUES (950002, 400.00, 'completed', '2026-11-30T10:00:00+00:00', '2026-11-30T10:00:00+00:00');
                """
            )
        conn.commit()

    r_fail = client.post(
        "/staff/cases/950002/actions/950002/approve",
        headers=h,
        json={"reason": "Approving out-of-stock refund."},
    )
    assert r_fail.status_code == 200
    assert r_fail.json()["action_status"] == "failed"
    assert r_fail.json()["complaint_status"] == "awaiting_human"

    # Staff creates and approves a separate goodwill coupon override on the same complaint
    r_ov = client.post(
        "/staff/cases/950002/override",
        headers=h,
        json={"action_type": "coupon", "amount": "100.00", "reason": "Goodwill coupon while refund is reviewed."},
    )
    assert r_ov.status_code == 201
    override_action_id = r_ov.json()["action_id"]

    r_app_ov = client.post(
        f"/staff/cases/950002/actions/{override_action_id}/approve",
        headers=h,
        json={"reason": "Approving goodwill coupon."},
    )
    assert r_app_ov.status_code == 200
    body = r_app_ov.json()
    assert body["action_status"] == "done"
    assert body["executed"] is True
    # Because original action 950002 is still 'failed', complaint MUST stay 'awaiting_human'
    assert body["complaint_status"] == "awaiting_human"

    with psycopg.connect(staff_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM recovery_actions WHERE id = 950002;")
            assert cur.fetchone()[0] == "failed"
            cur.execute("SELECT status FROM recovery_actions WHERE id = %s;", (override_action_id,))
            assert cur.fetchone()[0] == "done"
            cur.execute("SELECT status FROM complaints WHERE id = 950002;")
            assert cur.fetchone()[0] == "awaiting_human"
