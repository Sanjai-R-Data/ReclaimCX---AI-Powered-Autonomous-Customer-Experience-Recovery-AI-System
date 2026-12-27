"""Grounded customer reply writer backed by local Ollama (Day 4, Stage 2).

Strictly independent of classifier, database access, policy decisions,
recovery execution, and LangGraph. Receives only verified recorded facts
(never the raw customer message). Any transport, format, or grounding failure
falls back safely to a deterministic, fact-only customer-friendly template.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx

from backend.app.config import settings

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 64 * 1024  # 64 KB upper bound on Ollama /api/chat response
MAX_REPLY_CHARS = 600
MAX_REASON_CHARS = 500  # Controlled application/policy reason bound (never truncated)
VERIFICATION_PHRASE = "Did this solve your problem?"
RECORDED_CONFIRMATION_STEP = "customer_confirmed_resolution"

ActionType = Literal[
    "apology",
    "priority_ticket",
    "coupon",
    "refund",
    "replacement",
    "reship",
]
ActionStatus = Literal[
    "pending_approval",
    "approved",
    "rejected",
    "done",
    "failed",
]
ComplaintStatus = Literal[
    "open",
    "awaiting_human",
    "awaiting_customer",
    "resolved",
    "reopened",
]
ComplaintType = Literal[
    "delayed",
    "damaged",
    "missing_item",
    "wrong_item",
    "refund_delay",
    "unclear",
]
ReplySource = Literal["ollama", "template"]

_VALID_ACTION_TYPES = frozenset(
    {"apology", "priority_ticket", "coupon", "refund", "replacement", "reship"}
)
_VALID_ACTION_STATUSES = frozenset(
    {"pending_approval", "approved", "rejected", "done", "failed"}
)
_VALID_COMPLAINT_STATUSES = frozenset(
    {"open", "awaiting_human", "awaiting_customer", "resolved", "reopened"}
)
_VALID_COMPLAINT_TYPES = frozenset(
    {"delayed", "damaged", "missing_item", "wrong_item", "refund_delay", "unclear"}
)

_COMPLAINT_STATUS_LABELS: dict[str, str] = {
    "open": "open and being processed",
    "awaiting_human": "queued for support team review",
    "awaiting_customer": "awaiting your confirmation",
    "resolved": "resolved",
    "reopened": "reopened and queued for support team review",
}
_ACTION_TYPE_LABELS: dict[str, str] = {
    "apology": "apology",
    "priority_ticket": "priority ticket",
    "coupon": "coupon",
    "refund": "refund",
    "replacement": "replacement",
    "reship": "reshipment",
}
_ACTION_STATUS_LABELS: dict[str, str] = {
    "pending_approval": "pending staff approval",
    "approved": "approved and awaiting completion",
    "rejected": "rejected",
    "done": "completed",
    "failed": "could not be completed",
}

_ACTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "refund": re.compile(r"\brefund(?:s|ed|ing)?\b", re.IGNORECASE),
    "replacement": re.compile(r"\breplace(?:ment|ments|d|s|ing)?\b", re.IGNORECASE),
    "reship": re.compile(r"\breship(?:ment|ments|ped|ping|s)?\b", re.IGNORECASE),
    "coupon": re.compile(
        r"\b(?:coupon|coupons|voucher|vouchers|discount|store\s+credit)\b",
        re.IGNORECASE,
    ),
    "priority_ticket": re.compile(r"\bpriority\s+ticket(?:s)?\b", re.IGNORECASE),
    "apology": re.compile(r"\bapolog(?:y|ies|ize|ised|ized|izing|ising)\b", re.IGNORECASE),
}

_CURRENCY_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

_COMPLETION_RE = re.compile(
    r"\b(?:completed|issued|processed|refunded|replaced|reshipped|sent|applied|already\s+done|has\s+been\s+created)\b",
    re.IGNORECASE,
)
_APPROVED_RE = re.compile(r"\bapproved\b", re.IGNORECASE)
_APPROVAL_NEGATION_RE = re.compile(
    r"\b(?:pending|awaiting|needs|requires|not(?:\s+yet)?|hasn't\s+been|has\s+not\s+been|without)\s+(?:staff\s+)?approv(?:al|ed)\b",
    re.IGNORECASE,
)
_LOCAL_NEGATION_RE = re.compile(
    r"\b(?:not(?:\s+yet)?|hasn't\s+been|has\s+not\s+been|have\s+not\s+been|cannot\s+be|could\s+not\s+be|was\s+not|wasn't|unable\s+to\s+be|never)\s+(?:been\s+)?$",
    re.IGNORECASE,
)
_COMPLETION_NEGATION_RE = re.compile(
    r"\b(?:not(?:\s+yet)?|hasn't\s+been|has\s+not\s+been|cannot\s+be|could\s+not\s+be|was\s+not|wasn't|unable\s+to\s+be|never)\b",
    re.IGNORECASE,
)
_REJECTED_RE = re.compile(r"\b(?:rejected|declined|denied)\b", re.IGNORECASE)
_FAILED_RE = re.compile(r"\b(?:failed|could\s+not\s+be\s+completed|unsuccessful)\b", re.IGNORECASE)
_AMBIGUOUS_STATUS_RE = re.compile(
    r"\b(?:"
    r"on\s+(?:its|the)\s+way"
    r"|being\s+(?:processed|issued|refunded|replaced|reshipped|sent|handled|reviewed|created)"
    r"|in\s+progress|underway|en\s+route|heading\s+to\s+you|initiated|dispatched|shipped"
    r")\b",
    re.IGNORECASE,
)

# Strict allowlisted status phrase patterns mapped 1:1 to recorded ActionStatus.
_ALLOWED_ACTION_STATUS_PATTERNS: dict[str, re.Pattern[str]] = {
    "pending_approval": re.compile(
        r"\b(?:pending\s+(?:staff\s+)?approval|awaiting\s+(?:staff\s+)?approval|not(?:\s+yet)?\s+(?:been\s+)?approved|has\s+not\s+been\s+approved)\b",
        re.IGNORECASE,
    ),
    "approved": re.compile(
        r"\b(?:approved(?:\s+and\s+awaiting\s+completion)?)\b",
        re.IGNORECASE,
    ),
    "done": re.compile(
        r"\b(?:completed|issued|processed|refunded|replaced|reshipped|sent|applied)\b",
        re.IGNORECASE,
    ),
    "rejected": re.compile(
        r"\b(?:rejected|declined|denied)\b",
        re.IGNORECASE,
    ),
    "failed": re.compile(
        r"\b(?:failed|could\s+not\s+be\s+completed|unsuccessful)\b",
        re.IGNORECASE,
    ),
}

_RESOLVED_RE = re.compile(
    r"\b(?:resolved|case\s+is\s+closed|ticket\s+(?:is\s+)?closed)\b",
    re.IGNORECASE,
)
_CONFIRMATION_CLAIM_RE = re.compile(
    r"\b(?:you\s+confirmed|thank\s+you\s+for\s+confirming|following\s+your\s+confirmation|customer\s+confirmation)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_PROMISE_RE = re.compile(
    r"\b(?:"
    r"we\s+will\s+(?:refund|replace|reship|issue|send|update|follow\s+up|contact|credit|approve|process)"
    r"|will\s+be\s+(?:refunded|replaced|reshipped|issued|approved|processed|credited|resolved|sent)"
    r"|will\s+(?:update\s+you|follow\s+up|get\s+back\s+to\s+you|reach\s+out)"
    r"|guarantee[sd]?"
    r"|24\s+hours?|48\s+hours?|business\s+days?|working\s+days?|bank\s+transfer"
    r"|within\s+\d+\s+(?:hour|hours|day|days|week|weeks)"
    r"|probably|maybe|might\s+be|may\s+be|should\s+receive|shortly|soon|expect\s+(?:a|your|the)|hopefully|likely|usually|typically"
    r")\b",
    re.IGNORECASE,
)

_VERIFICATION_PHRASE_RE = re.compile(
    r"\s*" + re.escape(VERIFICATION_PHRASE) + r"\s*",
    re.IGNORECASE,
)

REPLY_SYSTEM_PROMPT = """You are a customer support reply writer for an e-commerce recovery system.

