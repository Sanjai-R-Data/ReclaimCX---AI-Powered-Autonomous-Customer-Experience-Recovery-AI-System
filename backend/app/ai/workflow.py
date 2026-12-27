"""Single 3-node LangGraph recovery workflow (Day 4, Stage 3).

Graph topology:
    START -> classify -> process_recovery -> write_reply -> END

Strict invariants:
- No database connections live inside RecoveryWorkflowState.
- `classify` and `write_reply` never hold an open DB connection or row lock.
- `process_recovery` owns one short atomic DB transaction reusing the existing
  locking, complaint creation, and `evaluate_and_persist_complaint()` services.
- Unexpected exceptions in injected classifier or reply writer fall back safely
  without losing complaints or suppressing verification phrases.
- `reply_generated` (including the exact reply text, never raw customer message)
  is persisted in a separate short transaction whose failure never rolls back
  the already-committed complaint.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb

from backend.app.ai.classifier import (
    ClassificationOutcome,
    ClassificationResult,
    classify_complaint,
)
from backend.app.ai.reply_writer import (
    MAX_REPLY_CHARS,
    VERIFICATION_PHRASE,
    RecordedActionFact,
    ReplyContext,
    ReplyOutcome,
    build_template_reply,
    write_reply,
)
from backend.app.config import settings
from backend.app.services.complaints import create_complaint
from backend.app.services.recovery import (
    evaluate_and_persist_complaint,
    lock_order_and_item,
)

logger = logging.getLogger(__name__)

DbFactory = Callable[[], AbstractContextManager[psycopg.Connection]]
ClassifierFn = Callable[[str], ClassificationOutcome]
ReplyWriterFn = Callable[[ReplyContext], ReplyOutcome]


class RecoveryWorkflowState(TypedDict, total=False):
    """Pure serializable state (no DB connections or client objects)."""

    # Inputs
    customer_id: int
    order_id: int
    order_item_id: int | None
    message: str
    photo_path: str | None
    has_photo: bool

    # Node 1: classify outputs
    classification: ClassificationResult
    classification_source: str
    classification_fallback_used: bool
    classification_fallback_reason: str | None

    # Node 2: process_recovery outputs (committed snapshots only)
    complaint: dict[str, Any]
    reply_context: ReplyContext

    # Node 3: write_reply outputs
    reply_outcome: ReplyOutcome


def _fallback_classification(reason: str = "unexpected_error") -> ClassificationOutcome:
    return ClassificationOutcome(
        result=ClassificationResult(
            complaint_type="unclear",
            sentiment="neutral",
            urgency="medium",
        ),
        classification_source="fallback",
        fallback_used=True,
        fallback_reason=reason,
    )


def _fallback_reply(context: ReplyContext, reason: str = "unexpected_error") -> ReplyOutcome:
    reply_text = build_template_reply(context)
    return ReplyOutcome(
        reply=reply_text,
        reply_source="template",
        fallback_used=True,
        fallback_reason=reason,
        verification_prompt_included=(VERIFICATION_PHRASE in reply_text),
        complaint_status=context.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in context.actions
        ),
    )


def _read_reply_context_from_db(
    conn: psycopg.Connection,
    *,
    evaluated: dict[str, Any],
) -> ReplyContext:
    """Build ReplyContext strictly from committed-to-be DB rows (no raw message)."""
    complaint_id: int = evaluated["id"]
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT details->>'reason'
            FROM audit_log
            WHERE complaint_id = %s
              AND step = 'policy_decided'
            ORDER BY id DESC
            LIMIT 1;
            """,
            (complaint_id,),
        )
        reason_row = cur.fetchone()
        policy_reason = (
            reason_row[0]
            if (reason_row is not None and isinstance(reason_row[0], str))
            else "Complaint evaluated."
        )

        cur.execute(
            """
            SELECT action_type, status, amount
            FROM recovery_actions
            WHERE complaint_id = %s
            ORDER BY id ASC;
            """,
            (complaint_id,),
        )
        action_rows = cur.fetchall()

    actions: list[RecordedActionFact] = []
    for action_type, action_status, amount in action_rows:
        amt: Decimal | None = amount if isinstance(amount, Decimal) else None
        actions.append(
            RecordedActionFact(
                action_type=action_type,
                status=action_status,
                amount=amt,
            )
        )

    return ReplyContext(
        complaint_id=complaint_id,
        complaint_status=evaluated["status"],
        complaint_type=evaluated["complaint_type"],
        reason=policy_reason,
        actions=tuple(actions),
        customer_confirmed_resolution=False,
        confirmation_event_step=None,
    )


