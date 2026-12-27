"""Focused tests for the 3-node LangGraph recovery workflow (Day 4, Stage 3).

Covers:
    START -> classify -> process_recovery -> write_reply -> END

Connects exclusively to TEST_DATABASE_URL (asserting
current_database() == 'customer_recovery_test') and leaves all 12 tables at
0 rows after teardown. Never calls a live Ollama server.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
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
    MAX_REPLY_CHARS,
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


def _make_valid_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(15, 110, 210)).save(buf, format="PNG")
    return buf.getvalue()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _template_outcome(
    ctx: ReplyContext,
    *,
    reply_source: str = "template",
    fallback_used: bool = False,
    fallback_reason: str | None = None,
) -> ReplyOutcome:
    text = build_template_reply(ctx)
    return ReplyOutcome(
        reply=text,
        reply_source=reply_source,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        verification_prompt_included=(VERIFICATION_PHRASE in text),
        complaint_status=ctx.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in ctx.actions
        ),
    )


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping workflow tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping workflow tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run workflow tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def wf_env(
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

    db_metrics = {"active": 0, "opened": 0}

    def override_get_db() -> Iterator[psycopg.Connection]:
        db_metrics["active"] += 1
        db_metrics["opened"] += 1
        conn = psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False)
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
            db_metrics["active"] -= 1

    @contextmanager
    def override_conn_ctx() -> Iterator[psycopg.Connection]:
        db_metrics["active"] += 1
        db_metrics["opened"] += 1
        conn = psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False)
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
            db_metrics["active"] -= 1

    def override_get_db_factory():
        return override_conn_ctx

    with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            pw_hash = hash_password("WfPass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES (980001, 'Workflow Customer', 'wf_cust@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO staff (id, name, email, password_hash)
                VALUES (980001, 'Workflow Staff', 'wf_staff@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES (980001, 'Studio Microphone', 1500.00, 5);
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
                VALUES (980001, 980001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-25', '2026-11-29T10:00:00+00:00');
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES (980001, 980001, 980001, 1, 1500.00);
                """
            )
            cur.execute(
                """
                INSERT INTO payments (id, order_id, amount, status, paid_at)
                VALUES (980001, 980001, 1500.00, 'paid', '2026-11-20T10:05:00+00:00');
                """
            )
        conn.commit()

    handlers = {
        "classifier": lambda _msg: ClassificationOutcome(
            result=ClassificationResult(
                complaint_type="wrong_item",
                sentiment="negative",
                urgency="high",
            ),
            classification_source="ollama",
            fallback_used=False,
        ),
        "reply_writer": lambda ctx: _template_outcome(ctx, reply_source="ollama"),
    }

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_db_factory] = override_get_db_factory
    app.dependency_overrides[get_classifier] = lambda: handlers["classifier"]
    app.dependency_overrides[get_reply_writer] = lambda: handlers["reply_writer"]
    try:
        yield {
            "client": TestClient(app),
            "dsn": test_db_dsn,
            "upload_dir": upload_dir,
            "db_metrics": db_metrics,
            "handlers": handlers,
            "conn_ctx": override_conn_ctx,
            "cust_token": create_access_token(980001, "customer", "wf_cust@example.invalid"),
            "staff_token": create_access_token(980001, "staff", "wf_staff@example.invalid"),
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


def _fetch_audits(dsn: str, complaint_id: int) -> list[tuple[str, dict]]:
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT step, details FROM audit_log WHERE complaint_id = %s ORDER BY id ASC;",
                (complaint_id,),
            )
            return list(cur.fetchall())


# --- Required Stage 3 regression tests ---


def test_reply_generated_audit_persists_exact_reply_text_without_customer_message(
    wf_env: dict,
) -> None:
    raw_customer_msg = "SECRET_CANARY_RAW_MESSAGE: Please send the right studio microphone."
    expected_reply = (
        "Your replacement has been completed. " + VERIFICATION_PHRASE
    )
    wf_env["handlers"]["reply_writer"] = lambda ctx: ReplyOutcome(
        reply=expected_reply,
        reply_source="ollama",
        fallback_used=False,
        fallback_reason=None,
        verification_prompt_included=True,
        complaint_status=ctx.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in ctx.actions
        ),
    )

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": raw_customer_msg,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["reply"] == expected_reply
    assert body["reply_source"] == "ollama"

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    assert [s for s, _ in audits] == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
        "reply_generated",
    ]
    reply_details = audits[-1][1]
    assert reply_details["reply"] == expected_reply
    assert reply_details["reply_source"] == "ollama"
    assert reply_details["verification_prompt_included"] is True
    assert "SECRET_CANARY_RAW_MESSAGE" not in str(reply_details)
    assert "message" not in reply_details


