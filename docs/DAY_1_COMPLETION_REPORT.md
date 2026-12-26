# Day 1 Completion & Handover Report
## Autonomous Customer Experience Recovery

**Project:** TCS Socially Relevant Project 06 — AI for Business (Sector: **e-commerce**)  
**Timeline:** 7-Day Sprint — End of **Day 1**  
**Report Date:** 2026-12-26  
**Report File:** `docs/DAY_1_COMPLETION_REPORT.md`  
**Evaluation Reference Date (`APP_TODAY` / `EVAL_REFERENCE_DATE`):** `2026-12-01`

> **Scope Statement:** Day 1 completed environment setup, repository organization, PostgreSQL 18.6 schema and synthetic data loading, local Ollama (`qwen3.5:4b`) verification, backend configuration hardening, a minimal FastAPI `/health` service, smoke tests, README documentation, and Git initialization/staging. **The complaint recovery workflow itself (policy rules engine, recovery action execution, LangGraph pipeline, authentication, photo upload, and React frontend) has NOT been implemented yet.**

---

## Executive Summary

At the end of Day 1, the development foundation for **Autonomous Customer Experience Recovery** is fully established and verified:

- **Database:** PostgreSQL **18.6** (`UTF8`) is running with database `customer_recovery`, all **12 tables** created from `database/schema.sql`, synthetic seed data loaded via `data/seed/load.sql`, and historical complaint statuses updated via `database/fix_status.sql` (`awaiting_human = 220`, `awaiting_customer = 80`). All 12 table row counts were **newly verified** directly against PostgreSQL.
- **Local LLM:** Ollama **0.35.1** is running with `qwen3.5:4b` (`Q4_K_M`, 4.2B parameters, `3.3 GB`). Verified JSON classification smoke test with `think: false`, `num_ctx: 4096`, `temperature: 0`, `presence_penalty: 0` returned valid JSON in **6.51 s cold** (`5.52 s` load) and **1.07 s warm** (`0.01 s` load) with `0` thinking tokens.
- **Backend Foundation:** Python **3.11.0** `.venv` installed from `requirements.txt`. Hardened configuration (`SecretStr`, sanitized DB error messages, absolute project-root `.env` path) and a minimal FastAPI app exposing `GET /health` are in place.
- **Testing:** Non-database smoke tests (`3 passed, 1 deselected in 2.54s`) were executed by the agent before `.env` existed; the full suite (`4 passed in 2.82s`) and live `GET /health` check (HTTP `200`, `"status": "ok"`) were executed and confirmed by the user after configuring `.env`.
- **Git & Documentation:** `README.md` is updated with accurate Day 1 instructions. Git is initialized on branch `master` with **33 intended files staged**, **no commit created**, **no remote configured**, and **no secrets staged**. Original source files remain untouched and untracked on disk.

---

## Part 1 — Project Overview and Original Objective

### 1.1 Project Title
**Autonomous Customer Experience Recovery** (TCS Socially Relevant Project 06, AI for Business — **e-commerce**).

### 1.2 Problem Statement
Closing a support ticket does not mean the customer's problem is actually solved. In e-commerce, delivery delays, damaged items, missing items, wrong items, and stalled refunds frequently end with generic replies or premature ticket closures rather than verified resolutions.

### 1.3 Why This Problem Matters in E-Commerce
- E-commerce recovery involves real financial exposure (refunds, replacements, reships, coupons) and strict operational constraints (time windows, stock levels, photo evidence, repeat-claim abuse).
- Poor recovery drives customer churn, repeat contacts, and manual support backlog.
- Prematurely closing tickets hides unresolved failures instead of measuring true resolution.

### 1.4 The Exact Problem We Intend to Solve
Build an AI-assisted recovery system that resolves e-commerce delivery and order complaints through:
1. Policy-controlled actions (never arbitrary AI promises).
2. Human escalation for high-value, unclear, conflicting, or out-of-policy cases.
3. Explicit verification of whether the customer's issue was actually resolved.

### 1.5 Proposed Solution
A single FastAPI + PostgreSQL + LangGraph + local Ollama (`qwen3.5:4b`) + React/Tailwind CSS web application covering five complaint categories in v1:
- `delayed` (delayed delivery)
- `damaged` (damaged item)
- `missing_item` (missing item)
- `wrong_item` (wrong item)
- `refund_delay` (refund delay)

All refunds, replacements, reships, coupons, and priority tickets are **simulated** inside PostgreSQL. Out of scope for the 1-week MVP: multilingual support, voice, social media, learning from outcomes, analytics dashboard, and email notifications.

### 1.6 Target Workflow (Planned — Not Yet Implemented)
```text
Detect → Understand → Investigate → Decide → Act → Verify
```

| Stage | Responsibility | Component (Planned) |
|---|---|---|
| **Detect** | Customer signs in, selects their own order, submits complaint (and optional damage photo) | React UI + FastAPI (`FR-01`, `FR-10`) |
| **Understand** | Classify complaint type, urgency, and sentiment into structured JSON | Ollama `qwen3.5:4b` (`FR-02`) |
| **Investigate** | Fetch order, item, stock, delivery, payment, refund, and complaint history | PostgreSQL query layer (`FR-03`) |
| **Decide** | Apply `POLICY.md` deterministically; choose eligible action(s), human approval, or escalation | Python policy rules engine (`FR-04`, `FR-06`) |
| **Act** | Execute simulated action(s) or queue for staff approval/override, guarded by duplicate-action index | Backend action service + staff UI (`FR-05`, `FR-07`, `FR-09`) |
| **Verify** | Confirm action succeeded, ask customer if resolved, reopen if unresolved | Backend verification + feedback loop (`FR-08`) |

### 1.7 Fundamental Design Principle
> **"AI understands and writes; code decides."**

Technically, this means:
- The **LLM (Ollama `qwen3.5:4b`)** is strictly limited to unstructured language tasks: interpreting free-text complaint messages into structured fields (`complaint_type`, `urgency`, `sentiment`) and drafting customer-facing explanations/apologies.
- **Deterministic Python code + PostgreSQL constraints** own 100% of business decisions: calendar-day math, policy eligibility, refund thresholds, repeat-claim checks, conflict detection, stock checks, human escalation, state transitions, and duplicate-action prevention.
- The LLM never directly mutates balances, approves refunds, rejects complaints, or bypasses `POLICY.md`.

