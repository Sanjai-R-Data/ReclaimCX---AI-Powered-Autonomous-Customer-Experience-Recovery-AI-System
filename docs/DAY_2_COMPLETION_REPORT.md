# Day 2 Completion & Handover Report
## ReclaimCX — Autonomous Customer Experience Recovery

**Project:** TCS Socially Relevant Project 06 — AI for Business (Sector: **e-commerce**)
**Timeline:** 7-Day Sprint — End of **Day 2**
**Report Date:** 2026-12-26
**Branch:** `master` (local commits `fe76e0c`, `d25353f`, `c26c4db`, `f4e5a69`; Stage 3 docs uncommitted awaiting review)
**Evaluation Reference Date:** `2026-12-01`

> **Scope Statement:** Day 2 implemented and verified the **deterministic Python policy rules engine**, the separate **PostgreSQL fact loader**, **monetary validation hardening**, **unit tests**, **100-case evaluation harness**, and **real PostgreSQL integration tests**. No Ollama classification, LangGraph workflow, FastAPI recovery endpoints, action execution, authentication, photo upload, or React frontend were implemented on Day 2.

---

## Executive Summary

At the end of Day 2, all core deterministic decision logic required by `POLICY.md` is complete, isolated from AI/database side effects, and verified:

- **Stage 0 (`d25353f`):** Sanitized Ollama health-check errors, moved smoke tests to `backend/tests/test_smoke.py`, added `GET /health` tests (healthy & degraded/error paths), updated `README.md` paths, and corrected 3 contradictory evaluation message strings (cases `26`, `28`, `29` — message column only).
- **Stage 1 (`c26c4db`):** Built `backend/app/policy/` (`models.py`, `engine.py`, `facts.py`, `__init__.py`), 46 unit/hardening tests in `backend/tests/test_policy_engine.py`, and read-only evaluation runner `scripts/eval_policy.py` (**100/100 matched**).
- **Stage 2 (`f4e5a69` — committed):** Added 13 real PostgreSQL 18.6 integration tests in `backend/tests/test_policy_facts_integration.py` using transaction rollback and explicit unused high IDs (`900001..900099`). Verified **zero persistent row changes** and **zero sequence changes** across all 12 tables.
- **Stage 3 (uncommitted docs):** Re-verified `scripts/eval_policy.py` (`100/100 matched`, `0` mismatches) and full `pytest -v` (`65 passed in 4.41s`, `0` skipped, `0` deselected); finalized `docs/DAY_2_COMPLETION_REPORT.md` and `README.md`.
- **Total test suite:** **65 passed in 4.41s** (`0` failed, `0` skipped).
- **Policy evaluation:** **100/100 cases matched** (`0` mismatches).

### Change Classification
- **Already committed:** Day 1 (`fe76e0c`), Day 2 Stage 0 (`d25353f`), Day 2 Stage 1 (`c26c4db`), Day 2 Stage 2 (`f4e5a69`).
- **Stage 3 uncommitted documentation:** `README.md`, `docs/DAY_2_COMPLETION_REPORT.md`.
- **Deferred (Days 3–6):** FastAPI recovery endpoints, auth, action execution, photo upload, `audit_log` writes, Ollama/LangGraph workflow, CORS + React UI, and end-to-end LLM evaluation.

---

## 1. Day 2 Objectives

Per `MASTER_PROMPT.md` and `docs/DAY_1_COMPLETION_REPORT.md` (Part 12):

- Implement all `POLICY.md` rules purely in Python (**no LLM decisions**).
- Separate pure decision logic (`decide(facts)`) from PostgreSQL data access (`load_facts()`).
- Enforce inclusive calendar-day rules, ownership checks, conflict detection, stock fallback, ₹2,000 threshold, 90-day 3rd-refund detection, human approval/no-action escalation, and duplicate-action awareness.
- Validate all 100 cases in `data/eval/test_complaints.csv` without label leakage.
- Verify `load_facts()` against real PostgreSQL 18.6 safely without mutating seed data or sequences.

