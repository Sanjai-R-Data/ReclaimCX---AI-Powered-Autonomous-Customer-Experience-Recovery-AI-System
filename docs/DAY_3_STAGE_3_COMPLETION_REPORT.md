# Day 3 Stage 3 Completion Report
## ReclaimCX — Deterministic Policy Integration

**Project:** ReclaimCX — Autonomous Customer Experience Recovery
**Branch:** `master` (HEAD `661ae1b`, `[ahead 1]` of `origin/master`; Stages 2 and 3 **uncommitted**)
**Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)

---

## 1. Summary

Stage 3 integrated customer complaint submission (`POST /customer/complaints`) with the existing pure deterministic policy engine (`backend/app/policy/engine.decide`) and read-only PostgreSQL fact loader (`backend/app/policy/facts.load_facts`), without modifying any policy code, schema, seed data, or evaluation labels, and without calling Ollama, LangGraph, or executing recovery actions.

Implemented workflow:

`Validate -> Lock -> Load facts -> Decide -> Persist decision -> Audit`

All steps after input validation and optional photo storage execute inside a single atomic PostgreSQL transaction owned by `POST /customer/complaints` via `get_db()`.

---

## 2. Files Created & Modified

### Created in Stage 3
- `backend/app/services/recovery.py` — row locking (`lock_order_and_item`), live item duplicate guard (`check_live_item_duplicates`), deterministic evaluation & persistence coordinator (`evaluate_and_persist_complaint`), and parameterized `JSONB` `audit_log` writer.
- `backend/tests/test_policy_integration.py` — 14 PostgreSQL integration tests against `customer_recovery_test` (including real two-thread concurrent submission locking).
- `docs/DAY_3_STAGE_3_COMPLETION_REPORT.md` — this report.

### Modified in Stage 3
- `backend/app/api/customer.py` — inside the existing atomic `try` block, calls `lock_order_and_item()` -> `create_complaint()` -> `evaluate_and_persist_complaint()` before `conn.commit()`; rolls back and removes any uploaded photo on any failure.
- `backend/tests/test_customer_api.py` — updated the single status assertion in `test_submit_valid_complaint_without_photo` (`"open"` -> `"awaiting_human"`), because the Stage 2 fixture already seeds a live complaint on item `920001` and no payment row on order `920001`.

