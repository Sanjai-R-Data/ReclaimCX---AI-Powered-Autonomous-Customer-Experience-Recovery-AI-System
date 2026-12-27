"""Stage 3 deterministic policy integration tests.

Verifies the full complaint submission workflow against PostgreSQL
`customer_recovery_test`:
    Validate -> Lock -> Load facts -> Decide -> Persist decision -> Audit

Never touches the demo database `customer_recovery` or leaves leftover rows/files.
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

from backend.app.ai import workflow as workflow_module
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
from backend.app.services import recovery as recovery_module


def _make_valid_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(12, 120, 220)).save(buf, format="PNG")
    return buf.getvalue()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping Stage 3 integration tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping Stage 3 integration tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run Stage 3 tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def stage3_env(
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
                VALUES (930001, 'Stage3 Customer One', 's3_cust1@example.invalid', %s),
                       (930002, 'Stage3 Customer Two', 's3_cust2@example.invalid', %s);
                """,
                (pw_hash, pw_hash),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES (930001, 'Mechanical Keyboard', 1500.00, 10),
                       (930002, 'Wireless Mouse', 800.00, 0);
                """
            )
            # Policy rules matching data/seed/policy_rules.csv IDs 1..8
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
            # Orders (app_today = 2026-12-01):
            # 930001: delivered 2026-11-29 (2 days ago), paid, promised 2026-11-25 (4 days late)
            # 930002: delivered 2026-11-28 (3 days ago), paid, cust2
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (930001, 930001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00'),
                    (930002, 930002, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-28T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES
                    (930001, 930001, 930001, 1, 1500.00),
                    (930002, 930002, 930001, 1, 1500.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES
                    (930001, 930001, 1500.00, 'paid', '2026-11-20T10:05:00+00:00'),
                    (930002, 930002, 1500.00, 'paid', '2026-11-20T10:05:00+00:00');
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
            "cust1_token": create_access_token(930001, "customer", "s3_cust1@example.invalid"),
            "cust2_token": create_access_token(930002, "customer", "s3_cust2@example.invalid"),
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


def _fetch_complaint_state(dsn: str, complaint_id: int) -> tuple[str, list[tuple], list[tuple]]:
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM complaints WHERE id = %s;", (complaint_id,))
            status = cur.fetchone()[0]
            cur.execute(
                """
                SELECT action_type, policy_rule_id, amount, status, reviewed_by, reason
                FROM recovery_actions
                WHERE complaint_id = %s
                ORDER BY id ASC;
                """,
                (complaint_id,),
            )
            actions = cur.fetchall()
            cur.execute(
                """
                SELECT step, details
                FROM audit_log
                WHERE complaint_id = %s
                ORDER BY id ASC;
                """,
                (complaint_id,),
            )
            audits = cur.fetchall()
            return status, actions, audits


def test_eligible_auto_wrong_item_persists_approved_action_and_audit(stage3_env: dict) -> None:
    client = stage3_env["client"]
    stage3_env["set_complaint_type"]("wrong_item")
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Received the wrong keyboard layout.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    # Stage 4 executes policy-'approved' action and moves complaint to awaiting_customer (never 'resolved')
    assert body["status"] == "awaiting_customer"

    status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    assert status == "awaiting_customer"
    assert len(actions) == 1
    action_type, rule_id, amount, action_status, reviewed_by, reason = actions[0]
    assert action_type == "replacement"
    assert rule_id == 7
    assert amount is None
    assert action_status == "done"
    assert reviewed_by is None
    assert "Wrong-item" in reason

    assert [s for s, _ in audits] == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
        "reply_generated",
    ]
    assert audits[2][1]["outcome"] == "auto_eligible"
    assert audits[2][1]["needs_human"] is False
    assert audits[2][1]["blocked_by_duplicate_guard"] is False
    assert audits[3][1]["persisted_count"] == 1
    assert audits[4][1]["action_type"] == "replacement"
    assert audits[4][1]["status"] == "done"
    assert audits[4][1]["remaining_stock"] == 9
    assert audits[5][1]["reply"] == body["reply"]
    assert "photo_path" not in str(audits)

    with psycopg.connect(stage3_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT stock FROM products WHERE id = 930001;")
            assert cur.fetchone()[0] == 9


def test_eligible_auto_delayed_order_persists_coupon_and_priority(stage3_env: dict) -> None:
    client = stage3_env["client"]
    stage3_env["set_complaint_type"]("delayed")
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "message": "Order arrived four days late.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_customer"

    _status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    assert [(a[0], a[1], a[2], a[3]) for a in actions] == [
        ("coupon", 3, Decimal("100.00"), "done"),
        ("priority_ticket", 4, None, "done"),
    ]
    assert audits[2][1]["outcome"] == "auto_eligible"
    assert audits[3][1]["persisted_count"] == 2
    assert [s for s, _ in audits[4:]] == ["action_executed", "action_executed", "reply_generated"]


def test_damaged_with_photo_persists_pending_approval_and_awaiting_human(stage3_env: dict) -> None:
    client = stage3_env["client"]
    stage3_env["set_complaint_type"]("damaged")
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Keyboard keycaps arrived cracked.",
        },
        files={"photo": ("damage.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_human"
    assert body["has_photo"] is True
    assert "photo_path" not in body

    status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    assert status == "awaiting_human"
    assert len(actions) == 1
    assert actions[0][0] == "replacement"
    assert actions[0][1] == 5
    assert actions[0][3] == "pending_approval"
    assert audits[1][1]["has_photo"] is True
    assert audits[2][1]["outcome"] == "human_approval"
    assert audits[2][1]["needs_human"] is True
    assert "photo_path" not in str(audits)


def test_ineligible_complaint_without_photo_routes_to_awaiting_human_no_action(stage3_env: dict) -> None:
    client = stage3_env["client"]
    stage3_env["set_complaint_type"]("damaged")
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Item arrived damaged but I have no photo.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_human"

    status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    assert status == "awaiting_human"
    assert actions == []
    assert audits[2][1]["outcome"] == "ineligible"
    assert audits[2][1]["needs_human"] is True
    assert audits[3][1]["persisted_count"] == 0


def test_existing_live_complaint_routes_second_complaint_to_awaiting_human(stage3_env: dict) -> None:
    client = stage3_env["client"]
    stage3_env["set_complaint_type"]("wrong_item")
    # First complaint is eligible for auto replacement
    first = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Wrong item received.",
        },
    )
    assert first.status_code == 201
    first_id = first.json()["id"]

    # Second complaint for the same item must be routed to awaiting_human with 0 new actions
    second = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Submitting again about the same keyboard.",
        },
    )
    assert second.status_code == 201
    second_body = second.json()
    assert second_body["status"] == "awaiting_human"

    status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], second_body["id"])
    assert status == "awaiting_human"
    assert actions == []
    assert first_id in audits[1][1]["duplicate_live_complaint_ids"]
    assert "replacement" in audits[1][1]["duplicate_live_item_action_types"]
    assert audits[2][1]["blocked_by_duplicate_guard"] is True
    assert audits[3][1]["persisted_count"] == 0


@pytest.mark.parametrize(
    ("action_type", "action_status", "should_block"),
    [
        ("refund", "pending_approval", True),
        ("replacement", "approved", True),
        ("reship", "done", True),
        ("replacement", "rejected", False),
        ("refund", "failed", False),
    ],
)
def test_existing_item_recovery_action_on_resolved_complaint(
    stage3_env: dict,
    action_type: str,
    action_status: str,
    should_block: bool,
) -> None:
    # Seed a resolved prior complaint with a specific recovery action status
    with psycopg.connect(stage3_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (930500, 930001, 930001, 930001, 'Prior resolved', 'wrong_item', 'resolved', '2026-11-30T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO recovery_actions
                    (complaint_id, policy_rule_id, action_type, amount, reason, status)
                VALUES
                    (930500, 7, %s, NULL, 'prior action', %s);
                """,
                (action_type, action_status),
            )
        conn.commit()

    stage3_env["set_complaint_type"]("wrong_item")
    resp = stage3_env["client"].post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Follow-up wrong item claim.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()

    status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    if should_block:
        assert body["status"] == "awaiting_human"
        assert status == "awaiting_human"
        assert actions == []
        assert audits[1][1]["duplicate_live_complaint_ids"] == []
        assert audits[1][1]["duplicate_live_item_action_types"] == [action_type]
        assert audits[2][1]["blocked_by_duplicate_guard"] is True
    else:
        assert body["status"] == "awaiting_customer"
        assert status == "awaiting_customer"
        assert len(actions) == 1
        assert actions[0][0] == "replacement"
        assert actions[0][3] == "done"
        assert audits[2][1]["blocked_by_duplicate_guard"] is False


