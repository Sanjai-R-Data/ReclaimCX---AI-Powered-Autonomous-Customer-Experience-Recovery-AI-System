from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import main as main_module
from backend.app.config import settings

ROOT = Path(__file__).resolve().parents[2]


def test_required_layout_exists() -> None:
    expected_paths = [
        ROOT / "database" / "schema.sql",
        ROOT / "database" / "fix_status.sql",
        ROOT / "data" / "seed" / "load.sql",
        ROOT / "data" / "seed" / "customers.csv",
        ROOT / "data" / "eval" / "test_complaints.csv",
        ROOT / "scripts" / "generate_data.py",
        ROOT / "POLICY.md",
        ROOT / "README.md",
        ROOT / "MASTER_PROMPT.md",
    ]
    for path in expected_paths:
        assert path.exists(), f"Missing expected file: {path}"


def test_ollama_model_available() -> None:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(f"{settings.ollama_base_url}/api/tags")
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", [])]
    assert settings.ollama_model in models, f"{settings.ollama_model} not found in {models}"


def test_ollama_settings_defaults() -> None:
    assert settings.ollama_model == "qwen3.5:4b"
    assert settings.ollama_think is False
    assert settings.ollama_num_ctx == 4096
    assert settings.ollama_temperature == 0.0
    assert settings.ollama_presence_penalty == 0.0


def test_database_if_configured() -> None:
    if "CHANGE_ME" in settings.database_url.get_secret_value():
        pytest.skip("DATABASE_URL still uses CHANGE_ME; configure .env to run DB smoke checks.")

    import psycopg

    with psycopg.connect(settings.database_url.get_secret_value(), connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' ORDER BY table_name;"
            )
            tables = [row[0] for row in cur.fetchall()]

    expected_tables = [
        "audit_log",
        "complaints",
        "customers",
        "feedback",
        "order_items",
        "orders",
        "payments",
        "policy_rules",
        "products",
        "recovery_actions",
        "refunds",
        "staff",
    ]
    assert tables == expected_tables


def test_health_ok_with_healthy_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_db_check() -> tuple[bool, str]:
        return True, "customer_recovery (PostgreSQL 18.6)"

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"models": [{"name": settings.ollama_model}]}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            return False

        async def get(self, url: str) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(main_module, "check_db_connection", fake_db_check)
    monkeypatch.setattr(main_module.httpx, "AsyncClient", FakeAsyncClient)

    client = TestClient(main_module.app)
    resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == {"ok": True, "detail": "customer_recovery (PostgreSQL 18.6)"}
    assert body["ollama"]["ok"] is True
    assert body["ollama"]["model"] == settings.ollama_model
    assert body["ollama"]["detail"] == f"model {settings.ollama_model} available"


def test_health_degraded_on_ollama_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_db_check() -> tuple[bool, str]:
        return True, "customer_recovery (PostgreSQL 18.6)"

    class FailingAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            return False

        async def get(self, url: str):
            raise httpx.ConnectError("internal-host:11434 connection refused secret-detail")

    monkeypatch.setattr(main_module, "check_db_connection", fake_db_check)
    monkeypatch.setattr(main_module.httpx, "AsyncClient", FailingAsyncClient)

    client = TestClient(main_module.app)
    resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["database"]["ok"] is True
    assert body["ollama"]["ok"] is False
    assert body["ollama"]["detail"] == "Ollama connection failed."
    assert "internal-host" not in body["ollama"]["detail"]
    assert "secret-detail" not in body["ollama"]["detail"]
