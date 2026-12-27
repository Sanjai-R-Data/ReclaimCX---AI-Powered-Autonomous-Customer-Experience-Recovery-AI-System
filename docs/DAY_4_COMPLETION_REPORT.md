# Day 4 Completion Report
## ReclaimCX — AI Classification, Grounded Reply Writer, LangGraph Workflow & Dev Evaluation

**Project:** ReclaimCX — Autonomous Customer Experience Recovery (TCS SRP 06)
**Branch:** `master` (HEAD `8d1694b`, Day 4 changes **uncommitted** awaiting review)
**Report Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched baseline); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)
**Ollama Runtime:** Local Ollama on `http://localhost:11434` (`qwen3.5:4b`, `think=False`, `temperature=0.0`, `num_ctx=4096`, `presence_penalty=0.0`, `timeout_seconds=15.0`)
**Core Principle:** *"AI understands and writes; code decides."*

---

## 1. Stage-by-Stage Completion Status

| Stage | Scope | Status | Git State |
|---|---|---|---|
| **Stage 1** | Structured Ollama complaint classifier (`backend/app/ai/classifier.py`, `backend/tests/test_ai_classifier.py`) | Complete & verified | Uncommitted |
| **Stage 2** | Grounded, DB-free customer reply writer (`backend/app/ai/reply_writer.py`, `backend/tests/test_ai_reply_writer.py`) | Complete & verified | Uncommitted |
| **Stage 3** | 3-node LangGraph workflow integration + customer API update + short-lived auth connection & reply-length hardening (`workflow.py`, `customer.py`, `dependencies.py`, `db.py`, `complaints.py`, `recovery.py`, tests) | Complete & verified | Uncommitted |
| **Stage 4** | 30-example development dataset, stdlib LLM evaluation harness, offline unit tests, baseline evaluation (`data/dev/dev_complaints.csv`, `scripts/eval_llm.py`, `backend/tests/test_eval_llm.py`) | Complete & verified (macro-F1 `0.9663`, prompt untouched) | Uncommitted |
| **Final Closure** | Live Ollama smoke tests (`2 passed in 12.75s`), 6 real authenticated `POST /customer/complaints` submissions against `qwen3.5:4b`, `GET /customer/complaints` latest `reply`/`reply_source` retrieval (`LEFT JOIN LATERAL`), final verification (`281` collected, `279 passed, 2 skipped, 0 failed`), policy eval `100/100` | Complete & verified | Uncommitted |
| **Reply Writer Correction** | Application-owned verification-phrase handling (`_strip_verification_phrase()`, `_finalize_reply_text()`; `_validate_reply_grounding()` unchanged), minimal reply-prompt refinements, focused tests (`26 passed, 1 skipped`), final 6 live API submissions (`3/6` Ollama accepted, `3/6` safe `unsupported_action_status_claim` fallbacks), live smoke (`2 passed in 7.63s`), full suite (`285` collected, `283 passed, 2 skipped, 0 failed`), policy eval `100/100` | Complete & verified | Uncommitted |

### File Inventory (Day 4, Uncommitted)

**Created:**
- `backend/app/ai/__init__.py`
- `backend/app/ai/classifier.py`
- `backend/app/ai/reply_writer.py`
- `backend/app/ai/workflow.py`
- `backend/tests/test_ai_classifier.py`
- `backend/tests/test_ai_reply_writer.py`
- `backend/tests/test_ai_workflow.py`
- `backend/tests/test_eval_llm.py`
- `data/dev/dev_complaints.csv`
- `scripts/eval_llm.py`
- `docs/DAY_4_COMPLETION_REPORT.md`

**Modified:**
- `backend/app/api/customer.py`
- `backend/app/auth/dependencies.py`
- `backend/app/db.py`
- `backend/app/services/complaints.py`
- `backend/app/services/recovery.py`
- `backend/tests/test_action_executor.py`
- `backend/tests/test_auth.py`
- `backend/tests/test_confirmation_api.py`
- `backend/tests/test_customer_api.py`
- `backend/tests/test_e2e_workflows.py`
- `backend/tests/test_phase1_hardening.py`
- `backend/tests/test_policy_integration.py`
- `backend/tests/test_staff_api.py`

