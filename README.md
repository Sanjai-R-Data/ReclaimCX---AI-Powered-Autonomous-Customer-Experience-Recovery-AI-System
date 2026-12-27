# Autonomous Customer Experience Recovery

TCS Socially Relevant Project (Project 06), AI for Business. Initial sector: **e-commerce**.

> **Status (Day 3 + Phase 1 backend hardening complete):** Authentication, customer APIs with Pillow image validation, deterministic policy integration, simulated recovery action execution (with cumulative refund limits and `refunds.recovery_action_id` linkage), staff review/override/failed-action review endpoints, staff-only failed-payment exception handling, customer confirmation/reopen verification, local CORS (`http://localhost:5173`), full test suite (`210 passed`), and policy evaluation (`100/100 matched`) are verified. LangGraph + Ollama AI classification (Day 4) and React frontend (Day 5) are **planned and not yet implemented**. Timeline: 1 week.

---

## Problem Statement

Closing a support ticket does not mean the customer's problem is solved. This project aims to resolve e-commerce delivery and order complaints through policy-controlled actions, human escalation, and verification of the outcome.

## Scope & Target Workflow

Complaint types in the first version: **delayed delivery**, **damaged item**, **missing item**, **wrong item**, and **refund delay**. All refunds and replacements are **simulated**.

Planned workflow (not yet implemented):

`Detect → Understand → Investigate → Decide → Act → Verify`

The AI model will read complaints and draft replies. Deterministic Python policy rules will decide which action is allowed.

---

## Current Status: Completed vs. Planned

### Completed (Day 1)
- Organized repository layout with SHA-256-verified copies of SQL, synthetic seed data, and the isolated 100-case evaluation set.
- PostgreSQL 18.6 database (`customer_recovery`) with all 12 tables, seed data loaded, and `database/fix_status.sql` applied.
- Python 3.11 virtual environment and `requirements.txt` dependencies installed.
- Local Ollama configured with `qwen3.5:4b` (thinking disabled by default, `num_ctx: 4096`).
- Hardened configuration ([backend/app/config.py](backend/app/config.py), [backend/app/db.py](backend/app/db.py)) using `SecretStr`, sanitized database errors, and project-root `.env` resolution.
- Minimal FastAPI app ([backend/app/main.py](backend/app/main.py)) exposing `GET /health` to verify PostgreSQL and Ollama connectivity (returns `"status": "ok"`).
- Smoke test suite ([backend/tests/test_smoke.py](backend/tests/test_smoke.py)) passing (`6 passed`).

### Completed (Day 2)
- Deterministic Python policy rules engine ([backend/app/policy/](backend/app/policy/)) implementing `POLICY.md` with strict `Decimal` monetary validation and zero DB/AI/network dependencies inside `decide(facts)`.
- Separate parameterized PostgreSQL fact loader (`load_facts()`) with ownership-first checks, `LEFT JOIN` item/product distinction, UTC 90-day refund window, multi-payment/refund conflict detection, and duplicate-action awareness.
- Unit tests ([backend/tests/test_policy_engine.py](backend/tests/test_policy_engine.py)) and rolled-back PostgreSQL integration tests ([backend/tests/test_policy_facts_integration.py](backend/tests/test_policy_facts_integration.py)) — full suite passing (`65 passed`).
- Independent 100-case policy evaluation harness ([scripts/eval_policy.py](scripts/eval_policy.py)) matching `100/100` cases.

### Planned (Days 3–7 — Not Yet Implemented)
- Complaint submission, customer/staff authentication, simulated recovery actions, human review endpoints, photo upload, and audit logging (Day 3)
- LangGraph single-workflow AI pipeline integrating Ollama `qwen3.5:4b` (Day 4)
- React + Tailwind CSS frontend for customers and staff (Day 5)
- End-to-end testing and LLM-only vs. LLM+rules evaluation on `data/eval/test_complaints.csv` (Day 6)
- Final report and live demo (Day 7)

---

## Technology Stack

| Layer | Choice | Status |
|---|---|---|
| Language & Runtime | Python 3.11 | Configured |
| Backend API | FastAPI, Uvicorn, Pydantic v2, psycopg v3 | Health skeleton ready |
| Database | PostgreSQL 18.6 | Schema & seed data loaded |
| Local LLM | Ollama (`qwen3.5:4b`, `think: false`, `num_ctx: 4096`) | Verified locally |
| AI Workflow | LangGraph (`langchain-ollama`) | Dependency installed; workflow planned |
| Frontend | React, Tailwind CSS | Planned (Day 5) |
| Testing | pytest, httpx | Smoke tests passing |
| Version Control | Git, GitHub | Git initialized locally; remote pending |