### 1.8 Verified Resolution vs. Ticket Closure
Traditional helpdesk workflows treat "action triggered" or "reply sent" as "ticket closed." This project focuses on **verified resolution** (`FR-08`): after an action completes, complaints move to `awaiting_customer` (not immediately `resolved`), the system collects explicit customer confirmation in `feedback` (`resolved`, `rating`, `comment`), and unresolved cases transition to `reopened`. *(Per `MASTER_PROMPT.md`, autonomous actions already exist in commercial tools, so we do not claim them as novel; the literature review must test whether verified resolution represents a real gap.)*

### 1.9 Difference from an Ordinary Chatbot
| Aspect | Ordinary Chatbot | Planned Recovery System |
|---|---|---|
| Decision authority | LLM improvises replies/promises | Deterministic Python rules enforce `POLICY.md` |
| Data grounding | Conversation text only | Live PostgreSQL order, payment, refund, stock & history records |
| High-risk handling | Often guesses or refuses | Mandatory human approval/escalation (`never reject automatically`) |
| Side effects | None (text only) | Simulated, auditable DB actions with unique partial index protection |
| Closure criteria | Last message sent | Explicit outcome verification + customer feedback + reopen path |
| Auditability | Chat transcript | Structured JSONB `audit_log` for every workflow step |

### 1.10 Implemented vs. Planned Status
- **Implemented (Day 1):** Project structure, SHA-256-verified file copies, PostgreSQL 18.6 schema/seed/status setup, Python 3.11 `.venv`, Ollama `qwen3.5:4b` verification, hardened config/DB module, FastAPI `GET /health`, 4 smoke tests, updated `README.md`, Git initialization and staging.
- **Planned (Days 2–7):** Policy rules engine, auth & ownership enforcement, complaint/action/review/upload APIs, LangGraph workflow, React/Tailwind frontend, 100-case evaluation (LLM-only vs. LLM+rules), final report and demo.

---

## Part 2 — Original Technical Decisions

| Decision | Choice | Status | Notes / Basis |
|---|---|---|---|
| Backend framework | Python + FastAPI (Uvicorn) | Day 1 skeleton ready | Confirmed in `MASTER_PROMPT.md` and `README.md` |
| Database | PostgreSQL **18.6** | Verified live | Team environment confirmed PG 18; DB name `customer_recovery` |
| Database driver | `psycopg` v3 (`psycopg[binary]`) | Installed (`3.3.11`) | Native PG 18 compatibility on Windows Python 3.11 |
| AI runtime | Ollama (`0.35.1`) | Verified live | Local inference, no external API keys or data egress |
| Selected LLM | `qwen3.5:4b` | Verified live | Chosen for team setup (originally "Gemma 4 or Qwen 3.5") |
| Model quantization | `Q4_K_M` | Verified (`ollama show`) | `3.3 GB` artifact, 4.2B parameters |
| Context window override | `num_ctx = 4096` | Configured in `.env.example` / `config.py` | Caps native `262144` context to fit RTX 4050 6 GB VRAM |
| Thinking mode | `think = false` (disabled by default) | Configured & tested | Avoids hidden CoT latency tax against 10 s p95 target |
| Temperature | `0.0` | Configured & tested | Overrides model default `1.0` for deterministic JSON |
| Presence penalty | `0.0` | Configured & tested | Overrides model default `1.5` for clean structured output |
| Model timeout | `15.0` seconds | Configured in `config.py` | Aligned with local latency envelope |
| Frontend | React + Tailwind CSS | Planned (Day 5) | Fallback: Streamlit if React screens are not ready by end of Day 5 |
| Workflow orchestration | LangGraph (`langgraph 1.3.6`, `langchain-ollama 1.2.0`) | Installed; workflow planned (Day 4) | Single graph, not multi-agent |
| Testing | `pytest` (`8.4.2`) | Active (`4 passed` user-confirmed) | Smoke tests implemented; rules/API/eval tests planned |
| Version control | Git (`2.51.0.windows.1`) + GitHub | Git initialized; remote not set | 33 files staged; no commit or push yet |

### Key Process & Architecture Decisions
- **Windows 11 + Python 3.11 virtual environment:** All three team members run Windows 11 with Python 3.11. On the primary machine, default `python` resolved to **Python 3.14.7** and `py -3.11` failed due to a user-folder `PATH` mismatch (space vs. hyphen). Invoking the Python 3.11 executable directly ensured consistent dependency wheels and matched the team's Python 3.11 target.
- **Absolute executable paths without mutating global `PATH`:** Where shell `PATH` did not resolve `psql`, `ollama`, or `py -3.11`, commands invoked the absolute executable paths directly so global Windows settings remained untouched.
- **COPY rather than MOVE for original source files:** Explicit project decision to preserve original files (`schema.sql`, `fix_status.sql`, `generate_data.py`, and `generated_data/`) untouched as backups. All 18 copied files were verified via SHA-256 checksums. Only the duplicate `generated_data/generate_data.py` (byte-for-byte identical to root `generate_data.py`) was omitted from `data/seed/`.
- **`database/` instead of `db/`:** Explicitly confirmed in the approved Day 1 directory layout (`database/` was selected over the initially proposed `db/`; no separate written rationale was recorded beyond the explicit structural approval).
- **Why `fix_status.sql` runs immediately after `load.sql`:** `data/seed/complaints.csv` imports all 300 historical complaints with status `open`. `database/fix_status.sql` updates each complaint to `awaiting_human` (no recovery actions yet, or has a `pending_approval` action) or `awaiting_customer` (otherwise), matching the lifecycle rules in `database/schema.sql`.
- **Single LangGraph workflow rather than multiple agents:** Confirmed in `MASTER_PROMPT.md` ("One LangGraph workflow, not many agents") to keep the 1-week system debuggable, deterministic, auditable, and fast on a local 4B model.

---

## Part 3 — Development Environment Setup

### 3.1 Primary Machine & Toolchain (Observed)