def test_concurrent_submissions_cannot_create_duplicate_live_actions(stage3_env: dict) -> None:
    barrier = threading.Barrier(2)
    orig_lock = recovery_module.lock_order_and_item

    def synchronized_lock(*args, **kwargs):
        # Align both threads right before acquiring FOR UPDATE on the same order/item
        barrier.wait(timeout=5)
        return orig_lock(*args, **kwargs)

    stage3_env["set_complaint_type"]("wrong_item")
    orig_wf_lock = workflow_module.lock_order_and_item
    workflow_module.lock_order_and_item = synchronized_lock
    try:
        def submit_one(idx: int):
            with TestClient(app) as local_client:
                return local_client.post(
                    "/customer/complaints",
                    headers=_auth_header(stage3_env["cust1_token"]),
                    data={
                        "order_id": "930001",
                        "order_item_id": "930001",
                        "message": f"Concurrent wrong item {idx}.",
                    },
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(submit_one, 1)
            f2 = pool.submit(submit_one, 2)
            r1 = f1.result(timeout=15)
            r2 = f2.result(timeout=15)
    finally:
        workflow_module.lock_order_and_item = orig_wf_lock

    assert r1.status_code == 201
    assert r2.status_code == 201

    statuses = sorted([r1.json()["status"], r2.json()["status"]])
    assert statuses == ["awaiting_customer", "awaiting_human"]

    with psycopg.connect(stage3_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM recovery_actions ra
                JOIN complaints c ON c.id = ra.complaint_id
                WHERE c.order_id = 930001
                  AND c.order_item_id = 930001
                  AND ra.action_type IN ('refund', 'replacement', 'reship')
                  AND ra.status IN ('pending_approval', 'approved', 'done');
                """
            )
            live_count = cur.fetchone()[0]
            cur.execute("SELECT stock FROM products WHERE id = 930001;")
            remaining_stock = cur.fetchone()[0]
    assert live_count == 1
    assert remaining_stock == 9


def test_policy_facts_loaded_from_same_transaction_connection(
    stage3_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_conns: list[int] = []
    orig_lock = recovery_module.lock_order_and_item
    orig_load_facts = recovery_module.load_facts
    orig_write_audit = recovery_module._write_audit_log

    def spy_lock(conn, **kwargs):
        seen_conns.append(id(conn))
        return orig_lock(conn, **kwargs)

    def spy_load_facts(conn, **kwargs):
        seen_conns.append(id(conn))
        return orig_load_facts(conn, **kwargs)

    def spy_audit(conn, **kwargs):
        seen_conns.append(id(conn))
        return orig_write_audit(conn, **kwargs)

    monkeypatch.setattr(workflow_module, "lock_order_and_item", spy_lock)
    monkeypatch.setattr(recovery_module, "load_facts", spy_load_facts)
    monkeypatch.setattr(recovery_module, "_write_audit_log", spy_audit)

    stage3_env["set_complaint_type"]("wrong_item")
    resp = stage3_env["client"].post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Wrong keyboard received.",
        },
    )
    assert resp.status_code == 201
    assert len(seen_conns) == 6  # lock + load_facts + 4 audit writes
    assert len(set(seen_conns)) == 1


def test_failed_policy_persistence_rolls_back_all_changes_and_removes_photo(
    stage3_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom_audit(*args, **kwargs):
        if kwargs.get("step") == "recovery_actions_persisted":
            raise psycopg.OperationalError("simulated audit write failure")
        return None

    monkeypatch.setattr(recovery_module, "_write_audit_log", boom_audit)

    stage3_env["set_complaint_type"]("damaged")
    resp = stage3_env["client"].post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Damaged keyboard with photo.",
        },
        files={"photo": ("damaged.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not save complaint."

    # Zero leftover uploaded files
    assert list(stage3_env["upload_dir"].iterdir()) == []

    # Entire transaction rolled back (complaint, recovery_actions, audit_log all 0)
    with psycopg.connect(stage3_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            for tbl in ("complaints", "recovery_actions", "audit_log"):
                cur.execute(f"SELECT COUNT(*) FROM {tbl};")
                assert cur.fetchone()[0] == 0


def test_ownership_protections_remain_intact(stage3_env: dict) -> None:
    client = stage3_env["client"]

    # Cross-customer order
    r1 = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930002",
            "message": "Trying to access another customer's order.",
        },
        files={"photo": ("x.png", _make_valid_png(), "image/png")},
    )
    assert r1.status_code == 404

    # Mismatched order item
    r2 = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930002",
            "message": "Trying to reference another order's item.",
        },
        files={"photo": ("x.png", _make_valid_png(), "image/png")},
    )
    assert r2.status_code == 404

    assert not stage3_env["upload_dir"].exists() or list(stage3_env["upload_dir"].iterdir()) == []
    with psycopg.connect(stage3_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            for tbl in ("complaints", "recovery_actions", "audit_log"):
                cur.execute(f"SELECT COUNT(*) FROM {tbl};")
                assert cur.fetchone()[0] == 0


# --- Task 1: Order-level duplicate complaint & live coupon guard ---


def test_order_level_same_type_live_complaint_routes_to_awaiting_human(stage3_env: dict) -> None:
    client = stage3_env["client"]
    stage3_env["set_complaint_type"]("delayed")
    # First delayed complaint (order_item_id=None) auto-executes coupon + priority_ticket
    first = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "message": "First delayed complaint.",
        },
    )
    assert first.status_code == 201
    assert first.json()["status"] == "awaiting_customer"

    # Second delayed complaint on the same order must go to awaiting_human with 0 new actions
    second = client.post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "message": "Second delayed complaint.",
        },
    )
    assert second.status_code == 201
    body = second.json()
    assert body["status"] == "awaiting_human"

    status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    assert status == "awaiting_human"
    assert actions == []
    assert first.json()["id"] in audits[1][1]["duplicate_order_type_complaint_ids"]
    assert audits[2][1]["blocked_by_duplicate_guard"] is True
    assert audits[3][1]["persisted_count"] == 0


def test_order_level_different_type_without_coupon_uses_normal_policy(stage3_env: dict) -> None:
    # Seed a live 'unclear' complaint on order 930001 (no item, no coupon)
    with psycopg.connect(stage3_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (930600, 930001, 930001, NULL, 'General inquiry', 'unclear', 'awaiting_human', '2026-11-30T10:00:00+00:00');
                """
            )
        conn.commit()

    # Different complaint_type ('delayed') with no coupon conflict executes normally
    stage3_env["set_complaint_type"]("delayed")
    resp = stage3_env["client"].post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "message": "Order arrived four days late.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_customer"
    _status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])
    assert [a[0] for a in actions] == ["coupon", "priority_ticket"]
    assert audits[2][1]["blocked_by_duplicate_guard"] is False