Write a short, clear, polite plain-text reply (2 to 4 sentences) describing ONLY the exact recorded complaint state in the user JSON.

Strict rules:
- Use ONLY facts explicitly present in the provided JSON.
- Write exactly one recorded action per sentence. End each action sentence with a period. Never combine multiple actions in one sentence or join them with "and".
- Describe each action strictly with its OWN recorded status and OWN recorded amount. Never borrow a status or amount from another action.
- Refer to the case generically as "your complaint". Do NOT repeat complaint_type labels or mention action words (refund, replacement, reship, coupon, priority ticket, apology) that are not present in actions.
- When complaint_status is "awaiting_customer", write "awaiting your confirmation" — never write "awaiting customer confirmation".
- Never claim an action is completed/issued/sent unless that specific action has status "done".
- Never claim an action is approved unless that specific action has status "approved" or "done".
- If an action has status "pending_approval", state it is pending staff approval.
- If an action has status "failed", state it could not be completed.
- If an action has status "rejected", state it was rejected.
- Do NOT claim the complaint is resolved unless complaint_status is "resolved".
- Do NOT claim the customer confirmed resolution unless confirmation_verified is true.
- Do NOT promise future refunds, replacements, approvals, updates, timelines, or outcomes, and avoid hedging words like soon, shortly, probably, or might.
- Do NOT include "Did this solve your problem?" — the system handles the verification question automatically.
- Output plain text only. No Markdown, bullets, headings, JSON, signatures, or placeholders."""


def _strip_verification_phrase(text: str) -> str:
    """Remove all occurrences of the verification phrase and tidy whitespace."""
    cleaned = _VERIFICATION_PHRASE_RE.sub(" ", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"[,;:]\s*$", ".", cleaned)
    return cleaned


def _finalize_reply_text(stripped_body: str, complaint_status: str) -> str:
    """Append the exact verification phrase once iff status is 'awaiting_customer'."""
    if complaint_status != "awaiting_customer":
        return stripped_body
    separator = ". " if stripped_body[-1].isalnum() else " "
    return f"{stripped_body}{separator}{VERIFICATION_PHRASE}"


@dataclass(frozen=True)
class RecordedActionFact:
    """Single verified recovery_actions row passed into the reply writer."""

    action_type: ActionType
    status: ActionStatus
    amount: Decimal | None = None


@dataclass(frozen=True)
class ReplyContext:
    """Verified, DB-free input facts for reply generation.

    Trusted-input provenance contract (NOT independently verified by this DB-free module):
    - `reason`: must be controlled application/policy output (e.g., `Decision.reason`
      from `backend/app/policy/engine.py` or `effective_reason` from
      `backend/app/services/recovery.py`), NEVER raw customer message text.
      Bounded by `MAX_REASON_CHARS` without silent truncation.
    - `customer_confirmed_resolution` / `confirmation_event_step`: Stage 3 MUST
      source `confirmation_event_step` strictly from a matching `audit_log` row
      (`step == "customer_confirmed_resolution"` for this `complaint_id`), NEVER
      from customer input or model output. Leave both at defaults (False / None)
      when no matching recorded audit event exists.
    """

    complaint_id: int
    complaint_status: ComplaintStatus
    complaint_type: ComplaintType
    reason: str
    actions: tuple[RecordedActionFact, ...] = ()
    customer_confirmed_resolution: bool = False
    confirmation_event_step: str | None = None

    @property
    def has_verified_confirmation(self) -> bool:
        return (
            self.customer_confirmed_resolution is True
            and self.confirmation_event_step == RECORDED_CONFIRMATION_STEP
        )


@dataclass(frozen=True)
class ReplyOutcome:
    """Reply result ready for API responses and `reply_generated` audit events."""

    reply: str
    reply_source: ReplySource
    fallback_used: bool
    fallback_reason: str | None = None
    verification_prompt_included: bool = False
    complaint_status: str = ""
    action_refs: tuple[dict[str, str], ...] = ()

    def to_audit_details(self) -> dict[str, Any]:
        return {
            "reply": self.reply,
            "reply_source": self.reply_source,
            "fallback_used": self.fallback_used,
            "fallback_reason": self.fallback_reason,
            "verification_prompt_included": self.verification_prompt_included,
            "complaint_status": self.complaint_status,
            "actions": [dict(a) for a in self.action_refs],
        }


def _format_amount(value: Decimal) -> str:
    return f"₹{value:.2f}"


def _describe_action(fact: RecordedActionFact) -> str:
    label = _ACTION_TYPE_LABELS[fact.action_type]
    status_label = _ACTION_STATUS_LABELS[fact.status]
    if fact.amount is not None:
        return f"a {label} of {_format_amount(fact.amount)} ({status_label})"
    article = "an" if label[0] in "aeiou" else "a"
    return f"{article} {label} ({status_label})"


def build_template_reply(context: ReplyContext) -> str:
    """Build a strictly fact-only, customer-friendly deterministic reply."""
    cid = context.complaint_id
    c_status = context.complaint_status

    if c_status == "resolved":
        if context.has_verified_confirmation:
            return f"Your complaint #{cid} is resolved following your recorded confirmation."
        return f"Your complaint #{cid} is currently recorded as resolved."

    status_label = _COMPLAINT_STATUS_LABELS[c_status]
    if context.actions:
        summaries = "; ".join(_describe_action(a) for a in context.actions)
        base = f"Your complaint #{cid} is currently {status_label}. Recorded update(s): {summaries}."
    else:
        base = f"Your complaint #{cid} is currently {status_label}. No recovery action has been recorded."

    if c_status == "awaiting_customer":
        return f"{base} {VERIFICATION_PHRASE}"
    return base


def _validate_context(context: object) -> str | None:
    if not isinstance(context, ReplyContext):
        return "invalid_context"
    if isinstance(context.complaint_id, bool) or not isinstance(context.complaint_id, int) or context.complaint_id <= 0:
        return "invalid_context"
    if context.complaint_status not in _VALID_COMPLAINT_STATUSES:
        return "invalid_context"
    if context.complaint_type not in _VALID_COMPLAINT_TYPES:
        return "invalid_context"
    if not isinstance(context.reason, str):
        return "invalid_context"
    if len(context.reason) > MAX_REASON_CHARS:
        return "invalid_context"
    if not isinstance(context.actions, tuple):
        return "invalid_context"
    for action in context.actions:
        if not isinstance(action, RecordedActionFact):
            return "invalid_context"
        if action.action_type not in _VALID_ACTION_TYPES:
            return "invalid_context"
        if action.status not in _VALID_ACTION_STATUSES:
            return "invalid_context"
        if action.amount is not None:
            if not isinstance(action.amount, Decimal) or not action.amount.is_finite() or action.amount <= Decimal("0"):
                return "invalid_context"
    return None


def _template_outcome(context: ReplyContext, reason: str) -> ReplyOutcome:
    reply = build_template_reply(context)
    return ReplyOutcome(
        reply=reply,
        reply_source="template",
        fallback_used=True,
        fallback_reason=reason,
        verification_prompt_included=(VERIFICATION_PHRASE in reply),
        complaint_status=context.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in context.actions
        ),
    )


def _read_bounded_response(response: httpx.Response) -> bytes | None:
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_RESPONSE_BYTES:
                return None
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _extract_amounts(sentence: str) -> list[Decimal] | None:
    amounts: list[Decimal] = []
    for match in _CURRENCY_RE.finditer(sentence):
        raw = match.group(1).replace(",", "")
        try:
            val = Decimal(raw)
        except InvalidOperation:
            return None
        if not val.is_finite():
            return None
        amounts.append(val.quantize(Decimal("0.01")))
    return amounts


def _is_locally_negated(sentence: str, match_start: int) -> bool:
    """Check negation strictly within the clause window immediately preceding a verb.

    Prevents an unrelated negation elsewhere in the sentence (e.g.
    "has been completed, but it has not been approved") from cancelling a positive claim.
    """
    prefix = sentence[max(0, match_start - 32):match_start]
    # Stop at the nearest clause boundary so negation in another clause never leaks across
    for sep in (",", ";", " but ", " and ", " however ", " although ", " while ", " though "):
        idx = prefix.lower().rfind(sep)
        if idx != -1:
            prefix = prefix[idx + len(sep):]
    return bool(_LOCAL_NEGATION_RE.search(prefix))


def _validate_single_action_sentence(sentence: str, statuses: set[str]) -> str | None:
    """Validate a single-action sentence against strict status phrase patterns."""
    # Reject ambiguous or indirect progress phrasing unconditionally
    if _AMBIGUOUS_STATUS_RE.search(sentence):
        return "unsupported_action_status_claim"

    # Must match an approved status phrase pattern for at least one recorded status
    # (and for single/uniform status, all recorded statuses must permit the claim).
    if len(statuses) != 1:
        return "unsupported_action_status_claim"
    recorded_status = next(iter(statuses))

    # Inspect every completion verb occurrence locally (no cross-clause negation leakage)
    for m in _COMPLETION_RE.finditer(sentence):
        negated = _is_locally_negated(sentence, m.start())
        if negated:
            if recorded_status == "done":
                return "unsupported_action_status_claim"
        else:
            if recorded_status != "done":
                return "unsupported_action_status_claim"

    # Inspect approval phrasing (reject contradictory negated approval on approved/done)
    if _APPROVAL_NEGATION_RE.search(sentence):
        if recorded_status in ("approved", "done"):
            return "unsupported_action_status_claim"
    stripped_neg_approval = _APPROVAL_NEGATION_RE.sub("", sentence)
    for m in _APPROVED_RE.finditer(stripped_neg_approval):
        if _is_locally_negated(stripped_neg_approval, m.start()):
            if recorded_status in ("approved", "done"):
                return "unsupported_action_status_claim"
        elif recorded_status not in ("approved", "done"):
            return "unsupported_action_status_claim"

    if _REJECTED_RE.search(sentence) and recorded_status != "rejected":
        return "unsupported_action_status_claim"

    if _FAILED_RE.search(sentence) and recorded_status != "failed":
        return "unsupported_action_status_claim"

    # Require explicit recognition of an approved status phrase for this recorded status
    allowed_pattern = _ALLOWED_ACTION_STATUS_PATTERNS.get(recorded_status)
    if allowed_pattern is None or not allowed_pattern.search(sentence):
        return "unsupported_action_status_claim"

    return None


def _validate_reply_grounding(reply: str, context: ReplyContext) -> str | None:
    """Conservatively validate reply against recorded facts.

    Returns a fixed safe failure reason string when rejected, else None.
    """
    if not reply or not reply.strip():
        return "empty_response"
    if len(reply) > MAX_REPLY_CHARS:
        return "invalid_format"
    if "```" in reply or "{" in reply or "}" in reply:
        return "invalid_format"

    # Mandatory verification phrase rule (exact match)
    has_phrase = VERIFICATION_PHRASE in reply
    if context.complaint_status == "awaiting_customer" and not has_phrase:
        return "verification_prompt_mismatch"
    if context.complaint_status != "awaiting_customer" and has_phrase:
        return "verification_prompt_mismatch"

    # Global unsupported promise / timeline / hedge check
    if _UNSUPPORTED_PROMISE_RE.search(reply):
        return "unsupported_promise"

    # Global complaint-status and confirmation-provenance checks
    if context.complaint_status != "resolved" and _RESOLVED_RE.search(reply):
        for sentence in _SENTENCE_SPLIT_RE.split(reply):
            for match in _RESOLVED_RE.finditer(sentence):
                if not _is_locally_negated(sentence, match.start()):
                    return "unsupported_status_claim"
    if not context.has_verified_confirmation and _CONFIRMATION_CLAIM_RE.search(reply):
        return "unsupported_status_claim"

    # Index recorded actions strictly by their own action_type
    by_type: dict[str, list[RecordedActionFact]] = {}
    for action in context.actions:
        by_type.setdefault(action.action_type, []).append(action)

    # Sentence-level action-specific status and amount checks
    for sentence in _SENTENCE_SPLIT_RE.split(reply):
        if not sentence.strip():
            continue

        mentioned_types = [
            atype for atype, pattern in _ACTION_PATTERNS.items() if pattern.search(sentence)
        ]

        # Reject any action type not present in recorded context
        for atype in mentioned_types:
            if atype not in by_type:
                return "unsupported_action_claim"

        # Amount check: must map unambiguously to exactly one action_type in this sentence
        amounts = _extract_amounts(sentence)
        if amounts is None:
            return "unsupported_amount_claim"
        if amounts:
            if len(mentioned_types) != 1:
                return "unsupported_amount_claim"
            matched_actions = by_type[mentioned_types[0]]
            allowed_amounts = {
                a.amount.quantize(Decimal("0.01"))
                for a in matched_actions
                if a.amount is not None
            }
            if not allowed_amounts or any(amt not in allowed_amounts for amt in amounts):
                return "unsupported_amount_claim"

        # Ambiguous multi-action status sentences are rejected conservatively
        has_status_word = bool(
            _COMPLETION_RE.search(sentence)
            or _APPROVED_RE.search(sentence)
            or _REJECTED_RE.search(sentence)
            or _FAILED_RE.search(sentence)
        )
        if has_status_word and not mentioned_types:
            # Allow pure complaint-status sentences handled by global checks above
            if _COMPLETION_RE.search(sentence) or _APPROVED_RE.search(sentence) or _REJECTED_RE.search(sentence):
                return "unsupported_action_status_claim"
        if has_status_word and len(mentioned_types) > 1:
            return "unsupported_action_status_claim"

        # Single-action status check using strict allowlisted patterns + local negation
        if len(mentioned_types) == 1:
            matched_actions = by_type[mentioned_types[0]]
            statuses = {a.status for a in matched_actions}
            action_err = _validate_single_action_sentence(sentence, statuses)
            if action_err is not None:
                return action_err

    return None


def _build_payload(context: ReplyContext) -> dict[str, Any]:
    context_json = {
        "complaint_id": context.complaint_id,
        "complaint_status": context.complaint_status,
        "complaint_type": context.complaint_type,
        "reason": context.reason,
        "confirmation_verified": context.has_verified_confirmation,
        "actions": [
            {
                "action_type": a.action_type,
                "status": a.status,
                "amount": f"{a.amount:.2f}" if a.amount is not None else None,
            }
            for a in context.actions
        ],
    }
    return {
        "model": settings.ollama_model,
        "messages": [
            {"role": "system", "content": REPLY_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(context_json)},
        ],
        "stream": False,
        "think": settings.ollama_think,
        "options": {
            "temperature": settings.ollama_temperature,
            "num_ctx": settings.ollama_num_ctx,
            "presence_penalty": settings.ollama_presence_penalty,
        },
    }


def write_reply(
    context: ReplyContext,
    *,
    client: httpx.Client | None = None,
) -> ReplyOutcome:
    """Generate a grounded customer reply or fall back to a fact-only template.

    Never raises on Ollama or validation failures. Closes only internally
    created httpx.Client instances.
    """
    context_err = _validate_context(context)
    if context_err is not None:
        is_awaiting_customer = (
            isinstance(context, ReplyContext)
            and context.complaint_status == "awaiting_customer"
        )
        if is_awaiting_customer:
            fallback_text = (
                "Your complaint has been recorded and is awaiting your confirmation. "
                f"{VERIFICATION_PHRASE}"
            )
            return ReplyOutcome(
                reply=fallback_text,
                reply_source="template",
                fallback_used=True,
                fallback_reason=context_err,
                verification_prompt_included=True,
                complaint_status="awaiting_customer",
            )
        return ReplyOutcome(
            reply="Your complaint has been recorded and is being handled by our support system.",
            reply_source="template",
            fallback_used=True,
            fallback_reason=context_err,
            verification_prompt_included=False,
        )

    url = f"{settings.ollama_base_url.rstrip('/')}/api/chat"
    payload = _build_payload(context)

    owns_client = client is None
    active_client = (
        httpx.Client(timeout=settings.ollama_timeout_seconds)
        if owns_client
        else client
    )

    try:
        with active_client.stream(
            "POST",
            url,
            json=payload,
            timeout=settings.ollama_timeout_seconds,
        ) as response:
            if response.status_code != 200:
                logger.warning(
                    "Ollama reply writer returned non-200 status (status_code=%s)",
                    response.status_code,
                )
                return _template_outcome(context, "ollama_unavailable")

            raw_bytes = _read_bounded_response(response)
            if raw_bytes is None:
                logger.warning("Ollama reply writer response exceeded size bound.")
                return _template_outcome(context, "response_too_large")
    except httpx.TimeoutException:
        logger.warning("Ollama reply writer timed out.")
        return _template_outcome(context, "timeout")
    except httpx.HTTPError as exc:
        logger.warning(
            "Ollama reply writer request failed (error_type=%s)",
            type(exc).__name__,
        )
        return _template_outcome(context, "ollama_unavailable")
    except Exception as exc:
        logger.warning(
            "Unexpected error during Ollama reply generation (error_type=%s)",
            type(exc).__name__,
        )
        return _template_outcome(context, "unexpected_error")
    finally:
        if owns_client:
            active_client.close()

    try:
        envelope = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _template_outcome(context, "invalid_format")

    if not isinstance(envelope, dict):
        return _template_outcome(context, "invalid_format")

    message_obj = envelope.get("message")
    if not isinstance(message_obj, dict):
        return _template_outcome(context, "empty_response")

    content = message_obj.get("content")
    if not isinstance(content, str):
        return _template_outcome(context, "empty_response")

    cleaned_body = _strip_verification_phrase(content)
    if not cleaned_body:
        return _template_outcome(context, "empty_response")

    final_reply = _finalize_reply_text(cleaned_body, context.complaint_status)
    validation_err = _validate_reply_grounding(final_reply, context)
    if validation_err is not None:
        return _template_outcome(context, validation_err)

    return ReplyOutcome(
        reply=final_reply,
        reply_source="ollama",
        fallback_used=False,
        fallback_reason=None,
        verification_prompt_included=(VERIFICATION_PHRASE in final_reply),
        complaint_status=context.complaint_status,
        action_refs=tuple(
            {"action_type": a.action_type, "status": a.status} for a in context.actions
        ),
    )