| Component | Observed Value | Role in Project |
|---|---|---|
| Operating System | Microsoft Windows 11 Home Single Language, Version `10.0.26300` (Build `26300`) | Primary dev host (all 3 team members on Windows 11) |
| System RAM | `23.69 GB` usable observed *(confirmed team baseline spec: `16 GB RAM`)* | Supports PostgreSQL, FastAPI, Python, and local LLM |
| GPU | NVIDIA GeForce RTX 4050 Laptop GPU (`6141 MiB` total VRAM) | Local GPU inference for `qwen3.5:4b` |
| Python (default on `PATH`) | `3.14.7` | **Not used** for this project |
| Python (additional installed) | `3.13` and **`3.11.0`** | **3.11.0** used for `.venv` |
| Python 3.11 executable | `<USER_PROFILE>\AppData\Local\Programs\Python\Python311\python.exe` | Used explicitly to create `.venv` |
| Virtual environment | `<REPO_ROOT>\.venv\` (`pip` upgraded `22.3` → `26.3.1`) | Isolated Python 3.11 dependencies |
| Git | `2.51.0.windows.1` | Local version control |
| PostgreSQL | `18.6` (`server_encoding = UTF8`), service `postgresql-x64-18` (`Running`, `Automatic`) | Relational store & constraint enforcement |
| `psql` executable | `C:\Program Files\PostgreSQL\18\bin\psql.exe` | Schema, seed CSV `\copy`, and `fix_status.sql` execution |
| Ollama | `0.35.1` at `<USER_PROFILE>\AppData\Local\Programs\Ollama\ollama.exe` | Local LLM server on `http://localhost:11434` |
| Installed Ollama models | `qwen3.5:4b` (`d8b0f5e9760c`, `3.3 GB`), `qwen2.5:1.5b-instruct` (`986 MB`), `qwen2.5:3b` (`1.9 GB`) | Only `qwen3.5:4b` is configured for this project |

### 3.2 `qwen3.5:4b` Metadata & Smoke Test Verification
From `ollama show qwen3.5:4b`:
- **Architecture / Params / Quant:** `qwen35` / `4.2B` / `Q4_K_M` (`requires >= 0.30.0`, Apache 2.0)
- **Native context length:** `262144` (explicitly capped at `4096` in app config)
- **Embedding length:** `2560`
- **Capabilities:** `completion`, `vision` (`clip` projector, `333.51M`), `tools`, `thinking` (`false`, `true`; **default `true`**)
- **Model default sampling params:** `temperature: 1`, `top_k: 20`, `top_p: 0.95`, `presence_penalty: 1.5` *(overridden to `temperature: 0`, `presence_penalty: 0`)*

**Observed Ollama JSON classification smoke test** (`think: false`, `format: "json"`, `num_ctx: 4096`, `temperature: 0`, `presence_penalty: 0`):
- **Cold request:** `6.51 s` total (`5.52 s` model load, `~1.0 s` inference), `0` thinking tokens, valid JSON.
- **Warm request:** **`1.07 s` total** (`0.01 s` load), `0` thinking tokens, valid JSON:
  ```json
  {
    "complaint_type": "delayed",
    "urgency": "medium",
    "sentiment": "negative"
  }
  ```
- **GPU VRAM note:** At initial check, `4751 MiB` was used / `1170 MiB` free (other desktop apps using VRAM); at end-of-day live check, **`1157 MiB` used / `4764 MiB` free**.
- **Client latency note:** PowerShell `Invoke-RestMethod` against `localhost` added ~2 s of IPv6→IPv4 fallback latency on Windows; prefer `127.0.0.1` or `httpx` during Day 6 benchmarking.

### 3.3 `PATH` Issues Encountered & Resolution
| Issue | Cause | Handling (no global `PATH` changes) |
|---|---|---|
| `py -3.11` failed to launch | Windows `PATH`/launcher referenced a space-separated user-folder variant instead of the actual hyphenated `<USER_PROFILE>` directory | Invoked `<USER_PROFILE>\AppData\Local\Programs\Python\Python311\python.exe` directly for venv creation |
| `ollama` not found in shell | Same space-vs-hyphen mismatch in `PATH` | Used `<USER_PROFILE>\AppData\Local\Programs\Ollama\ollama.exe` and HTTP API `http://127.0.0.1:11434` |
| `psql` not found in shell | `C:\Program Files\PostgreSQL\18\bin` not on shell `PATH` | Invoked `C:\Program Files\PostgreSQL\18\bin\psql.exe` directly |
| Default `python` was `3.14.7` | Newer Python registered first in `py`/system `PATH` | Explicitly created and used `.venv` built with Python `3.11.0` |

### 3.4 Installed Python Dependencies (`requirements.txt`)
Installed in `.venv`: `fastapi 0.168.5`, `uvicorn 0.58.0`, `pydantic 2.14.4`, `pydantic-settings 2.16.4`, `python-dotenv 1.2.5`, `python-multipart 0.0.37`, `psycopg 3.3.11` + `psycopg-binary 3.3.11`, `langgraph 1.3.6`, `langchain-core 1.9.6`, `langchain-ollama 1.2.0`, `ollama 0.6.5`, `httpx 0.29.0`, `pytest 8.4.2`, `Faker 39.1.0` (plus transitive packages).

---

## Part 4 — Project Directory Structure

