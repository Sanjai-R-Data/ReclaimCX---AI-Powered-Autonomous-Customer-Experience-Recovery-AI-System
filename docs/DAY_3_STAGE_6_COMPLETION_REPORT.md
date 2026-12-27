# Day 3 Stage 6 Completion Report
## ReclaimCX — Customer Verification & Resolution

**Project:** ReclaimCX — Autonomous Customer Experience Recovery
**Branch:** `master` (HEAD `661ae1b`, `[ahead 1]` of `origin/master`; Stages 2–6 **uncommitted**)
**Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)

---

## 1. Summary

Stage 6 implemented the explicit customer verification endpoint (`POST /customer/complaints/{complaint_id}/confirmation`). Only explicit customer confirmation transitions a complaint to `'resolved'`; reporting the issue unresolved transitions it to `'reopened'` and makes it available in the staff review queue without executing any automatic recovery action.

**Active OpenAPI paths verified (12 distinct paths):**
- `/health`
- `/auth/customer/login`
- `/auth/staff/login`
- `/auth/me`
- `/customer/orders`
- `/customer/complaints` (`GET`, `POST`)
- `/customer/complaints/{complaint_id}/confirmation` (`POST`)
- `/staff/cases`
- `/staff/cases/{complaint_id}/photo`
- `/staff/cases/{complaint_id}/actions/{action_id}/approve`
- `/staff/cases/{complaint_id}/actions/{action_id}/reject`
- `/staff/cases/{complaint_id}/override`

---

## 2. Files Created & Modified

### Created in Stage 6
- `backend/tests/test_confirmation_api.py` — 11 focused integration tests against `customer_recovery_test`.
- `docs/DAY_3_STAGE_6_COMPLETION_REPORT.md` — this report.

### Modified in Stage 6
- `backend/app/services/complaints.py` — added `ALLOWED_CONFIRMATION_OUTCOMES`, `ConflictServiceError`, `_write_confirmation_audit()`, and `confirm_complaint_resolution()`.
- `backend/app/api/customer.py` — added `ComplaintConfirmationRequest` (`extra="forbid"`), `ComplaintConfirmationResponse`, and `POST /customer/complaints/{complaint_id}/confirmation`.