@pytest.mark.parametrize(
    ("coupon_status", "should_block"),
    [
        ("pending_approval", True),
        ("approved", True),
        ("done", True),
        ("rejected", False),
        ("failed", False),
    ],
)
def test_order_level_coupon_guard_by_status(
    stage3_env: dict,
    coupon_status: str,
    should_block: bool,
) -> None:
    # Seed a resolved prior delayed complaint with a coupon in the given status
    with psycopg.connect(stage3_env["dsn"], connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO complaints
                    (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (930610, 930001, 930001, NULL, 'Prior resolved delayed', 'delayed', 'resolved', '2026-11-30T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO recovery_actions
                    (id, complaint_id, policy_rule_id, action_type, amount, reason, status)
                VALUES
                    (930610, 930610, 3, 'coupon', 100.00, 'Prior coupon', %s);
                """,
                (coupon_status,),
            )
        conn.commit()

    # Submit a different complaint type ('wrong_item') on the same order
    stage3_env["set_complaint_type"]("wrong_item")
    resp = stage3_env["client"].post(
        "/customer/complaints",
        headers=_auth_header(stage3_env["cust1_token"]),
        data={
            "order_id": "930001",
            "order_item_id": "930001",
            "message": "Wrong keyboard received.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    _status, actions, audits = _fetch_complaint_state(stage3_env["dsn"], body["id"])

    if should_block:
        assert body["status"] == "awaiting_human"
        assert actions == []
        assert 930610 in audits[1][1]["duplicate_order_coupon_action_ids"]
        assert audits[2][1]["blocked_by_duplicate_guard"] is True
    else:
        assert body["status"] == "awaiting_customer"
        assert len(actions) == 1
        assert actions[0][0] == "replacement"
        assert actions[0][3] == "done"
        assert audits[2][1]["blocked_by_duplicate_guard"] is False


def test_concurrent_same_order_delayed_complaints_cannot_bypass_guard(stage3_env: dict) -> None:
    barrier = threading.Barrier(2)
    orig_lock = recovery_module.lock_order_and_item

    def synchronized_lock(*args, **kwargs):
        barrier.wait(timeout=5)
        return orig_lock(*args, **kwargs)

    stage3_env["set_complaint_type"]("delayed")
    orig_wf_lock = workflow_module.lock_order_and_item
    workflow_module.lock_order_and_item = synchronized_lock
    try:
        def submit_one(idx: int):
            with TestClient(app) as local_client:
                return local_client.post(
                    "/customer/complaints",
                    headers=_auth_header(stage3_env["cust1_token"]),
                    data={
                        "order_id": "930001",
                        "message": f"Concurrent delayed {idx}.",
                    },
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(submit_one, 1)
            f2 = pool.submit(submit_one, 2)
            r1 = f1.result(timeout=15)
            r2 = f2.result(timeout=15)
    finally:
        workflow_module.lock_order_and_item = orig_wf_lock

    assert r1.status_code == 201
    assert r2.status_code == 201
    assert sorted([r1.json()["status"], r2.json()["status"]]) == [
        "awaiting_customer",
        "awaiting_human",
    ]

    with psycopg.connect(stage3_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM recovery_actions ra
                JOIN complaints c ON c.id = ra.complaint_id
                WHERE c.order_id = 930001
                  AND ra.action_type = 'coupon'
                  AND ra.status IN ('pending_approval', 'approved', 'done');
                """
            )
            assert cur.fetchone()[0] == 1
