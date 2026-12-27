# Day 3 Stage 4 Completion Report
## ReclaimCX — Simulated Recovery Action Execution

**Project:** ReclaimCX — Autonomous Customer Experience Recovery
**Branch:** `master` (HEAD `661ae1b`, `[ahead 1]` of `origin/master`; Stages 2–4 **uncommitted**)
**Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)

---

## 1. Summary

Stage 4 implemented the reusable, safe, idempotent simulated execution layer for deterministic recovery actions (`backend/app/services/action_executor.py`) and integrated it into Stage 3's automatic policy-approved workflow inside the same PostgreSQL transaction.

- Only actions with `status='approved'` can be executed.
- Actions with `status='pending_approval'`, `'rejected'`, `'done'`, or `'failed'` are strictly refused (`ActionExecutionError`) with zero side effects.
- Complaints are **never** marked `'resolved'` by execution; successful automatic execution transitions the complaint to `'awaiting_customer'` (customer verification belongs to Stage 6).
- No staff endpoints (Stage 5), Ollama calls, LangGraph, React UI, real payment gateways, or shipping integrations were added.

---

## 2. Files Created & Modified

### Created in Stage 4
- `backend/app/services/action_executor.py` — reusable simulated executor (`execute_recovery_action`, `ExecutionResult`, `ActionExecutionError`).
- `backend/tests/test_action_executor.py` — 17 focused integration tests against `customer_recovery_test`.
- `docs/DAY_3_STAGE_4_COMPLETION_REPORT.md` — this report.

### Modified in Stage 4
- `backend/app/services/recovery.py` — after writing `policy_decided` and `recovery_actions_persisted` audit steps, executes policy-`'approved'` actions via `execute_recovery_action()` inside the same caller-owned transaction; routes complaint to `'awaiting_customer'` if all succeed or `'awaiting_human'` if any fails a business precondition.
- `backend/tests/test_policy_integration.py` — updated assertions to reflect Stage 4 execution (`'awaiting_customer'`, `'done'`, stock decremented from `10` to `9`, chronological `action_executed` audit entries).

