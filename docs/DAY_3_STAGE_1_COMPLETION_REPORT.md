# Day 3 Stage 1 Completion Report
## ReclaimCX — Authentication and Database Foundation

**Project:** ReclaimCX — Autonomous Customer Experience Recovery
**Branch:** `master` (HEAD `fe14ced`, Stage 1 changes **uncommitted**)
**Date:** 2026-12-27
**Python Runtime:** Python `3.11.0` (`.venv`)
**Database:** PostgreSQL `18.6` (`customer_recovery` untouched; `customer_recovery_test` created)

---

## 1. Summary

Stage 1 implemented the authentication foundation, database session dependency, configuration updates, demo password initializer, isolated test database, the 3 approved authentication endpoints, and 22 new authentication tests.

- **Protected files untouched:** `POLICY.md`, `database/schema.sql`, `data/seed/*`, `data/eval/*`, `backend/app/policy/*`, `docs/DAY_1_COMPLETION_REPORT.md`, `docs/DAY_2_COMPLETION_REPORT.md`, and the 4 preserved untracked items (`fix_status.sql`, `generate_data.py`, `generated_data/`, `schema.sql`).
- **No Ollama, LangGraph, or React work performed.**
- **No Git commits or pushes performed.**
- **Demo database (`customer_recovery`) untouched:** all 12 table counts match the Day 1/2 baseline.

---

## 2. Files Created & Modified

### Created
- `backend/app/auth/__init__.py`
- `backend/app/auth/security.py` — Argon2id password hashing/verification & HS256 JWT helpers
- `backend/app/auth/dependencies.py` — `AuthenticatedUser`, `get_current_user`, `require_customer`, `require_staff`
- `backend/app/api/__init__.py`
- `backend/app/api/auth.py` — `POST /auth/customer/login`, `POST /auth/staff/login`, `GET /auth/me`
- `scripts/set_demo_passwords.py` — explicit, transactional Argon2 password initializer (**not executed**)
- `backend/tests/test_auth.py` — 23 unit and real-`customer_recovery_test` API tests
- `docs/DAY_3_STAGE_1_COMPLETION_REPORT.md` — this report

### Modified
- `requirements.txt` — added `argon2-cffi>=23.1,<26.0` and `PyJWT>=2.9,<3.0`
- `.env.example` — added placeholder keys for `TEST_DATABASE_URL`, `JWT_*`, `DEMO_*`, and commented `APP_TODAY`
- `backend/app/config.py` — added `test_database_url`, `jwt_secret_key`, `jwt_algorithm`, `jwt_expire_minutes`, `app_today_override`/`app_today`, validators, and `require_jwt_secret()`
- `backend/app/db.py` — preserved `check_db_connection()` unchanged; added caller-owned `get_db()` dependency
- `backend/app/main.py` — registered `auth_router`; preserved `GET /health` unchanged

---

## 3. Dependency Versions Installed

| Package | Constraint in `requirements.txt` | Installed Version |
|---|---|---|
| `argon2-cffi` | `>=23.1,<26.0` | `25.1.0` |
| `PyJWT` | `>=2.9,<3.0` | `2.15.1` |

Transitive packages installed by pip: `argon2-cffi-bindings 26.2.0`, `cffi 2.1.1`, `pycparser 3.12`. No unrelated packages were upgraded.

---

## 4. Configuration Changes (`backend/app/config.py`)

- `database_url: SecretStr` — unchanged, still resolved from absolute project-root `ENV_FILE`.
- `test_database_url: SecretStr | None = None` — optional separate DSN for API tests (`TEST_DATABASE_URL`).
- `jwt_secret_key: SecretStr | None = None` — required for all token signing/verification; **no hardcoded fallback**.
  - Note: Kept nullable on `Settings` so non-auth scripts (`scripts/eval_policy.py`) and existing smoke/policy tests continue to import cleanly before the user adds `JWT_SECRET_KEY` to `.env`.
  - `require_jwt_secret()` fails closed with `RuntimeError` if unset, empty, contains `CHANGE_ME`/`REPLACE_WITH`, or is shorter than `32` characters.
- `jwt_algorithm: str = "HS256"` — validator rejects any value other than `"HS256"`.
- `jwt_expire_minutes: int = 60` — validator enforces `> 0`.
- `app_today_override: str | None = Field(default=None, validation_alias="APP_TODAY")` — validated ISO date when non-empty.
- `app_today` property — returns `APP_TODAY` if configured, otherwise falls back to `EVAL_REFERENCE_DATE` (`2026-12-01`).
- All Ollama settings remain unchanged.

---

## 5. Database Dependency Behavior (`backend/app/db.py`)