### Protected Files Untouched
- `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*`, `.env`, previous completion reports, and the 4 preserved untracked backup items (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`). Stage 5 staff code was not modified.

---

## 3. Endpoint Contract & Authentication

**`POST /customer/complaints/{complaint_id}/confirmation`**
- Auth: `require_customer` (`401` unauthenticated, `403` staff token).
- Request body (`extra="forbid"` rejects client-supplied `customer_id` or unknown keys with `422`):
  ```json
  {
    "outcome": "confirmed",
    "rating": 5,
    "comment": "Replacement lamp works great!"
  }
  ```
  - `outcome`: `"confirmed"` or `"not_resolved"` (else `422`).
  - `rating`: optional integer `1..5` (matches `feedback.rating CHECK`).
  - `comment`: optional for `"confirmed"` (max `1000` chars); **required** (`>= 3` chars after strip) for `"not_resolved"`.
- Response (`200 OK`):
  ```json
  {
    "complaint_id": 960001,
    "status": "resolved",
    "outcome": "confirmed",
    "message": "Thank you for confirming. Your complaint has been marked resolved.",
    "feedback_id": 1,
    "confirmed_at": "2026-12-01T09:15:00Z"
  }
  ```
- Error statuses: `401` (unauthenticated), `403` (staff role), `404` (missing complaint or owned by another customer), `409` (complaint not in `'awaiting_customer'` or concurrent confirmation lost the race), `422` (invalid outcome/rating/comment or extra fields such as `customer_id`), `500` (generic safe DB error).

---

## 4. Ownership, Eligibility & Behavior

- **Ownership:** Customer identity comes strictly from the verified JWT. Both missing complaints and another customer's complaints return the identical `404 "Complaint not found."` response.
- **Eligibility:** Only complaints in `'awaiting_customer'` status may be confirmed (`409` for `'open'`, `'awaiting_human'`, `'resolved'`, `'reopened'`).
- **On `outcome = "confirmed"`:**
  - Transitions `complaints.status` `'awaiting_customer' -> 'resolved'`.
  - Inserts `feedback(complaint_id, resolved=TRUE, rating, comment, created_at)`.
  - Writes `audit_log` step `'customer_confirmed_resolution'`.
- **On `outcome = "not_resolved"`:**
  - Transitions `complaints.status` `'awaiting_customer' -> 'reopened'`.
  - Inserts `feedback(complaint_id, resolved=FALSE, rating, comment, created_at)`.
  - Writes `audit_log` step `'customer_reported_unresolved'`.
  - Immediately visible to staff via `GET /staff/cases?status=reopened` and eligible for manual override in Stage 5 (`ELIGIBLE_OVERRIDE_STATUSES = {'awaiting_human', 'reopened'}`).
  - Executes **no** new recovery action, refund, or replacement.

---

## 5. Transaction & Concurrency Handling

- Caller-owned `psycopg.Connection` (`autocommit=False`); `confirm_complaint_resolution()` never commits or closes `conn`.
- Consistent canonical lock order matching Stages 3–5:
  `orders` (`FOR UPDATE`) -> `order_items` (`FOR UPDATE`, if present) -> `complaints` (`FOR UPDATE`).
- Conditional status update:
  `UPDATE complaints SET status = %s WHERE id = %s AND customer_id = %s AND status = 'awaiting_customer' RETURNING id`.
- Guarantees duplicate and concurrent confirmations produce exactly one `200`, one `feedback` row, and one `audit_log` row, while the competing request receives `409 Conflict`.
- `conn.commit()` runs once in the route handler; any DB or unexpected exception triggers `conn.rollback()`, reverting complaint status, feedback, and audit log atomically.

---

## 6. Test Results

**Focused Stage 6 tests** (`.\.venv\Scripts\python.exe -m pytest backend/tests/test_confirmation_api.py -v --tb=short`)
```text
collected 11 items
============================= 11 passed in 6.68s ==============================
STAGE6_EXIT=0
```
Covers:
- Unauthenticated (`401`) and staff token (`403`) rejected.
- Cross-customer complaint returns `404`; client-supplied `customer_id` returns `422`.
- `"confirmed"` transitions to `'resolved'`, saves `feedback` (`resolved=True`, `rating=5`, `comment`), and logs `customer_confirmed_resolution`.
- `"not_resolved"` transitions to `'reopened'`, appears in `GET /staff/cases?status=reopened`, saves `feedback` (`resolved=False`, `rating=2`, `comment`), logs `customer_reported_unresolved`, and creates zero new actions/refunds/stock changes.
- Missing/blank comment for `"not_resolved"` and invalid `outcome` return `422`.
- Invalid statuses (`'open'`, `'awaiting_human'`, `'resolved'`, `'reopened'`) return `409`.
- Concurrent `confirmed` vs `not_resolved` (`threading.Barrier(2)`) returns `[200, 409]` with exactly `1` `feedback` row and `1` `audit_log` row; sequential duplicate returns `409`.
- Simulated `OperationalError` during audit write returns `500` and rolls back status (`'awaiting_customer'`), `feedback` (`0`), and `audit_log` (`0`).

---

## 7. Preservation & Git Check

- **`customer_recovery` (demo):** `DEMO_DB_INTACT=True`, `DEMO_MODIFIED_CUSTOMER_HASHES=0`, `DEMO_MODIFIED_STAFF_HASHES=0`.
- **`customer_recovery_test` (test):** `TEST_DB_ALL_ZERO=True` (all 12 tables at `0` rows).
- **`uploads/`:** `uploads\.gitkeep` only.
- **Protected files:** `PROTECTED_DIFF_LINES=0`, `git diff --check` exit `0`.
- **Git:** `master...origin/master [ahead 1]`; nothing staged, committed, or pushed; all 4 original untracked backup items preserved.