---

## 2. Stage 0 Accomplishments (Commit `d25353f`)

- **Sanitized Ollama errors (`backend/app/main.py`):** Replaced raw `str(exc)` return with `"Ollama connection failed."` and logged only `type(exc).__name__`.
- **Organized tests (`tests/test_smoke.py` -> `backend/tests/test_smoke.py`):** Moved via `git mv`, updated `ROOT = Path(__file__).resolve().parents[2]`, updated `README.md` references.
- **Added `GET /health` tests:**
  - `test_health_ok_with_healthy_ollama` (HTTP `200`, `status == "ok"`, DB & Ollama ok).
  - `test_health_degraded_on_ollama_error` (HTTP `200`, `status == "degraded"`, `ollama.detail == "Ollama connection failed."`, no raw exception leakage).
- **Corrected 3 evaluation messages (`data/eval/test_complaints.csv`):** Updated **only** the `message` column for cases `26`, `28`, and `29`, which previously referenced attached evidence/photos while `has_photo = false`. Verified 100 total rows and zero label changes.

---

## 3. Stage 1 Architecture & Implementation (Commit `c26c4db`)

```text
backend/app/policy/
├── __init__.py    # Public exports
├── models.py      # Frozen dataclasses + OutcomeKind enum
├── engine.py      # Pure decide(facts) -> Decision
└── facts.py       # Read-only parameterized PostgreSQL load_facts()

backend/tests/
├── test_smoke.py                   # 6 smoke & /health tests (Stage 0)
├── test_policy_engine.py           # 46 pure unit & monetary hardening tests (Stage 1)
└── test_policy_facts_integration.py # 13 rolled-back PostgreSQL integration tests (Stage 2)

scripts/
└── eval_policy.py                  # Independent 100-case evaluation runner (Stage 1)
```

- **Strict separation:** `engine.py` imports only stdlib (`datetime`, `decimal`) and `backend.app.policy.models`. It contains zero `psycopg`, `httpx`, `ollama`, `langgraph`, `csv`, filesystem I/O, hardcoded `case_id` / `order_id`, or `expected_*` references.
- **Never modifies source policy/data:** `POLICY.md`, `database/schema.sql`, `data/seed/*`, and `data/eval/test_complaints.csv` labels were untouched.

---

## 4. Policy Engine Design (`backend/app/policy/engine.py`)

Evaluation runs in strict precedence order:

1. **Input validation (`INVALID_INPUT`):** Validates `complaint_type`, plain `date` (rejects `datetime`), `bool` `has_photo`, and non-negative counts.
2. **Order existence, ownership & payment presence (`MISSING_RECORD`):** Escalates when order is missing, ownership fails, `order_status`/`promised_date` is missing, or `payment_count == 0`.
3. **Conflicting records (`CONFLICTING_RECORD`)** — evaluated **before** any rule inspects quantity, price, or stock:
   - `order_status == "delivered"` with `delivered_date is None`
   - `has_failed_payment is True` on `shipped` or `delivered` orders
   - `pending_refund_count > 1`
   - *(`shipped` with `delivered_date is None` is explicitly **not** a conflict.)*
4. **Cancelled orders (`INELIGIBLE`):** Escalated with no invented automated action because `POLICY.md` defines no rule for cancelled orders.
5. **Unclear complaints (`UNCLEAR`):** Escalated with no action and `needs_human=True`.
6. **Complaint-type rules (inclusive calendar days, exact `policy_rules.id` mapping):**
   - `delayed`: `<= 0` -> human; `1..3` -> `apology` (1) + `priority_ticket` (2); `>= 4` -> `coupon` ₹100.00 (3) + `priority_ticket` (4).
   - `damaged`: `0..7` days + photo required -> `replacement` (5) if in stock, else `refund` (`quantity * unit_price`, `policy_rule_id=None`); always `needs_human=True`.
   - `missing_item`: `0..3` days -> `reship` (6); always `needs_human=True`.
   - `wrong_item`: `0..7` days -> `replacement` (7) if in stock (`needs_human=False`), else `refund` (`quantity * unit_price`, `policy_rule_id=None`; human if `> ₹2,000.00` or `>= 2` other refunds in 90d).
   - `refund_delay`: pending `<= 7` days -> human (no action); `>= 8` days -> `priority_ticket` (8; human if pending refund amount `> ₹2,000.00` or `>= 2` other refunds in 90d).