- `check_db_connection()` is **unchanged**.
- Added `get_db()`:
  - Opens a `psycopg` connection using `settings.database_url.get_secret_value()` with `connect_timeout=5` and `autocommit=False`.
  - Yields the caller-owned connection without auto-committing.
  - Rolls back on unhandled exceptions and re-raises.
  - Always closes the connection in `finally`.

---

## 6. Authentication Architecture

### `backend/app/auth/security.py`
- `hash_password(password)` — Argon2id hash via `argon2.PasswordHasher()`.
- `verify_password(password, password_hash)` — returns `False` safely for `None`, empty, malformed, or placeholder hashes (e.g., `FAKE_NOT_A_REAL_PASSWORD_HASH`); catches `VerifyMismatchError`, `VerificationError`, `InvalidHashError`.
- `verify_password_with_dummy(password, password_hash, dummy_hash)` — runs a dummy Argon2 verification for placeholder, non-Argon2, or malformed (`$argon2id$corrupted`) stored hashes to avoid immediate early-return timing differences, while performing only a **single** Argon2 verification on ordinary password mismatches.
- `create_access_token(user_id, role, email, *, expires_delta=None)` — signs HS256 JWT with string `sub`, `role` (`"customer"` or `"staff"`), normalized `email`, `iat`, and `exp`.
- `decode_access_token(token)` — enforces `algorithms=["HS256"]`, `require=["sub", "role", "email", "iat", "exp"]`, signature/expiry/iat verification, positive-integer string `sub`, valid `role`, and non-empty `email`. Raises `TokenError` without leaking tokens or secrets.

### `backend/app/auth/dependencies.py`
- `AuthenticatedUser(id, role, email, name)` frozen dataclass.
- `get_current_user` — parses `Authorization: Bearer <token>`, decodes JWT, verifies user still exists in `customers` (for `customer`) or `staff` (for `staff`) with matching `id` and `LOWER(email)`, and returns `401` otherwise (`500` generic message if `JWT_SECRET_KEY` is unconfigured).
- `require_customer` / `require_staff` — enforce role match (`403` on cross-role token).

---

## 7. Authentication Endpoints (Exact OpenAPI Routes Verified)

Active routes on `app`:
- `GET /health` *(unchanged)*
- `POST /auth/customer/login`
- `POST /auth/staff/login`
- `GET /auth/me`

### `POST /auth/customer/login` & `POST /auth/staff/login`
Request:
```json
{
  "email": "customer0001@example.com",
  "password": "<DEMO_PASSWORD>"
}
```
Success (`200 OK`):
```json
{
  "access_token": "<SIGNED_HS256_JWT>",
  "token_type": "bearer",
  "user": {
    "id": 1,
    "role": "customer",
    "email": "customer0001@example.com",
    "name": "Zaid Dixit"
  }
}
```
Failure (`401 Unauthorized` — identical for unknown email, wrong password, placeholder hash, or wrong role table):
```json
{
  "detail": "Invalid email or password."
}
```
When an email is not found, `verify_password()` runs against a module-level dummy Argon2 hash to reduce timing differences.

### `GET /auth/me`
Header: `Authorization: Bearer <SIGNED_HS256_JWT>`
Success (`200 OK`):
```json
{
  "id": 1,
  "role": "customer",
  "email": "customer0001@example.com",
  "name": "Zaid Dixit"
}
```
Missing/invalid/expired/deleted-user token: `401 Unauthorized` (`WWW-Authenticate: Bearer`).

---

## 8. Separate Test Database Setup (`customer_recovery_test`)

- Verified absent in Step 0 (`TEST_DB_EXISTS=False`).
- Created with `CREATE DATABASE customer_recovery_test WITH ENCODING 'UTF8';`.
- Loaded unchanged `database/schema.sql` cleanly in a single transaction.
- Verified 12 empty tables (`0` rows each): `audit_log`, `complaints`, `customers`, `feedback`, `order_items`, `orders`, `payments`, `policy_rules`, `products`, `recovery_actions`, `refunds`, `staff`.
- Verified `customer_recovery` counts remain exact baseline: `customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`.
- `backend/tests/test_auth.py` uses `TEST_DATABASE_URL` exclusively, asserts `current_database() == "customer_recovery_test"`, and rolls back every transaction in `finally`.

---

## 9. Demo Password Script (`scripts/set_demo_passwords.py`)

**Not executed** — waiting for explicit user confirmation and real `.env` values.

Verified accounts in `customer_recovery`:
- Staff emails present: `staff01@example.com` through `staff05@example.com`
- Customer sample emails: `customer0001@example.com`, `customer0002@example.com`, `customer0003@example.com`

Required env vars in local `.env` (or PowerShell session):
```env
DEMO_STAFF_EMAIL=staff01@example.com
DEMO_STAFF_PASSWORD=<CHOOSE_STRONG_PASSWORD>
DEMO_CUSTOMER_EMAILS=customer0001@example.com,customer0002@example.com
DEMO_CUSTOMER_PASSWORD=<CHOOSE_STRONG_PASSWORD>
```

