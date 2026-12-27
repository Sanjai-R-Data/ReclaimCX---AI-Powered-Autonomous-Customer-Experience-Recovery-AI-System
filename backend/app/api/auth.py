"""Authentication API endpoints (Stage 1: exact 3-endpoint contract)."""

from __future__ import annotations

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from backend.app.auth.dependencies import AuthenticatedUser, get_current_user
from backend.app.auth.security import (
    create_access_token,
    hash_password,
    verify_password,
    verify_password_with_dummy,
)
from backend.app.db import get_db

router = APIRouter(prefix="/auth", tags=["auth"])

# Dummy hash used when an email is not found to avoid quick-return timing differences
_DUMMY_HASH = hash_password("not-a-valid-user-password-placeholder")
_INVALID_CREDENTIALS_DETAIL = "Invalid email or password."


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class UserResponse(BaseModel):
    id: int
    role: str
    email: str
    name: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


def _authenticate(
    conn: psycopg.Connection,
    *,
    role: str,
    email: str,
    password: str,
) -> TokenResponse:
    normalized_email = email.strip().lower()
    query = (
        "SELECT id, email, name, password_hash FROM customers WHERE LOWER(email) = %s;"
        if role == "customer"
        else "SELECT id, email, name, password_hash FROM staff WHERE LOWER(email) = %s;"
    )
    with conn.cursor() as cur:
        cur.execute(query, (normalized_email,))
        row = cur.fetchone()

    if row is None:
        verify_password(password, _DUMMY_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id, db_email, name, password_hash = row
    if not verify_password_with_dummy(password, password_hash, _DUMMY_HASH):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        token = create_access_token(user_id=user_id, role=role, email=db_email)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service is not configured.",
        ) from exc

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user=UserResponse(id=user_id, role=role, email=db_email, name=name),
    )


@router.post("/customer/login", response_model=TokenResponse)
def customer_login(
    payload: LoginRequest,
    conn: psycopg.Connection = Depends(get_db),
) -> TokenResponse:
    return _authenticate(
        conn,
        role="customer",
        email=payload.email,
        password=payload.password,
    )


@router.post("/staff/login", response_model=TokenResponse)
def staff_login(
    payload: LoginRequest,
    conn: psycopg.Connection = Depends(get_db),
) -> TokenResponse:
    return _authenticate(
        conn,
        role="staff",
        email=payload.email,
        password=payload.password,
    )


@router.get("/me", response_model=UserResponse)
def me(user: AuthenticatedUser = Depends(get_current_user)) -> UserResponse:
    return UserResponse(id=user.id, role=user.role, email=user.email, name=user.name)