```text
customer-recovery/
├── backend/
│   ├── app/
│   │   ├── __init__.py          # Implemented (empty package marker)
│   │   ├── config.py            # Implemented (Pydantic Settings, SecretStr, absolute .env path)
│   │   ├── db.py                # Implemented (psycopg 3 check, sanitized errors)
│   │   └── main.py              # Implemented (FastAPI app, GET /health)
│   └── tests/
│       └── .gitkeep             # Placeholder (Day 2/3 backend tests)
├── data/
│   ├── eval/
│   │   └── test_complaints.csv  # 100-case isolated evaluation set (DO NOT tune prompts on this)
│   └── seed/
│       ├── README.txt           # Synthetic dataset documentation
│       ├── load.sql             # Transactional \copy loader + SERIAL sequence resets
│       ├── customers.csv        # 500 rows
│       ├── staff.csv            # 5 rows
│       ├── products.csv         # 100 rows
│       ├── orders.csv           # 2,000 rows
│       ├── order_items.csv      # 3,897 rows
│       ├── payments.csv         # 2,000 rows
│       ├── refunds.csv          # 200 rows
│       ├── policy_rules.csv     # 8 rows
│       ├── complaints.csv       # 300 rows
│       ├── recovery_actions.csv # 163 rows
│       ├── feedback.csv         # 0 rows (header only)
│       └── audit_log.csv        # 0 rows (header only)
├── database/
│   ├── schema.sql               # Implemented (12-table PostgreSQL DDL)
│   └── fix_status.sql           # Implemented (complaint status backfill)
├── docs/
│   ├── .gitkeep                 # Placeholder
│   └── DAY_1_COMPLETION_REPORT.md # This report (created after initial staging)
├── frontend/
│   └── .gitkeep                 # Placeholder (Day 5 React + Tailwind CSS)
├── scripts/
│   └── generate_data.py         # Canonical reference copy of synthetic data generator
├── tests/
│   └── test_smoke.py            # Implemented (4 Day 1 smoke tests)
├── uploads/
│   └── .gitkeep                 # Placeholder (Day 3 FR-10 damage photos; contents gitignored)
├── .env                         # Local only (NEVER committed — gitignored)
├── .env.example                 # Implemented (safe placeholder template)
├── .gitignore                   # Implemented (ignores .env, .venv, caches, node_modules, uploads)
├── MASTER_PROMPT.md             # Project specification & mentor context
├── POLICY.md                    # Authoritative business recovery policy
├── README.md                    # Updated Day 1 setup & architecture documentation
├── requirements.txt             # Python 3.11 dependency specification
├── [UNTRACKED] schema.sql       # Preserved untouched original copy
├── [UNTRACKED] fix_status.sql   # Preserved untouched original copy
├── [UNTRACKED] generate_data.py # Preserved untouched original copy
└── [UNTRACKED] generated_data/  # Preserved untouched original folder (incl. duplicate generate_data.py)
```

- **Local-only ignored directories present on disk:** `.venv/`, `.pytest_cache/`, `backend/app/__pycache__/`, `tests/__pycache__/`.
- **Why original files remain outside the staged structure:** Per the explicit COPY-not-MOVE policy, original files were preserved intact as unmodified backups and intentionally excluded from Git staging so the repository contains a single clean copy of each asset.

---

## Part 5 — Database Implementation

### 5.1 Creation & Non-Secret Connection Metadata
- **Engine:** PostgreSQL `18.6` (`server_encoding = UTF8`, client load encoding `PGCLIENTENCODING=UTF8`).
- **Database:** `customer_recovery` on `localhost:5432`, role `postgres` (password stored only in gitignored local `.env`).
- **Execution order:**
  1. `database/schema.sql` (with `-v ON_ERROR_STOP=1`)
  2. `data/seed/load.sql` (run from `data/seed/` with `-v ON_ERROR_STOP=1` and `PGCLIENTENCODING=UTF8`)
  3. `database/fix_status.sql` (with `-v ON_ERROR_STOP=1`)
- No modifications were needed to `schema.sql`, `load.sql`, or `fix_status.sql` for PostgreSQL 18.6.

### 5.2 Complete Schema Overview (Exact Columns from `database/schema.sql`)

| # | Table | Exact Columns & Key Constraints | Purpose |
|---|---|---|---|
| 1 | `customers` | `id SERIAL PK`, `name TEXT NOT NULL`, `email TEXT NOT NULL UNIQUE`, `password_hash TEXT NOT NULL` | Customer accounts |
| 2 | `staff` | `id SERIAL PK`, `name TEXT NOT NULL`, `email TEXT NOT NULL UNIQUE`, `password_hash TEXT NOT NULL` | Support staff who review/approve escalations |
| 3 | `products` | `id SERIAL PK`, `name TEXT NOT NULL`, `price NUMERIC(10,2) NOT NULL CHECK (>= 0)`, `stock INT NOT NULL DEFAULT 0 CHECK (>= 0)` | Catalog & stock availability (drives refund-vs-replacement fallback) |
| 4 | `orders` | `id SERIAL PK`, `customer_id INT NOT NULL FK→customers(id)`, `status TEXT CHECK ('placed','shipped','delivered','cancelled')`, `ordered_at TIMESTAMPTZ NOT NULL`, `promised_date DATE NOT NULL`, `delivered_at TIMESTAMPTZ`, `UNIQUE (id, customer_id)` | Customer order lifecycle & delivery dates |
| 5 | `order_items` | `id SERIAL PK`, `order_id INT NOT NULL FK→orders(id)`, `product_id INT NOT NULL FK→products(id)`, `quantity INT NOT NULL CHECK (> 0)`, `unit_price NUMERIC(10,2) NOT NULL CHECK (>= 0)`, `UNIQUE (id, order_id)` | Purchased line items (refund amount = `quantity × unit_price`) |
| 6 | `payments` | `id SERIAL PK`, `order_id INT NOT NULL FK→orders(id)`, `amount NUMERIC(10,2) NOT NULL CHECK (> 0)`, `status TEXT CHECK ('paid','failed')`, `paid_at TIMESTAMPTZ` | Payment outcomes (detects failed-payment conflicts) |
| 7 | `refunds` | `id SERIAL PK`, `payment_id INT NOT NULL FK→payments(id)`, `amount NUMERIC(10,2) NOT NULL CHECK (> 0)`, `status TEXT CHECK ('pending','completed','failed')`, `requested_at TIMESTAMPTZ NOT NULL DEFAULT now()`, `completed_at TIMESTAMPTZ` | Historical & pending refunds (drives refund delay & 90-day 3rd-claim rule) |
| 8 | `policy_rules` | `id SERIAL PK`, `complaint_type TEXT CHECK ('delayed','damaged','missing_item','wrong_item','refund_delay')`, `min_days INT`, `max_days INT`, `action TEXT NOT NULL`, `coupon_amount NUMERIC(10,2)`, `needs_photo BOOLEAN NOT NULL DEFAULT FALSE`, `needs_human BOOLEAN NOT NULL DEFAULT FALSE` | Reference table of recovery policy rules |
| 9 | `complaints` | `id SERIAL PK`, `customer_id INT NOT NULL FK→customers(id)`, `order_id INT NOT NULL`, `order_item_id INT`, `message TEXT NOT NULL`, `photo_path TEXT`, `complaint_type TEXT CHECK (...,'unclear')`, `sentiment TEXT CHECK ('positive','neutral','negative')`, `urgency TEXT CHECK ('low','medium','high')`, `status TEXT NOT NULL DEFAULT 'open' CHECK ('open','awaiting_human','awaiting_customer','resolved','reopened')`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`, composite FKs `(order_id, customer_id)→orders(id, customer_id)` and `(order_item_id, order_id)→order_items(id, order_id)` | Customer complaints with ownership integrity |
| 10 | `recovery_actions` | `id SERIAL PK`, `complaint_id INT NOT NULL FK→complaints(id)`, `policy_rule_id INT FK→policy_rules(id)`, `action_type TEXT CHECK ('apology','priority_ticket','coupon','refund','replacement','reship')`, `amount NUMERIC(10,2)`, `reason TEXT NOT NULL`, `status TEXT CHECK ('pending_approval','approved','rejected','done','failed')`, `reviewed_by INT FK→staff(id)`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()` | Proposed, approved, rejected, executed, or failed recovery actions |
| 11 | `feedback` | `id SERIAL PK`, `complaint_id INT NOT NULL FK→complaints(id)`, `resolved BOOLEAN NOT NULL`, `rating INT CHECK (1..5)`, `comment TEXT`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()` | Customer resolution verification (`FR-08`) |
| 12 | `audit_log` | `id SERIAL PK`, `complaint_id INT NOT NULL FK→complaints(id)`, `step TEXT NOT NULL`, `details JSONB NOT NULL DEFAULT '{}'`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()` | Step-by-step workflow trace (`FR-09`) |