Usage (from repository root):
```powershell
.\.venv\Scripts\python.exe scripts/set_demo_passwords.py
```
Behavior: verifies every target account exists before updating, hashes with Argon2id, updates only the listed accounts inside one transaction, rolls back on error, and never prints passwords or hashes.

---

## 10. Test & Evaluation Results

### Final Environment Configuration Check (Directly from `.env`, No Injection, No Secrets Printed)
- `DATABASE_URL`: **VALID** — connected to `customer_recovery` (PostgreSQL `18.6`).
- `TEST_DATABASE_URL`: **VALID** — connected to `customer_recovery_test` (PostgreSQL `18.6`).
- `JWT_SECRET_KEY`: **VALID** (`JWT_SECRET_KEY_VALID=True`).
- `ENV_EXIT=0`.

### Authentication tests (`.\.venv\Scripts\python.exe -m pytest backend/tests/test_auth.py -v` — NO env injection)
```text
collected 23 items
============================= 23 passed in 3.49s ==============================
AUTH_EXIT=0
```
- **23 passed, 0 skipped, 0 failed, 0 warnings** against real `customer_recovery_test`.
- Includes `test_placeholder_and_malformed_hashes_use_dummy_verify_path`, confirming dummy Argon2 verification runs for both `FAKE_NOT_A_REAL_PASSWORD_HASH` and `$argon2id$corrupted`, and does **not** run extra dummy verification for ordinary wrong passwords on valid hashes.

### Regression suite (`.\.venv\Scripts\python.exe -m pytest backend/tests -v -k "not test_ollama_model_available"` — NO env injection)
```text
collected 88 items / 1 deselected / 87 selected
====================== 87 passed, 1 deselected in 4.67s =======================
REG_EXIT=0
```
- `23` auth tests passed (against `customer_recovery_test`).
- `46` policy engine unit tests passed.
- `13` policy PostgreSQL integration tests passed (against `customer_recovery`).
- `5` smoke tests passed (`1` Ollama smoke test deselected because Ollama daemon is not running).
- **0 skipped, 0 failed, 0 warnings.**

### Policy evaluation (`.\.venv\Scripts\python.exe scripts/eval_policy.py`)
```text
Policy evaluation complete: 100/100 cases matched.
All 100/100 cases matched.
EVAL_EXIT=0
```

### Database Preservation Verification
- **Demo DB (`customer_recovery`):** Exact match across all 12 tables (`DEMO_COUNT_MISMATCHES=0`): `customers=500`, `staff=5`, `products=100`, `orders=2000`, `order_items=3897`, `payments=2000`, `refunds=200`, `policy_rules=8`, `complaints=300`, `recovery_actions=163`, `feedback=0`, `audit_log=0`.
- **Demo password hashes untouched:** `DEMO_PLACEHOLDER_CUSTOMERS=500`, `DEMO_PLACEHOLDER_STAFF=5` (confirms `scripts/set_demo_passwords.py` has **not** been executed).
- **Test DB (`customer_recovery_test`):** Confirmed separate database with all `12` schema tables and `0` rows in every table (`audit_log`, `complaints`, `customers`, `feedback`, `order_items`, `orders`, `payments`, `policy_rules`, `products`, `recovery_actions`, `refunds`, `staff`).

---

## 11. Security Checks

- Passwords hashed with Argon2id; unique random salts per hash.
- Placeholder seed hashes (`FAKE_NOT_A_REAL_PASSWORD_HASH`) strictly rejected.
- HS256 JWTs signed with a validated `>= 32`-char secret from `JWT_SECRET_KEY`; no hardcoded fallback secret.
- Algorithm allowlist restricted strictly to `["HS256"]`.
- Identical generic `401` response for missing email, wrong password, placeholder hash, and cross-role login.
- Dummy Argon2 verification on unknown email reduces timing leakage.
- No passwords, password hashes, tokens, or DSNs logged or returned in API responses.
- All SQL queries parameterized (`%s`).
- `customer_recovery_test` strictly isolated from `customer_recovery`.

---

## 12. Outstanding Issues & Next Steps

1. **Stage 1 verification is completely green** (directly from `.env`, no injection).
2. **Start Ollama before running `test_smoke.py::test_ollama_model_available`** (currently excluded only because Ollama daemon is not running).
3. **Demo account passwords are still placeholders** until you explicitly approve/run `scripts/set_demo_passwords.py` after configuring `DEMO_*` in `.env`.
4. **Commit decision:** All Stage 1 changes are unstaged and uncommitted awaiting your review before moving to Stage 2.
