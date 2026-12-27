# Day 3 Completion Report
## ReclaimCX — Complete Backend Actions, APIs & Verified Resolution

**Project:** ReclaimCX — Autonomous Customer Experience Recovery (TCS SRP 06)
**Branch:** `master` (HEAD `661ae1b`, `[ahead 1]` of `origin/master`; Stages 2–7 and Final Closure Hardening **uncommitted** awaiting review)
**Report Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)
**Ollama Runtime:** `0.35.1` running locally on `http://localhost:11434` (`qwen3.5:4b` verified available; **no** Ollama classification calls added on Day 3)
**Core Principle:** *"AI understands and writes; code decides."*

---

## 1. Stage-by-Stage Completion Status

| Stage | Scope | Status | Git State |
|---|---|---|---|
| **Stage 1** | Authentication (`argon2-cffi`, `PyJWT` HS256, `require_customer`/`require_staff`, `/auth/*`) | Complete & verified | Committed locally (`661ae1b`) |
| **Stage 2** | Customer APIs (`GET /customer/orders`, `GET`/`POST /customer/complaints`) + two-pass Pillow image validation (`<= 5 MB`, `<= 25M px`, decompression-bomb safe) | Complete & verified | Uncommitted |
| **Stage 3** | Deterministic policy integration (`Validate -> Lock -> Load facts -> Decide -> Persist -> Audit`) + same-item duplicate guard | Complete & accepted | Uncommitted |
| **Stage 4** | Safe, idempotent simulated action executor (`refund`, `replacement`, `reship`, `coupon`, `apology`, `priority_ticket`) + cumulative refund hardening | Complete & verified | Uncommitted |
| **Stage 5** | Staff case queue, anti-traversal photo access, approve (delegating to Stage 4 executor), reject, manual override (`pending_approval` only) | Complete & accepted | Uncommitted |
| **Stage 6** | Customer verification (`POST /customer/complaints/{id}/confirmation`, `confirmed -> resolved`, `not_resolved -> reopened`, `feedback` + audit) | Complete & verified | Uncommitted |
| **Stage 7** | Integration audit, OpenAPI verification, end-to-end Workflows A–E, final report | Complete & verified | Uncommitted |
| **Closure Hardening** | Order-level duplicate guard, failed-action keeps `awaiting_human`, Workflows F–H, exact local CORS (`http://localhost:5173`), Ollama live verification, **201/201** full suite | Complete & verified | Uncommitted |

---

## 2. Implemented API Surface

**Actual OpenAPI count verified:** **`12` distinct URL paths**, **`13` total HTTP operations** (`/customer/complaints` exposes both `GET` and `POST`).

| # | Method & Path | Auth Dependency | Purpose |
|---|---|---|---|
| 1 | `GET /health` | Public | PostgreSQL & Ollama health check (sanitized errors) |
| 2 | `POST /auth/customer/login` | Public | Customer Argon2 login, returns HS256 JWT |
| 3 | `POST /auth/staff/login` | Public | Staff Argon2 login, returns HS256 JWT |
| 4 | `GET /auth/me` | `get_current_user` | Returns authenticated identity & role |
| 5 | `GET /customer/orders` | `require_customer` | Lists authenticated customer's orders & items |
| 6 | `GET /customer/complaints` | `require_customer` | Lists authenticated customer's complaints (no `photo_path`) |
| 7 | `POST /customer/complaints` | `require_customer` | Multipart submission + Pillow photo check + Stage 3 policy + Stage 4 auto execution |
| 8 | `POST /customer/complaints/{complaint_id}/confirmation` | `require_customer` | Explicit `confirmed -> resolved` or `not_resolved -> reopened` + `feedback` |
| 9 | `GET /staff/cases` | `require_staff` | Filtered, paginated staff review queue (`status`, `complaint_type`, `limit`, `offset`) |
| 10 | `GET /staff/cases/{complaint_id}/photo` | `require_staff` | Private photo fetch with anti-traversal/symlink checks + `nosniff` |
| 11 | `POST /staff/cases/{complaint_id}/actions/{action_id}/approve` | `require_staff` | Reason required; delegates execution to Stage 4 `execute_recovery_action()` |
| 12 | `POST /staff/cases/{complaint_id}/actions/{action_id}/reject` | `require_staff` | Reason required; transitions to `'rejected'`, never executes |
| 13 | `POST /staff/cases/{complaint_id}/override` | `require_staff` | Creates manual `'pending_approval'` action (`policy_rule_id=NULL`), never executes immediately |