def test_unexpected_classifier_exception_falls_back_to_unclear_and_saves_complaint(
    wf_env: dict,
) -> None:
    def boom_classifier(_msg: str) -> ClassificationOutcome:
        raise RuntimeError("unexpected classifier failure")

    wf_env["handlers"]["classifier"] = boom_classifier

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Something went wrong with my microphone.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["complaint_type"] == "unclear"
    assert body["sentiment"] == "neutral"
    assert body["urgency"] == "medium"
    assert body["status"] == "awaiting_human"
    assert VERIFICATION_PHRASE not in body["reply"]

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    submitted_details = audits[0][1]
    assert submitted_details["classification_source"] == "fallback"
    assert submitted_details["fallback_used"] is True
    assert submitted_details["fallback_reason"] == "unexpected_error"


def test_unexpected_reply_writer_exception_uses_template_and_preserves_verification_phrase(
    wf_env: dict,
) -> None:
    def boom_reply_writer(_ctx: ReplyContext) -> ReplyOutcome:
        raise ValueError("unexpected reply writer crash")

    wf_env["handlers"]["reply_writer"] = boom_reply_writer

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Wrong microphone shipped.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_customer"
    assert body["reply_source"] == "template"
    assert VERIFICATION_PHRASE in body["reply"]

    # Complaint remains committed and replacement executed despite reply writer crash
    audits = _fetch_audits(wf_env["dsn"], body["id"])
    assert audits[-1][0] == "reply_generated"
    assert audits[-1][1]["reply"] == body["reply"]
    assert audits[-1][1]["reply_source"] == "template"
    assert audits[-1][1]["fallback_used"] is True
    assert audits[-1][1]["fallback_reason"] == "unexpected_error"
    assert audits[-1][1]["verification_prompt_included"] is True


# --- Core workflow invariants ---


def test_happy_path_persists_sentiment_urgency_and_reply(wf_env: dict) -> None:
    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "You sent the wrong studio microphone!",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["complaint_type"] == "wrong_item"
    assert body["sentiment"] == "negative"
    assert body["urgency"] == "high"
    assert body["status"] == "awaiting_customer"
    assert VERIFICATION_PHRASE in body["reply"]

    with psycopg.connect(wf_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT complaint_type, sentiment, urgency, status FROM complaints WHERE id = %s;",
                (body["id"],),
            )
            assert cur.fetchone() == ("wrong_item", "negative", "high", "awaiting_customer")
            cur.execute("SELECT stock FROM products WHERE id = 980001;")
            assert cur.fetchone()[0] == 4


def test_damaged_with_photo_escalates_to_staff_queue_without_prompt_or_photo_leak(
    wf_env: dict,
) -> None:
    wf_env["handlers"]["classifier"] = lambda _msg: ClassificationOutcome(
        result=ClassificationResult(
            complaint_type="damaged",
            sentiment="negative",
            urgency="high",
        ),
        classification_source="ollama",
        fallback_used=False,
    )

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Microphone grille is dented.",
        },
        files={"photo": ("dent.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_human"
    assert body["has_photo"] is True
    assert "photo_path" not in body
    assert VERIFICATION_PHRASE not in body["reply"]

    queue = wf_env["client"].get(
        "/staff/cases?status=awaiting_human",
        headers=_auth(wf_env["staff_token"]),
    )
    assert queue.status_code == 200
    assert queue.json()["items"][0]["id"] == body["id"]

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    assert "photo_path" not in str(audits)


@pytest.mark.parametrize("supplied_type", ["delayed", "wrong_item", "damaged", "billing_error"])
def test_client_supplied_complaint_type_rejected_422(
    wf_env: dict,
    supplied_type: str,
) -> None:
    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Trying to bypass classifier.",
            "complaint_type": supplied_type,
        },
    )
    assert resp.status_code == 422
    assert "complaint_type" in resp.json()["detail"].lower()


