# ReclaimCX — Faculty Demonstration Script

**Project:** ReclaimCX — Autonomous Customer Experience Recovery (TCS SRP 06, E-Commerce)
**Interface:** FastAPI Swagger UI — `http://127.0.0.1:8000/docs`
**Database:** `customer_recovery` (PostgreSQL `18.6`)
**Business Date (`APP_TODAY` / `EVAL_REFERENCE_DATE`):** `2026-12-01`
**LLM Runtime:** Local Ollama (`http://localhost:11434`, model `qwen3.5:4b`, `think=False`, `temperature=0.0`)
**Verified Rehearsal Baseline Backup:** `backups/day5/customer_recovery_day5_rehearsal_baseline_20261227.dump` (`133,330` bytes)

> [!IMPORTANT]
> **Security & rehearsal status:**
> - **Never** store, display, or share real passwords, password hashes, JWT secrets, access tokens, or database connection strings during the demo or inside this file. Enter credentials directly from your private local `.env` or password manager when calling login endpoints.
> - All three scenarios below have been **rehearsed and verified** against `customer_recovery` (complaints `#301`, `#302`, and `#303`). Afterward, `customer_recovery` was **restored to its verified rehearsal baseline** (`complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`, `Air Fryer 4` stock `29`), so those rehearsal records do not currently exist in the database.

---

## 1. Project Introduction & Core Principle

ReclaimCX resolves e-commerce delivery and order complaints end to end using a single 3-node LangGraph workflow:

```text
Detect (customer submits complaint)
  -> Understand (Ollama qwen3.5:4b classifies type, sentiment, urgency)
  -> Investigate & Decide (PostgreSQL facts + deterministic Python policy engine)
  -> Act (simulated execution OR human approval queue)
  -> Reply (grounded Ollama reply writer with deterministic template fallback)
  -> Verify (explicit customer confirmation before marking resolved)
```

**Core Design Principle:** *"AI understands and writes; code decides."*
- **AI** extracts structured intent (`complaint_type`, `sentiment`, `urgency`) and drafts polite plain-text replies grounded solely in recorded facts.
- **Code** enforces ownership, row locks, duplicate guards, `POLICY.md` rules, simulated action execution, cumulative refund limits, inventory checks, and mandatory verification-question phrasing (`"Did this solve your problem?"`).
- AI never approves refunds, executes actions, accesses PostgreSQL directly, or resolves complaints.

---

## 2. Prerequisites