### 5.3 Key Relational & Integrity Features
- **Ownership enforcement in SQL:** `UNIQUE (id, customer_id)` on `orders` and `UNIQUE (id, order_id)` on `order_items`, paired with composite foreign keys on `complaints`, make it impossible at the database level for a customer to file a complaint against another customer's order or mismatched order item.
- **Duplicate-action prevention:** Partial unique index:
  ```sql
  CREATE UNIQUE INDEX one_live_action ON recovery_actions (complaint_id, action_type)
    WHERE status IN ('pending_approval','approved','done');
  ```
  Blocks the same action type from being simultaneously pending, approved, or completed twice for the same complaint, while still allowing retries after `rejected` or `failed`.
- **`SERIAL` & sequence resetting:** All 12 tables use `SERIAL PRIMARY KEY`. Because `load.sql` imports explicit IDs via `\copy`, it runs `setval(pg_get_serial_sequence(<table>, 'id'), COALESCE((SELECT MAX(id) FROM <table>), 1), EXISTS (SELECT 1 FROM <table>))` for every table so future inserts never collide with seeded IDs (and empty tables `feedback` and `audit_log` start cleanly at `1`).
- **`JSONB` usage:** `audit_log.details` stores flexible structured payloads per workflow step (classification output, retrieved facts, rule trace, action result, errors) without requiring schema migrations as steps evolve.
- **Complaint lifecycle relationships:** One `complaints` row links to zero or more `recovery_actions` (each optionally referencing `policy_rules` and reviewed by `staff`), zero or more `feedback` entries confirming resolution, and an append-only stream of `audit_log` records.

---

## Part 6 — Synthetic Data Generation and Loading

- **Generator:** `scripts/generate_data.py` (identical copy of root `generate_data.py`, SHA-256 `6860B65EB8115593A7AA6D6BF15B7A89419EEC17D2693618E3BAF979F97D6AC7`).
- **Libraries & determinism:** Python standard library + `Faker("en_IN")`, fixed `SEED = 20261201`, fixed `REFERENCE_DATE = date(2026, 12, 1)`.
- **Self-checks:** Per `data/seed/README.txt`, the generator reads CSVs back and checks labels, case distribution, unique test messages, foreign keys, ownership, date ordering, payment totals, refund limits, and duplicate live actions.
- **Why synthetic data:** Avoids real customer PII, reproduces exact edge cases (conflicts, thresholds, 3rd refund claims, out-of-stock), and supports deterministic automated evaluation.
- **Why COPY not MOVE:** Original `generated_data/` and root files remain untouched as clean backups; SHA-256 verification confirmed all 18 copied files matched bit-for-bit.
- **Loading safeguards:** `data/seed/load.sql` wraps all 12 `\copy ... WITH (FORMAT csv, HEADER true, NULL '')` commands and sequence resets in a single `BEGIN; ... COMMIT;` transaction in foreign-key dependency order (`customers` → `staff` → `products` → `orders` → `order_items` → `payments` → `refunds` → `policy_rules` → `complaints` → `recovery_actions` → `feedback` → `audit_log`). Executed with `PGCLIENTENCODING=UTF8` (protects non-ASCII UTF-8 data such as `₹` in `recovery_actions.csv` and names in `customers.csv`) and `-v ON_ERROR_STOP=1`.

### 6.1 Verified Row Counts (Newly Queried Against PostgreSQL 18.6)

| Table | Expected | Actual (Verified via `psycopg`) | Status |
|---|---|---|---|
| `customers` | 500 | **500** | Exact match |
| `staff` | 5 | **5** | Exact match |
| `products` | 100 | **100** | Exact match |
| `orders` | 2000 | **2000** | Exact match |
| `order_items` | 3897 | **3897** | Exact match |
| `payments` | 2000 | **2000** | Exact match |
| `refunds` | 200 | **200** | Exact match |
| `policy_rules` | 8 | **8** | Exact match |
| `complaints` | 300 | **300** | Exact match |
| `recovery_actions` | 163 | **163** *(all 163 in `pending_approval`/`approved`/`done`)* | Exact match |
| `feedback` | 0 | **0** | Exact match |
| `audit_log` | 0 | **0** | Exact match |

- **Verified complaint status distribution after `database/fix_status.sql`:**
  - `awaiting_human`: **220**
  - `awaiting_customer`: **80**
  - Total: **300**
