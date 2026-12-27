# Day 3 Stage 5 Completion Report
## ReclaimCX — Staff Management & Human Review

**Project:** ReclaimCX — Autonomous Customer Experience Recovery
**Branch:** `master` (HEAD `661ae1b`, `[ahead 1]` of `origin/master`; Stages 2–5 **uncommitted**)
**Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)

---

## 1. Summary

Stage 5 implemented the staff-facing case queue, secure private photo retrieval, action approval/rejection with explicit audit trails, and manual override creation (`pending_approval` only). All approval execution delegates exclusively to the existing Stage 4 `execute_recovery_action()` service inside the same PostgreSQL transaction—zero refund or inventory logic was duplicated.

**Active OpenAPI routes verified (11 total):**
- `GET /health`
- `POST /auth/customer/login`
- `POST /auth/staff/login`
- `GET /auth/me`
- `GET /customer/orders`
- `GET /customer/complaints`
- `POST /customer/complaints`
- `GET /staff/cases`
- `GET /staff/cases/{complaint_id}/photo`
- `POST /staff/cases/{complaint_id}/actions/{action_id}/approve`
- `POST /staff/cases/{complaint_id}/actions/{action_id}/reject`
- `POST /staff/cases/{complaint_id}/override`

*(Count: 11 distinct paths total — `/health`, 3 `/auth/*`, 2 `/customer/*`, 5 `/staff/*`, with `GET` + `POST` on `/customer/complaints`.)*

---

## 2. Files Created & Modified

### Created in Stage 5
- `backend/app/services/staff.py` — parameterized staff case queue listing, safe photo loading with anti-traversal/symlink checks, locked approval/rejection workflows delegating to Stage 4 `execute_recovery_action()`, and manual override creation (`status='pending_approval'`, `policy_rule_id=None`).
- `backend/app/api/staff.py` — 5 staff endpoints gated by `require_staff`, Pydantic request/response schemas, atomic `conn.commit()`/`conn.rollback()`.
- `backend/tests/test_staff_api.py` — 13 focused integration tests against `customer_recovery_test` and isolated `tmp_path` uploads.
- `docs/DAY_3_STAGE_5_COMPLETION_REPORT.md` — this report.

### Modified in Stage 5
- `backend/app/main.py` — registered `staff_router`.