### Unchanged / Protected
- `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*` (`__init__.py`, `models.py`, `engine.py`, `facts.py`), `.env`, `docs/DAY_1_COMPLETION_REPORT.md`, `docs/DAY_2_COMPLETION_REPORT.md`, `docs/DAY_3_STAGE_1_COMPLETION_REPORT.md`, and the 4 preserved untracked backup items (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`).

*(Uncommitted Stage 2 files also remain in the working tree: `requirements.txt`, `backend/app/config.py`, `backend/app/main.py`, `backend/app/services/__init__.py`, `backend/app/services/uploads.py`, `backend/app/services/complaints.py`, `docs/DAY_3_STAGE_2_COMPLETION_REPORT.md`.)*

---

## 3. Architecture & Transaction Boundaries

1. **Validate & pre-check ownership (before disk write or row locks):**
   - `require_customer` authenticates JWT and derives `user.id`.
   - Rejects client-supplied `customer_id` (`422`), blank/oversized `message` (`422`), invalid `complaint_type` (`422`).
   - `verify_customer_order_and_item()` confirms ownership before any photo is written to disk.
2. **Optional photo validation & private storage:**
   - Existing Pillow two-pass validator stores valid JPEG/PNG/WebP under a UUID filename (`uploads/complaints/<uuid>.<ext>`).
3. **Single atomic transaction (`conn` from `get_db()`, `autocommit=False`):**
   - `lock_order_and_item()` acquires `SELECT ... FOR UPDATE` locks (order first, then optional order item) and re-verifies ownership under lock.
   - `create_complaint()` inserts the complaint row with initial `status='open'` and UTC business date from `settings.app_today`.
   - `evaluate_and_persist_complaint()` runs inside the same connection (never commits or closes `conn`):
     1. Writes `audit_log` step `complaint_submitted`.
     2. Checks `check_live_item_duplicates()` under the held locks.
     3. Calls unchanged `load_facts(conn, ...)` on the same locked connection.
     4. Writes `audit_log` step `policy_facts_loaded`.
     5. Calls unchanged pure `decide(facts)`.
     6. Persists complaint status update and `recovery_actions` rows (or `0` rows when blocked or no action proposed).
     7. Writes `audit_log` steps `policy_decided` and `recovery_actions_persisted`.
   - `conn.commit()` commits complaint, status, recovery actions, and audit log atomically.
4. **Failure handling:**
   - On `ValidationServiceError`, `OwnershipError`, `psycopg.Error`, or any unexpected exception: `conn.rollback()` reverts complaint, status update, recovery actions, and audit rows, and `remove_stored_photo()` deletes the uploaded photo.

---

## 4. Lock Strategy & Duplicate Protection

- **Consistent lock ordering:** `lock_order_and_item()` always locks `orders` before `order_items` (`FOR UPDATE`), preventing deadlocks between concurrent submissions targeting the same order/item.
- **Same-item live complaint guard:** Queries other complaints (`id <> new_complaint_id`) on the same `(order_id, order_item_id)` with `status IN ('open', 'awaiting_human', 'awaiting_customer', 'reopened')`.
- **Same-item live recovery-action guard:** Queries `recovery_actions` joined to `complaints` (`c.id <> new_complaint_id`) on the same `(order_id, order_item_id)` with `ra.action_type IN ('refund', 'replacement', 'reship')` and `ra.status IN ('pending_approval', 'approved', 'done')`.
  - `'rejected'` and `'failed'` actions do **not** block a subsequent complaint from normal evaluation.
- **Escalation rule:** If either guard matches, the new complaint is routed to `status='awaiting_human'` with **zero** new `recovery_actions` inserted. No complaint is ever automatically rejected.

---

## 5. Decision Persistence & Audit Trail

### Status Mapping (No Execution in Stage 3)

| Case | `complaints.status` | `recovery_actions.status` | Actions Inserted |
|---|---|---|---|
| Duplicate live complaint or live `refund`/`replacement`/`reship` on item | `awaiting_human` | *(none)* | `0` |
| `decision.needs_human == True`, actions proposed (e.g., `damaged` w/ photo, `missing_item`, refund `> ₹2,000`, 3rd refund) | `awaiting_human` | `pending_approval` | `len(decision.actions)` |
| `decision.needs_human == True`, no actions (e.g., ineligible, unclear, conflict, missing, invalid) | `awaiting_human` | *(none)* | `0` |
| `decision.needs_human == False` (`AUTO_ELIGIBLE`) | `open` *(pending Stage 4 execution)* | `approved` *(policy-approved, awaiting Stage 4 execution)* | `len(decision.actions)` |

*Note: `recovery_actions.status='approved'` is covered by the existing `one_live_action` partial unique index and accurately reflects that Stage 3 has not yet executed actions (Stage 4 will execute them, mark them `'done'`/`'failed'`, and transition the complaint to `'awaiting_customer'`).*

### `audit_log` Steps (Parameterized `JSONB`, No Secrets or `photo_path`)
1. `complaint_submitted` — `order_id`, `order_item_id`, `complaint_type`, `has_photo`, `complaint_date`.
2. `policy_facts_loaded` — factual snapshot from `ComplaintFacts` + `duplicate_live_complaint_ids` and `duplicate_live_item_action_types`.
3. `policy_decided` — `outcome`, `needs_human`, `policy_needs_human`, `reason`, `policy_reason`, `proposed_actions`, `skipped_duplicates`, `blocked_by_duplicate_guard`, `final_complaint_status`.
4. `recovery_actions_persisted` — `persisted_count` and list of persisted action IDs, types, amounts, `policy_rule_id`, and statuses.

---

## 6. Test Results

### Stage 3 Integration Tests (`.\.venv\Scripts\python.exe -m pytest backend/tests/test_policy_integration.py -v --tb=short`)
```text
collected 14 items
============================= 14 passed in 9.44s ==============================
STAGE3_EXIT=0
```
Covered cases:
- Eligible auto `wrong_item` -> `replacement` (`policy_rule_id=7`, `status='approved'`), `complaints.status='open'`, 4 `audit_log` steps, no `photo_path` leakage.
- Eligible auto `delayed` (4 days late, `order_item_id=None`) -> `coupon` (`100.00`, rule `3`) + `priority_ticket` (rule `4`), both `'approved'`.
- `damaged` with valid PNG photo -> `replacement` (`policy_rule_id=5`, `status='pending_approval'`), `complaints.status='awaiting_human'`.
- Ineligible `damaged` without photo -> `complaints.status='awaiting_human'`, `0` actions, `outcome='ineligible'`.
- Existing live complaint for same item -> second complaint routed to `awaiting_human`, `0` new actions, `blocked_by_duplicate_guard=True`.
- Existing `refund`/`replacement`/`reship` on a **resolved** prior complaint (`5` parametrized cases): `pending_approval`, `approved`, `done` block duplicates; `rejected` and `failed` permit re-evaluation.
- Two real concurrent threads synchronized with `threading.Barrier(2)` on the same eligible item -> both return `201`, statuses `['awaiting_human', 'open']`, exactly `1` live item recovery action in PostgreSQL.
- Same-connection verification: `lock_order_and_item`, `load_facts`, and all `4` `_write_audit_log` calls share the exact same `psycopg.Connection` instance.
- Simulated `psycopg.OperationalError` during final `audit_log` write with a valid uploaded PNG -> HTTP `500`, `complaints`/`recovery_actions`/`audit_log` all rolled back to `0`, uploaded photo deleted.
- Cross-customer order (`404`) and mismatched item (`404`) leave `0` DB rows and `0` uploaded files.

### Full Regression Suite (`.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short -k "not test_ollama_model_available"`)
```text
collected 134 items / 1 deselected / 133 selected
===================== 133 passed, 1 deselected in 28.05s ======================
REGRESSION_EXIT=0
```
- `23` auth tests passed (`test_auth.py`)
- `32` customer API & Pillow upload security tests passed (`test_customer_api.py`)
- `46` policy engine unit tests passed (`test_policy_engine.py`)
- `13` policy fact-loader PostgreSQL integration tests passed (`test_policy_facts_integration.py`)
- `14` Stage 3 policy integration tests passed (`test_policy_integration.py`)
- `5` smoke tests passed (`test_smoke.py`; `test_ollama_model_available` deselected while Ollama is stopped)
- **0 failures, 0 skips.**

### Policy Evaluation (`.\.venv\Scripts\python.exe scripts/eval_policy.py`)
```text
Policy evaluation complete: 100/100 cases matched.
All 100/100 cases matched.
EVAL_EXIT=0
```

---

## 7. Database & Protected-File Verification

- **`customer_recovery` (demo):** `DEMO_DB_INTACT=True` — `customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`.
- **Demo password hashes:** `DEMO_MODIFIED_CUSTOMER_HASHES=0`, `DEMO_MODIFIED_STAFF_HASHES=0`.
- **`customer_recovery_test` (test):** `TEST_DB_ALL_ZERO=True` — all 12 tables at `0` rows after teardown.
- **`uploads/`:** contains only `uploads\.gitkeep`.
- **Protected files:** `PROTECTED_DIFF_LINES=0`, `git diff --check` exit `0`.

---

## 8. Remaining Work (Stage 4+)

- **Stage 4:** Simulated recovery-action execution (`apology`, `priority_ticket`, `coupon`, `refund`, `replacement`, `reship`) transitioning policy-`'approved'` actions to `'done'`/`'failed'` and updating `complaints.status` to `'awaiting_customer'`.
- **Stage 5:** Staff review, approve/reject/override endpoints, and private authenticated photo-viewing endpoint.
- **Stage 6:** Customer verification/feedback endpoint (`resolved` / `reopened`).
- **Stage 7:** CORS middleware, security review, final Day 3 report.
- **Note on order-level duplicates:** `check_live_item_duplicates()` guards same-item complaints and same-item `refund`/`replacement`/`reship` actions (when `order_item_id IS NOT NULL`). Order-level duplicate `coupon`/`priority_ticket` deduplication across separate complaints with `order_item_id IS NULL` is not restricted by this item-level guard (for example, `delayed` and `refund_delay` are both valid order-level complaints on the same order).
- **Note on API response schema:** `ComplaintResponse` preserves its exact Stage 2 fields (returning the updated `status`). Surfacing persisted action summaries to the frontend can be added cleanly in Stage 4/5 without breaking Stage 2 clients.