def test_model_calls_run_with_zero_open_db_connections_and_clean_reply_context(
    wf_env: dict,
) -> None:
    observed: dict = {}
    raw_msg = "DO_NOT_LEAK_TO_REPLY_WRITER wrong mic delivered"

    def spy_classifier(message: str) -> ClassificationOutcome:
        observed["cls_active_conns"] = wf_env["db_metrics"]["active"]
        observed["cls_message"] = message
        return ClassificationOutcome(
            result=ClassificationResult(
                complaint_type="wrong_item",
                sentiment="negative",
                urgency="medium",
            ),
            classification_source="ollama",
            fallback_used=False,
        )

    def spy_reply_writer(ctx: ReplyContext) -> ReplyOutcome:
        observed["rw_active_conns"] = wf_env["db_metrics"]["active"]
        observed["rw_context"] = ctx
        return _template_outcome(ctx, reply_source="ollama")

    wf_env["handlers"]["classifier"] = spy_classifier
    wf_env["handlers"]["reply_writer"] = spy_reply_writer

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": raw_msg,
        },
    )
    assert resp.status_code == 201
    assert observed["cls_active_conns"] == 0
    assert observed["rw_active_conns"] == 0
    assert observed["cls_message"] == raw_msg

    ctx: ReplyContext = observed["rw_context"]
    assert not hasattr(ctx, "message")
    assert "DO_NOT_LEAK_TO_REPLY_WRITER" not in ctx.reason
    assert ctx.customer_confirmed_resolution is False
    assert ctx.confirmation_event_step is None

    audits = _fetch_audits(wf_env["dsn"], resp.json()["id"])
    policy_reason = next(d["reason"] for s, d in audits if s == "policy_decided")
    assert ctx.reason == policy_reason
    # 4 distinct short-lived connections: auth lookup + pre-check + process_recovery + reply_generated audit
    assert wf_env["db_metrics"]["opened"] == 4