### Protected Files Untouched
- `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*`, `.env`, previous completion reports, and the 4 preserved untracked backup items (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`).

---

## 3. Endpoint Behavior & Authorization

All 5 endpoints require `Authorization: Bearer <STAFF_JWT>` via `require_staff` (`401` unauthenticated, `403` customer role).

1. **`GET /staff/cases`**
   - Optional filters: `status` (`open|awaiting_human|awaiting_customer|resolved|reopened`), `complaint_type` (`delayed|damaged|missing_item|wrong_item|refund_delay|unclear`); invalid values return `422`.
   - Pagination: `limit` (`1..100`, default `20`), `offset` (`>= 0`, default `0`), returning `{total, limit, offset, items}`.
   - Stable ordering: `ORDER BY c.created_at DESC, c.id DESC`; nested actions ordered by `id ASC`.
   - Exposes customer (`id`, `name`, `email`), order, optional item/product (including `product_stock`), and recovery actions. Never exposes `password_hash`, `photo_path`, or secrets.

2. **`GET /staff/cases/{complaint_id}/photo`**
   - Verifies complaint exists and has `photo_path` (`404` if missing).
   - Enforces exact `"complaints/<filename>"` structure; rejects null bytes, backslashes, `..`, symlinks, unsupported extensions, and any resolved path failing `candidate.relative_to(upload_dir)`.
   - Returns raw bytes with verified image media type (`image/jpeg`, `image/png`, `image/webp`) and `X-Content-Type-Options: nosniff`. Never exposes filesystem paths.

3. **`POST /staff/cases/{complaint_id}/actions/{action_id}/approve`**
   - Requires non-blank `reason` (`3..1000` chars after strip; else `422`).
   - Validates `action_id` belongs to `complaint_id` (`404` if mismatched/missing).
   - Requires `status == 'pending_approval'` under row lock (`409` otherwise).
   - Transitions `'pending_approval' -> 'approved'`, sets `reviewed_by = staff.id`, writes `staff_action_approved` audit event (with `staff_id`, `staff_email`, `reason`, `approved_at`).
   - Invokes Stage 4 `execute_recovery_action(conn, action_id=action_id, executed_at=ts)` inside the same transaction.
   - Moves complaint to `'awaiting_customer'` only when execution succeeds (`'done'`) and no other actions remain `'pending_approval'`; keeps `'awaiting_human'` on execution failure or remaining pending actions. Never marks `'resolved'` (Stage 6).

4. **`POST /staff/cases/{complaint_id}/actions/{action_id}/reject`**
   - Requires non-blank `reason` (`3..1000` chars; else `422`).
   - Validates complaint/action association (`404`) and `status == 'pending_approval'` (`409`).
   - Transitions `'pending_approval' -> 'rejected'`, sets `reviewed_by = staff.id`, writes `staff_action_rejected` audit event. Never executes the action.

5. **`POST /staff/cases/{complaint_id}/override`** (`201 Created`)
   - Requires valid `action_type` (`apology|priority_ticket|coupon|refund|replacement|reship`), schema-valid `amount` (positive finite `Decimal` with `<= 2` decimal places required for `refund`/`coupon`; `null` required for others), non-null `order_item_id` for `replacement`/`reship`, and meaningful `reason` (`3..1000` chars).
   - Eligible complaint statuses: `'awaiting_human'` or `'reopened'` (`409` otherwise).
   - Respects `one_live_action` partial unique index (pre-check + savepoint catching `UniqueViolation` -> `409`).
   - Inserts `recovery_actions` with `policy_rule_id=NULL`, `status='pending_approval'`, `reviewed_by=staff.id`. Never executes immediately and never alters prior policy decisions or audit records.
   - Writes separate `staff_override_created` audit entry.

---

## 4. Transaction & Locking Design

- All service functions operate on the caller-owned `psycopg.Connection` (`autocommit=False`) and never call `commit()` or `close()`.
- Consistent canonical lock order shared with Stages 3 and 4:
  `orders` (`FOR UPDATE`) -> `order_items` (`FOR UPDATE`, if present) -> `recovery_actions` (`FOR UPDATE`) -> `payments` / `products` (inside `execute_recovery_action`).
- Conditional status updates (`WHERE id = %s AND complaint_id = %s AND status = 'pending_approval'`) guarantee only one concurrent approve/reject operation can win.
- On `psycopg.Error` or unexpected exceptions, the route calls `conn.rollback()` so action status, `reviewed_by`, execution effects, and `audit_log` entries revert atomically.
- On Stage 4 business precondition failures (e.g., cumulative refund exceeded, failed payment, insufficient stock), `execute_recovery_action()` records `status='failed'` and `action_execution_failed` and leaves the complaint in `'awaiting_human'`.

---

## 5. How Approval & Overrides Respect Existing Safeguards

- **Approval uses Stage 4 directly:** `approve_recovery_action()` calls `execute_recovery_action(conn, action_id=action_id, executed_at=ts)` with zero duplicated refund or stock logic. Cumulative refund validation (`COALESCE(SUM(amount), 0)` for `'pending'`/`'completed'` refunds under `payments` `FOR UPDATE`) and the failed-payment eligibility rule remain fully enforced.
- **Overrides stay pending:** `create_manual_override()` only inserts `status='pending_approval'` with `policy_rule_id=None`. Executing an override requires a subsequent explicit `approve` call that goes through the exact same locked executor and preconditions.

---

## 6. Test Results

**Focused Stage 5 tests** (`.\.venv\Scripts\python.exe -m pytest backend/tests/test_staff_api.py -v --tb=short`)
```text
collected 13 items
============================= 13 passed in 10.23s =============================
STAGE5_EXIT=0
```
Covered scenarios:
- `test_unauthenticated_and_customer_denied_all_staff_endpoints` (`401` and `403` on all 5 endpoints)
- `test_staff_queue_filtering_pagination_and_no_sensitive_fields` (status/type filter, `limit`/`offset`/`total`, invalid filter `422`, zero `password_hash`/`photo_path` leakage)
- `test_staff_photo_access_valid_missing_and_traversal_blocked` (valid PNG + `nosniff`, missing photo/complaint `404`, `..` / `\` / absolute path traversal `404` without path leakage)
- `test_approve_validates_complaint_action_association` (`404` on cross-complaint `action_id`)
- `test_approve_replacement_executes_via_stage4_executor_and_audits` (stock `4 -> 3`, action `'done'`, complaint `'awaiting_customer'`, `staff_action_approved` + `action_executed` audit entries with `staff_id`, `staff_email`, `reason`)
- `test_approve_refund_respects_cumulative_refund_guard` (existing `400.00` completed refund on `500.00` payment causes approved `500.00` refund to fail safely with `1` refund row and complaint `'awaiting_human'`)
- `test_reject_action_never_executes_and_audits` (`'rejected'`, `0` refunds, `staff_action_rejected` audit)
- `test_approve_reject_override_require_meaningful_reason` (`""`, `"   "`, `"ok"` -> `422`)
- `test_override_creates_pending_action_never_executes_and_enforces_rules` (`201`, `'pending_approval'`, `policy_rule_id=None`, duplicate `409`, resolved complaint `409`, invalid params `422`, `staff_override_created` audit)
- `test_double_and_concurrent_approve_reject_blocked` (sequential `409`s + concurrent `approve` vs `reject` with `threading.Barrier(2)` -> `[200, 409]`)
- `test_approve_failure_rolls_back_status_and_audit` (simulated `OperationalError` -> `500`, action remains `'pending_approval'`, `reviewed_by=None`, stock untouched, `0` audit rows)

---

## 7. Preservation & Git Check

- **`customer_recovery` (demo):** `DEMO_DB_INTACT=True`, `DEMO_MODIFIED_CUSTOMER_HASHES=0`, `DEMO_MODIFIED_STAFF_HASHES=0`.
- **`customer_recovery_test` (test):** `TEST_DB_ALL_ZERO=True` (all 12 tables at `0` rows).
- **`uploads/`:** contains only `uploads\.gitkeep`.
- **Protected files:** `PROTECTED_DIFF_LINES=0`, `git diff --check` exit `0`.
- **Git:** `master...origin/master [ahead 1]`; nothing staged, committed, or pushed; all 4 untracked backups preserved.

---

## 8. Known Limitations

- Failed-payment eligibility rule remains strict (any failed payment on the order blocks simulated refund execution until an explicit policy decision is made).
- `GET /staff/cases` filters by `status` and `complaint_type` with pagination; search/date-range filters and CORS middleware are deferred (Stage 7 / frontend).
- Customer verification / feedback (`resolved` / `reopened`) is deferred to Stage 6.
