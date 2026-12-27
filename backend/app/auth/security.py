"""Argon2 password hashing and HS256 JWT helpers.

Never logs or prints plaintext passwords, password hashes, secrets, or tokens.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from backend.app.config import settings

VALID_ROLES = frozenset({"customer", "staff"})
_PASSWORD_HASHER = PasswordHasher()


class TokenError(Exception):
    """Raised when an access token is invalid, expired, or missing required claims."""


@dataclass(frozen=True)
class TokenPayload:
    user_id: int
    role: str
    email: str


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string.")
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Verify a plaintext password against an Argon2 hash safely.

    Returns False for invalid, empty, malformed, or placeholder hashes.
    """
    if not isinstance(password, str) or not password:
        return False
    if not isinstance(password_hash, str) or not password_hash.startswith("$argon2"):
        return False
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password_with_dummy(
    password: str,
    password_hash: str | None,
    dummy_hash: str,
) -> bool:
    """Verify a password, falling back to a dummy Argon2 verify for bad stored hashes.

    Avoids double Argon2 verification on ordinary password mismatches while
    removing the immediate early return for placeholder or malformed hashes.
    """
    if not isinstance(password, str) or not password:
        return False
    if not isinstance(password_hash, str) or not password_hash.startswith("$argon2"):
        verify_password(password, dummy_hash)
        return False
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except (VerificationError, InvalidHashError):
        verify_password(password, dummy_hash)
        return False


def create_access_token(
    user_id: int,
    role: str,
    email: str,
    *,
    expires_delta: timedelta | None = None,
) -> str:
    """Create a signed HS256 JWT with string sub, role, email, iat, and exp."""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id must be a positive integer.")
    if role not in VALID_ROLES:
        raise ValueError("role must be 'customer' or 'staff'.")
    if not isinstance(email, str) or not email.strip():
        raise ValueError("email must be a non-empty string.")

    secret = settings.require_jwt_secret()
    now = datetime.now(timezone.utc)
    delta = (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.jwt_expire_minutes)
    )
    payload = {
        "sub": str(user_id),
        "role": role,
        "email": email.strip().lower(),
        "iat": int(now.timestamp()),
        "exp": int((now + delta).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> TokenPayload:
    """Decode and strictly validate an HS256 JWT access token."""
    if not isinstance(token, str) or not token.strip():
        raise TokenError("Missing authentication token.")

    secret = settings.require_jwt_secret()
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[settings.jwt_algorithm],
            options={
                "require": ["sub", "role", "email", "iat", "exp"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iat": True,
            },
        )
    except jwt.PyJWTError as exc:
        raise TokenError("Invalid or expired authentication token.") from exc

    sub = claims.get("sub")
    role = claims.get("role")
    email = claims.get("email")

    if not isinstance(sub, str) or not sub.isdigit():
        raise TokenError("Invalid token subject.")
    user_id = int(sub)
    if user_id <= 0:
        raise TokenError("Invalid token subject.")
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise TokenError("Invalid token role.")
    if not isinstance(email, str) or not email.strip():
        raise TokenError("Invalid token email.")

    return TokenPayload(user_id=user_id, role=role, email=email.strip().lower())