Confirm before presenting:
1. **PostgreSQL 18** service (`postgresql-x64-18`) is running with database `customer_recovery` at the verified rehearsal baseline.
2. **Ollama** is running at `http://localhost:11434` with `qwen3.5:4b` installed.
3. **Python 3.11 virtual environment** (`.venv`) is present.
4. **FastAPI** is running on `http://127.0.0.1:8000`.
5. **Swagger UI** is open in a browser: `http://127.0.0.1:8000/docs`.
6. **Illustrative damage demo image ready locally** for Scenario B: `<PATH_TO_DAMAGE_DEMO_IMAGE.jpg>` (must be a real decodable JPEG, PNG, or WebP image, `<= 5 MB`, `<= 25 million` pixels; treat it as illustrative demonstration evidence for upload, validation, and staff review — not as genuine evidence from the customer's actual order). Do **not** use a renamed text file or fabricated dummy bytes — Pillow `verify()` + `load()` validates full image integrity.

---

## 3. Startup Commands & Health Verification

From the repository root in PowerShell (only if not already running):

```powershell
# Verify PostgreSQL service
Get-Service postgresql-x64-18

# Verify Ollama model availability
Invoke-RestMethod -Uri "http://localhost:11434/api/tags" | Select-Object -ExpandProperty models | Select-Object name

# Start FastAPI (only if not already running)
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

### Health Check
In Swagger UI (`GET /health`) or PowerShell:

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" | ConvertTo-Json -Depth 4
```

**Expected response (`200 OK`):**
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

## 4. Demo Accounts & Swagger Authorize Workflow

### Pre-Initialized Accounts in `customer_recovery` (No Passwords Listed)
| Role | Database ID | Email | Name | Demo Usage |
|---|---:|---|---|---|
| `staff` | `1` | `staff01@example.com` | Aarav Sharma | Inspect Scenario B photo, review queue, approve replacement |
| `customer` | `1` | `customer0001@example.com` | Zaid Dixit | Scenario A (`order 1569`) & Scenario C (`order 596`) |
| `customer` | `2` | `customer0002@example.com` | Reyansh Gandhi | Optional spare customer account (verified login) |
| `customer` | `358` | `customer0358@example.com` | Lakshmi Jani | Scenario B (`order 1919`, `item 3816`, with photo) |

### Login & Authorize Steps in Swagger UI
1. Expand **`POST /auth/customer/login`** (or **`POST /auth/staff/login`** for staff) → click **Try it out**.
2. Enter the JSON body (supply password from your private `.env` / password manager):
   ```json
   {
     "email": "customer0001@example.com",
     "password": "<ENTER_CONFIGURED_CUSTOMER_PASSWORD>"
   }
   ```
   *(For staff login use `POST /auth/staff/login` with `staff01@example.com` and `<ENTER_CONFIGURED_STAFF_PASSWORD>`.)*
3. Execute (`200 OK`) and copy the returned `access_token` string (do **not** paste it into notes or chat).
4. Click the green **Authorize** button at the top right of Swagger UI → paste the token into the `HTTPBearer` **Value** box (Swagger adds `Bearer ` automatically) → click **Authorize** → **Close**.
5. Optional identity confirmation: execute **`GET /auth/me`** to confirm `id`, `role`, `email`, and `name` match the active user.
6. Whenever switching accounts (e.g., `customer0001` → `customer0358` → `staff01`), click **Authorize → Logout**, log in as the next account, and authorize with the new token.

---

## 5. Scenario A — Delayed Delivery (Automatic Recovery)

**Active account:** `customer0001@example.com` (`id=1`)

### Verified Order Facts (Rehearsal Baseline)
- **Order ID:** `1569` | **Status:** `delivered`
- **Promised date:** `2026-10-28` | **Delivered date (UTC):** `2026-11-02` (**5 calendar days late**)
- **Payment:** `1` paid, `0` failed, `0` pending refunds
- **Existing complaints / live actions:** `0` / `0`
- **Item (optional reference):** `order_item_id=3129` (`Bedsheet Set 2`, qty `1`, ₹199.00, stock `1`)

### Exact Submission (`POST /customer/complaints`, `multipart/form-data`)
| Field | Value | Required? |
|---|---|---|
| `order_id` | `1569` | Yes |
| `message` | `My order arrived five days after the promised delivery date and I am disappointed.` | Yes |
| `order_item_id` | *(leave blank)* | No |
| `photo` | *(leave blank)* | No |

> **Do not** send `complaint_type` or `customer_id` — the API explicitly rejects both with HTTP **`422`**.

### Expected & Rehearsed Results
- **HTTP status:** `201 Created`
- **Classification (`qwen3.5:4b`):** `complaint_type="delayed"`, `sentiment` likely `"negative"`, `urgency` `"medium"`/`"high"`
- **Policy decision:** `auto_eligible` — 5 calendar days late triggers the 4+ day rule
- **Recovery actions created & executed immediately:**
  1. `coupon` — `amount="100.00"`, `policy_rule_id=3`, `status="done"`
  2. `priority_ticket` — `amount=null`, `policy_rule_id=4`, `status="done"`
- **Complaint status:** **`awaiting_customer`** *(never auto-`resolved`)*
- **Customer reply:** Must end with `"Did this solve your problem?"` exactly once. `reply_source` will be `"ollama"` if all grounding checks pass, or `"template"` if the validator safely falls back (e.g., `unsupported_action_status_claim` observed in earlier Stage 3 testing on `customer_recovery_test`).
- **Response schema note:** `photo_path`, `fallback_used`, and `fallback_reason` are never exposed on the HTTP response; fallback metadata is recorded in `audit_log`.
- **Verified rehearsal result *(subsequently reset to baseline)*:** Complaint `#301` (`201 Created`), `delayed` / `negative` / `medium` (`ollama`), coupon `#164` and priority ticket `#165` `done`, `reply_source="template"` (`fallback_reason="unsupported_action_status_claim"`), customer confirmed resolution (`resolved`), `8` audit events.

### Customer Confirmation (Yes / No Verification)
Keep `customer0001@example.com` authorized, note the returned complaint `id` (e.g., `<SCENARIO_A_COMPLAINT_ID>`), and call:

**Endpoint:** **`POST /customer/complaints/{complaint_id}/confirmation`** (`application/json`, `extra="forbid"`)

| Field | Constraints |
|---|---|
| `outcome` | Required: `"confirmed"` or `"not_resolved"` |
| `rating` | Optional: integer `1`–`5` (or `null`) |
| `comment` | Optional string, max `1000` chars; **required with at least `3` non-whitespace characters when `outcome == "not_resolved"`** |

**Option 1 — Customer confirms resolution (recommended for demo):**
```json
{
  "outcome": "confirmed",
  "rating": 5,
  "comment": "Coupon and priority ticket received; issue resolved."
}
```
- **Expected result:** `status="resolved"`, `feedback.resolved=true`, audit step `customer_confirmed_resolution`.
- *Rehearsal note:* The example above demonstrates optional rating/comment fields; the actual verified rehearsal confirmed complaint `#301` using `{"outcome":"confirmed","rating":null,"comment":null}`.

**Option 2 — Customer reports unresolved (alternative explanation):**
```json
{
  "outcome": "not_resolved",
  "rating": 2,
  "comment": "Still need further help with this delivery delay."
}
```
- **Expected result:** `status="reopened"`, `feedback.resolved=false`, audit step `customer_reported_unresolved`. Returns to the staff queue with **no** duplicate automatic recovery action created.

---

## 6. Scenario B — Damaged Item with Photo (Human Approval → Staff Execution)

**Switch active account:** Log in as `customer0358@example.com` (`id=358`) via `POST /auth/customer/login` and re-authorize Swagger UI.

### Verified Order Facts (Rehearsal Baseline)
- **Order ID:** `1919` | **Order Item ID:** `3816` | **Status:** `delivered`
- **Promised date:** `2026-11-28` | **Delivered date (UTC):** `2026-12-01` (**`0` days since `APP_TODAY=2026-12-01`**, within inclusive `0–7` day window)
- **Product:** `Air Fryer 4` (`product_id=79`), qty `1`, unit price `₹1,299.00`, current **`stock=29`**
- **Payment:** `1` paid (`id=1919`, `₹1,299.00`), `0` failed, `0` pending refunds
- **Existing complaints / live actions on order `1919`:** `0` / `0` *(customer `358` has an unrelated complaint `id=285` on a different item `570`; it does not block order `1919`)*

### Exact Submission (`POST /customer/complaints`, `multipart/form-data`)
| Field | Value | Required? |
|---|---|---|
| `order_id` | `1919` | Yes |
| `order_item_id` | `3816` | Yes (identifies the damaged item) |
| `message` | `The Air Fryer arrived with a cracked lid and a deep dent on the side.` | Yes |
| `photo` | Click **Choose File** in Swagger UI and select `<PATH_TO_DAMAGE_DEMO_IMAGE.jpg>` (illustrative demonstration JPEG/PNG/WebP image, `<= 5 MB`, `<= 25M` px — demonstrates upload, validation, and staff review; not claimed as genuine evidence from the customer's actual order) | Yes (policy requires photo) |

### Expected & Rehearsed Results
- **HTTP status:** `201 Created`
- **Response check:** `has_photo=true` (no `photo_path` exposed)
- **Classification (`qwen3.5:4b`):** `complaint_type="damaged"`
- **Policy decision:** `human_approval` (`needs_human=true`) — damage within 7 days with photo and item in stock
- **Recovery action created (NOT executed yet):** `replacement`, `policy_rule_id=5`, `status="pending_approval"` (`stock` remains **`29`**)
- **Complaint status:** **`awaiting_human`**
- **Customer reply:** `"Did this solve your problem?"` is **absent**. In the final Stage 3 live test, `damaged` produced an accepted `ollama` reply (e.g., stating the replacement is pending staff approval and the complaint is awaiting human approval).
- **Verified rehearsal result *(subsequently reset to baseline)*:** Complaint `#302` (`201 Created`), `damaged` / `negative` / `medium` (`ollama`), `reply_source="ollama"`, replacement action `#166` initially `pending_approval` (stock `29`), then approved and executed (`done`, stock `29 → 28`, complaint `awaiting_customer`), `7` audit events.

### Staff Demonstration Flow
**Switch active account:** Log in as `staff01@example.com` (`id=1`) via `POST /auth/staff/login` and re-authorize Swagger UI.

1. **Retrieve the damaged case:**
   - Call **`GET /staff/cases`** with query parameters `status=awaiting_human`, `complaint_type=damaged` (defaults: `limit=20`, `offset=0`).
   - Locate Scenario B's complaint `id` (`<SCENARIO_B_COMPLAINT_ID>`) and its `recovery_actions[0].id` (`<REPLACEMENT_ACTION_ID>`).
   - Verify `recovery_actions[0].status == "pending_approval"` and `item.product_stock == 29`.
2. **Inspect the uploaded photo:**
   - Call **`GET /staff/cases/{complaint_id}/photo`** with `complaint_id=<SCENARIO_B_COMPLAINT_ID>`.
   - Confirms the private uploaded image streams back (`200 OK`, `X-Content-Type-Options: nosniff`) without exposing disk paths.
3. **Approve the replacement:**
   - Call **`POST /staff/cases/{complaint_id}/actions/{action_id}/approve`** (`application/json`) with:
     ```json
     {
       "reason": "Damaged Air Fryer photo reviewed; approved replacement."
     }
     ```
     *(Field `acknowledged_failed_payment_ids` is optional and may be omitted here because order `1919` has `0` failed payments.)*
   - **Expected response (`200 OK`):** `action_status="done"`, `executed=true`, `product_id=79`, `quantity_deducted=1`, `remaining_stock=28`, `complaint_status="awaiting_customer"`.
4. **Verify via customer complaint listing (optional):**
   - Switch back to `customer0358@example.com` and call **`GET /customer/complaints`** to show the saved `reply` and `reply_source` retrieved from `audit_log` via `LEFT JOIN LATERAL` (no AI call executed during `GET`).

---

## 7. Scenario C — Unclear Complaint (Human Escalation, Zero Actions)

**Switch active account:** Log in as `customer0001@example.com` (`id=1`) via `POST /auth/customer/login` and re-authorize Swagger UI.

### Verified Order Facts (Rehearsal Baseline)
- **Order ID:** `596` | **Status:** `delivered`
- **Promised date:** `2026-09-12` | **Delivered date (UTC):** `2026-09-12`
- **Payment:** `1` paid, `0` failed, `0` pending refunds
- **Existing complaints / live actions:** `0` / `0`

### Exact Submission (`POST /customer/complaints`, `multipart/form-data`)
| Field | Value | Required? |
|---|---|---|
| `order_id` | `596` | Yes |
| `message` | `Hello, I need some help with my recent order please.` | Yes |
| `order_item_id` | *(leave blank)* | No |
| `photo` | *(leave blank)* | No |

### Expected & Rehearsed Results
- **HTTP status:** `201 Created`
- **Classification (`qwen3.5:4b`):** `complaint_type="unclear"`
- **Policy decision:** `unclear` (`needs_human=true`) — intent is ambiguous
- **Recovery actions created:** **None (`0` actions)**
- **Complaint status:** **`awaiting_human`**
- **Customer reply:** `"Did this solve your problem?"` is **absent**. In the final Stage 3 live test, `unclear` produced an accepted `ollama` reply stating the complaint is awaiting human review with no actions recorded.
- **Verified rehearsal result *(subsequently reset to baseline)*:** Complaint `#303` (`201 Created`), `unclear` / `neutral` / `low` (`ollama`), `0` recovery actions, `reply_source="ollama"`, `awaiting_human`, `5` audit events.
- Confirm in the staff queue (`GET /staff/cases?status=awaiting_human&complaint_type=unclear`) using `staff01@example.com`.

---

## 8. Read-Only `audit_log` Verification (SQL)

Actual `audit_log` columns (`database/schema.sql`):
- `id` (`SERIAL PRIMARY KEY`)
- `complaint_id` (`INT NOT NULL REFERENCES complaints(id)`)
- `step` (`TEXT NOT NULL`)
- `details` (`JSONB NOT NULL DEFAULT '{}'`)
- `created_at` (`TIMESTAMPTZ NOT NULL DEFAULT now()`)

Run read-only against `customer_recovery` (replace `<COMPLAINT_ID>` with the returned complaint ID):

```sql
SELECT
    id,
    complaint_id,
    step,
    details,
    created_at
FROM audit_log
WHERE complaint_id = <COMPLAINT_ID>
ORDER BY created_at ASC, id ASC;
```

### Expected Chronological Audit Steps
- **Scenario A (delayed, after customer `confirmed`):**
  1. `complaint_submitted` *(includes `classification_source`, `fallback_used`, `fallback_reason`, `sentiment`, `urgency`)*
  2. `policy_facts_loaded`
  3. `policy_decided`
  4. `recovery_actions_persisted`
  5. `action_executed` *(coupon)*
  6. `action_executed` *(priority_ticket)*
  7. `reply_generated` *(includes exact `reply`, `reply_source`, `fallback_used`, `fallback_reason`, `verification_prompt_included`)*
  8. `customer_confirmed_resolution`
- **Scenario B (damaged, after staff `approve`):**
  1. `complaint_submitted`
  2. `policy_facts_loaded` *(confirms `has_photo: true`, never disk `photo_path`)*
  3. `policy_decided`
  4. `recovery_actions_persisted` *(`pending_approval`)*
  5. `reply_generated`
  6. `staff_action_approved`
  7. `action_executed` *(replacement, `remaining_stock: 28`)*
- **Scenario C (unclear):**
  1. `complaint_submitted`
  2. `policy_facts_loaded`
  3. `policy_decided`
  4. `recovery_actions_persisted` *(`persisted_count: 0`)*
  5. `reply_generated`

*(Note: verify `reply_generated.details` contains the saved reply text and never leaks the raw customer message.)*

---

## 9. Why These Three Scenarios Demonstrate the System

| Scenario | Recovery Mode | What Faculty See |
|---|---|---|
| **A — Delayed delivery** | **Automatic recovery** | AI identifies `delayed`; deterministic code computes 5 days late, issues a simulated ₹100 coupon + priority ticket inside a locked transaction, asks `"Did this solve your problem?"`, and waits for explicit customer confirmation (`POST .../confirmation`) before setting `resolved`. |
| **B — Damaged item + photo** | **Human approval** | Even with clear AI classification (`damaged`) and a Pillow-validated image upload, policy refuses to auto-replace. The action stays `pending_approval` (`stock` unchanged at `29`) until an authenticated staff member inspects the private photo and explicitly approves it — atomically decrementing stock to `28` and logging every step. |
| **C — Unclear complaint** | **Human escalation** | Ambiguous intent never guesses an action and never auto-rejects. Code records `0` actions, routes the complaint to `awaiting_human`, omits the verification question, and surfaces it directly in the staff queue for manual review. |

Together they show the core architectural guarantee: **verified resolution with full auditability, zero autonomous policy violations, and strict separation between AI language tasks and deterministic business decisions.**

---

## 10. Resetting After Rehearsal (Reference Only)

After the verified rehearsal completed, `customer_recovery` was restored from the verified baseline (`backups/day5/customer_recovery_day5_rehearsal_baseline_20261227.dump`). For any future reset after stopping FastAPI, restore that baseline atomically with `pg_restore --clean --if-exists --single-transaction --exit-on-error` (and optionally remove orphaned rehearsal images from `uploads/complaints/` while keeping `.gitkeep`). Do not modify the two saved backups in `backups/day5/` or the earlier backup in `backups/phase1/`.