def _persist_reply_audit(
    conn_factory: DbFactory,
    *,
    complaint_id: int,
    reply_outcome: ReplyOutcome,
) -> None:
    """Write `reply_generated` in its own short transaction.

    Failure is logged safely and never rolls back the committed complaint.
    """
    ts = datetime.combine(
        settings.app_today,
        datetime.now(timezone.utc).time(),
        tzinfo=timezone.utc,
    )
    try:
        with conn_factory() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_log (complaint_id, step, details, created_at)
                    VALUES (%s, 'reply_generated', %s, %s);
                    """,
                    (complaint_id, Jsonb(reply_outcome.to_audit_details()), ts),
                )
            conn.commit()
    except Exception as exc:
        logger.warning(
            "Failed to persist reply_generated audit event (error_type=%s)",
            type(exc).__name__,
        )


def build_recovery_graph(
    *,
    conn_factory: DbFactory,
    classifier_fn: ClassifierFn = classify_complaint,
    reply_writer_fn: ReplyWriterFn = write_reply,
):
    """Build and compile the 3-node LangGraph complaint recovery workflow."""

    def classify_node(state: RecoveryWorkflowState) -> dict[str, Any]:
        # Runs strictly with NO database connection or lock held.
        try:
            outcome = classifier_fn(state["message"])
        except Exception as exc:
            logger.warning(
                "Unexpected classifier exception; falling back to unclear (error_type=%s)",
                type(exc).__name__,
            )
            outcome = _fallback_classification("unexpected_error")

        if not isinstance(outcome, ClassificationOutcome):
            logger.warning("Classifier returned invalid outcome type; falling back to unclear.")
            outcome = _fallback_classification("unexpected_error")

        return {
            "classification": outcome.result,
            "classification_source": outcome.classification_source,
            "classification_fallback_used": outcome.fallback_used,
            "classification_fallback_reason": outcome.fallback_reason,
        }

    def process_recovery_node(state: RecoveryWorkflowState) -> dict[str, Any]:
        # Single atomic DB transaction, committed & closed before returning.
        cls = state["classification"]
        classification_meta = {
            "classification_source": state["classification_source"],
            "fallback_used": state["classification_fallback_used"],
            "fallback_reason": state["classification_fallback_reason"],
            "sentiment": cls.sentiment,
            "urgency": cls.urgency,
        }

        with conn_factory() as conn:
            lock_order_and_item(
                conn,
                customer_id=state["customer_id"],
                order_id=state["order_id"],
                order_item_id=state["order_item_id"],
            )
            created = create_complaint(
                conn,
                customer_id=state["customer_id"],
                order_id=state["order_id"],
                order_item_id=state["order_item_id"],
                message=state["message"],
                complaint_type=cls.complaint_type,
                photo_path=state["photo_path"],
                sentiment=cls.sentiment,
                urgency=cls.urgency,
            )
            evaluated = evaluate_and_persist_complaint(
                conn,
                complaint=created,
                customer_id=state["customer_id"],
                classification_meta=classification_meta,
            )
            reply_context = _read_reply_context_from_db(conn, evaluated=evaluated)
            conn.commit()

        return {
            "complaint": evaluated,
            "reply_context": reply_context,
        }

    def write_reply_node(state: RecoveryWorkflowState) -> dict[str, Any]:
        # Runs strictly AFTER process_recovery committed and closed its DB connection.
        reply_context = state["reply_context"]
        try:
            outcome = reply_writer_fn(reply_context)
        except Exception as exc:
            logger.warning(
                "Unexpected reply writer exception; using template (error_type=%s)",
                type(exc).__name__,
            )
            outcome = _fallback_reply(reply_context, "unexpected_error")

        if not isinstance(outcome, ReplyOutcome):
            logger.warning("Reply writer returned invalid outcome type; using template.")
            outcome = _fallback_reply(reply_context, "unexpected_error")
        elif not isinstance(outcome.reply, str) or len(outcome.reply) > MAX_REPLY_CHARS:
            logger.warning(
                "Reply writer returned oversized or invalid reply (max_chars=%d); using template.",
                MAX_REPLY_CHARS,
            )
            outcome = _fallback_reply(reply_context, "response_too_large")

        # Separate short transaction for reply_generated audit (never rolls back complaint)
        _persist_reply_audit(
            conn_factory,
            complaint_id=state["complaint"]["id"],
            reply_outcome=outcome,
        )
        return {"reply_outcome": outcome}

    graph = StateGraph(RecoveryWorkflowState)
    graph.add_node("classify", classify_node)
    graph.add_node("process_recovery", process_recovery_node)
    graph.add_node("write_reply", write_reply_node)

    graph.add_edge(START, "classify")
    graph.add_edge("classify", "process_recovery")
    graph.add_edge("process_recovery", "write_reply")
    graph.add_edge("write_reply", END)

    return graph.compile()


def run_recovery_workflow(
    *,
    customer_id: int,
    order_id: int,
    order_item_id: int | None,
    message: str,
    photo_path: str | None,
    has_photo: bool,
    conn_factory: DbFactory,
    classifier_fn: ClassifierFn = classify_complaint,
    reply_writer_fn: ReplyWriterFn = write_reply,
) -> dict[str, Any]:
    """Execute the full 3-node workflow and return API-ready complaint + reply dict."""
    compiled = build_recovery_graph(
        conn_factory=conn_factory,
        classifier_fn=classifier_fn,
        reply_writer_fn=reply_writer_fn,
    )
    final_state = compiled.invoke(
        {
            "customer_id": customer_id,
            "order_id": order_id,
            "order_item_id": order_item_id,
            "message": message,
            "photo_path": photo_path,
            "has_photo": has_photo,
        }
    )

    response_payload = dict(final_state["complaint"])
    reply_outcome: ReplyOutcome = final_state["reply_outcome"]
    response_payload["reply"] = reply_outcome.reply
    response_payload["reply_source"] = reply_outcome.reply_source
    return response_payload