7. **Individual duplicate-action filtering:** Actions already present in `existing_live_actions` (`pending_approval`, `approved`, `done`) are dropped individually and recorded in `skipped_duplicates`. If all proposed actions are duplicates, returns `actions=()`, `needs_human=True`, `OutcomeKind.DUPLICATE_ACTION`.
8. **Hard invariant:** No rejection action or rejection outcome exists; the engine never automatically rejects a complaint.

### How `decide(facts)` Works — In Simple Words

Think of `decide(facts)` as a careful checklist clerk reading a single paper folder (`facts`) that someone else already prepared:

- **What it never does:** It does **not** connect to PostgreSQL, does **not** call Ollama or any AI model, and does **not** issue refunds, coupons, replacements, or tickets. It only reads the folder and writes down a recommendation.
- **Step 1 — Check the form (fact validation):** It verifies that the complaint type, complaint date, photo flag, counts, and any money amounts are valid. If something is missing, malformed, or invalid (for example, a missing product price or a negative refund amount), it stops and hands the folder to a human.
- **Step 2 — Check for contradictions (conflict detection):** Before looking at prices or stock, it checks whether the records disagree with each other—such as an order marked `"delivered"` with no delivery date, a failed payment on a shipped or delivered order, or more than one pending refund. If anything conflicts (or if the order is `"cancelled"` or the complaint is `"unclear"`), it proposes no automated action and sends the case to a human. *(A `"shipped"` order without a delivery date yet is normal and not a conflict.)*
- **Step 3 — Apply the rulebook (policy application):** It follows `POLICY.md` step by step using exact calendar-day counts—checking whether a delivery is `1–3` or `4+` days late, whether a damaged item has a photo within `7` days, whether a missing item is within `3` days, whether a wrong item is within `7` days (and in stock or out of stock), or whether a refund has been pending `8+` days. It also flags human approval whenever required (damaged items, missing items, refunds above `₹2,000.00`, or `2+` other refund requests in the prior `90` days).
- **Step 4 — Avoid repeats (duplicate filtering):** If any proposed action is already `pending_approval`, `approved`, or `done` for that complaint, it removes that duplicate individually so the customer never gets the same action twice. If every proposed action already exists, it sends the case to a human with no new action.
- **Step 5 — Return the recommendation (the decision):** It always returns a `Decision` containing the proposed `actions`, a `needs_human` flag, a plain-English `reason` explaining why, an `outcome` category, and any `skipped_duplicates`. It never automatically rejects a customer.

---

## 5. Fact-Loader Design (`backend/app/policy/facts.py`)

- All 6 queries are **parameterized (`%s`)** and **read-only**.
- **Ownership-first isolation:** Queries `orders` first; returns immediately when the order is missing or `customer_id` mismatches, never reading another customer's item, payment, refund, or action rows.
- **`LEFT JOIN products`:** Distinguishes missing order item (`order_item_found=False`) from missing product (`product_found=False`).
- **All-payment aggregation:** `SELECT COUNT(*), BOOL_OR(status = 'failed') FROM payments WHERE order_id = %s;` handles orders with multiple payment rows safely.
- **Pending refund handling:** Populates amount/date only when `pending_refund_count == 1`; sets both to `None` when `0` or `> 1`.
- **90-day inclusive window in UTC:** Counts all refund requests across all statuses on **other orders** (`o.id <> %s`) where `(r.requested_at AT TIME ZONE 'UTC')::date` is within `[complaint_date - 90 days, complaint_date]` inclusive.
- **Duplicate action loading:** Queries `recovery_actions` matching the exact `one_live_action` partial unique index predicate (`pending_approval`, `approved`, `done`); excludes `rejected` and `failed`.
- **Consistent UTC conversion:** Python `_to_utc_date()` converts timezone-aware `TIMESTAMPTZ` values with `.astimezone(timezone.utc).date()`.

