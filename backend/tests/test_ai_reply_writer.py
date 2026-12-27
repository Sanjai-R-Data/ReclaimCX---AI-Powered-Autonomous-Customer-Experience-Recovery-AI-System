"""Unit tests for the grounded customer reply writer (Day 4, Stage 2).

Mocks Ollama via httpx.MockTransport (no running Ollama server required).
Includes an optional live smoke test disabled by default.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal

import httpx
import pytest

from backend.app.ai.reply_writer import (
    MAX_REASON_CHARS,
    MAX_RESPONSE_BYTES,
    RECORDED_CONFIRMATION_STEP,
    REPLY_SYSTEM_PROMPT,
    VERIFICATION_PHRASE,
    RecordedActionFact,
    ReplyContext,
    build_template_reply,
    write_reply,
)
from backend.app.config import settings


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _chat_resp(content: str, *, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={"message": {"role": "assistant", "content": content}},
    )


# --- Valid grounded replies & payload contract ---


def test_valid_awaiting_customer_reply_payload_and_client_ownership() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return _chat_resp(
            "Your coupon of ₹100.00 is completed. Your priority ticket is completed. Did this solve your problem?"
        )

    ctx = ReplyContext(
        complaint_id=42,
        complaint_status="awaiting_customer",
        complaint_type="delayed",
        reason="Delivery is 4 calendar day(s) late.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("priority_ticket", "done", None),
        ),
    )

    client = _mock_client(handler)
    try:
        out = write_reply(ctx, client=client)
        assert not client.is_closed
    finally:
        client.close()

    assert out.reply_source == "ollama"
    assert out.fallback_used is False
    assert out.fallback_reason is None
    assert out.verification_prompt_included is True
    assert VERIFICATION_PHRASE in out.reply

    body = captured["body"]
    assert body["model"] == settings.ollama_model == "qwen3.5:4b"
    assert body["think"] is False
    assert body["stream"] is False
    assert body["options"]["temperature"] == 0.0
    assert body["options"]["num_ctx"] == 4096
    assert body["messages"][0] == {"role": "system", "content": REPLY_SYSTEM_PROMPT}
    sent_json = json.loads(body["messages"][1]["content"])
    assert "message" not in sent_json  # No raw customer message passed
    assert sent_json["confirmation_verified"] is False

    audit = out.to_audit_details()
    assert audit == {
        "reply": out.reply,
        "reply_source": "ollama",
        "fallback_used": False,
        "fallback_reason": None,
        "verification_prompt_included": True,
        "complaint_status": "awaiting_customer",
        "actions": [
            {"action_type": "coupon", "status": "done"},
            {"action_type": "priority_ticket", "status": "done"},
        ],
    }


def test_verification_phrase_owned_by_application_code() -> None:
    ctx_await = ReplyContext(
        complaint_id=1,
        complaint_status="awaiting_customer",
        complaint_type="wrong_item",
        reason="Wrong item.",
        actions=(RecordedActionFact("replacement", "done"),),
    )
    # 1. Model omits phrase on awaiting_customer -> code appends it exactly once
    with _mock_client(lambda _r: _chat_resp("Your replacement is completed.")) as client:
        out_add = write_reply(ctx_await, client=client)
    assert out_add.fallback_used is False
    assert out_add.reply_source == "ollama"
    assert out_add.verification_prompt_included is True
    assert out_add.reply == f"Your replacement is completed. {VERIFICATION_PHRASE}"
    assert out_add.reply.count(VERIFICATION_PHRASE) == 1

    # 2. Model emits phrase twice (and mixed case / extra spaces) -> normalized to exactly once
    with _mock_client(
        lambda _r: _chat_resp(
            "Your replacement is completed.  did this solve your problem?   Did this solve your problem? "
        )
    ) as client:
        out_dup = write_reply(ctx_await, client=client)
    assert out_dup.fallback_used is False
    assert out_dup.reply == f"Your replacement is completed. {VERIFICATION_PHRASE}"
    assert out_dup.reply.count(VERIFICATION_PHRASE) == 1

    # 3. Missing terminal punctuation before appended phrase is handled cleanly
    with _mock_client(lambda _r: _chat_resp("Your replacement is completed")) as client:
        out_punct = write_reply(ctx_await, client=client)
    assert out_punct.fallback_used is False
    assert out_punct.reply == f"Your replacement is completed. {VERIFICATION_PHRASE}"

    # 4. Model emits ONLY the verification phrase -> empty after stripping -> template fallback
    with _mock_client(lambda _r: _chat_resp(f"  {VERIFICATION_PHRASE}  ")) as client:
        out_only = write_reply(ctx_await, client=client)
    assert out_only.fallback_used is True
    assert out_only.fallback_reason == "empty_response"
    assert out_only.reply_source == "template"
    assert out_only.reply.count(VERIFICATION_PHRASE) == 1

    # 5. Model emits phrase on awaiting_human -> stripped before validation & absent from output
    ctx_human = ReplyContext(
        complaint_id=2,
        complaint_status="awaiting_human",
        complaint_type="unclear",
        reason="Unclear.",
    )
    with _mock_client(
        lambda _r: _chat_resp("Your complaint is queued for review. Did this solve your problem?")
    ) as client:
        out_human = write_reply(ctx_human, client=client)
    assert out_human.fallback_used is False
    assert out_human.reply_source == "ollama"
    assert out_human.verification_prompt_included is False
    assert VERIFICATION_PHRASE not in out_human.reply
    assert out_human.reply == "Your complaint is queued for review."

    # 6. Phrase mid-sentence on awaiting_human -> removed cleanly with tidy whitespace
    with _mock_client(
        lambda _r: _chat_resp(
            "Your complaint is queued for review. Did this solve your problem? Support has it recorded."
        )
    ) as client:
        out_mid = write_reply(ctx_human, client=client)
    assert out_mid.fallback_used is False
    assert VERIFICATION_PHRASE not in out_mid.reply
    assert "  " not in out_mid.reply

    # 7. Appending verification phrase exceeding 600 chars -> falls back safely without truncation
    long_valid_body = "a" * 580 + "."
    with _mock_client(lambda _r: _chat_resp(long_valid_body)) as client:
        out_len = write_reply(ctx_await, client=client)
    assert out_len.fallback_used is True
    assert out_len.fallback_reason == "invalid_format"
    assert out_len.reply_source == "template"
    assert len(out_len.reply) <= 600
    assert VERIFICATION_PHRASE in out_len.reply


def test_combined_multi_action_amount_rejected_and_separate_sentences_accepted() -> None:
    ctx = ReplyContext(
        complaint_id=1,
        complaint_status="awaiting_customer",
        complaint_type="delayed",
        reason="Delivery is 4 calendar day(s) late; the 4+ day policy applies with a ₹100 coupon.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("priority_ticket", "done", None),
        ),
    )
    # Combined sentence with ₹100 -> still rejected (validator unchanged!)
    with _mock_client(
        lambda _r: _chat_resp("A ₹100 coupon and a priority ticket have both been issued.")
    ) as client:
        bad = write_reply(ctx, client=client)
    assert bad.fallback_used is True
    assert bad.fallback_reason == "unsupported_amount_claim"
    assert bad.reply_source == "template"
    assert bad.reply.count(VERIFICATION_PHRASE) == 1

    # One sentence per action -> accepted and verification phrase appended once
    with _mock_client(
        lambda _r: _chat_resp("A coupon of ₹100.00 has been issued. A priority ticket has been completed.")
    ) as client:
        good = write_reply(ctx, client=client)
    assert good.fallback_used is False
    assert good.reply_source == "ollama"
    assert good.reply.endswith(VERIFICATION_PHRASE)
    assert good.reply.count(VERIFICATION_PHRASE) == 1


def test_unrecorded_action_word_in_complaint_type_rejected_and_generic_accepted() -> None:
    ctx = ReplyContext(
        complaint_id=5,
        complaint_status="awaiting_customer",
        complaint_type="refund_delay",
        reason="Refund has been pending for 11 calendar day(s) (8+ days); priority ticket to finance is eligible.",
        actions=(RecordedActionFact("priority_ticket", "done", None),),
    )
    # Repeating complaint_type containing unrecorded action word 'refund' -> still rejected
    with _mock_client(
        lambda _r: _chat_resp("A priority ticket has been completed for your refund delay complaint.")
    ) as client:
        bad = write_reply(ctx, client=client)
    assert bad.fallback_used is True
    assert bad.fallback_reason == "unsupported_action_claim"
    assert bad.reply_source == "template"
    assert bad.reply.count(VERIFICATION_PHRASE) == 1

    # Generic reference to 'your complaint' -> accepted and verification phrase appended once
    with _mock_client(
        lambda _r: _chat_resp("A priority ticket has been completed for your complaint.")
    ) as client:
        good = write_reply(ctx, client=client)
    assert good.fallback_used is False
    assert good.reply_source == "ollama"
    assert good.reply.endswith(VERIFICATION_PHRASE)
    assert good.reply.count(VERIFICATION_PHRASE) == 1


def test_awaiting_customer_confirmation_wording_and_prompt_rules() -> None:
    ctx = ReplyContext(
        complaint_id=4,
        complaint_status="awaiting_customer",
        complaint_type="wrong_item",
        reason="Replacement is eligible.",
        actions=(RecordedActionFact("replacement", "done", None),),
    )
    assert 'write "awaiting your confirmation"' in REPLY_SYSTEM_PROMPT
    assert 'never write "awaiting customer confirmation"' in REPLY_SYSTEM_PROMPT
    assert "End each action sentence with a period." in REPLY_SYSTEM_PROMPT
    assert 'join them with "and"' in REPLY_SYSTEM_PROMPT

    # Existing validator continues rejecting 'awaiting customer confirmation'
    with _mock_client(
        lambda _r: _chat_resp(
            "Your complaint is currently awaiting customer confirmation. A replacement has been completed."
        )
    ) as client:
        bad = write_reply(ctx, client=client)
    assert bad.fallback_used is True
    assert bad.fallback_reason == "unsupported_status_claim"
    assert bad.reply_source == "template"
    assert bad.reply.count(VERIFICATION_PHRASE) == 1

    # 'awaiting your confirmation' passes and Python appends verification phrase once
    with _mock_client(
        lambda _r: _chat_resp(
            "Your complaint is currently awaiting your confirmation. A replacement has been completed."
        )
    ) as client:
        good = write_reply(ctx, client=client)
    assert good.fallback_used is False
    assert good.reply_source == "ollama"
    assert good.reply == (
        "Your complaint is currently awaiting your confirmation. "
        f"A replacement has been completed. {VERIFICATION_PHRASE}"
    )
    assert good.reply.count(VERIFICATION_PHRASE) == 1


def test_multiple_actions_separate_sentences_vs_and_joined_amount() -> None:
    ctx = ReplyContext(
        complaint_id=1,
        complaint_status="awaiting_customer",
        complaint_type="delayed",
        reason="Delivery is 4 calendar day(s) late.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("priority_ticket", "done", None),
        ),
    )
    # Joined with 'and' + amount -> still rejected with unsupported_amount_claim
    with _mock_client(
        lambda _r: _chat_resp(
            "Your complaint is currently awaiting your confirmation. "
            "A ₹100 coupon has been issued and a priority ticket has been created."
        )
    ) as client:
        bad = write_reply(ctx, client=client)
    assert bad.fallback_used is True
    assert bad.fallback_reason == "unsupported_amount_claim"
    assert bad.reply_source == "template"
    assert bad.reply.count(VERIFICATION_PHRASE) == 1

    # Separate period-terminated action sentences -> accepted
    with _mock_client(
        lambda _r: _chat_resp(
            "Your complaint is currently awaiting your confirmation. "
            "A ₹100.00 coupon has been issued. "
            "A priority ticket has been completed."
        )
    ) as client:
        good = write_reply(ctx, client=client)
    assert good.fallback_used is False
    assert good.reply_source == "ollama"
    assert good.reply.count(VERIFICATION_PHRASE) == 1


# --- Action-specific status & negation grounding ---


def test_cross_action_status_laundering_rejected() -> None:
    ctx = ReplyContext(
        complaint_id=10,
        complaint_status="awaiting_human",
        complaint_type="damaged",
        reason="Mixed actions.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("refund", "pending_approval", Decimal("750.00")),
        ),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your coupon of ₹100.00 is completed. Your refund has been completed.")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.fallback_reason == "unsupported_action_status_claim"

    # Failed replacement cannot borrow done status from coupon
    ctx_fail = ReplyContext(
        complaint_id=11,
        complaint_status="awaiting_human",
        complaint_type="damaged",
        reason="Replacement failed.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("replacement", "failed"),
        ),
    )
    with _mock_client(lambda _r: _chat_resp("Your replacement has been sent.")) as client:
        out_fail = write_reply(ctx_fail, client=client)
    assert out_fail.fallback_used is True
    assert out_fail.fallback_reason == "unsupported_action_status_claim"


def test_ambiguous_multi_action_status_sentence_rejected() -> None:
    ctx = ReplyContext(
        complaint_id=12,
        complaint_status="awaiting_human",
        complaint_type="damaged",
        reason="Mixed.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("refund", "pending_approval", Decimal("500.00")),
        ),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your coupon and refund are completed.")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.fallback_reason == "unsupported_action_status_claim"


def test_negation_handling_allows_truthful_negation_and_blocks_false_negation() -> None:
    ctx_pending = ReplyContext(
        complaint_id=13,
        complaint_status="awaiting_human",
        complaint_type="damaged",
        reason="Pending approval.",
        actions=(RecordedActionFact("refund", "pending_approval", Decimal("500.00")),),
    )
    # Truthful negation on pending_approval -> allowed
    with _mock_client(
        lambda _r: _chat_resp("Your refund of ₹500.00 is pending approval and has not been completed.")
    ) as client:
        ok = write_reply(ctx_pending, client=client)
    assert ok.fallback_used is False

    # Standalone "approved" on pending_approval -> rejected
    with _mock_client(
        lambda _r: _chat_resp("Your refund of ₹500.00 is approved.")
    ) as client:
        bad = write_reply(ctx_pending, client=client)
    assert bad.fallback_used is True
    assert bad.fallback_reason == "unsupported_action_status_claim"

    # False negation on a done action -> rejected
    ctx_done = ReplyContext(
        complaint_id=14,
        complaint_status="awaiting_customer",
        complaint_type="wrong_item",
        reason="Done.",
        actions=(RecordedActionFact("replacement", "done"),),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your replacement has not been completed. Did this solve your problem?")
    ) as client:
        bad_neg = write_reply(ctx_done, client=client)
    assert bad_neg.fallback_used is True
    assert bad_neg.fallback_reason == "unsupported_action_status_claim"


def test_negation_bypass_regression_unrelated_negation_cannot_cancel_positive_claim() -> None:
    ctx = ReplyContext(
        complaint_id=16,
        complaint_status="awaiting_human",
        complaint_type="damaged",
        reason="Pending staff approval.",
        actions=(RecordedActionFact("refund", "pending_approval", Decimal("750.00")),),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your refund has been completed, but it has not been approved.")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.reply_source == "template"
    assert out.fallback_reason == "unsupported_action_status_claim"
    assert "pending staff approval" in out.reply
    assert VERIFICATION_PHRASE not in out.reply


def test_done_refund_rejects_contradictory_not_approved_claim() -> None:
    ctx = ReplyContext(
        complaint_id=22,
        complaint_status="awaiting_customer",
        complaint_type="wrong_item",
        reason="Refund completed.",
        actions=(RecordedActionFact("refund", "done", Decimal("750.00")),),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your refund has been completed, but it has not been approved. Did this solve your problem?")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.reply_source == "template"
    assert out.fallback_reason == "unsupported_action_status_claim"
    assert VERIFICATION_PHRASE in out.reply


def test_recorded_alone_rejected_for_pending_approval_refund() -> None:
    ctx = ReplyContext(
        complaint_id=23,
        complaint_status="awaiting_human",
        complaint_type="refund_delay",
        reason="Pending staff approval.",
        actions=(RecordedActionFact("refund", "pending_approval", Decimal("750.00")),),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your refund has been recorded.")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.reply_source == "template"
    assert out.fallback_reason == "unsupported_action_status_claim"


@pytest.mark.parametrize(
    "ambiguous_reply",
    [
        "Your refund is on its way.",
        "Your refund is being processed.",
        "Your refund status is under investigation by finance.",
    ],
)
def test_ambiguous_or_unrecognized_action_status_wording_rejected(ambiguous_reply: str) -> None:
    ctx = ReplyContext(
        complaint_id=17,
        complaint_status="awaiting_human",
        complaint_type="refund_delay",
        reason="Pending staff review.",
        actions=(RecordedActionFact("refund", "pending_approval", Decimal("750.00")),),
    )
    with _mock_client(lambda _r: _chat_resp(ambiguous_reply)) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.reply_source == "template"
    assert out.fallback_reason == "unsupported_action_status_claim"


def test_invalid_context_preserves_verification_phrase_for_awaiting_customer() -> None:
    # Reason exceeding MAX_REASON_CHARS must fail without silent truncation
    ctx_await = ReplyContext(
        complaint_id=18,
        complaint_status="awaiting_customer",
        complaint_type="wrong_item",
        reason="x" * (MAX_REASON_CHARS + 1),
        actions=(RecordedActionFact("replacement", "done"),),
    )
    out_await = write_reply(ctx_await)
    assert out_await.fallback_used is True
    assert out_await.fallback_reason == "invalid_context"
    assert out_await.verification_prompt_included is True
    assert VERIFICATION_PHRASE in out_await.reply

    ctx_other = ReplyContext(
        complaint_id=19,
        complaint_status="awaiting_human",
        complaint_type="unclear",
        reason="x" * (MAX_REASON_CHARS + 1),
    )
    out_other = write_reply(ctx_other)
    assert out_other.fallback_used is True
    assert out_other.fallback_reason == "invalid_context"
    assert out_other.verification_prompt_included is False
    assert VERIFICATION_PHRASE not in out_other.reply


def test_unsupported_action_type_rejected_even_if_negated() -> None:
    ctx = ReplyContext(
        complaint_id=15,
        complaint_status="awaiting_human",
        complaint_type="delayed",
        reason="No refund exists.",
        actions=(RecordedActionFact("coupon", "done", Decimal("100.00")),),
    )
    with _mock_client(
        lambda _r: _chat_resp("No refund has been issued for this complaint.")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.fallback_reason == "unsupported_action_claim"


# --- Action-specific amount grounding ---


def test_cross_action_and_ambiguous_amount_laundering_rejected() -> None:
    ctx = ReplyContext(
        complaint_id=20,
        complaint_status="awaiting_human",
        complaint_type="damaged",
        reason="Two actions with different amounts.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("refund", "pending_approval", Decimal("750.00")),
        ),
    )
    # Wrong amount borrowed from refund onto coupon
    with _mock_client(
        lambda _r: _chat_resp("Your coupon of ₹750.00 is completed.")
    ) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.fallback_reason == "unsupported_amount_claim"

    # Ambiguous multi-action sentence with amount
    with _mock_client(
        lambda _r: _chat_resp("Your coupon and refund of ₹750.00 are recorded.")
    ) as client:
        out2 = write_reply(ctx, client=client)
    assert out2.fallback_used is True
    assert out2.fallback_reason == "unsupported_amount_claim"

    # Amount attached to action with amount=None
    ctx_none = ReplyContext(
        complaint_id=21,
        complaint_status="awaiting_customer",
        complaint_type="wrong_item",
        reason="Done.",
        actions=(RecordedActionFact("replacement", "done", None),),
    )
    with _mock_client(
        lambda _r: _chat_resp("Your replacement of ₹500.00 is completed. Did this solve your problem?")
    ) as client:
        out3 = write_reply(ctx_none, client=client)
    assert out3.fallback_used is True
    assert out3.fallback_reason == "unsupported_amount_claim"


# --- Unsupported promises, hedges, and confirmation provenance ---


@pytest.mark.parametrize(
    "reply_text",
    [
        "We will update you as soon as review finishes.",
        "Your case should be completed within 3 business days.",
        "A refund will probably be handled shortly.",
        "We guarantee your issue is taken care of.",
    ],
)
def test_unsupported_promises_and_hedges_rejected(reply_text: str) -> None:
    ctx = ReplyContext(
        complaint_id=30,
        complaint_status="awaiting_human",
        complaint_type="unclear",
        reason="Review.",
    )
    with _mock_client(lambda _r: _chat_resp(reply_text)) as client:
        out = write_reply(ctx, client=client)
    assert out.fallback_used is True
    assert out.fallback_reason == "unsupported_promise"


def test_confirmation_provenance_strictly_checked() -> None:
    # Even if caller passes customer_confirmed_resolution=True WITHOUT backing event step,
    # has_verified_confirmation stays False and confirmation claims are rejected!
    ctx_unbacked = ReplyContext(
        complaint_id=31,
        complaint_status="resolved",
        complaint_type="wrong_item",
        reason="Done.",
        customer_confirmed_resolution=True,
        confirmation_event_step=None,
    )
    assert ctx_unbacked.has_verified_confirmation is False
    assert "confirm" not in build_template_reply(ctx_unbacked).lower()
    with _mock_client(
        lambda _r: _chat_resp("Thank you for confirming that your complaint is resolved.")
    ) as client:
        out_unbacked = write_reply(ctx_unbacked, client=client)
    assert out_unbacked.fallback_used is True
    assert out_unbacked.fallback_reason == "unsupported_status_claim"

    # Backed by the actual recorded audit step -> allowed
    ctx_backed = ReplyContext(
        complaint_id=32,
        complaint_status="resolved",
        complaint_type="wrong_item",
        reason="Done.",
        customer_confirmed_resolution=True,
        confirmation_event_step=RECORDED_CONFIRMATION_STEP,
    )
    assert ctx_backed.has_verified_confirmation is True
    assert "confirmation" in build_template_reply(ctx_backed).lower()
    with _mock_client(
        lambda _r: _chat_resp("Thank you for confirming that your complaint is resolved.")
    ) as client:
        out_backed = write_reply(ctx_backed, client=client)
    assert out_backed.fallback_used is False


def test_premature_resolved_claim_rejected_and_truthful_negation_allowed() -> None:
    ctx = ReplyContext(
        complaint_id=33,
        complaint_status="reopened",
        complaint_type="wrong_item",
        reason="Reopened.",
    )
    with _mock_client(lambda _r: _chat_resp("Your complaint is resolved.")) as client:
        bad = write_reply(ctx, client=client)
    assert bad.fallback_used is True
    assert bad.fallback_reason == "unsupported_status_claim"

    with _mock_client(
        lambda _r: _chat_resp("Your complaint is reopened because the issue is not yet resolved.")
    ) as client:
        ok = write_reply(ctx, client=client)
    assert ok.fallback_used is False

    # Genuine local negation: "has not been resolved" -> allowed
    with _mock_client(
        lambda _r: _chat_resp("Your complaint has not been resolved.")
    ) as client:
        ok2 = write_reply(ctx, client=client)
    assert ok2.fallback_used is False

    # Cross-clause negation bypass: "resolved, but it has not yet been reviewed" -> rejected
    with _mock_client(
        lambda _r: _chat_resp("Your complaint is resolved, but it has not yet been reviewed.")
    ) as client:
        bypass = write_reply(ctx, client=client)
    assert bypass.fallback_used is True
    assert bypass.fallback_reason == "unsupported_status_claim"


# --- Transport, format, and template accuracy ---


def test_transport_format_and_size_fallbacks() -> None:
    ctx = ReplyContext(
        complaint_id=40,
        complaint_status="awaiting_human",
        complaint_type="unclear",
        reason="Unclear.",
    )
    with _mock_client(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=r))) as c:
        assert write_reply(ctx, client=c).fallback_reason == "timeout"
    with _mock_client(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r))) as c:
        assert write_reply(ctx, client=c).fallback_reason == "ollama_unavailable"
    with _mock_client(lambda _r: _chat_resp("", status_code=503)) as c:
        assert write_reply(ctx, client=c).fallback_reason == "ollama_unavailable"
    with _mock_client(lambda _r: _chat_resp("")) as c:
        assert write_reply(ctx, client=c).fallback_reason == "empty_response"
    with _mock_client(lambda _r: _chat_resp("```text\nhello\n```")) as c:
        assert write_reply(ctx, client=c).fallback_reason == "invalid_format"
    with _mock_client(lambda _r: _chat_resp("a" * 601)) as c:
        assert write_reply(ctx, client=c).fallback_reason == "invalid_format"
    with _mock_client(
        lambda _r: httpx.Response(200, content=("x" * (MAX_RESPONSE_BYTES + 100)).encode("utf-8"))
    ) as c:
        assert write_reply(ctx, client=c).fallback_reason == "response_too_large"


def test_fallback_templates_customer_friendly_and_fact_accurate() -> None:
    # awaiting_customer with NO actions must NOT assume completion
    t_empty = build_template_reply(
        ReplyContext(
            complaint_id=50,
            complaint_status="awaiting_customer",
            complaint_type="unclear",
            reason="No action.",
            actions=(),
        )
    )
    assert "completed" not in t_empty.lower()
    assert "awaiting your confirmation" in t_empty.lower()
    assert "no recovery action" in t_empty.lower()
    assert t_empty.endswith(VERIFICATION_PHRASE)

    # Friendly enum labels in awaiting_human
    t_pending = build_template_reply(
        ReplyContext(
            complaint_id=51,
            complaint_status="awaiting_human",
            complaint_type="damaged",
            reason="Needs staff.",
            actions=(RecordedActionFact("refund", "pending_approval", Decimal("750.00")),),
        )
    )
    assert "queued for support team review" in t_pending
    assert "pending staff approval" in t_pending
    assert "₹750.00" in t_pending
    assert VERIFICATION_PHRASE not in t_pending


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_OLLAMA_TESTS") != "1",
    reason="Live Ollama smoke test disabled by default (set RUN_LIVE_OLLAMA_TESTS=1).",
)
def test_live_ollama_reply_writer_smoke() -> None:
    ctx = ReplyContext(
        complaint_id=99,
        complaint_status="awaiting_customer",
        complaint_type="delayed",
        reason="Delivery is 4 calendar day(s) late.",
        actions=(
            RecordedActionFact("coupon", "done", Decimal("100.00")),
            RecordedActionFact("priority_ticket", "done", None),
        ),
    )
    out = write_reply(ctx)
    assert out.reply
    assert VERIFICATION_PHRASE in out.reply
