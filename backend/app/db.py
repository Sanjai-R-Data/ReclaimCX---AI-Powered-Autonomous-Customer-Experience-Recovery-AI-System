import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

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


def get_db() -> Iterator[psycopg.Connection]:
    """Yield a caller-owned psycopg connection without auto-committing.

    Rolls back on unhandled exceptions and always closes the connection.
    """
    conn = psycopg.connect(
        settings.database_url.get_secret_value(),
        connect_timeout=5,
        autocommit=False,
    )
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_db_factory() -> Callable[[], AbstractContextManager[psycopg.Connection]]:
    """Return a factory opening short-lived caller-owned DB connections on demand."""

    @contextmanager
    def _open_connection() -> Iterator[psycopg.Connection]:
        yield from get_db()

    return _open_connection
