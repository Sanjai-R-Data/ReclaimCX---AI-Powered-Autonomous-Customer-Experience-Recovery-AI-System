"""Authentication and authorization package."""

from backend.app.auth.dependencies import (
    AuthenticatedUser,
    get_current_user,
    require_customer,
    require_staff,
)
from backend.app.auth.security import (
    TokenError,
    TokenPayload,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

__all__ = [
    "AuthenticatedUser",
    "TokenError",
    "TokenPayload",
    "create_access_token",
    "decode_access_token",
    "get_current_user",
    "hash_password",
    "require_customer",
    "require_staff",
    "verify_password",
]