**Unchanged / Protected:**
- `backend/app/policy/*`, `scripts/eval_policy.py`, `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*` (never read or accessed during Stage 4), `requirements.txt` (no new packages installed), and preserved untracked root items (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`).

---

## 2. Day 4 Architecture & LangGraph Workflow

Day 4 connects the complaint classifier, existing deterministic recovery orchestration, and grounded reply writer inside one 3-node LangGraph `StateGraph` (`backend/app/ai/workflow.py`), keeping all model calls strictly outside database transactions and row locks.

```mermaid
flowchart LR
    Req["POST /customer/complaints"] --> Auth["get_current_user() (short DB read, rollback, close)"]
    Auth --> Pre["Ownership pre-check (short DB read, rollback, close)"]
    Pre --> Photo["Optional Pillow photo validation (no DB open)"]
    Photo --> S["START"]
    S --> N1["Node 1: classify (no DB open)"]
    N1 --> N2["Node 2: process_recovery (1 atomic DB tx, commit & close)"]
    N2 --> N3["Node 3: write_reply (no DB open; separate audit tx)"]
    N3 --> E["END"]
    E --> Resp["201 ComplaintResponse"]
```

### Pure Workflow State (`RecoveryWorkflowState`)
`RecoveryWorkflowState` is a serializable `TypedDict(total=False)` containing **no** database connections or HTTP client instances:
- **Inputs:** `customer_id`, `order_id`, `order_item_id`, `message`, `photo_path`, `has_photo`
- **Node 1 (`classify`) outputs:** `classification` (`ClassificationResult`), `classification_source`, `classification_fallback_used`, `classification_fallback_reason`
- **Node 2 (`process_recovery`) outputs:** `complaint` (committed row snapshot), `reply_context` (`ReplyContext` without raw customer message)
- **Node 3 (`write_reply`) outputs:** `reply_outcome` (`ReplyOutcome`)

### Node Responsibilities & Failure Safeguards
1. **`classify` (`classify_node`):**
   - Calls `classifier_fn(state["message"])` with **0** open application DB connections.
   - Any unexpected exception or non-`ClassificationOutcome` return value falls back safely to `unclear` / `neutral` / `medium` (`classification_source="fallback"`, `fallback_used=True`, `fallback_reason="unexpected_error"`).
2. **`process_recovery` (`process_recovery_node`):**
   - Opens one short atomic transaction (`autocommit=False`) via `conn_factory()`.
   - Reuses existing services unchanged in policy semantics:
     1. `lock_order_and_item()` (`orders -> order_items FOR UPDATE`)
     2. `create_complaint(..., complaint_type=cls.complaint_type, sentiment=cls.sentiment, urgency=cls.urgency)`
     3. `evaluate_and_persist_complaint(..., classification_meta=classification_meta)`
     4. `_read_reply_context_from_db()` (reads latest `policy_decided.details->>'reason'` and `recovery_actions` rows ordered by `id ASC`; sets `customer_confirmed_resolution=False` and `confirmation_event_step=None`)
   - Commits and closes the connection before returning.
   - Any DB exception rolls back the transaction and causes `customer.py` to remove any newly uploaded photo file.
3. **`write_reply` (`write_reply_node`):**
   - Calls `reply_writer_fn(state["reply_context"])` strictly after `process_recovery` has committed and closed its connection.
   - Any unexpected exception or non-`ReplyOutcome` return value falls back to `_fallback_reply(reply_context, "unexpected_error")` using `build_template_reply()`.
   - If `not isinstance(outcome.reply, str)` or `len(outcome.reply) > MAX_REPLY_CHARS` (`600`), falls back to `_fallback_reply(reply_context, "response_too_large")` without truncating the unsafe reply, preserving `"Did this solve your problem?"` iff `complaint_status == "awaiting_customer"`.
   - Persists `reply_generated` (including exact `"reply"` text, never the raw customer message) in a separate short transaction (`_persist_reply_audit()`). A failure in this audit transaction logs only `type(exc).__name__` and never rolls back the committed complaint or suppresses the `201` response.

---

## 3. Classification Schema, Model Configuration & Fallback Behaviour

Source: `backend/app/ai/classifier.py`, `backend/app/config.py`.

### Strict Output Schema (`ClassificationResult`)
`ConfigDict(extra="forbid")` rejects unexpected fields:
- `complaint_type`: `"delayed" | "damaged" | "missing_item" | "wrong_item" | "refund_delay" | "unclear"`
- `sentiment`: `"positive" | "neutral" | "negative"`
- `urgency`: `"low" | "medium" | "high"`

Fallback metadata is kept separate in `ClassificationOutcome`:
- `result: ClassificationResult`
- `classification_source: "ollama" | "fallback"`
- `fallback_used: bool`
- `fallback_reason: str | None = None`

### Model Configuration & Request Safeguards
| Setting (`backend/app/config.py`) | Value |
|---|---|
| `ollama_base_url` | `http://localhost:11434` (calls `POST /api/chat`) |
| `ollama_model` | `qwen3.5:4b` |
| `ollama_think` | `False` |
| `ollama_num_ctx` | `4096` |
| `ollama_temperature` | `0.0` |
| `ollama_presence_penalty` | `0.0` |
| `ollama_timeout_seconds` | `15.0` |
| Request options | `stream=False`, `format="json"` |

- **Role separation:** `CLASSIFICATION_SYSTEM_PROMPT` is sent in the `system` role; raw customer `message` is sent strictly in the `user` role as untrusted data.
- **No silent truncation:** `message` must be a non-empty `str` with `len(message) <= MAX_MESSAGE_LENGTH` (`2000`).
- **Bounded response reading:** Uses `active_client.stream(...)` enforcing `MAX_RESPONSE_BYTES = 64 * 1024` (`64 KB`).
- **Client ownership:** Closes `httpx.Client` only when created internally; caller-injected clients remain open.
- **Prompt status:** `CLASSIFICATION_SYSTEM_PROMPT` was **not modified** during Stage 4.

### Fallback Reasons (Always Returns `unclear` / `neutral` / `medium`)
| `fallback_reason` | Trigger |
|---|---|
| `invalid_input` | `message` is not a `str` |
| `empty_message` | `message.strip()` is empty |
| `message_too_long` | `len(message) > 2000` |
| `ollama_unavailable` | Non-200 HTTP status or `httpx.HTTPError` |
| `response_too_large` | Content-Length or streamed body exceeds `64 KB` |
| `timeout` | `httpx.TimeoutException` |
| `unexpected_error` | Unexpected exception in classifier or workflow node |
| `invalid_json` | Non-UTF-8/invalid JSON envelope, non-dict envelope, invalid JSON content, or non-dict parsed content |
| `empty_response` | Missing/non-dict `message` or empty/non-str `content` |
| `validation_failed` | `pydantic.ValidationError` on `ClassificationResult.model_validate(...)` |

---

## 4. Deterministic Policy Integration & Human Escalation

The AI classifier only extracts `complaint_type`, `sentiment`, and `urgency`. It has **no** database access, policy rules, or authority to choose actions, amounts, approvals, or statuses.

Inside `process_recovery`, `evaluate_and_persist_complaint()` (`backend/app/services/recovery.py`):
1. Writes `complaint_submitted` with `classification_meta` (`classification_source`, `fallback_used`, `fallback_reason`, `sentiment`, `urgency`) merged into `details`.
2. Runs `check_live_item_duplicates()` (same-item live complaints, live `refund`/`replacement`/`reship` actions, order-level same-`complaint_type` live complaints, and order-level live `coupon` actions).
3. Calls unchanged `load_facts()` and `decide()` on the locked transaction connection.
4. Applies deterministic routing:
   - Duplicate guard blocked → `status="awaiting_human"`, `0` actions created.
   - `decision.needs_human == True` (including `unclear`, missing photo, conflict, high-value refund, or policy-required review) → `status="awaiting_human"`, actions persisted as `pending_approval` (never executed).
   - `decision.needs_human == False` → actions persisted as policy-`approved` and executed immediately inside the same transaction via `execute_recovery_action()`:
     - All executed actions reach `done` → `status="awaiting_customer"` (**never** auto-`resolved`).
     - Any execution precondition failure (e.g., insufficient stock, cumulative refund limit, failed payment) → `status="awaiting_human"`.
   - Never automatically rejects a complaint.

---

## 5. Customer Reply Generation, Grounding Validation & Verification Phrase

Source: `backend/app/ai/reply_writer.py`, `backend/app/ai/workflow.py`.

### Inputs & Output Contract
- **`ReplyContext` (DB-free, NO raw customer message):**
  - `complaint_id: int` (`> 0`)
  - `complaint_status: "open" | "awaiting_human" | "awaiting_customer" | "resolved" | "reopened"`
  - `complaint_type: "delayed" | "damaged" | "missing_item" | "wrong_item" | "refund_delay" | "unclear"`
  - `reason: str` (controlled app/policy text, `len <= MAX_REASON_CHARS = 500`, never truncated)
  - `actions: tuple[RecordedActionFact, ...]` (`action_type`, `status`, `amount: Decimal | None`)
  - `customer_confirmed_resolution: bool = False` and `confirmation_event_step: str | None = None` (trusted-input provenance contract: `has_verified_confirmation` is `True` only when both match `RECORDED_CONFIRMATION_STEP = "customer_confirmed_resolution"`; Stage 3 workflow leaves both at `False` / `None` because confirmation happens later in Stage 6).
- **`ReplyOutcome`:**
  - `reply`, `reply_source` (`"ollama" | "template"`), `fallback_used`, `fallback_reason`, `verification_prompt_included`, `complaint_status`, `action_refs`.
  - `to_audit_details()` returns: `reply`, `reply_source`, `fallback_used`, `fallback_reason`, `verification_prompt_included`, `complaint_status`, and `actions` (`[{"action_type": ..., "status": ...}]`).

### Grounding Safeguards
- Exact length limit: `MAX_REPLY_CHARS = 600` (enforced both inside `_validate_reply_grounding()` and at the workflow boundary in `write_reply_node()` without truncation).
- Rejects code fences (`` ``` ``) and JSON braces (`{`, `}`).
- **Mandatory verification phrase (application-owned):**
  - The LLM is no longer responsible for generating `"Did this solve your problem?"`.
  - `_strip_verification_phrase()` removes all model-emitted occurrences (case-insensitive, collapsing whitespace and tidying stray trailing `,;:` to `.`) before validation, regardless of status. Empty post-strip content falls back to `_template_outcome(context, "empty_response")`.
  - `_finalize_reply_text()` appends `"Did this solve your problem?"` **once** iff `complaint_status == "awaiting_customer"` (adding `. ` when the body ends with an alphanumeric character) and leaves it absent for every other status.
  - `_validate_reply_grounding()` remains **100% unchanged**, including `verification_prompt_mismatch` and `MAX_REPLY_CHARS = 600` (if appending the phrase pushes total length over `600`, validation rejects with `invalid_format` and falls back to template without truncation).
- **Final minimal reply-prompt refinements (`REPLY_SYSTEM_PROMPT` only; classifier prompt untouched):**
  1. Write **exactly one recorded action per sentence**, ending each action sentence with a period; never combine multiple actions or join them with `"and"`.
  2. Refer generically to **`"your complaint"`**; do not repeat `complaint_type` labels or mention unrecorded action words (`refund`, `replacement`, `reship`, `coupon`, `priority ticket`, `apology`).
  3. When `complaint_status` is `"awaiting_customer"`, write **`"awaiting your confirmation"`** — never `"awaiting customer confirmation"`.
  4. Do not include `"Did this solve your problem?"` — application code appends or omits it deterministically.
- Rejects unsupported promises, timelines, and hedging (`we will refund`, `within N days`, `business days`, `guarantee`, `shortly`, `soon`, `probably`, `might`, etc.).
- Complaint-status guard: rejects positive `"resolved"` claims when `complaint_status != "resolved"` using clause-local negation (prevents cross-clause bypass such as `"Your complaint is resolved, but it has not yet been reviewed."`).
- Confirmation-provenance guard: rejects confirmation phrasing unless `has_verified_confirmation` is `True`.
- Action-type allowlist: rejects mentions of any action type not recorded in `context.actions` (even if negated).
- Amount grounding: monetary mentions must attach unambiguously to one recorded action type and match that action's exact quantized `Decimal` amount (no cross-action amount laundering).
- Action-status grounding: strict per-status phrase allowlist with clause-local negation (`"recorded"` is excluded from `done`, ambiguous phrasing like `"on its way"` / `"being processed"` is rejected, and contradictory `"completed ... not approved"` claims are rejected).
- Customer-friendly deterministic template fallback (`build_template_reply()`) uses fact-accurate labels (`"queued for support team review"`, `"pending staff approval"`, `"completed"`, `"could not be completed"`, etc.) and preserves `"Did this solve your problem?"` iff `complaint_status == "awaiting_customer"`.

### Reply Writer Fallback Reasons
`invalid_context`, `ollama_unavailable`, `response_too_large`, `timeout`, `unexpected_error`, `invalid_format`, `empty_response`, `verification_prompt_mismatch`, `unsupported_promise`, `unsupported_status_claim`, `unsupported_action_claim`, `unsupported_amount_claim`, `unsupported_action_status_claim`.

---

## 6. Database Transaction Isolation & Audit Persistence

### Four Short-Lived Connections on `POST /customer/complaints`
1. **Authentication (`backend/app/auth/dependencies.py`):** `get_current_user()` switched from `Depends(get_db)` to `Depends(get_db_factory)`. Missing/malformed/expired bearer tokens fail with `401` before any DB connection opens. Valid tokens open a connection solely for the `SELECT`, explicitly execute `conn.rollback()` in `finally:`, and close the connection **before** returning `AuthenticatedUser`.
2. **Ownership pre-check (`backend/app/api/customer.py`):** Opens `conn_factory()`, calls `verify_customer_order_and_item()`, rolls back, and closes **before** photo I/O and `classify`.
3. **Recovery transaction (`backend/app/ai/workflow.py`):** Opens `conn_factory()`, locks `orders` / `order_items`, creates the complaint, runs policy evaluation/persistence/execution, reads `ReplyContext`, commits, and closes **before** `write_reply`.
4. **Reply audit (`backend/app/ai/workflow.py`):** Opens `conn_factory()`, inserts `reply_generated` (with exact `"reply"` text and metadata, never the raw customer message or `photo_path`), commits, and closes. If this connection or insert fails, it logs only `type(exc).__name__` and still returns `201`.

**Verified invariant:** `test_model_calls_run_with_zero_open_db_connections_and_clean_reply_context` tracks **both** `get_db` and `get_db_factory`, confirming `active == 0` inside both `classify` and `write_reply` and `opened == 4`.

### Audit Step Sequence
- Auto-eligible path: `complaint_submitted` → `policy_facts_loaded` → `policy_decided` → `recovery_actions_persisted` → `action_executed` (one per executed action) → `reply_generated`
- Human-escalation / duplicate-guard / ineligible path: `complaint_submitted` → `policy_facts_loaded` → `policy_decided` → `recovery_actions_persisted` → `reply_generated`

### Test Fixture Consistency
All 8 DB-backed test files that override `get_db` now also override `get_db_factory` (and remove both during teardown) so `get_current_user()` always queries `customer_recovery_test`: `test_action_executor.py`, `test_ai_workflow.py`, `test_auth.py`, `test_confirmation_api.py`, `test_customer_api.py`, `test_e2e_workflows.py`, `test_phase1_hardening.py`, and `test_staff_api.py`.

---

## 7. Customer Complaint API Changes

Source: `backend/app/api/customer.py`, `backend/app/main.py`, `backend/app/services/complaints.py`.

### `POST /customer/complaints` Contract Changes
- **Removed** client `complaint_type` form parameter.
- Explicitly rejects client-supplied `customer_id` or `complaint_type` form fields with HTTP **`422`**.
- **Multipart form fields:**
  - `order_id` (required `int`, `> 0`)
  - `message` (required `str`, `1..2000`, non-blank after `.strip()`)
  - `order_item_id` (optional `int`, `> 0`)
  - `photo` (optional upload; Pillow-validated JPEG, PNG, or WebP, `<= 5 MB`, `<= 25M` pixels)
- Injects `get_db_factory`, `get_classifier`, and `get_reply_writer` via FastAPI `Depends(...)` (enabling deterministic test overrides without exposing client flags).
- Runs `run_recovery_workflow()` off the event loop via `await anyio.to_thread.run_sync(...)`.
- **`ComplaintResponse` schema (12 fields; exact source-backed contract):**
  - `id: int`
  - `order_id: int`
  - `order_item_id: int | None`
  - `message: str`
  - `has_photo: bool`
  - `complaint_type: str | None`
  - `sentiment: str | None`
  - `urgency: str | None`
  - `status: str`
  - `created_at: datetime`
  - `reply: str | None = None` *(populated on `POST /customer/complaints` and retrieved on `GET /customer/complaints` from the latest `reply_generated` audit event; `null` if none exists)*
  - `reply_source: str | None = None` *(`"ollama"` or `"template"` on `POST` and `GET`; `null` if no `reply_generated` event exists)*
- **`photo_path`, `fallback_used`, and `fallback_reason` are never exposed** in `ComplaintResponse`.
- **HTTP status codes:** `201` created, `400` invalid photo, `401` unauthenticated, `403` wrong role (staff denied), `404` order/item ownership mismatch, `422` validation failure or client-supplied `customer_id`/`complaint_type`, `500` DB persistence failure (`"Could not save complaint."`, uploaded photo deleted).
- **CORS (`backend/app/main.py`):** `allow_origins=["http://localhost:5173"]`, `allow_credentials=False`, `allow_methods=["GET", "POST", "OPTIONS"]`, `allow_headers=["Authorization", "Content-Type"]`.

### `GET /customer/complaints` Reply Retrieval (`backend/app/services/complaints.py`)
- Updated `list_customer_complaints()` to retrieve each complaint's latest saved `reply` and `reply_source` in a **single SQL query** using `LEFT JOIN LATERAL` against `audit_log` (no N+1 queries):
  - Matches `a.complaint_id = c.id` and `a.step = 'reply_generated'`
  - Orders by `a.created_at DESC, a.id DESC` with `LIMIT 1` (latest event wins, including higher-`id` tie-breaking on equal timestamps)
  - Extracts `a.details->>'reply'` and `a.details->>'reply_source'`
- Preserves strict ownership filtering (`WHERE c.customer_id = %s`) so another customer's complaints or audit records are never exposed.
- Returns `null` for both `reply` and `reply_source` when no `reply_generated` audit event exists (even if other audit steps exist).
- Performs **no** AI/model calls and **no** audit writes during `GET`.
- Continues to exclude `photo_path` and preserve all existing response fields (`test_customer_api.py`: `34 passed in 20.65s`).

---

## 8. Development Evaluation (`data/dev/dev_complaints.csv` & `scripts/eval_llm.py`)

### Dataset Design
- Path: `data/dev/dev_complaints.csv` (UTF-8 CSV; columns: `dev_id,message,expected_type,category,notes`).
- Freshly authored strictly from the six label definitions (zero inspection or overlap with `data/eval/`).
- **Total:** `30` rows (`dev_id` `1..30`, unique).
- **Label distribution:** `delayed: 5`, `damaged: 5`, `missing_item: 5`, `wrong_item: 5`, `refund_delay: 5`, `unclear: 5`.
- **Category distribution:** `clean: 12`, `hinglish: 6`, `typo: 6`, `ambiguous: 6` (exact balance per class: 2 `clean`, 1 `hinglish`, 1 `typo`, 1 `ambiguous`).

### Harness Safeguards (`scripts/eval_llm.py`)
- Evaluates **`complaint_type` only** using Python stdlib metrics (no external ML packages).
- Rejects any `--dataset` path resolving inside `data/eval/` without reading or listing that directory.
- Never imports `psycopg` or connects to PostgreSQL.
- Passes **only** `ex.message` into `classify_complaint(ex.message, client=active_client)`.
- Runs **1 unmeasured warmup call** and reports its duration separately.
- Default exit code `0` on completed run; optional `--min-macro-f1 <float>` returns exit code `1` when below threshold; optional `--json-out <path>`.

### Baseline Results (Untouched Stage 1 Prompt)
Command: `.\.venv\Scripts\python.exe scripts/eval_llm.py`
- **Model config:** `qwen3.5:4b @ http://localhost:11434` (`think=False`, `temp=0.0`, `num_ctx=4096`, `timeout=15.0s`)
- **Warmup (unmeasured):** `3.137s` (`pred=delayed`, `source=ollama`, `fallback=False`)
- **Overall Accuracy:** **`29/30 (0.9667)`**
- **Macro-F1:** **`0.9663`** (target `>= 0.85`)
- **Fallbacks Used:** **`1`** (`{'validation_failed': 1}`)

#### Per-Class Metrics
| Label | Support | Pred | TP | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| `delayed` | 5 | 5 | 5 | 1.0000 | 1.0000 | 1.0000 |
| `damaged` | 5 | 4 | 4 | 1.0000 | 0.8000 | 0.8889 |
| `missing_item` | 5 | 5 | 5 | 1.0000 | 1.0000 | 1.0000 |
| `wrong_item` | 5 | 5 | 5 | 1.0000 | 1.0000 | 1.0000 |
| `refund_delay` | 5 | 5 | 5 | 1.0000 | 1.0000 | 1.0000 |
| `unclear` | 5 | 6 | 5 | 0.8333 | 1.0000 | 0.9091 |

#### 6×6 Confusion Matrix (rows = expected, columns = predicted)
| exp \ pred | `del` | `dmg` | `mis` | `wrg` | `ref` | `unc` |
|---|---:|---:|---:|---:|---:|---:|
| `delayed` | 5 | 0 | 0 | 0 | 0 | 0 |
| `damaged` | 0 | 4 | 0 | 0 | 0 | 1 |
| `missing_item` | 0 | 0 | 5 | 0 | 0 | 0 |
| `wrong_item` | 0 | 0 | 0 | 5 | 0 | 0 |
| `refund_delay` | 0 | 0 | 0 | 0 | 5 | 0 |
| `unclear` | 0 | 0 | 0 | 0 | 0 | 5 |

#### Diagnostic Category Accuracy
- `clean`: `12/12 (1.0000)`
- `hinglish`: `6/6 (1.0000)`
- `typo`: `6/6 (1.0000)`
- `ambiguous`: `5/6 (0.8333)`

#### Latency Statistics (seconds, excluding warmup)
- `count=30`, `min=0.681s`, `mean=0.790s`, `median=0.793s`, `p95=0.804s` (nearest-rank), `max=0.808s`, `total=23.699s`, **`>10s=0`**

#### Single Misclassification & Safe Fallback Analysis
- `dev_id=10` (`ambiguous`): `expected=damaged`, `predicted=unclear` (`0.794s`) `[fallback: validation_failed]` | `"The outer box looked fine but when I plugged in the blender, the plastic jar ..."`
- **Root-cause forensic check:** Because execution reached `ClassificationResult.model_validate(parsed_content)` in `classifier.py`, **invalid JSON, non-dict JSON, empty responses, HTTP errors, timeouts, and oversized responses are ruled out**. The classifier properly failed closed to `unclear` (`awaiting_human`). The exact Pydantic error (`missing`, `extra_forbidden`, invalid enum literal, or wrong field type) was **not** recorded in the original run because `except ValidationError:` returns `_fallback("validation_failed")` without logging `exc.errors()`. No prompt or schema change was justified given macro-F1 `0.9663`.

---

## 9. Verification & Testing Evidence

Runs below are listed separately exactly as executed (Sections 9.A–9.C are earlier milestones; final closure results are recorded in Sections 9.D–9.I).

### A. Stage 3 Focused & Full Backend Runs (executed *before* adding `backend/tests/test_eval_llm.py`)
| Command | Result |
|---|---|
| `pytest backend/tests/test_auth.py -v --tb=short` | `25 passed in 4.20s` |
| `pytest backend/tests/test_ai_classifier.py backend/tests/test_ai_reply_writer.py -v --tb=short` | `41 passed, 2 skipped in 1.29s` |
| `pytest backend/tests/test_ai_workflow.py -v --tb=short` | `15 passed in 11.99s` |
| `pytest backend/tests/test_confirmation_api.py backend/tests/test_phase1_hardening.py backend/tests/test_staff_api.py -v --tb=short` | `34 passed in 27.42s` |
| **`pytest backend/tests/ -v --tb=short`** | **`269 passed, 2 skipped in 106.81s (0:01:46)`** |

The 2 skipped tests are opt-in live Ollama smoke tests (disabled unless `RUN_LIVE_OLLAMA_TESTS=1`):
- `backend/tests/test_ai_classifier.py::test_live_ollama_classification_smoke`
- `backend/tests/test_ai_reply_writer.py::test_live_ollama_reply_writer_smoke`

`backend/tests/test_smoke.py::test_ollama_model_available` passed live against `http://localhost:11434`.

### B. Stage 4 Evaluation-Harness Unit Tests (executed separately *after* adding Stage 4 files)
| Command | Result |
|---|---|
| `pytest backend/tests/test_eval_llm.py -v --tb=short` | **`9 passed in 63.17s (0:01:03)`** |

*(Note: `test_main_exit_codes_and_json_output` took ~60s due to default `httpx.Client()` instantiation inside `main()` on Windows even with `classify_complaint` mocked; no network call occurred.)*

### C. Earlier Combined Backend Suite (executed *after* adding `backend/tests/test_eval_llm.py`, *before* `GET` reply retrieval)
| Metric | Value |
|---|---|
| Collected | `280` |
| Passed | **`278`** |
| Skipped | `2` (optional live Ollama tests: `test_live_ollama_classification_smoke`, `test_live_ollama_reply_writer_smoke`) |
| Failed | **`0`** |
| Duration | `164.24s` |

*(Historical milestone preserved alongside Sections 9.A and 9.B; final Day 4 closure verification is recorded in Sections 9.D–9.H below.)*

### D. Standalone Live Ollama Smoke Tests (`RUN_LIVE_OLLAMA_TESTS=1`)
- **Model:** `qwen3.5:4b` @ `http://localhost:11434`
- `backend/tests/test_ai_classifier.py::test_live_ollama_classification_smoke` — **PASSED**
- `backend/tests/test_ai_reply_writer.py::test_live_ollama_reply_writer_smoke` — **PASSED**
- **Combined result:** **`2 passed in 12.75s`** (neither test was skipped).

### E. Six Real Authenticated API Submissions (`POST /customer/complaints` + Live `qwen3.5:4b`)
Executed against `customer_recovery_test` only (`TestClient(app)` overriding `get_db` and `get_db_factory` only; `get_classifier` and `get_reply_writer` **unoverridden**; `settings.app_today_override = "2026-12-01"`; temporary upload dir; dedicated fixture orders `990001–990006` and standard `policy_rules` `1–8`). **All tracked IDs (`complaints [1..6]`, `recovery_actions [1..6]`, `refunds [990005]`, `34 audit_log` rows, fixtures, and rules) were cleaned up in an FK-safe transaction, leaving all 12 tables at `0` rows.**

| # / Complaint ID | HTTP | Message | Predicted Type | Actual Actions (type, status) | Complaint Status | Exact Reply Returned | `reply_source` (audit fallback reason) | Duration |
|---|---:|---|---|---|---|---|---|---:|
| 1 (`id=1`, `order 990001`) | `201` | My Bluetooth speaker was promised four days earlier than it finally arrived. | `delayed` (`ollama`, no fallback) | `coupon` (`done`, ₹100.00); `priority_ticket` (`done`) | `awaiting_customer` | Your complaint #1 is currently awaiting your confirmation. Recorded update(s): a coupon of ₹100.00 (completed); a priority ticket (completed). Did this solve your problem? | `template` (`unsupported_amount_claim`) | `6.669s` |
| 2 (`id=2`, `order 990002`, PNG) | `201` | The speaker grille came deeply dented and cracked on one side. | `damaged` (`ollama`, no fallback) | `replacement` (`pending_approval`) | `awaiting_human` | Your complaint #2 is currently queued for support team review. Recorded update(s): a replacement (pending staff approval). | `template` (`verification_prompt_mismatch`) | `6.651s` |
| 3 (`id=3`, `order 990003`) | `201` | The box arrived with only the charging cable; the speaker itself was missing. | `missing_item` (`ollama`, no fallback) | `reship` (`pending_approval`) | `awaiting_human` | Your complaint #3 is currently queued for support team review. Recorded update(s): a reshipment (pending staff approval). | `template` (`verification_prompt_mismatch`) | `6.474s` |
| 4 (`id=4`, `order 990004`) | `201` | I ordered a black Bluetooth speaker, but you sent a red portable radio instead. | `wrong_item` (`ollama`, no fallback) | `replacement` (`done`) | `awaiting_customer` | Your replacement has been completed. Did this solve your problem? | `ollama` (no fallback) | `6.162s` |
| 5 (`id=5`, `order 990005`) | `201` | My refund of 1200 rupees has been pending for eleven days and has not arrived in my account. | `refund_delay` (`ollama`, no fallback) | `priority_ticket` (`done`) | `awaiting_customer` | Your complaint #5 is currently awaiting your confirmation. Recorded update(s): a priority ticket (completed). Did this solve your problem? | `template` (`unsupported_action_claim`) | `6.613s` |
| 6 (`id=6`, `order 990006`) | `201` | Hello, I need some help with my recent order please. | `unclear` (`ollama`, no fallback) | None | `awaiting_human` | Your complaint #6 is currently queued for support team review. No recovery action has been recorded. | `template` (`verification_prompt_mismatch`) | `6.593s` |

- **Classifications:** **`6/6` matched** intended categories (`fallback_used=False` on all 6 classifier calls).
- **HTTP responses:** **`6/6` HTTP `201 Created`**.
- **Replies:** **`1/6` Ollama-generated reply accepted** (`id=4`, `wrong_item`); **`5/6` safely fell back to deterministic templates** (`unsupported_amount_claim`, `unsupported_action_claim`, and 3× `verification_prompt_mismatch`). Template replies are deterministic code output—**not** LLM-generated.
- **Verification phrase:** `"Did this solve your problem?"` present on all 3 `awaiting_customer` responses and absent on all 3 `awaiting_human` responses.
- **End-to-end latency:** **`6.162s – 6.669s`** (all 6 completed within the `10s` target).
- **Prompt tuning:** None performed.

### F. Final Closure Focused & Combined Backend Suite (after `GET` reply retrieval)
| Command | Result |
|---|---|
| `pytest backend/tests/test_customer_api.py -v --tb=short` | **`34 passed in 20.65s`** (includes new latest-reply & isolation tests) |
| **`pytest backend/tests/ -v --tb=short`** | **`281` collected — `279 passed, 2 skipped, 0 failed in 167.78s (0:02:47)`** |

The 2 skipped tests in the ordinary full-suite run are the opt-in live Ollama tests (`test_live_ollama_classification_smoke`, `test_live_ollama_reply_writer_smoke`), which were run separately and passed in Section 9.D.

### G. Deterministic Policy Evaluation (Unchanged)
| Command | Result |
|---|---|
| `.\.venv\Scripts\python.exe scripts/eval_policy.py` | **`100/100 cases matched.`** |

### H. Database, Upload, Backup & Git Hygiene Checks
- **Test DB (`customer_recovery_test`):** all **12 tables at `0` rows** after full suite (and after Stage 2 cleanup).
- **Demo DB (`customer_recovery`, read-only):** untouched baseline (`customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`, `refunds.recovery_action_id IS NOT NULL == 0`, Argon2 hashes `0`/`0`).
- **Open DB connections (`pg_stat_activity`):** **`0`** unexpected open connections to `customer_recovery` or `customer_recovery_test`.
- **`uploads/`:** contains only `.gitkeep`.
- **`backups/phase1/`:** preserved (`customer_recovery_pre_phase1_20261227_150055.dump`, `132,121` bytes).
- **Protected files diff:** empty (`0` changes).
- **`git diff --check`:** exit **`0`** (LF→CRLF notices only).

### I. Evidence Classification (Mocked vs. Live)
| Evidence Tier | What Ran | AI Model Mode |
|---|---|---|
| **Mocked / stubbed automated tests** | `pytest backend/tests/` (`283 passed, 2 skipped` final; `279+2` prior; `278+2` earlier; `34` customer API; `26+1` reply writer) | Deterministic mocks/stubs (except `test_smoke.py::test_ollama_model_available`, which queried live `/api/tags`) |
| **Standalone live Ollama smoke tests** | `RUN_LIVE_OLLAMA_TESTS=1` (`2 passed in 7.63s` final; `2 passed in 12.75s` prior) | Live `qwen3.5:4b` direct calls |
| **Six real API submissions** | `POST /customer/complaints` × 6 against `customer_recovery_test` (Section 9.E initial run; Section 9.J final run) | Live `qwen3.5:4b` end-to-end (`classify` + `write_reply`) |
| **Dev classification benchmark** | `scripts/eval_llm.py` on `data/dev/dev_complaints.csv` (`29/30`, macro-F1 `0.9663`) | Live `qwen3.5:4b` classifier only |
| **Deterministic policy benchmark** | `scripts/eval_policy.py` (`100/100`) | Pure Python rules (no AI) |

### J. Final Reply Writer Correction Verification

#### 1. Focused Reply-Writer Unit Tests
| Command | Result |
|---|---|
| `pytest backend/tests/test_ai_reply_writer.py -v --tb=short` | **`26 passed, 1 skipped in 1.37s`** |

Includes regression tests for application-owned verification phrase handling (omitted, duplicated, mid-sentence, phrase-only, `>600` chars after append), `"awaiting customer confirmation"` rejection vs. `"awaiting your confirmation"` acceptance, `"and"`-joined multi-action amount rejection vs. separate period-terminated sentences, and unrecorded action words inside `complaint_type` references.

#### 2. Final Six Live Authenticated `POST /customer/complaints` Submissions (`qwen3.5:4b`)
Executed against `customer_recovery_test` only (`get_classifier` and `get_reply_writer` **unoverridden**; `settings.app_today_override = "2026-12-01"`; temporary upload dir; dedicated fixture orders `990001–990006` and standard `policy_rules` `1–8`). All tracked IDs (`complaints [1..6]`, `recovery_actions [1..6]`, `refunds [990005]`, `34 audit_log` rows, fixtures, and rules) were deleted cleanly in an FK-safe transaction.

| # (`id`) | HTTP | Message | Predicted Type | Actions (type, status) | Complaint Status | Exact Final Reply | `reply_source` (`fallback_reason`) | Phrase Count | Duration |
|---|---:|---|---|---|---|---|---|---:|---:|
| 1 (`id=1`) | `201` | My Bluetooth speaker was promised four days earlier than it finally arrived. | `delayed` (`ollama`, `fallback=False`) | `coupon` (`done`, ₹100.00); `priority_ticket` (`done`) | `awaiting_customer` | Your complaint #1 is currently awaiting your confirmation. Recorded update(s): a coupon of ₹100.00 (completed); a priority ticket (completed). Did this solve your problem? | `template` (`unsupported_action_status_claim`) | `1` | `18.980s`* |
| 2 (`id=2`, PNG) | `201` | The speaker grille came deeply dented and cracked on one side. | `damaged` (`ollama`, `fallback=False`) | `replacement` (`pending_approval`) | `awaiting_human` | Your replacement is pending staff approval. Your complaint is awaiting human approval. | **`ollama`** (`None`) | `0` | `6.237s` |
| 3 (`id=3`) | `201` | The box arrived with only the charging cable; the speaker itself was missing. | `missing_item` (`ollama`, `fallback=False`) | `reship` (`pending_approval`) | `awaiting_human` | Your complaint is awaiting human approval. The reship action is pending staff approval. | **`ollama`** (`None`) | `0` | `6.365s` |
| 4 (`id=4`) | `201` | I ordered a black Bluetooth speaker, but you sent a red portable radio instead. | `wrong_item` (`ollama`, `fallback=False`) | `replacement` (`done`) | `awaiting_customer` | Your complaint #4 is currently awaiting your confirmation. Recorded update(s): a replacement (completed). Did this solve your problem? | `template` (`unsupported_action_status_claim`) | `1` | `6.603s` |
| 5 (`id=5`) | `201` | My refund of 1200 rupees has been pending for eleven days and has not arrived in my account. | `refund_delay` (`ollama`, `fallback=False`) | `priority_ticket` (`done`) | `awaiting_customer` | Your complaint #5 is currently awaiting your confirmation. Recorded update(s): a priority ticket (completed). Did this solve your problem? | `template` (`unsupported_action_status_claim`) | `1` | `6.264s` |
| 6 (`id=6`) | `201` | Hello, I need some help with my recent order please. | `unclear` (`ollama`, `fallback=False`) | None | `awaiting_human` | Your complaint is awaiting human review. No actions have been recorded for this case. | **`ollama`** (`None`) | `0` | `6.299s` |

*\*Cold-start model load on the first request (`18.980s`); remaining 5 requests completed in `6.237s–6.603s`.*

- **Outcomes:** `6/6` HTTP `201`, `6/6` classification matches, **`3/6` accepted Ollama replies** (up from `1/6` in Section 9.E), **`3/6` safe deterministic template fallbacks** (`unsupported_action_status_claim` on all 3 `awaiting_customer` cases).
- **Eliminated rejections vs. Section 9.E:** `verification_prompt_mismatch` (`3 → 0`), `unsupported_amount_claim` (`1 → 0`), `unsupported_action_claim` (`1 → 0`), `unsupported_status_claim` (`0` in final run; `"awaiting customer confirmation"` eliminated).
- **Verification phrase:** `count=1` on all 3 `awaiting_customer` responses; `count=0` on all 3 `awaiting_human` responses.
- **Note on rejected raw text:** `reply_writer.py` does not log rejected model text, so the exact raw text rejected for `unsupported_action_status_claim` in this run was not stored and is not reconstructed here.

#### 3. Final Regression, Smoke, Policy & Hygiene Verification
| Check | Result |
|---|---|
| Live Ollama smoke tests (`RUN_LIVE_OLLAMA_TESTS=1`, `qwen3.5:4b`) | **`2 passed in 7.63s`** (classifier & reply writer PASSED; neither skipped) |
| Full backend pytest suite (`pytest backend/tests/ -v --tb=short`) | **`285` collected — `283 passed, 2 skipped, 0 failed in 160.55s (0:02:40)`** |
| Deterministic policy evaluation (`scripts/eval_policy.py`) | **`100/100 cases matched.`** |
| `customer_recovery_test` | All **12 tables at `0` rows** |
| `customer_recovery` (demo, read-only) | Unchanged baseline (`customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`, `refunds.recovery_action_id IS NOT NULL == 0`, Argon2 hashes `0`/`0`) |
| Open DB connections (`pg_stat_activity`) | **`[]`** (`0` unexpected connections) |
| `uploads/` & `backups/phase1/` | Only `.gitkeep` / `customer_recovery_pre_phase1_20261227_150055.dump` (`132,121` bytes) |
| Protected files diff | Empty (`0` changes) |
| `git diff --check` | Exit **`0`** (LF→CRLF notices only) |

---

## 10. React Integration Examples (Day 5 Reference Only)

> [!NOTE]
> **No React frontend exists yet** (`frontend/` currently contains only `.gitkeep`). The snippets and JSON payloads below are **reference integration examples** matching the exact FastAPI contract in `backend/app/api/customer.py` and `backend/app/main.py`. All IDs, timestamps, messages, and reply texts are **illustrative values**.

### A. Complaint Submission Request (`multipart/form-data`)
- Do **not** append `complaint_type` or `customer_id` (both return HTTP `422`).
- Do **not** manually set `Content-Type` (the browser sets the multipart boundary).

```ts
export interface ComplaintResponse {
  id: number;
  order_id: number;
  order_item_id: number | null;
  message: string;
  has_photo: boolean;
  complaint_type:
    | "delayed"
    | "damaged"
    | "missing_item"
    | "wrong_item"
    | "refund_delay"
    | "unclear"
    | null;
  sentiment: "positive" | "neutral" | "negative" | null;
  urgency: "low" | "medium" | "high" | null;
  status: "open" | "awaiting_human" | "awaiting_customer" | "resolved" | "reopened";
  created_at: string;
  reply: string | null;
  reply_source: "ollama" | "template" | null;
}

export async function submitComplaint(params: {
  token: string;
  orderId: number;
  message: string;
  orderItemId?: number;
  photo?: File;
}): Promise<ComplaintResponse> {
  const form = new FormData();
  form.append("order_id", String(params.orderId));
  form.append("message", params.message);
  if (params.orderItemId !== undefined) {
    form.append("order_item_id", String(params.orderItemId));
  }
  if (params.photo) {
    form.append("photo", params.photo);
  }

  const res = await fetch("http://localhost:8000/customer/complaints", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${params.token}`,
    },
    body: form,
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Request failed." }));
    // 400: photo validation | 401/403: auth/role | 404: ownership | 422: field/rejected keys | 500: server error
    throw new Error(`${res.status}: ${err.detail}`);
  }
  return (await res.json()) as ComplaintResponse;
}
```

### B. Successful Automatic-Recovery Response (`201 Created`, illustrative values)
```json
{
  "id": 301,
  "order_id": 1042,
  "order_item_id": 2089,
  "message": "You sent the wrong keyboard layout.",
  "has_photo": false,
  "complaint_type": "wrong_item",
  "sentiment": "negative",
  "urgency": "high",
  "status": "awaiting_customer",
  "created_at": "2026-12-01T10:15:30.123456Z",
  "reply": "Your replacement has been completed. Did this solve your problem?",
  "reply_source": "ollama"
}
```
When `status === "awaiting_customer"`, the UI should render the confirmation controls backed by `POST /customer/complaints/{id}/confirmation`.

### C. Human-Escalation Response (`201 Created`, illustrative values)
```json
{
  "id": 302,
  "order_id": 1043,
  "order_item_id": 2090,
  "message": "The mug arrived cracked.",
  "has_photo": true,
  "complaint_type": "damaged",
  "sentiment": "negative",
  "urgency": "high",
  "status": "awaiting_human",
  "created_at": "2026-12-01T10:18:05.654321Z",
  "reply": "Your complaint #302 is currently queued for support team review. Recorded update(s): a replacement (pending staff approval).",
  "reply_source": "ollama"
}
```
Note: `photo_path` is never returned; `"Did this solve your problem?"` is absent when `status !== "awaiting_customer"`.

### D. Safe Fallback Response (`201 Created`, illustrative values)
```json
{
  "id": 303,
  "order_id": 1044,
  "order_item_id": null,
  "message": "Please check my recent order.",
  "has_photo": false,
  "complaint_type": "unclear",
  "sentiment": "neutral",
  "urgency": "medium",
  "status": "awaiting_human",
  "created_at": "2026-12-01T10:21:12.000111Z",
  "reply": "Your complaint #303 is currently queued for support team review. No recovery action has been recorded.",
  "reply_source": "template"
}
```
Note: `fallback_used` and `fallback_reason` are **not** included in `ComplaintResponse`—they are persisted only in `audit_log` (`complaint_submitted` and `reply_generated`).

---

## 11. Known Limitations, Caveats & Open Items

1. **No live React frontend exists yet:** `frontend/` contains only `.gitkeep`. No frontend implementation was performed; Section 10 provides contract-matched reference snippets for Day 5 implementation only.
2. **Exact Pydantic error for `dev_id=10` is unavailable from the baseline run:** `except ValidationError:` in `backend/app/ai/classifier.py` returns `_fallback("validation_failed")` without logging sanitized `(type, loc)` metadata.
3. **Separate vs. combined test runs preserved:** Sections 9.A (`269 passed, 2 skipped`), 9.B (`9 passed`), 9.C (`280` collected, `278 passed, 2 skipped, 0 failed`), and 9.F (`281` collected, `279 passed, 2 skipped, 0 failed`) record earlier milestones; Section 9.J records the final Day 4 suite (`285` collected, `283 passed, 2 skipped, 0 failed` in `160.55s`).
4. **Live reply fallback rate & non-logged rejected text:** After application-owned verification-phrase handling and minimal reply-prompt refinements (Section 9.J), **6/6** classifications matched via `qwen3.5:4b`, **3/6** Ollama-generated replies passed strict grounding validation (`#2 damaged`, `#3 missing_item`, `#6 unclear`), and **3/6** `awaiting_customer` replies safely fell back to deterministic templates (`unsupported_action_status_claim`). Rejected raw model text is not logged by `reply_writer.py`, so historical rejected text from the live runs is unavailable (never reconstructed). No classifier prompt tuning was performed.
5. **No JSON report file was saved from the baseline `scripts/eval_llm.py` run:** all Stage 4 evaluation figures come directly from the captured console stdout of that run.
6. **`fallback_used` / `fallback_reason` remain audit-only:** `ComplaintResponse` does not expose `fallback_used` or `fallback_reason` (stored in `audit_log` only). `GET /customer/complaints` now retrieves saved `reply` and `reply_source` from the latest `reply_generated` audit event (returning `null` when none exists).

### Additional Readiness Notes for Day 5
- `data/dev/dev_complaints.csv` is a 30-example development set only; the locked `data/eval/` benchmark remains unexecuted for the final LLM-only vs. LLM+rules comparison.
- All Day 4 changes remain uncommitted awaiting user review and commit approval before starting Day 5 frontend development.
