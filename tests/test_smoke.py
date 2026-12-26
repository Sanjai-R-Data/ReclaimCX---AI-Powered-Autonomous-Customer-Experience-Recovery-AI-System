from pathlib import Path

import httpx
import pytest

from backend.app.config import settings

ROOT = Path(__file__).resolve().parent.parent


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