---

## 3. Closure Hardening Details

### A. Order-Level Duplicate Guard (`backend/app/services/recovery.py`)
Added deterministically under the existing `orders` `FOR UPDATE` lock, keeping `decide()` and `load_facts()` completely unchanged:
- **Condition A (same order + same `complaint_type`):** if another complaint on the same order with the same `complaint_type` is in `('open', 'awaiting_human', 'awaiting_customer', 'reopened')`, the new complaint is assigned `'awaiting_human'` with `0` automatic actions.
- **Condition B (existing live `coupon` on the order):** if another complaint on the same order has a `coupon` action in `('pending_approval', 'approved', 'done')`, the new complaint is assigned `'awaiting_human'` with `0` automatic actions. (`'rejected'` and `'failed'` coupons do not trigger the guard.)
- Existing same-item live complaint and live `refund`/`replacement`/`reship` guards remain fully intact.
- Audit records include `duplicate_order_type_complaint_ids` and `duplicate_order_coupon_action_ids` in `policy_facts_loaded`, plus an explicit human-review reason in `policy_decided`.
- Concurrency-safe: serialized by `lock_order_and_item()` acquiring `orders FOR UPDATE` before `create_complaint()` and duplicate checks.

### B. Failed Action Keeps Complaint `awaiting_human` (`backend/app/services/staff.py`)
- Inside `approve_recovery_action()`, after a separate override or action executes to `'done'`, the query checks **both** `status = 'pending_approval'` **and** `status = 'failed'` on `complaint_id`.
- If any `'failed'` recovery action exists on the complaint, `complaints.status` stays `'awaiting_human'` (never silently moves to `'awaiting_customer'`).
- **Schema limitation:** `database/schema.sql` has no dedicated column/status to distinguish an explicitly acknowledged/dismissed `'failed'` action from an unreviewed one without a schema change. Therefore we enforce the conservative invariant (keep `'awaiting_human'`) rather than inventing an unsafe auto-dismissal interpretation.

### C. Exact Local CORS Configuration (`backend/app/main.py`)
```python
ALLOWED_CORS_ORIGINS = ["http://localhost:5173"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_CORS_ORIGINS,
    allow_credentials=False,  # Bearer JWT in Authorization header (no cookies)
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
```
- Verified via `backend/tests/test_cors.py`: preflight and actual requests allow `http://localhost:5173` only, do not emit `*` or `access-control-allow-credentials: true`, and reject unrelated origins (`http://evil.example` -> `400`, no `access-control-allow-origin`).
- No frontend app was created (`frontend/` contains only `.gitkeep`).

---

## 4. End-to-End Workflow Results (`backend/tests/test_e2e_workflows.py`)

All 8 end-to-end workflows passed against `customer_recovery_test`:

| Workflow | Path Exercised | Result |
|---|---|---|
| **A — Automatic recovery (`wrong_item`)** | Login -> orders -> `wrong_item` -> auto `replacement` (`done`, stock `5 -> 4`) -> `awaiting_customer` -> confirm (`rating=5`) -> `resolved` + `feedback(True)` | **PASS** |
| **B — Human review (`damaged` w/ photo)** | Submit w/ PNG -> `awaiting_human` (`pending_approval`, stock `5`) -> staff login -> queue -> photo -> approve -> `done` (stock `5 -> 4`) -> `awaiting_customer` | **PASS** |
| **C — Rejected action** | Submit `damaged` w/ PNG -> staff rejects -> `rejected` (stock `5`, `0` refunds, no `action_executed`) | **PASS** |
| **D — Manual override** | Submit `damaged` w/o photo -> `awaiting_human` -> staff `refund` `500.00` override (`pending_approval`, `policy_rule_id=None`) -> approve -> `refunds(500.00, 'completed')`, `done`, `awaiting_customer` | **PASS** |
| **E — Unsuccessful recovery** | Auto `replacement` (`done`, stock `5 -> 4`) -> `awaiting_customer` -> `not_resolved` -> `reopened`, `feedback(False)`, visible in `GET /staff/cases?status=reopened`, no duplicate action | **PASS** |
| **F — Delayed delivery (`delayed`, 4+ days)** | Login -> orders -> `delayed` -> auto `coupon` (`100.00`, rule `3`) + `priority_ticket` (rule `4`), both `done`, `0` refunds, stock `5` -> `awaiting_customer` -> confirm -> `resolved` | **PASS** |
| **G — Missing item (`missing_item`, day 2)** | Login -> orders -> `missing_item` -> `awaiting_human`, `reship` (`pending_approval`, stock `5`) -> staff approve -> `done` (stock `5 -> 4`) -> `awaiting_customer` -> confirm -> `resolved` | **PASS** |
| **H — Refund delay (`refund_delay`) & safeguards** | H1: 11d pending `₹1,200` -> auto `priority_ticket` (`done`, no new refund) -> `resolved`; H2: 11d pending `₹2,500` -> `priority_ticket` (`pending_approval`); H3: failed payment on delivered order -> conflict `awaiting_human`, and manual refund override still blocked by Stage 4 executor (`failed`, `0` new refunds) | **PASS** |

---

## 5. Ollama Verification

- **Config:** `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_MODEL=qwen3.5:4b`.
- **Daemon:** started via `ollama.exe serve` (`version 0.35.1`).
- **Models found:** `['qwen3.5:4b', 'qwen2.5:1.5b-instruct', 'qwen2.5:3b']`.
- **FastAPI `GET /health` response (`200 OK`):**
  ```json
  {
    "status": "ok",
    "database": {
      "ok": true,
      "detail": "customer_recovery (PostgreSQL 18.6 on x86_64-windows)"
    },
    "ollama": {
      "ok": true,
      "model": "qwen3.5:4b",
      "think": false,
      "num_ctx": 4096,
      "detail": "model qwen3.5:4b available"
    }
  }
  ```

---

## 6. Full Test Suite & Policy Evaluation Results

### Full Test Suite (No `-k`, No Exclusions)
**Command:** `.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short`
```text
collected 201 items
======================= 201 passed in 72.81s (0:01:12) ========================
PYTEST_EXIT=0
```
- **Passed:** `201` | **Failed:** `0` | **Skipped:** `0` | **Deselected:** `0`
- Includes `backend/tests/test_smoke.py::test_ollama_model_available PASSED`.

| Test File | Passed |
|---|---|
| `backend/tests/test_action_executor.py` | 22 |
| `backend/tests/test_auth.py` | 23 |
| `backend/tests/test_confirmation_api.py` | 11 |
| `backend/tests/test_cors.py` | 4 |
| `backend/tests/test_customer_api.py` | 32 |
| `backend/tests/test_e2e_workflows.py` | 8 |
| `backend/tests/test_policy_engine.py` | 46 |
| `backend/tests/test_policy_facts_integration.py` | 13 |
| `backend/tests/test_policy_integration.py` | 22 |
| `backend/tests/test_smoke.py` | 6 |
| `backend/tests/test_staff_api.py` | 14 |
| **Total** | **201 passed** |

### Policy Evaluation
**Command:** `.\.venv\Scripts\python.exe scripts/eval_policy.py`
```text
Policy evaluation complete: 100/100 cases matched.
All 100/100 cases matched.
EVAL_EXIT=0
```

---

## 7. Database, Security & Preservation Checks

- **Demo database (`customer_recovery`):** `DEMO_DB_INTACT=True`
  - `customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`.
  - `DEMO_MODIFIED_CUSTOMER_HASHES=0`, `DEMO_MODIFIED_STAFF_HASHES=0` (`scripts/set_demo_passwords.py` not executed).
