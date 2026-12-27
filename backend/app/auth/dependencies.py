"""FastAPI authentication and role-based authorization dependencies."""

from __future__ import annotations

from dataclasses import dataclass

import psycopg
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.app.auth.security import TokenError, decode_access_token
from backend.app.db import get_db

_BEARER_SCHEME = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedUser:
    id: int
    role: str
    email: str
    name: str


def _unauthorized(detail: str = "Authentication required.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER_SCHEME),
    conn: psycopg.Connection = Depends(get_db),
) -> AuthenticatedUser:
    """Resolve the current authenticated customer or staff user from Bearer JWT."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Authentication required.")

    try:
        payload = decode_access_token(credentials.credentials)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service is not configured.",
        ) from exc
    except TokenError as exc:
        raise _unauthorized("Invalid or expired authentication token.") from exc

    table_sql = (
        "SELECT id, email, name FROM customers WHERE id = %s AND LOWER(email) = %s;"
        if payload.role == "customer"
        else "SELECT id, email, name FROM staff WHERE id = %s AND LOWER(email) = %s;"
    )
    with conn.cursor() as cur:
        cur.execute(table_sql, (payload.user_id, payload.email))
        row = cur.fetchone()

    if row is None:
        raise _unauthorized("Invalid or expired authentication token.")

    user_id, email, name = row
    return AuthenticatedUser(id=user_id, role=payload.role, email=email, name=name)


def require_customer(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """Ensure the authenticated user has the 'customer' role."""
    if user.role != "customer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Customer access required.",
        )
    return user


def require_staff(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """Ensure the authenticated user has the 'staff' role."""
    if user.role != "staff":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff access required.",
        )
    return user