- **Why `feedback` and `audit_log` are initially empty:** Their CSVs are header-only. Rows are created at runtime once the Day 3/4 recovery workflow executes and collects customer outcome verification (`FR-08`) and step-by-step audit events (`FR-09`).
- **Evaluation isolation:** `data/eval/test_complaints.csv` (100 cases) is intentionally excluded from `data/seed/load.sql` and isolated under `data/eval/`.

---

## Part 7 — Policy and Business Logic Context

Authoritative source: **`POLICY.md`** *(takes precedence over `MASTER_PROMPT.md` wherever details differ)*.  
- **Day calculation rule:** All day counts are **calendar days**, limits are **inclusive**.  
- **Evaluation reference date:** `APP_TODAY` / `EVAL_REFERENCE_DATE` = **`2026-12-01`**.

### 7.1 Rules by Complaint Type (`POLICY.md`)

| Complaint Type | Condition | Action(s) | Human Approval |
|---|---|---|---|
| `delayed` | 1 to 3 days late | `apology`, `priority_ticket` | No |
| `delayed` | 4 or more days late | `₹100 coupon`, `priority_ticket` | No |
| `damaged` | 0 to 7 days since delivery, **with photo** | `replacement` (`refund` if out of stock) | **Yes** |
| `missing_item` | 0 to 3 days since delivery | `reship` | **Yes** |
| `wrong_item` | 0 to 7 days since delivery | `replacement` (`refund` if out of stock) | No, unless a rule below applies |
| `refund_delay` | Refund pending 8 or more days | `priority_ticket` | No, unless a rule below applies |

- **Days late formula:** `delivery_date` (or `complaint_date`, if not yet delivered) minus `promised_date`.

### 7.2 Cross-Cutting Rules Requiring Human Approval
- Refund amount (`quantity × unit_price`) **above ₹2,000**.
- **Third refund claim:** customer has **2 or more other refunds** requested in the **90 days before the complaint**. Applies to `refund_delay` complaints and `refund` actions.
- When approval is needed, the system **proposes the action and waits** (`pending_approval`).

### 7.3 Cases with No Action (Send to a Human)
- Outside every rule: not late, time limit passed, no photo for damage, or refund pending 7 days or less.
- Unclear complaint (`unclear`).
- Missing or conflicting records:
  - Status `"delivered"` with no `delivered_at` delivery date.
  - Failed payment on a `"shipped"` or `"delivered"` order.
- **Explicit non-conflict:** A `"shipped"` order that has no delivery date yet is **not** a conflict.
- **Hard invariant:** **Never reject a complaint automatically.**

### 7.4 Separation of Responsibilities
1. **AI classification (Ollama):** Produces `complaint_type`, `urgency`, `sentiment` only.
2. **Deterministic policy engine (Python):** Evaluates DB facts + `POLICY.md` rules → eligible actions, approval flag, escalation flag, plain-English reason.
3. **Human approval (staff):** Reviews, approves, rejects, or overrides escalated/proposed actions.
4. **Simulated execution (backend):** Persists actions guarded by `one_live_action` index and logs every step.
5. **Outcome verification (backend + customer):** Records customer `feedback` and reopens unresolved cases.

---

## Part 8 — Configuration and Security Hardening

Inspected files: `backend/app/config.py`, `backend/app/db.py`, `.env.example`, `.gitignore`.

### 8.1 Three Hardening Improvements Applied
1. **`SecretStr` for `database_url` (`config.py`, `db.py`, `tests/test_smoke.py`):**
   - `database_url: SecretStr` masks the DSN as `**********` in `str()` / `repr()` / tracebacks.
   - `db.py` calls `settings.database_url.get_secret_value()` exclusively inside `psycopg.connect(...)`.
2. **Sanitized database errors (`db.py`):**
   - `check_db_connection()` catches `psycopg.Error` and `Exception`, logs only `type(exc).__name__` (and the 5-character `exc.sqlstate` for `psycopg.Error`), never logs `str(exc)` or tracebacks, and returns the generic message `"Database connection failed."` to `/health`.
3. **Absolute project-root `.env` path (`config.py`):**
   - `ENV_FILE = Path(__file__).resolve().parents[2] / ".env"` passed to `SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")`.
   - Resolves the root `.env` regardless of working directory.