def test_secondary_reply_audit_failure_logs_warning_and_returns_201(
    wf_env: dict,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = {"n": 0}
    orig_ctx = wf_env["conn_ctx"]

    @contextmanager
    def fail_fourth_conn() -> Iterator[psycopg.Connection]:
        calls["n"] += 1
        # 1 = auth user lookup, 2 = pre-check, 3 = process_recovery, 4 = reply_generated audit
        if calls["n"] == 4:
            raise psycopg.OperationalError("simulated audit conn failure")
        with orig_ctx() as conn:
            yield conn

    app.dependency_overrides[get_db_factory] = lambda: fail_fourth_conn

    with caplog.at_level(logging.WARNING, logger="backend.app.ai.workflow"):
        resp = wf_env["client"].post(
            "/customer/complaints",
            headers=_auth(wf_env["cust_token"]),
            data={
                "order_id": "980001",
                "order_item_id": "980001",
                "message": "Wrong mic arrived.",
            },
        )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_customer"
    assert VERIFICATION_PHRASE in body["reply"]
    assert any("OperationalError" in rec.message for rec in caplog.records)
    assert "simulated audit conn failure" not in " ".join(r.message for r in caplog.records)

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    assert [s for s, _ in audits] == [
        "complaint_submitted",
        "policy_facts_loaded",
        "policy_decided",
        "recovery_actions_persisted",
        "action_executed",
    ]


def test_process_recovery_failure_rolls_back_and_deletes_uploaded_photo(
    wf_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom_eval(*args, **kwargs):
        raise psycopg.OperationalError("simulated recovery failure")

    monkeypatch.setattr(workflow_module, "evaluate_and_persist_complaint", boom_eval)
    wf_env["handlers"]["classifier"] = lambda _msg: ClassificationOutcome(
        result=ClassificationResult(
            complaint_type="damaged",
            sentiment="negative",
            urgency="high",
        ),
        classification_source="ollama",
        fallback_used=False,
    )

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Cracked mic body.",
        },
        files={"photo": ("cracked.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not save complaint."
    assert list(wf_env["upload_dir"].iterdir()) == []
    with psycopg.connect(wf_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            for tbl in ("complaints", "recovery_actions", "audit_log"):
                cur.execute(f"SELECT COUNT(*) FROM {tbl};")
                assert cur.fetchone()[0] == 0


def test_classifier_and_reply_writer_fallbacks_propagate_cleanly(wf_env: dict) -> None:
    wf_env["handlers"]["classifier"] = lambda _msg: ClassificationOutcome(
        result=ClassificationResult(
            complaint_type="unclear",
            sentiment="neutral",
            urgency="medium",
        ),
        classification_source="fallback",
        fallback_used=True,
        fallback_reason="timeout",
    )
    wf_env["handlers"]["reply_writer"] = lambda ctx: _template_outcome(
        ctx,
        reply_source="template",
        fallback_used=True,
        fallback_reason="ollama_unavailable",
    )

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "message": "Hello, I have a question about my order.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["complaint_type"] == "unclear"
    assert body["status"] == "awaiting_human"
    assert body["reply_source"] == "template"

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    assert audits[0][1]["fallback_reason"] == "timeout"
    assert audits[-1][1]["fallback_reason"] == "ollama_unavailable"
    assert audits[-1][1]["reply"] == body["reply"]


def test_oversized_injected_reply_awaiting_customer_uses_template_fallback(wf_env: dict) -> None:
    oversized_text = "UNSAFE_OVERSIZED_REPLY " + ("x" * (MAX_REPLY_CHARS + 50))
    assert len(oversized_text) > MAX_REPLY_CHARS

    wf_env["handlers"]["reply_writer"] = lambda ctx: ReplyOutcome(
        reply=oversized_text,
        reply_source="ollama",
        fallback_used=False,
        fallback_reason=None,
        verification_prompt_included=False,
        complaint_status=ctx.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in ctx.actions
        ),
    )

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Wrong microphone received.",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_customer"
    assert body["reply_source"] == "template"
    assert len(body["reply"]) <= MAX_REPLY_CHARS
    assert "UNSAFE_OVERSIZED_REPLY" not in body["reply"]
    assert VERIFICATION_PHRASE in body["reply"]

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    reply_details = audits[-1][1]
    assert reply_details["reply"] == body["reply"]
    assert reply_details["reply_source"] == "template"
    assert reply_details["fallback_used"] is True
    assert reply_details["fallback_reason"] == "response_too_large"
    assert reply_details["verification_prompt_included"] is True
    assert "UNSAFE_OVERSIZED_REPLY" not in str(reply_details)


def test_oversized_injected_reply_awaiting_human_uses_template_fallback(wf_env: dict) -> None:
    oversized_text = "UNSAFE_OVERSIZED_HUMAN " + ("y" * (MAX_REPLY_CHARS + 50))
    assert len(oversized_text) > MAX_REPLY_CHARS

    wf_env["handlers"]["classifier"] = lambda _msg: ClassificationOutcome(
        result=ClassificationResult(
            complaint_type="damaged",
            sentiment="negative",
            urgency="high",
        ),
        classification_source="ollama",
        fallback_used=False,
    )
    wf_env["handlers"]["reply_writer"] = lambda ctx: ReplyOutcome(
        reply=oversized_text,
        reply_source="ollama",
        fallback_used=False,
        fallback_reason=None,
        verification_prompt_included=True,
        complaint_status=ctx.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in ctx.actions
        ),
    )

    resp = wf_env["client"].post(
        "/customer/complaints",
        headers=_auth(wf_env["cust_token"]),
        data={
            "order_id": "980001",
            "order_item_id": "980001",
            "message": "Microphone grille arrived cracked.",
        },
        files={"photo": ("cracked.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "awaiting_human"
    assert body["reply_source"] == "template"
    assert len(body["reply"]) <= MAX_REPLY_CHARS
    assert "UNSAFE_OVERSIZED_HUMAN" not in body["reply"]
    assert VERIFICATION_PHRASE not in body["reply"]

    audits = _fetch_audits(wf_env["dsn"], body["id"])
    reply_details = audits[-1][1]
    assert reply_details["reply"] == body["reply"]
    assert reply_details["reply_source"] == "template"
    assert reply_details["fallback_used"] is True
    assert reply_details["fallback_reason"] == "response_too_large"
    assert reply_details["verification_prompt_included"] is False
    assert "UNSAFE_OVERSIZED_HUMAN" not in str(reply_details)