---

## 6. Monetary Validation Hardening

Added `_is_valid_decimal(value, *, allow_zero)` in `backend/app/policy/engine.py`:
- Requires `isinstance(value, Decimal)` (no silent float/str conversion).
- Requires `value.is_finite()` (rejects `NaN`, `Infinity`, `-Infinity`).
- Requires `>= 0` for `item_unit_price` (`MISSING_RECORD` escalation before any refund calculation).
- Requires `> 0` for `pending_refund_amount` in `refund_delay` (`INVALID_INPUT` escalation before threshold comparison).
- All refund arithmetic uses `Decimal` quantized to `0.01`.

---

## 7. Test Coverage & Results

| Suite | File | Tests | Result |
|---|---|---|---|
| Smoke & `/health` | `backend/tests/test_smoke.py` | 6 | **6 passed** |
| Pure unit & monetary hardening | `backend/tests/test_policy_engine.py` | 46 | **46 passed** |
| Real PostgreSQL integration | `backend/tests/test_policy_facts_integration.py` | 13 | **13 passed in 2.14s** |
| **Complete pytest suite** | `pytest -v` | **65** | **65 passed in 4.41s** |

### Exact Full `pytest -v` Output (Stage 3 Verification)
```text
============================= test session starts =============================
platform win32 -- Python 3.11.0, pytest-8.4.2, pluggy-1.7.0 -- <REPO_ROOT>\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: <REPO_ROOT>
plugins: anyio-4.16.0, Faker-39.1.0, langsmith-0.18.3
collecting ... collected 65 items

backend/tests/test_policy_engine.py::test_delayed_not_late_escalates[-2] PASSED [  1%]
backend/tests/test_policy_engine.py::test_delayed_not_late_escalates[0] PASSED [  3%]
backend/tests/test_policy_engine.py::test_delayed_1_to_3_days_auto_apology_and_priority[1] PASSED [  4%]
backend/tests/test_policy_engine.py::test_delayed_1_to_3_days_auto_apology_and_priority[3] PASSED [  6%]
backend/tests/test_policy_engine.py::test_delayed_4_days_auto_coupon_and_priority PASSED [  7%]
backend/tests/test_policy_engine.py::test_shipped_without_delivery_date_is_not_a_conflict PASSED [  9%]
backend/tests/test_policy_engine.py::test_damaged_day_7_with_photo_in_stock_proposes_replacement_with_human PASSED [ 10%]
backend/tests/test_policy_engine.py::test_damaged_day_7_with_photo_out_of_stock_proposes_refund_no_rule_id PASSED [ 12%]
backend/tests/test_policy_engine.py::test_damaged_day_8_outside_window_escalates PASSED [ 13%]
backend/tests/test_policy_engine.py::test_damaged_missing_photo_in_window_escalates PASSED [ 15%]
backend/tests/test_policy_engine.py::test_missing_item_day_3_proposes_reship_with_human PASSED [ 16%]
backend/tests/test_policy_engine.py::test_missing_item_day_4_outside_window_escalates PASSED [ 18%]
backend/tests/test_policy_engine.py::test_wrong_item_day_7_in_stock_auto_replacement PASSED [ 20%]
backend/tests/test_policy_engine.py::test_wrong_item_day_8_outside_window_escalates PASSED [ 21%]
backend/tests/test_policy_engine.py::test_wrong_item_out_of_stock_exactly_2000_auto_refund PASSED [ 23%]
backend/tests/test_policy_engine.py::test_wrong_item_out_of_stock_above_2000_requires_human PASSED [ 24%]
backend/tests/test_policy_engine.py::test_wrong_item_out_of_stock_two_other_refunds_requires_human PASSED [ 26%]
backend/tests/test_policy_engine.py::test_refund_delay_pending_7_days_escalates_no_action PASSED [ 27%]
backend/tests/test_policy_engine.py::test_refund_delay_pending_8_days_exact_2000_and_1_other_refund_auto PASSED [ 29%]
backend/tests/test_policy_engine.py::test_refund_delay_pending_8_days_above_2000_requires_human PASSED [ 30%]
backend/tests/test_policy_engine.py::test_refund_delay_pending_8_days_two_other_refunds_requires_human PASSED [ 32%]
backend/tests/test_policy_engine.py::test_refund_delay_uses_pending_refund_amount_not_item_price PASSED [ 33%]
backend/tests/test_policy_engine.py::test_delivered_without_delivery_date_is_conflict PASSED [ 35%]
backend/tests/test_policy_engine.py::test_failed_payment_on_shipped_or_delivered_is_conflict[shipped] PASSED [ 36%]
backend/tests/test_policy_engine.py::test_failed_payment_on_shipped_or_delivered_is_conflict[delivered] PASSED [ 38%]
backend/tests/test_policy_engine.py::test_multiple_pending_refunds_is_conflict PASSED [ 40%]
backend/tests/test_policy_engine.py::test_cancelled_order_escalates_without_invented_rule PASSED [ 41%]
backend/tests/test_policy_engine.py::test_missing_order_item_and_missing_product_distinguished PASSED [ 43%]
backend/tests/test_policy_engine.py::test_missing_ownership_and_missing_order_escalate PASSED [ 44%]
backend/tests/test_policy_engine.py::test_unclear_and_invalid_complaint_types PASSED [ 46%]
backend/tests/test_policy_engine.py::test_duplicate_actions_partial_and_full_skip PASSED [ 47%]
backend/tests/test_policy_engine.py::test_load_facts_stops_immediately_on_ownership_mismatch PASSED [ 49%]
backend/tests/test_policy_engine.py::test_load_facts_uses_inclusive_90_day_window_and_left_join PASSED [ 50%]
backend/tests/test_policy_engine.py::test_invalid_item_unit_price_escalates_no_action[bad_price0] PASSED [ 52%]
backend/tests/test_policy_engine.py::test_invalid_item_unit_price_escalates_no_action[bad_price1] PASSED [ 53%]
backend/tests/test_policy_engine.py::test_invalid_item_unit_price_escalates_no_action[bad_price2] PASSED [ 55%]
backend/tests/test_policy_engine.py::test_invalid_item_unit_price_escalates_no_action[bad_price3] PASSED [ 56%]
backend/tests/test_policy_engine.py::test_invalid_item_unit_price_escalates_no_action[500.0] PASSED [ 58%]
backend/tests/test_policy_engine.py::test_invalid_item_unit_price_escalates_no_action[500.00] PASSED [ 60%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[bad_amount0] PASSED [ 61%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[bad_amount1] PASSED [ 63%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[bad_amount2] PASSED [ 64%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[bad_amount3] PASSED [ 66%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[bad_amount4] PASSED [ 67%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[2500.0] PASSED [ 69%]
backend/tests/test_policy_engine.py::test_invalid_pending_refund_amount_escalates_no_action[2500.00] PASSED [ 70%]
backend/tests/test_policy_facts_integration.py::test_nonexistent_order PASSED [ 72%]
backend/tests/test_policy_facts_integration.py::test_ownership_mismatch_hides_child_records PASSED [ 73%]
backend/tests/test_policy_facts_integration.py::test_missing_order_item_on_valid_order PASSED [ 75%]
backend/tests/test_policy_facts_integration.py::test_inclusive_90_day_refund_history_boundaries PASSED [ 76%]
backend/tests/test_policy_facts_integration.py::test_utc_timezone_conversion_equivalent_instants PASSED [ 78%]
backend/tests/test_policy_facts_integration.py::test_multiple_payments_paid_and_failed_is_conflict PASSED [ 80%]
backend/tests/test_policy_facts_integration.py::test_multiple_pending_refunds_is_conflict PASSED [ 81%]
backend/tests/test_policy_facts_integration.py::test_duplicate_action_filtering_by_status[pending_approval-True] PASSED [ 83%]
backend/tests/test_policy_facts_integration.py::test_duplicate_action_filtering_by_status[approved-True] PASSED [ 84%]
backend/tests/test_policy_facts_integration.py::test_duplicate_action_filtering_by_status[done-True] PASSED [ 86%]
backend/tests/test_policy_facts_integration.py::test_duplicate_action_filtering_by_status[rejected-False] PASSED [ 87%]
backend/tests/test_policy_facts_integration.py::test_duplicate_action_filtering_by_status[failed-False] PASSED [ 89%]
backend/tests/test_policy_facts_integration.py::test_exact_decimal_round_trip PASSED [ 90%]
backend/tests/test_smoke.py::test_required_layout_exists PASSED          [ 92%]
backend/tests/test_smoke.py::test_ollama_model_available PASSED          [ 93%]
backend/tests/test_smoke.py::test_ollama_settings_defaults PASSED        [ 95%]
backend/tests/test_smoke.py::test_database_if_configured PASSED          [ 96%]
backend/tests/test_smoke.py::test_health_ok_with_healthy_ollama PASSED   [ 98%]
backend/tests/test_smoke.py::test_health_degraded_on_ollama_error PASSED [100%]

============================= 65 passed in 4.41s ==============================
```