### 8.2 Configuration Precedence & Git Protection
- **Precedence:** OS environment variables → `<REPO_ROOT>/.env` (UTF-8) → field defaults in `Settings`.
- **`.env.example`:** Safe placeholder template (`CHANGE_ME` only, no real credentials).
- **`.gitignore`:** Excludes `.env`, `.env.local`, `.env.*.local`, `.venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `frontend/node_modules/`, `frontend/dist/`, `frontend/.vite/`, `uploads/*` (except `uploads/.gitkeep`), OS/IDE files, and `*.log`.
- **Synthetic passwords:** `customers.csv` and `staff.csv` use the literal placeholder `FAKE_NOT_A_REAL_PASSWORD_HASH`.
- **Secret scan:** Automated scan across all 33 staged files returned **`0` hits** for credentials or personal machine paths.
- **Note for later hardening:** `backend/app/main.py` line 27 still returns raw `str(exc)` for Ollama connection failures (low risk, no credentials involved, but worth sanitizing later for consistency).

---

## Part 9 — Testing and Verification Results

### 9.1 Smoke Test Suite (`tests/test_smoke.py`)
| Test | What It Checks |
|---|---|
| `test_required_layout_exists` | Confirms SQL, seed, eval, script, and doc files exist |
| `test_ollama_model_available` | Queries `/api/tags` and confirms `qwen3.5:4b` is installed |
| `test_ollama_settings_defaults` | Verifies `qwen3.5:4b`, `think=False`, `num_ctx=4096`, `temperature=0.0`, `presence_penalty=0.0` |
| `test_database_if_configured` | Connects via `SecretStr` and verifies exact 12 public tables (skips only if `CHANGE_ME`) |

### 9.2 Actual Test Results & Provenance
| Run | Command | Result | Verified By |
|---|---|---|---|
| Initial smoke run (pre-`.env`) | `.\.venv\Scripts\python.exe -m pytest -v` | `3 passed, 1 skipped in 2.75s` | Agent executed |
| Post-hardening non-DB run | `.\.venv\Scripts\python.exe -m pytest -v -k "not database"` | `3 passed, 1 deselected in 2.54s` | Agent executed |
| Full suite (post-`.env`) | `.\.venv\Scripts\python.exe -m pytest -v` | **`4 passed in 2.82s`** | User confirmed |

### 9.3 FastAPI Verification
- **Startup command (from repository root):**
  ```powershell
  .\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
  ```
- **Endpoints:**
  - `GET http://127.0.0.1:8000/health` → **HTTP `200 OK`**, `"status": "ok"`, PostgreSQL healthy, Ollama (`qwen3.5:4b`) healthy *(user confirmed during live test)*.
  - `GET http://127.0.0.1:8000/docs` → Swagger UI (FastAPI default).
  - `GET http://127.0.0.1:8000/` → **HTTP `404 Not Found`** (expected; no root route is implemented yet).
- **Live check at report-generation time:** FastAPI is currently **stopped** (`FASTAPI_UP=False` on port `8000`).
- **Known local-dev note:** CORS middleware is not configured yet (does not affect `curl`/PowerShell/`/docs`, will be needed on Day 5 for React/Vite). `/health` also always returns HTTP `200` even when `"status"` is `"degraded"`.

---

## Part 10 — README and Git Status

### 10.1 `README.md` Updates
Updated [README.md](../README.md) with: problem statement, scope, planned workflow, explicit Day 1 completed vs. Days 2–7 planned status (clearly stating recovery workflow is not yet implemented), tech stack table, clean folder structure, prerequisites, Python 3.11 `.venv` and `pip` setup, placeholder-only `.env` instructions, PostgreSQL 18.6 creation/load commands (`PGCLIENTENCODING=UTF8`, `-v ON_ERROR_STOP=1`), Ollama `qwen3.5:4b` setup, FastAPI startup command, `/health` and `/docs` URLs with sample JSON, `pytest -v` command, MVP requirements status, quality targets, data/evaluation overview, roadmap, and team table. Verified zero secrets and zero personal paths.

### 10.2 Git State (Verified Live)
- **Initialized:** Yes (`master` branch, **no commits yet**).
- **Remote configured:** None (`git remote -v` empty).
- **Pushed to GitHub:** No.
- **`.env` staged:** No (ignored by `.gitignore:12`).
- **`.venv` staged:** No (ignored by `.gitignore:2`).
- **`.env.example`:** Staged and verified safe (placeholders only).
- **Staged count:** **33 files** (this report `docs/DAY_1_COMPLETION_REPORT.md` is newly created and **not yet staged**).

**Complete list of 33 currently staged files:**
```text
.env.example
.gitignore
MASTER_PROMPT.md
POLICY.md
README.md
backend/app/__init__.py
backend/app/config.py
backend/app/db.py
backend/app/main.py
backend/tests/.gitkeep
data/eval/test_complaints.csv
data/seed/README.txt
data/seed/audit_log.csv
data/seed/complaints.csv
data/seed/customers.csv
data/seed/feedback.csv
data/seed/load.sql
data/seed/order_items.csv
data/seed/orders.csv
data/seed/payments.csv
data/seed/policy_rules.csv
data/seed/products.csv
data/seed/recovery_actions.csv
data/seed/refunds.csv
data/seed/staff.csv
database/fix_status.sql
database/schema.sql
docs/.gitkeep
frontend/.gitkeep
requirements.txt
scripts/generate_data.py
tests/test_smoke.py
uploads/.gitkeep
```

**Untracked items left untouched on disk:**
- `fix_status.sql` (original root backup)
- `generate_data.py` (original root backup)
- `schema.sql` (original root backup)
- `generated_data/` (original folder incl. duplicate `generate_data.py`)
- `docs/DAY_1_COMPLETION_REPORT.md` (created after staging; unstaged)

---

## Part 11 — Day 1 Completion Status

| Deliverable | Status | Evidence / Notes |
|---|---|---|
| Repository restructuring (COPY, SHA-256 verified) | **COMPLETED** | All 18 copied files matched SHA-256; originals untouched |
| Python 3.11 `.venv` & `requirements.txt` | **COMPLETED** | Python `3.11.0`, `pip 26.3.1`, all packages installed |
| PostgreSQL 18.6 schema (12 tables) | **COMPLETED** | All 12 tables newly verified via `psycopg` |
| Synthetic data load & sequence resets | **COMPLETED** | Exact expected counts verified on all 12 tables |
| `fix_status.sql` complaint status update | **COMPLETED** | `awaiting_human=220`, `awaiting_customer=80` verified |
| Ollama `qwen3.5:4b` setup & JSON smoke test | **COMPLETED** | Cold `6.51 s`, warm `1.07 s`, valid JSON, `think=false` |
| `.env.example`, `.gitignore`, local `.env` | **COMPLETED** | `.env` gitignored and never read/printed by agent |
| Config & DB security hardening | **COMPLETED** | `SecretStr`, sanitized DB errors, absolute `ENV_FILE` |
| FastAPI `/health` skeleton | **COMPLETED** | User confirmed HTTP `200`, `"status": "ok"` (stopped now) |
| Smoke test suite (`pytest`) | **COMPLETED** | Agent: `3 passed, 1 deselected`; User: `4 passed in 2.82s` |
| `README.md` Day 1 documentation | **COMPLETED** | Updated, no secrets/personal paths |
| Git initialization & staging | **COMPLETED** | Branch `master`, 33 files staged, secret scan `0` hits |
| Initial Git commit | **NOT COMPLETED** | Intentionally held awaiting user approval |
| GitHub remote & push | **NOT COMPLETED** | No remote configured yet |
| Global Windows `PATH` fix (user-folder mismatch / `psql`) | **NOT COMPLETED** | Workaround via explicit paths; optional user-side cleanup |
| Literature review / stakeholder research | **NOT COMPLETED** | Noted as pending in `MASTER_PROMPT.md` |

### Remaining Technical Risks
- `PATH` mismatch on primary machine forces direct executable invocation until fixed by user in Windows Environment Variables.
- FastAPI has no CORS middleware yet (must add before Day 5 React integration).
- Ollama error path in `backend/app/main.py` returns raw `str(exc)` (low risk, sanitize later for consistency).
- `qwen3.5:4b` cold start (`~5.5 s` load) eats over half of the `10 s` p95 target if unloaded; keep model warm (`keep_alive`) during demos/benchmarks.

---

## Part 12 — Day 2 Handover Context (Deterministic Policy Rules Engine)

**Day 2 Goal:** Build and verify the **deterministic Python policy rules engine** strictly from `POLICY.md` — **no LLM decisions, no Ollama calls, no LangGraph yet.**

### 12.1 Planned Day 2 Objectives
1. Translate every rule in `POLICY.md` into clean, modular Python code (e.g., `backend/app/policy/`).
2. Implement eligibility checks and ownership/record-consistency checks.
3. Implement exact inclusive calendar-day calculations using `EVAL_REFERENCE_DATE = 2026-12-01` (or the complaint's `complaint_date`).
4. Implement all five complaint-type rule branches: `delayed`, `damaged`, `missing_item`, `wrong_item`, `refund_delay`.
5. Implement refund amount calculation (`quantity × unit_price`) and stock-based `replacement` → `refund` fallback.
6. Implement third-refund detection (`>= 2` **other** refunds requested in the 90 days before the complaint; applies to `refund_delay` complaints and `refund` actions).
7. Implement human approval triggers (`refund > ₹2,000`, 3rd refund claim, `damaged`, `missing_item`).
8. Implement no-action human escalation (`unclear`, out-of-window, missing damage photo, refund pending `<= 7` days, `"delivered"` without `delivered_at`, failed payment on `"shipped"`/`"delivered"` order; `"shipped"` without `delivered_at` is **not** a conflict).
9. Implement duplicate-action awareness (matching `one_live_action` index semantics).
10. Generate clear, deterministic human-readable `reason` strings explaining why each action/escalation was chosen.
11. Write thorough unit tests plus an evaluation runner checking **all 100 cases** in `data/eval/test_complaints.csv`.

### 12.2 Strict Day 2 Constraints
- Python rules engine **only** — no LLM calls, no Ollama, no LangGraph.
- Do **not** modify `POLICY.md`, `database/schema.sql`, seed CSVs, or `data/eval/test_complaints.csv` (or expected labels).
- **Never** pass `expected_type`, `expected_actions`, `expected_human`, or `reason` from `data/eval/test_complaints.csv` as runtime inputs.
- Never reject a complaint automatically.

### 12.3 Exact `data/eval/test_complaints.csv` Columns
```text
case_id, complaint_date, customer_id, order_id, order_item_id, message, has_photo,
expected_type, expected_actions, expected_human, reason
```
*(Note: `expected_actions` is semicolon-delimited, e.g. `apology;priority_ticket`.)*

### 12.4 Conceptual Rules Engine Input / Output Contract (Design Target Only)
- **Inputs (facts retrieved from DB + classification label):**
  - `complaint_type` (one of `delayed`, `damaged`, `missing_item`, `wrong_item`, `refund_delay`, `unclear`)
  - `complaint_date`, `has_photo`
  - Order record (`status`, `promised_date`, `delivered_at`)
  - Order item & product (`quantity`, `unit_price`, `stock`)
  - Payment & refund history (payment status, pending refund date, count of customer's other refunds in prior 90 days)
  - Existing live/done action types for the complaint (for duplicate prevention)
- **Output (structured decision object):**
  - `actions`: ordered list of proposed actions (each with `action_type`, optional `amount` e.g. `100.00` coupon or refund total, optional `policy_rule_id`)
  - `needs_human`: `bool`
  - `decision_type`: e.g. auto-eligible / propose-and-wait / escalate-no-action
  - `reason`: clear deterministic explanation citing the rule/days/conflict
  - `conflict_flags` / `skipped_duplicates` (optional trace metadata for `audit_log`)

### 12.5 Evaluation Target
- **100 / 100** cases passing in `data/eval/test_complaints.csv` when evaluated against supplied ground-truth `complaint_type` + PostgreSQL facts (isolating rules-engine correctness from LLM classification accuracy, which is evaluated separately on Day 6).
- Project-wide quality targets (`MASTER_PROMPT.md`): macro-F1 `>= 0.85`, `0` policy violations, `0` duplicate actions, p95 latency `<= 10 s`, strict customer order isolation.

---

## Part 13 — Current Project State and Next Actions

### Live End-of-Day-1 Snapshot
| Component | Current Verified State |
|---|---|
| PostgreSQL 18.6 (`postgresql-x64-18`) | **Running** (`Automatic`), DB `customer_recovery` (`UTF8`), all 12 tables & counts verified |
| Ollama (`127.0.0.1:11434`) | **Running**, `qwen3.5:4b` available (`4764 MiB` free VRAM) |
| FastAPI (`127.0.0.1:8000`) | **Not currently running** (previously verified HTTP `200`, `"status": "ok"` by user) |
| Python `.venv` | **Ready** (Python `3.11.0`, `requirements.txt` installed) |
| Automated tests | **Ready** (user-confirmed `4 passed in 2.82s`) |
| Git repository | Initialized on `master`, **33 files staged**, **0 commits**, **no remote** |
| New file created this turn | `docs/DAY_1_COMPLETION_REPORT.md` (**unstaged**) |

### Could Not Be Directly Re-Verified by Agent
- Live `GET http://127.0.0.1:8000/health` response (FastAPI server is currently stopped; user previously confirmed HTTP `200` / `"status": "ok"`).
- Full `pytest` run with populated `.env` (`4 passed in 2.82s` is cited from user confirmation; agent ran `3 passed, 1 deselected` prior to DB test approval).
- Contents of `.env` (intentionally never read).

### Immediate Next Actions
1. Review and approve `docs/DAY_1_COMPLETION_REPORT.md`.
2. Decide whether to stage `docs/DAY_1_COMPLETION_REPORT.md` alongside the 33 staged files, create the **first Git commit** (e.g., `Day 1: project setup, database, Ollama config, health check, and docs`), and optionally configure the GitHub remote later.
3. Begin **Day 2**: implement the deterministic Python policy rules engine against `POLICY.md` and validate all 100 cases in `data/eval/test_complaints.csv`.