### Protected Files Untouched
- `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*`, `.env`, previous completion reports, and the 4 preserved untracked backups (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`).

---

## 3. Execution Behavior by Action Type (Simulated Only)

| Action Type | Preconditions Checked | Simulated Effect | Failure Handling |
|---|---|---|---|
| `refund` | Positive finite `Decimal` amount; no prior `audit_log` `action_executed` with `refund_id` for same `action_id`; exactly 1 `'paid'` payment and no `'failed'` payment on the order; `amount <= payment.amount` | Locks order `payments` `FOR UPDATE`, inserts `refunds(payment_id, amount, status='completed', requested_at, completed_at)`, transitions action `'approved' -> 'done'`, audits `action_executed` with `refund_id` and `payment_id` | Marks action `'failed'` + audits `action_execution_failed`; no refund row inserted |
| `replacement` | `order_item_id` present and belongs to `order_id`; positive quantity; product exists; sufficient stock | Locks `products` `FOR UPDATE`, runs conditional `UPDATE products SET stock = stock - qty WHERE id = %s AND stock >= %s RETURNING stock`, transitions action `'approved' -> 'done'`, audits `action_executed` with `product_id`, `quantity_deducted`, `remaining_stock` | Marks action `'failed'` + audits `action_execution_failed`; stock untouched |
| `reship` | Same inventory locking & stock preconditions as `replacement` | Same conditional stock decrement as `replacement`, transitions action `'approved' -> 'done'`, audits `action_executed` | Same safe failure behavior |
| `coupon` | Positive finite `Decimal` amount | Record-only simulated execution: transitions action `'approved' -> 'done'`, audits `action_executed` with `amount` | Marks action `'failed'` if amount missing/invalid |
| `apology` | Valid `'approved'` state | Record-only simulated execution: transitions action `'approved' -> 'done'`, audits `action_executed` | Raises `ActionExecutionError` if not `'approved'` |
| `priority_ticket` | Valid `'approved'` state | Record-only simulated execution: transitions action `'approved' -> 'done'`, audits `action_executed` | Raises `ActionExecutionError` if not `'approved'` |

---

## 4. Transaction Boundaries, Idempotency & Concurrency

- **Caller-owned transaction:** `execute_recovery_action()` never calls `commit()` or `close()`. All simulated effects, action status updates, and `audit_log` entries commit or roll back atomically with the caller.
- **Canonical lock order (shared with Stage 3):**
  `orders` (`FOR UPDATE`) -> `order_items` (`FOR UPDATE`, if present) -> `recovery_actions` (`FOR UPDATE`) -> `payments` (`FOR UPDATE`, ordered by `id ASC`, refund only) / `products` (`FOR UPDATE`, replacement/reship only).
- **Conditional status transition:** Every status change uses `UPDATE recovery_actions SET status = %s WHERE id = %s AND status = 'approved' RETURNING id`.
- **Two-layer duplicate refund guard:**
  1. Row-locked `status == 'approved'` check prevents concurrent/repeat execution.
  2. `audit_log` check (`step='action_executed'`, `details->>'action_id' = str(action_id)`, `details ? 'refund_id'`) blocks inserting a second `refunds` row even if action status were manually reset.
- **Error separation:**
  - *State/eligibility errors* (`missing`, `pending_approval`, `rejected`, `done`, `failed`, ownership mismatch) -> raise `ActionExecutionError` with zero DB mutation.
  - *Business precondition failures* (insufficient stock, missing/conflicting payment, excessive refund amount, duplicate refund detected) -> mark action `'failed'`, write `action_execution_failed`, return `ExecutionResult(status='failed', executed=False)`.
  - *Database/infrastructure failures* (`psycopg.Error`, unexpected exceptions) -> propagate unmodified so caller rolls back the entire transaction atomically.

---

## 5. Human-Approval Boundary & Complaint Status Transitions

| Scenario | `recovery_actions.status` | Executed? | `complaints.status` |
|---|---|---|---|
| Duplicate live complaint/action on item | *(none inserted)* | No | `awaiting_human` |
| Policy requires human approval (`damaged`, `missing_item`, refund `> ₹2,000`, 3rd refund) | `pending_approval` | **No** | `awaiting_human` |
| Policy auto-approved, all actions succeed | `approved -> done` | Yes (simulated) | `awaiting_customer` *(never `'resolved'`)* |
| Policy auto-approved, any action fails business precondition | `approved -> failed` | Stopped safely | `awaiting_human` |

### Chronological `audit_log` Sequence (Automatic Execution)
1. `complaint_submitted`
2. `policy_facts_loaded`
3. `policy_decided`
4. `recovery_actions_persisted`
5. `action_executed` *(or `action_execution_failed`)* — one per executed action

---

## 6. Test Results

### Focused Stage 4 Tests (`.\.venv\Scripts\python.exe -m pytest backend/tests/test_action_executor.py -v --tb=short`)
```text
collected 17 items
============================= 17 passed in 11.64s =============================
STAGE4_EXIT=0
```
Covers all required cases:
1. Approved `refund` creates `refunds` row (`status='completed'`) and `action_executed` audit.
2. Approved `replacement` decrements `products.stock` once.
3. Approved `reship` decrements `products.stock` once.
4–6. `coupon`, `apology`, `priority_ticket` execute as recorded simulated actions with audits.
7–10. `pending_approval`, `rejected`, `done`, `failed` all raise `ActionExecutionError` with zero side effects.
11. Duplicate `refund` prevented both by `status='done'` and by `audit_log` `refund_id` guard.
12. Insufficient inventory marks action `'failed'`, writes `action_execution_failed`, never makes stock negative.
13. Real two-thread concurrent execution (`threading.Barrier(2)`) cannot double-decrement stock (`['blocked', 'ok:done']`, stock `5 -> 3`).
14. Real two-thread concurrent execution (`threading.Barrier(2)`) cannot create duplicate refunds (`['blocked', 'ok:done']`, `refunds` count `1`).
15. Simulated audit DB failure rolls back refund row, action status (`'approved'`), and audit log.
16–17. Stage 3 + Stage 4 integration: auto out-of-stock `wrong_item` refund executes and moves complaint to `'awaiting_customer'` (never `'resolved'`); human-approval `damaged` with photo remains `'pending_approval'` with `0` refunds and `0` `action_executed` logs.

*(During the first Stage 4 test run, both concurrency tests hit `BrokenBarrierError` solely due to a test bug calling `pool.submit(worker).result()` sequentially instead of submitting both futures before `.result()`. Fixed and re-verified cleanly above.)*

### Full Regression Suite (`.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short -k "not test_ollama_model_available"`)
```text
collected 151 items / 1 deselected / 150 selected
===================== 150 passed, 1 deselected in 38.58s ======================
REGRESSION_EXIT=0
```
- `17` action executor tests passed (`test_action_executor.py`)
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

## 7. Database, Uploads & Protected-File Preservation

- **`customer_recovery` (demo):** `DEMO_DB_INTACT=True` — `customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`.
- **Demo password hashes:** `DEMO_MODIFIED_CUSTOMER_HASHES=0`, `DEMO_MODIFIED_STAFF_HASHES=0`.
- **`customer_recovery_test` (test):** `TEST_DB_ALL_ZERO=True` — all 12 tables at `0` rows after teardown.
- **`uploads/`:** contains only `uploads\.gitkeep`.
- **Protected files:** `PROTECTED_DIFF_LINES=0`, `git diff --check` exit `0`.

---

## 8. Known Limitations

- `refunds` has no `recovery_action_id` column in `database/schema.sql`, so per-action refund idempotency relies on the `recovery_actions` `FOR UPDATE` status gate plus the `audit_log` `details->>'action_id'` + `refund_id` check (no schema change made).
- `execute_recovery_action()` executes simulated DB state changes only; no external payment gateway, coupon ledger, email, or shipping API exists.
- `audit_log` writes `policy_decided.initial_complaint_status` (`'open'`) before execution completes; final post-execution status is stored on `complaints.status` (`'awaiting_customer'` or `'awaiting_human'`) and reflected in `action_executed` / `action_execution_failed` events.

---

## 9. Stage 5 Integration Instructions (Staff Approval)

1. Staff approve endpoint (`POST /staff/cases/{complaint_id}/actions/{action_id}/approve`):
   - Lock `orders` -> `order_items` -> `recovery_actions` (`FOR UPDATE`), verify action belongs to `complaint_id` and is `'pending_approval'`, revalidate current facts, transition `'pending_approval' -> 'approved'` setting `reviewed_by = staff.id`, and record staff approval in `audit_log`.
   - Call `execute_recovery_action(conn, action_id=action_id)` inside the same transaction.
   - Update `complaints.status` to `'awaiting_customer'` if execution succeeds (`'done'`), or leave `'awaiting_human'` if execution returns `'failed'`.
   - Commit once at the route boundary; roll back on any DB error.
2. Staff reject endpoint transitions `'pending_approval' -> 'rejected'` (never calls `execute_recovery_action()`).