### PostgreSQL Integration Test Cases (All Rolled Back, Explicit Unused IDs `900001..900099`)
1. `test_nonexistent_order` -> `MISSING_RECORD`.
2. `test_ownership_mismatch_hides_child_records` -> child fields stay empty/`None`, `MISSING_RECORD`.
3. `test_missing_order_item_on_valid_order` -> `order_item_found=False`, `MISSING_RECORD`.
4. `test_inclusive_90_day_refund_history_boundaries` -> day `-91` excluded, `-90` included, `0` included, `+1` excluded, same-order excluded (`other_refunds_in_90d == 2`).
5. `test_utc_timezone_conversion_equivalent_instants` -> verified `2026-11-29T23:30:00+00:00 == 2026-11-30T05:00:00+05:30` both resolve to UTC date `2026-11-29`, and `2026-09-02T05:00:00+05:30` (`2026-09-01T23:30:00+00:00`) is excluded as day `-91`.
6. `test_multiple_payments_paid_and_failed_is_conflict` -> `payment_count=2`, `has_failed_payment=True`, `CONFLICTING_RECORD`.
7. `test_multiple_pending_refunds_is_conflict` -> `pending_refund_count=2`, `CONFLICTING_RECORD`.
8. `test_duplicate_action_filtering_by_status` (5 parametrized cases): `pending_approval`, `approved`, `done` block duplicates; `rejected`, `failed` permit retries.
9. `test_exact_decimal_round_trip` -> `Decimal("1234.56")` and `Decimal("2000.01")` round-trip as exact `Decimal` types and trigger human approval at `> ₹2,000.00`.

