# Day 3 Stage 2 Completion Report
## ReclaimCX — Customer APIs & Complaint Submission

**Project:** ReclaimCX — Autonomous Customer Experience Recovery
**Branch:** `master` (HEAD `661ae1b`, `[ahead 1]` of `origin/master`; Stage 2 changes **uncommitted**)
**Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Databases:** `customer_recovery` (demo — untouched); `customer_recovery_test` (isolated test DB — clean `0` rows after tests)

---

## 1. Summary

Stage 2 implemented the customer-facing API foundation and secure optional multipart damage-photo upload without invoking Ollama, LangGraph, automatic classification, policy execution, or staff endpoints:

- `GET /customer/orders`
- `GET /customer/complaints`
- `POST /customer/complaints` (multipart/form-data with optional photo)

**Active OpenAPI routes verified (7 total):**
- `GET /health`
- `POST /auth/customer/login`
- `POST /auth/staff/login`
- `GET /auth/me`
- `GET /customer/orders`
- `GET /customer/complaints`
- `POST /customer/complaints`

---

## 2. Files Created & Modified

### Created
- `backend/app/services/__init__.py`
- `backend/app/services/uploads.py` — two-pass Pillow image validation & full pixel decoding (JPEG, PNG, WebP), 5 MB chunked read limit, 25M pixel limit, decompression-bomb rejection, `declared_content_type` mismatch check, UUID filenames, private storage, orphan cleanup
- `backend/app/services/complaints.py` — parameterized read-only order/complaint listing, ownership verification, and caller-owned complaint insertion (`status='open'`, UTC date from `settings.app_today`)
- `backend/app/api/customer.py` — exact 3 customer endpoints with role gating, `customer_id` override rejection, pre-write ownership validation, atomic commit/rollback + photo cleanup, passing `declared_content_type=photo.content_type` to `store_validated_image()`
- `backend/tests/test_customer_api.py` — 32 tests covering customer API isolation, ownership, auth/role enforcement, and Pillow image-upload security against `customer_recovery_test` and isolated `tmp_path` uploads
- `docs/DAY_3_STAGE_2_COMPLETION_REPORT.md` — this report

### Modified (`3 files changed, 6 insertions(+)`)
- `backend/app/config.py` — added `upload_dir: Path` defaulting to `<REPO_ROOT>/uploads/complaints`
- `backend/app/main.py` — registered `customer_router`
- `requirements.txt` — added `Pillow>=11.0,<13.0` (`Pillow 12.3.0` installed in `.venv`; no unrelated packages upgraded)