---

## Project Structure

```text
customer-recovery/
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── config.py        # Pydantic Settings (SecretStr, absolute .env path)
│   │   ├── db.py            # PostgreSQL connectivity check (sanitized errors)
│   │   ├── main.py          # FastAPI app with GET /health
│   │   └── policy/
│   │       ├── __init__.py  # Package exports
│   │       ├── models.py    # ComplaintFacts, ProposedAction, Decision, OutcomeKind
│   │       ├── engine.py    # Pure deterministic decide(facts) -> Decision
│   │       └── facts.py     # Parameterized read-only PostgreSQL load_facts()
│   └── tests/
│       ├── test_smoke.py                   # Layout, Ollama, config, DB, and /health tests
│       ├── test_policy_engine.py           # Pure unit & monetary validation tests
│       └── test_policy_facts_integration.py # Rolled-back PostgreSQL integration tests
├── data/
│   ├── seed/                # 12 CSV tables, load.sql, and dataset README.txt
│   └── eval/                # Isolated 100-case test_complaints.csv
├── database/
│   ├── schema.sql           # 12-table PostgreSQL schema
│   ├── fix_status.sql       # Updates historical complaint statuses
│   └── migrations/          # Ordered, idempotent SQL migrations (001+)
├── docs/                    # Project documentation and reports
├── frontend/                # React + Tailwind CSS app (planned, Day 5)
├── scripts/
│   ├── apply_migrations.py  # Applies database/migrations/*.sql (--target test|demo)
│   ├── generate_data.py     # Synthetic dataset generator (reference copy)
│   └── eval_policy.py       # Read-only 100-case deterministic policy evaluation
├── uploads/                 # Local damage photos (FR-10; gitignored)
├── .env.example             # Environment variable template (placeholders only)
├── .gitignore
├── MASTER_PROMPT.md
├── POLICY.md                # Authoritative recovery policy rules
├── README.md
└── requirements.txt
```

---

## Prerequisites

- **OS:** Windows 11 (PowerShell) — commands also adapt cleanly to macOS/Linux.
- **Python:** 3.11
- **PostgreSQL:** 18 (running locally on `localhost:5432`, user `postgres`)
- **Ollama:** installed and running locally (`http://localhost:11434`)
- **Git:** 2.x
- **Hardware note:** 16 GB RAM and a 6 GB VRAM GPU (e.g., RTX 4050) comfortably run `qwen3.5:4b` when `num_ctx` is capped at `4096`.

---

## Local Setup (PowerShell)

Run all commands from the repository root (`customer-recovery/`).

### 1. Create and Activate the Python 3.11 Virtual Environment

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

*(If `py -3.11` is not on your `PATH`, invoke your Python 3.11 executable directly.)*

### 2. Install Dependencies

```powershell
pip install -r requirements.txt
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env` and replace `CHANGE_ME` with your local PostgreSQL password:

```powershell
Copy-Item .env.example .env
notepad .env
```

Template keys (placeholders only — never commit `.env`):

```env
DATABASE_URL=postgresql://postgres:CHANGE_ME@localhost:5432/customer_recovery

OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen3.5:4b
OLLAMA_THINK=false
OLLAMA_NUM_CTX=4096
OLLAMA_TEMPERATURE=0
OLLAMA_PRESENCE_PENALTY=0
OLLAMA_TIMEOUT_SECONDS=15

EVAL_REFERENCE_DATE=2026-12-01
```

If your database password contains URI-reserved characters (`@`, `:`, `/`, `#`, `%`, `?`, `&`), percent-encode them in `DATABASE_URL`.

### 4. Create the PostgreSQL Database and Load Data

Set `PGCLIENTENCODING=UTF8` so non-ASCII characters (such as `₹`) load cleanly on Windows. Ensure `psql` is on your `PATH` (or invoke it from your PostgreSQL `18\bin` directory).