- **Test database (`customer_recovery_test`):** `TEST_DB_ALL_ZERO=True` (all 12 tables at `0` rows after teardown).
- **External gateways scan:** `EXTERNAL_INTEGRATION_HITS=0`.
- **Uploads directory:** `uploads\.gitkeep` only.
- **Protected files:** `PROTECTED_DIFF_LINES=0` (`POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*`, Day 1/2/3-Stage-1 reports unchanged).
- **Formatting:** `git diff --check` exit `0`.
- **Secrets:** Zero `.env` contents, passwords, DSNs, or JWT secrets exposed or tracked.

---

## 8. Remaining Known Limitations

1. **Failed historical payment attempts:** Any `'failed'` payment on an order continues to block simulated refunds (including staff-approved refunds) under the conservative execution rule until an explicit policy decision is made.
2. **No `recovery_action_id` on `refunds`:** Per-action refund idempotency relies on `FOR UPDATE` locking, conditional status transitions, and the same-transaction `audit_log` `refund_id` check.
3. **No explicit "failed action reviewed" flag in schema:** Because `database/schema.sql` has no column/status for acknowledging a `'failed'` action, complaints with any `'failed'` action conservatively stay `'awaiting_human'` even after another override succeeds.
4. **Simulated only:** No real payment gateway, shipping provider, email, SMS, or external commerce integrations exist.
5. **Frontend not built yet:** `frontend/` contains only `.gitkeep` (planned for Day 5); CORS is pre-configured strictly for `http://localhost:5173`.
6. **Complaint classification still dev-supplied:** `complaint_type` remains a required form field until Day 4 introduces Ollama + LangGraph classification.

---

## 9. Exact Git State & Intended Day 3 File Classification

- **Branch:** `master...origin/master [ahead 1]`
- **Staged:** *(none — `STAGED_LINES=0`)*
- **Recent commit history:**
  - `661ae1b` — `Day 3 Stage 1: Implement secure customer and staff authentication` *(local, not pushed)*
  - `fe14ced` — `Day 2 Stage 3: Complete policy evaluation and documentation` *(`origin/master`)*
  - `c351ef3` — `Day 2 Stage 2: Add PostgreSQL fact-loader integration tests`
  - `8a22223` — `Day 2 Stage 1: Implement deterministic policy decision engine`
  - `50e2610` — `Day 2 Stage 0: Secure health checks and organize backend tests`
  - `0278284` — `Update team members in README.md`
  - `fe76e0c` — `Day 1: Complete project setup and database integration`

### Intended Day 3 Commit Files (Modified + New — NOT yet staged)
**Modified tracked (3):**
- `backend/app/config.py` (`+3`)
- `backend/app/main.py` (`+14`)
- `requirements.txt` (`+1`)

**New untracked Day 3 files:**
- `backend/app/api/customer.py`
- `backend/app/api/staff.py`
- `backend/app/services/` (`__init__.py`, `uploads.py`, `complaints.py`, `recovery.py`, `action_executor.py`, `staff.py`)
- `backend/tests/test_action_executor.py`
- `backend/tests/test_confirmation_api.py`
- `backend/tests/test_cors.py`
- `backend/tests/test_customer_api.py`
- `backend/tests/test_e2e_workflows.py`
- `backend/tests/test_policy_integration.py`
- `backend/tests/test_staff_api.py`
- `docs/DAY_3_STAGE_2_COMPLETION_REPORT.md`
- `docs/DAY_3_STAGE_3_COMPLETION_REPORT.md`
- `docs/DAY_3_STAGE_4_COMPLETION_REPORT.md`
- `docs/DAY_3_STAGE_5_COMPLETION_REPORT.md`
- `docs/DAY_3_STAGE_6_COMPLETION_REPORT.md`
- `docs/DAY_3_COMPLETION_REPORT.md`

### Excluded Root Backup Items (MUST Remain Untracked — Never Stage/Commit)
- `fix_status.sql`
- `generate_data.py`
- `generated_data/`
- `schema.sql`

### Unexpected / Sensitive Files
- **None.** `.env` and `.venv/` remain ignored and untracked.