---

## 8. 100-Case Policy Evaluation Results

**Command:** `.\.venv\Scripts\python.exe scripts/eval_policy.py`
```text
Policy evaluation complete: 100/100 cases matched.
All 100/100 cases matched.
```
- `expected_actions`, `expected_human`, and `reason` are read **strictly after** `decide(facts)` returns.
- `EVAL_EXIT=0`, **0 mismatches**.

---

## 9. Database Safety Verification (Before vs. After)

| Table | Before Count | After Count | Sequence | Before (`last_value`, `is_called`) | After (`last_value`, `is_called`) |
|---|---|---|---|---|---|
| `customers` | 500 | 500 | `customers_id_seq` | `(500, True)` | `(500, True)` |
| `staff` | 5 | 5 | `staff_id_seq` | `(5, True)` | `(5, True)` |
| `products` | 100 | 100 | `products_id_seq` | `(100, True)` | `(100, True)` |
| `orders` | 2000 | 2000 | `orders_id_seq` | `(2000, True)` | `(2000, True)` |
| `order_items` | 3897 | 3897 | `order_items_id_seq` | `(3897, True)` | `(3897, True)` |
| `payments` | 2000 | 2000 | `payments_id_seq` | `(2000, True)` | `(2000, True)` |
| `refunds` | 200 | 200 | `refunds_id_seq` | `(200, True)` | `(200, True)` |
| `policy_rules` | 8 | 8 | `policy_rules_id_seq` | `(8, True)` | `(8, True)` |
| `complaints` | 300 | 300 | `complaints_id_seq` | `(300, True)` | `(300, True)` |
| `recovery_actions` | 163 | 163 | `recovery_actions_id_seq` | `(163, True)` | `(163, True)` |
| `feedback` | 0 | 0 | `feedback_id_seq` | `(1, False)` | `(1, False)` |
| `audit_log` | 0 | 0 | `audit_log_id_seq` | `(1, False)` | `(1, False)` |