### Protected Files Untouched
- `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*`, `.env`, `docs/DAY_1_COMPLETION_REPORT.md`, `docs/DAY_2_COMPLETION_REPORT.md`, `docs/DAY_3_STAGE_1_COMPLETION_REPORT.md`, and the 4 preserved untracked backups (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`).

---

## 3. Endpoint Contracts & Sample Responses

All 3 endpoints require `Authorization: Bearer <CUSTOMER_JWT>` (`require_customer`: `401` if unauthenticated, `403` if staff token).

### `GET /customer/orders`
Returns orders belonging strictly to the authenticated customer, with nested order items and product names.
```json
[
  {
    "id": 920001,
    "status": "delivered",
    "ordered_at": "2026-11-20T10:00:00Z",
    "promised_date": "2026-11-24",
    "delivered_at": "2026-11-26T10:00:00Z",
    "items": [
      {
        "id": 920001,
        "product_id": 920001,
        "product_name": "USB-C Hub",
        "quantity": 2,
        "unit_price": "999.50"
      }
    ]
  }
]
```

### `GET /customer/complaints`
Returns complaints belonging strictly to the authenticated customer. Internal `photo_path` is never exposed; returns boolean `has_photo`.
```json
[
  {
    "id": 920001,
    "order_id": 920001,
    "order_item_id": 920001,
    "message": "Order 1 delayed",
    "has_photo": false,
    "complaint_type": "delayed",
    "sentiment": null,
    "urgency": null,
    "status": "open",
    "created_at": "2026-11-27T09:00:00Z"
  }
]
```

### `POST /customer/complaints` (`multipart/form-data`, `201 Created`)
Fields:
- `order_id` (`int > 0`, required)
- `order_item_id` (`int > 0`, optional)
- `message` (`str`, 1–2000 chars after trimming, required)
- `complaint_type` (`delayed|damaged|missing_item|wrong_item|refund_delay|unclear`, required dev-only input for Stage 2)
- `photo` (optional file; JPEG, PNG, or WebP, max 5 MB)

Response (`201 Created`):
```json
{
  "id": 1,
  "order_id": 920001,
  "order_item_id": 920001,
  "message": "Item arrived damaged.",
  "has_photo": true,
  "complaint_type": "damaged",
  "sentiment": null,
  "urgency": null,
  "status": "open",
  "created_at": "2026-12-01T08:35:00Z"
}
```
Error statuses: `400` (empty/oversized/unsupported/spoofed/malformed photo), `401` (unauthenticated), `403` (staff role), `404` (order not found / not owned / item not in order), `422` (missing/invalid fields or client-supplied `customer_id`).

---

## 4. Photo Upload Storage & Validation Design (`backend/app/services/uploads.py`)

- **Real image decoding via Pillow (`Pillow 12.3.0`, no image re-encoding):**
  - Strict allowlist passed directly to `PIL.Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP"))`, checked again against `_FORMAT_MAP`.
  - **Pass 1 (`verify()`):** Checks image format, validates positive dimensions and `width * height <= 25_000_000` (`MAX_IMAGE_PIXELS`), and calls `img.verify()` to validate container integrity.
  - **Pass 2 (`load()`):** Reopens `BytesIO(data)` after `verify()`, re-checks format and dimensions, and calls `img.load()` to ensure pixel data actually decodes cleanly.
  - **Decompression-bomb handling:** Promotes `Image.DecompressionBombWarning` to an error inside `warnings.catch_warnings()` and catches both `Image.DecompressionBombError` and `Image.DecompressionBombWarning`, rejecting uploads with `UploadValidationError` (`400 Bad Request`).
  - **Malformed / truncated / unsupported handling:** Catches `(UnidentifiedImageError, OSError, SyntaxError, ValueError, IndexError, EOFError, struct.error)` — including Pillow's `IndexError` when verifying crafted PNGs missing an `IDAT` chunk — and raises `UploadValidationError` (`400`).
  - **Format mismatch check:** When `declared_content_type` is present and not empty or `application/octet-stream`, strips parameters, lowercases, and rejects mismatches against the decoded image's canonical MIME type (`image/jpeg`, `image/png`, `image/webp`).
- **Size limit:** Chunked read (`64 KB`) aborts immediately past `5 MB` (`5 * 1024 * 1024` bytes) and rejects empty files.
- **Safe storage:** Random `uuid4().hex.<ext>` filename written with `os.O_CREAT | os.O_EXCL | os.O_WRONLY` + `fsync` inside resolved `settings.upload_dir` (default `uploads/complaints/`), verified with `dest.relative_to(target_dir)` against path traversal. Wraps `os.fdopen(fd, "wb")` with descriptor close and file cleanup on failure. Client filename is never trusted or stored.
- **DB reference:** Relative POSIX string `complaints/<uuid>.<ext>` stored in `complaints.photo_path`.
- **Private access:** No `StaticFiles` mount for `uploads/` (verified `GET /uploads/complaints/anything.png` returns `404`).
- **Orphan prevention:** Order/item ownership is verified **before** writing to disk. If DB insert or `conn.commit()` fails, the transaction rolls back and `remove_stored_photo()` deletes the uploaded file.

---

## 5. Authorization & Ownership Protections

- Customer identity is always derived from the verified JWT (`user.id` via `require_customer`).
- Client-supplied `customer_id` in form data is explicitly rejected with `422`.
- All queries in `backend/app/services/complaints.py` filter strictly by `customer_id` using `%s` placeholders.
- `verify_customer_order_and_item()` checks both `(order_id, customer_id)` and `(order_item_id, order_id)` before photo storage and complaint insertion (reinforced by composite FKs in `database/schema.sql`).
- `get_db()` owns connection lifecycle; service functions never commit or close caller-owned connections.

---

## 6. Test Cases & Exact Results

### Customer API & Upload Security Tests (`backend/tests/test_customer_api.py`)
```text
collected 32 items
============================= 32 passed in 16.47s =============================
TARGETED_EXIT=0
```
Covers all customer API and Pillow hardening scenarios using genuinely decodable Pillow-generated test images for valid cases:
- Own orders only, own complaints only, valid complaint submission without photo, cross-customer order rejected (`404`), mismatched order-item rejected (`404`), missing/blank/invalid fields rejected (`422`), unauthenticated (`401`), staff token (`403`).
- Valid JPEG (with `../../evil.exe` traversal filename), PNG, and WebP accepted with safe server-generated filenames.
- Exact `5 MB` (`5,242,880` bytes) valid `tEXt`-padded PNG accepted; `5 MB + 1` rejected (`400`).
- Solid `5001x5001` 1-bit PNG (`> 25M` pixels, `< 5 MB` compressed) rejected (`400`, `"25 million pixel"`).
- Negative malformed/spoofed/unsupported/empty cases rejected (`400`) with zero orphan files: `doc.pdf`, `anim.gif`, `spoofed.jpg`, `spoofed.png`, `png_no_idat.png` (valid `IHDR` + `IEND` with no `IDAT`), `webp_bad_payload.webp` (invalid `VP8L` payload), `mismatch_png_as_jpg.jpg`, `mismatch_jpg_as_png.png`, `truncated.jpg`, `truncated.png`, `corrupted_png.png`, `bad_webp.webp`, `empty.jpg`.
- Simulated DB insert failure deletes uploaded file (zero orphans), `customer_id` override rejected (`422`), and `/uploads/complaints/anything.png` not served statically (`404`).

### Targeted Decompression-Bomb Warning Check
Verified directly against `detect_and_validate_image()` with a simulated `Image.DecompressionBombWarning`:
```text
BOMB_WARNING_REJECTED=True (Uploaded photo exceeds the 25 million pixel limit.)
```

### Full Regression Suite (`.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short -k "not test_ollama_model_available"`)
```text
collected 120 items / 1 deselected / 119 selected
===================== 119 passed, 1 deselected in 19.83s ======================
REGRESSION_EXIT=0
```
- `23` auth tests passed (`customer_recovery_test`)
- `32` customer API & Pillow photo security tests passed (`customer_recovery_test` + `tmp_path`)
- `46` policy engine unit tests passed
- `13` policy fact-loader PostgreSQL integration tests passed (`customer_recovery`, rolled back)
- `5` smoke tests passed (`1` Ollama smoke test deselected while Ollama daemon is stopped)
- **0 skipped, 0 failed.**

### Policy Evaluation (`.\.venv\Scripts\python.exe scripts/eval_policy.py`)
```text
Policy evaluation complete: 100/100 cases matched.
All 100/100 cases matched.
EVAL_EXIT=0
```

### Database & Upload Isolation Verification
- `DEMO_DB=customer_recovery`, `DEMO_DB_INTACT=True`: `customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`.
- `DEMO_MODIFIED_CUSTOMER_HASHES=0`, `DEMO_MODIFIED_STAFF_HASHES=0` (all demo password hashes remain placeholders).
- `TEST_DB=customer_recovery_test`, `TEST_DB_ALL_ZERO=True`: all 12 tables at `0` rows after fixture cleanup.
- `uploads/` contains only `.gitkeep` (zero leftover test uploads).
- `git diff --check` exit `0`; `PROTECTED_DIFF_LINES=0`.

---

## 7. Known Limitations

- `POST /customer/complaints` creates complaints with `status='open'` and does not yet invoke policy evaluation or recovery action execution (deferred to Stages 3–4).
- `complaint_type` is currently a temporary dev-only required form field until Day 4 introduces automatic classification via Ollama + LangGraph.
- Starlette parses the incoming `multipart/form-data` request body (buffering files above its threshold to temp storage) before `read_upload_limited()` runs inside the route handler.
- Valid images are verified and decoded in memory without re-encoding, so embedded metadata (e.g., EXIF/tEXt chunks) is preserved in the stored file.
- `verify_customer_order_and_item()` runs without `FOR UPDATE` row locking and concurrent duplicate-complaint prevention is deferred to Stage 3.
- A narrow dual-write window exists if the process crashes or DB connection drops between writing the file and `conn.commit()` completing (though handled exceptions remove the file).
- `created_at` combines `settings.app_today` with the current UTC time-of-day.
- `customer_id` override check (`"customer_id" in form`) checks exact lowercase key only.
- No staff photo-viewing endpoint exists yet (Stage 5).
- No CORS middleware yet (Stage 7).
- `GET /customer/orders` returns all orders for the customer without pagination (sufficient for synthetic dataset size).
- `test_smoke.py::test_ollama_model_available` is deselected in Day 3 regression because Ollama is not running during Day 3.

---

## 8. Integration Points for Stage 3

1. Call `backend/app/policy/facts.load_facts(conn, ...)` inside the same transaction after `SELECT ... FOR UPDATE` row locks on the order/item.
2. Add `backend/app/services/classification.py` (`classify()` placeholder returning the dev-supplied `complaint_type` without calling Ollama).
3. Add duplicate/live complaint & live `refund`/`replacement`/`reship` action checks before executing automated recovery.
4. Pass facts into the unchanged `backend/app/policy/engine.decide(facts)` and hand resulting `Decision` to Stage 4 action execution + `audit_log` writer.
