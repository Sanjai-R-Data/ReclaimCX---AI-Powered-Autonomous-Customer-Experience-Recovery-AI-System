"""Initialize Argon2 password hashes for explicitly configured demo accounts.

Reads target emails and passwords from environment variables (or project-root .env).
Updates ONLY the listed accounts inside a single transaction.
Never prints passwords or password hashes.

Usage (from repository root, after setting env vars in .env or session):
    .\\.venv\\Scripts\\python.exe scripts/set_demo_passwords.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.auth.security import hash_password
from backend.app.config import ENV_FILE, settings

_PLACEHOLDER_MARKERS = ("CHANGE_ME", "REPLACE_WITH")


def _require_secret_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value or any(marker in value.upper() for marker in _PLACEHOLDER_MARKERS):
        raise ValueError(f"Environment variable {name} is missing or still uses a placeholder.")
    return value


def _parse_email_list(raw: str, name: str) -> list[str]:
    emails = [item.strip().lower() for item in raw.split(",") if item.strip()]
    if not emails:
        raise ValueError(f"Environment variable {name} must contain at least one email.")
    return list(dict.fromkeys(emails))


def main() -> int:
    load_dotenv(ENV_FILE, override=False)

    staff_email = _require_secret_env("DEMO_STAFF_EMAIL").lower()
    staff_password = _require_secret_env("DEMO_STAFF_PASSWORD")
    customer_emails = _parse_email_list(
        _require_secret_env("DEMO_CUSTOMER_EMAILS"),
        "DEMO_CUSTOMER_EMAILS",
    )
    customer_password = _require_secret_env("DEMO_CUSTOMER_PASSWORD")

    staff_hash = hash_password(staff_password)
    customer_hashes = {email: hash_password(customer_password) for email in customer_emails}

    with psycopg.connect(
        settings.database_url.get_secret_value(),
        connect_timeout=5,
        autocommit=False,
    ) as conn:
        try:
            with conn.cursor() as cur:
                # Verify all target accounts exist before updating anything
                cur.execute(
                    "SELECT id, email FROM staff WHERE LOWER(email) = %s;",
                    (staff_email,),
                )
                staff_row = cur.fetchone()
                if staff_row is None:
                    raise RuntimeError(f"Staff account not found: {staff_email}")

                missing_customers: list[str] = []
                customer_ids: list[tuple[int, str]] = []
                for email in customer_emails:
                    cur.execute(
                        "SELECT id, email FROM customers WHERE LOWER(email) = %s;",
                        (email,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        missing_customers.append(email)
                    else:
                        customer_ids.append((row[0], row[1]))

                if missing_customers:
                    raise RuntimeError(
                        f"Customer account(s) not found: {', '.join(missing_customers)}"
                    )

                # Update strictly the explicitly verified accounts
                cur.execute(
                    "UPDATE staff SET password_hash = %s WHERE id = %s;",
                    (staff_hash, staff_row[0]),
                )
                for cid, email in customer_ids:
                    cur.execute(
                        "UPDATE customers SET password_hash = %s WHERE id = %s;",
                        (customer_hashes[email.lower()], cid),
                    )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    print(
        f"Updated password hashes for 1 staff account ({staff_email}) "
        f"and {len(customer_ids)} customer account(s) ({', '.join(e for _, e in customer_ids)})."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except Exception as exc:
        print(f"Error: unexpected failure ({type(exc).__name__}).", file=sys.stderr)
        raise SystemExit(1)