**Result:** Exact match across all 12 tables and all 12 sequences.

---

## 10. Known Limitations

- The 100-case evaluation uses `expected_type` as the supplied complaint type to isolate policy-engine correctness from LLM classification accuracy (end-to-end LLM evaluation happens on Day 6).
- `cancelled` orders intentionally escalate to human review because `POLICY.md` defines no automated rule for them.
- Out-of-stock refunds use `policy_rule_id=None` because `data/seed/policy_rules.csv` has no dedicated refund rule row.
- `eval_policy.py` does not exercise duplicate actions (evaluation orders have no pre-existing complaints); duplicate behavior is covered by both unit tests and PostgreSQL integration tests.
- Integration tests must run sequentially against the shared dev database (not in parallel with `pytest-xdist`).
- Backend FastAPI app has no CORS middleware yet (needed by Day 5 for React).
- Policy engine is not yet wired into FastAPI endpoints, action execution, authentication, or `audit_log` (scheduled for Day 3).

---

## 11. Day 3 Handover Requirements

Day 3 implements **backend actions & APIs** on top of the verified Stage 1/2 policy module:

1. **Authentication & authorization (`FR-01`):** Customer and staff sign-in, strict customer-only order/complaint scoping.
2. **Complaint submission & retrieval (`FR-01`, `FR-03`, `FR-10`):** Create complaints (with safe damage photo upload into `uploads/`), list customer orders/complaints.
3. **Policy wiring (`FR-04`, `FR-06`):** Call `load_facts()` -> `decide(facts)` on submitted complaints; persist proposed `recovery_actions` respecting `one_live_action` index (handle `UniqueViolation` cleanly).
4. **Simulated action execution & staff review (`FR-05`, `FR-07`):** Execute auto-eligible simulated actions; staff endpoints to approve, reject, or override `pending_approval` and escalated complaints.
5. **Verification & reopen loop (`FR-08`):** Customer confirmation endpoint writing to `feedback`, transitioning complaints to `resolved` or `reopened`.
6. **Audit logging (`FR-09`):** Write structured `JSONB` step entries into `audit_log` for every step without logging passwords or secrets.
7. **Keep `POLICY.md` and `decide()` pure:** Do not move DB writes or LLM calls into `backend/app/policy/engine.py`.
