"""Apply SQL migrations in database/migrations/ safely to an explicit target DB.

Usage:
    .venv\\Scripts\\python.exe scripts/apply_migrations.py --target test
    .venv\\Scripts\\python.exe scripts/apply_migrations.py --target demo

Never prints database credentials or DSNs. Applies each migration inside a
transaction and aborts immediately on any error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import settings

MIGRATIONS_DIR = REPO_ROOT / "database" / "migrations"


def _resolve_target(target: str) -> tuple[str, str]:
    if target == "test":
        if settings.test_database_url is None:
            raise SystemExit("TEST_DATABASE_URL is not configured.")
        return settings.test_database_url.get_secret_value(), "customer_recovery_test"
    if target == "demo":
        return settings.database_url.get_secret_value(), "customer_recovery"
    raise SystemExit(f"Unsupported target: {target!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply ReclaimCX SQL migrations.")
    parser.add_argument(
        "--target",
        required=True,
        choices=("test", "demo"),
        help="Target database ('test' = customer_recovery_test, 'demo' = customer_recovery).",
    )
    args = parser.parse_args()

    dsn, expected_db = _resolve_target(args.target)
    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not migration_files:
        print("No migration files found.")
        return 0

    with psycopg.connect(dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            actual_db = cur.fetchone()[0]
            if actual_db != expected_db:
                raise SystemExit(
                    f"Refusing to migrate unexpected database: expected {expected_db!r}, got {actual_db!r}"
                )
            for mig_file in migration_files:
                sql = mig_file.read_text(encoding="utf-8")
                cur.execute(sql)
                print(f"APPLIED={mig_file.name}")
        conn.commit()

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'refunds'
                  AND column_name = 'recovery_action_id';
                """
            )
            col = cur.fetchone()
            cur.execute(
                """
                SELECT conname, pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'public.refunds'::regclass
                  AND conname IN ('refunds_recovery_action_id_fkey', 'refunds_recovery_action_id_key')
                ORDER BY conname;
                """
            )
            cons = cur.fetchall()
            print(f"DATABASE={actual_db}")
            print(f"COLUMN={col}")
            print(f"CONSTRAINTS={cons}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