```powershell
$env:PGCLIENTENCODING = "UTF8"

# Create database only if it does not already exist
$exists = psql -h localhost -p 5432 -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'customer_recovery';"
if ($exists -ne "1") {
  psql -h localhost -p 5432 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE customer_recovery WITH ENCODING 'UTF8';"
}

# 1. Schema
psql -h localhost -p 5432 -U postgres -d customer_recovery -v ON_ERROR_STOP=1 -f database/schema.sql

# 2. Seed data (must run from data/seed/ because load.sql uses relative CSV paths)
Push-Location data/seed
psql -h localhost -p 5432 -U postgres -d customer_recovery -v ON_ERROR_STOP=1 -f load.sql
Pop-Location

# 3. Update historical complaint statuses
psql -h localhost -p 5432 -U postgres -d customer_recovery -v ON_ERROR_STOP=1 -f database/fix_status.sql

# 4. Apply Phase 1+ SQL migrations (idempotent)
.\.venv\Scripts\python.exe scripts/apply_migrations.py --target demo
```

### 5. Set Up Ollama Model

Pull and verify the selected model:

```powershell
ollama pull qwen3.5:4b
ollama list
```

Default request settings in `.env.example` disable thinking mode (`OLLAMA_THINK=false`), cap context length (`OLLAMA_NUM_CTX=4096`), and use deterministic decoding (`OLLAMA_TEMPERATURE=0`, `OLLAMA_PRESENCE_PENALTY=0`) to stay within VRAM limits and support fast JSON output.

### 6. Start the FastAPI Server

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

Verify the running service:
- **Health endpoint:** `http://127.0.0.1:8000/health`
- **Swagger UI:** `http://127.0.0.1:8000/docs`

Expected `GET /health` response when PostgreSQL and Ollama are ready:

```json
{
  "status": "ok",
  "database": {
    "ok": true,
    "detail": "customer_recovery (PostgreSQL 18.6 ...)"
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

### 7. Run Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

*(To run only non-database unit tests before configuring `.env`, pass `-k "not database"`.)*

---

## Requirements (MVP Roadmap)

| ID | Requirement | Status |
|---|---|---|
| FR-01 | Customer signs in, picks an order and submits a complaint | Planned |
| FR-02 | System identifies complaint type, urgency and sentiment | Planned |
| FR-03 | System fetches order, delivery, refund and complaint history | Planned |
| FR-04 | Policy rules choose the eligible action and show the reason | Planned |
| FR-05 | Simulated refund, replacement or priority ticket is executed | Planned |
| FR-06 | Refunds above ₹2,000, unclear complaints and conflicting records go to a human | Planned |
| FR-07 | Staff can approve, reject or override | Planned |
| FR-08 | System checks the action succeeded, asks the customer, and reopens if unresolved | Planned |
| FR-09 | Every step is logged | Planned |
| FR-10 | Customer uploads a photo for damage claims, and a human reviews it | Planned |

Dropped for the 1-week MVP: analytics dashboard, email notification.
Later scope: multilingual support, voice, social media, learning from outcomes.

## Quality Targets (Proposed)

- Complaint classification: macro-F1 of at least `0.85` on `data/eval/test_complaints.csv`
- Zero policy violations or duplicate live/completed actions
- 95% of requests answered within 10 seconds on the local model
- Customers can access only their own orders

## Data & Evaluation

- Synthetic dataset generated with Faker (`en_IN`, seed `20261201`, reference date `2026-12-01`): 500 customers, 100 products, 2,000 orders, payments, refunds, 300 historical complaints, recovery actions, and 8 policy rules.
- `data/eval/test_complaints.csv` contains 100 independent evaluation cases and is intentionally excluded from `data/seed/load.sql` and prompt tuning.
- [Olist Brazilian E-Commerce dataset](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) referenced for order patterns (CC BY-NC-SA 4.0, non-commercial).

All data used is synthetic or public, and the AI model runs locally.

## Roadmap

- [x] Day 1: setup, database load, Ollama verification, config hardening, health endpoint, smoke tests
- [x] Day 2: deterministic policy rules engine, fact loader, unit & DB integration tests, 100/100 eval
- [x] Day 3: backend actions, authentication, customer/staff APIs, confirmation loop, CORS, Phase 1 hardening (`210 passed`)
- [ ] Day 4: AI workflow
- [ ] Day 5: frontend
- [ ] Day 6: testing and evaluation
- [ ] Day 7: report and demo

## Team

| Role | Member |
|---|---|
| Backend, database and policy rules |   Tharnish Y |
| LangGraph, Ollama and evaluation | Sanjai R |
| Frontend and test data | Keerthana P |

Documentation and testing are shared.
