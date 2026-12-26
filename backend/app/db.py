import logging

import psycopg

from backend.app.config import settings

logger = logging.getLogger(__name__)


def check_db_connection() -> tuple[bool, str]:
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database(), version();")
                db_name, version = cur.fetchone()
        return True, f"{db_name} ({version.split(',')[0]})"
    except psycopg.Error as exc:
        logger.warning(
            "Database connection check failed (error_type=%s, sqlstate=%s)",
            type(exc).__name__,
            exc.sqlstate,
        )
        return False, "Database connection failed."
    except Exception as exc:
        logger.warning(
            "Database connection check failed (error_type=%s)",
            type(exc).__name__,
        )
        return False, "Database connection failed."
