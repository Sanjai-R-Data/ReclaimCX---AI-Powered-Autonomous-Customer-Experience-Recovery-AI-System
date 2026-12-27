"""Unit and API integration tests for Stage 1 authentication and DB foundation.

All database-backed tests connect exclusively to TEST_DATABASE_URL
(asserting current_database() == 'customer_recovery_test') inside uncommitted,
rolled-back transactions. The demo database is never touched.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import jwt
import psycopg
import pytest
from fastapi import Depends, FastAPI
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from backend.app.auth import (
    AuthenticatedUser,
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    require_customer,
    require_staff,
    verify_password,
)
from backend.app.auth.dependencies import get_current_user
from backend.app.config import Settings, settings
from backend.app.db import get_db, get_db_factory
from backend.app.main import app


@pytest.fixture
def jwt_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    secret = secrets.token_urlsafe(32)
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr(secret))
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    monkeypatch.setattr(settings, "jwt_expire_minutes", 60)
    return secret


@pytest.fixture
def test_db_tx() -> Iterator[psycopg.Connection]:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping auth DB tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping auth DB tests.")

    conn = psycopg.connect(dsn, connect_timeout=5, autocommit=False)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run auth tests against non-test database: {db_name!r}"
            )
        yield conn
    finally:
        conn.rollback()
        conn.close()


class _SavepointLookupConn:
    """Expose uncommitted fixture rows to short-lived auth lookups without rolling back the outer tx."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn
        self._sp_name = "auth_lookup_sp"
        with self._conn.cursor() as cur:
            cur.execute(f"SAVEPOINT {self._sp_name};")

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def rollback(self) -> None:
        with self._conn.cursor() as cur:
            cur.execute(f"ROLLBACK TO SAVEPOINT {self._sp_name};")
            cur.execute(f"RELEASE SAVEPOINT {self._sp_name};")


@pytest.fixture
def auth_client(
    test_db_tx: psycopg.Connection,
    jwt_secret: str,
) -> Iterator[TestClient]:
    def override_get_db() -> Iterator[psycopg.Connection]:
        yield test_db_tx

    @contextmanager
    def override_conn_ctx() -> Iterator[_SavepointLookupConn]:
        yield _SavepointLookupConn(test_db_tx)

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_db_factory] = lambda: override_conn_ctx
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_db_factory, None)


def _seed_auth_users(conn: psycopg.Connection, *, customer_pw: str, staff_pw: str) -> dict:
    cust_hash = hash_password(customer_pw)
    staff_hash = hash_password(staff_pw)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO customers (id, name, email, password_hash)
            VALUES (910001, 'Test Customer', 'auth_customer@example.invalid', %s),
                   (910002, 'Placeholder Customer', 'placeholder_cust@example.invalid', 'FAKE_NOT_A_REAL_PASSWORD_HASH');
            """,
            (cust_hash,),
        )
        cur.execute(
            """
            INSERT INTO staff (id, name, email, password_hash)
            VALUES (910001, 'Test Staff', 'auth_staff@example.invalid', %s);
            """,
            (staff_hash,),
        )
    return {
        "customer_id": 910001,
        "customer_email": "auth_customer@example.invalid",
        "placeholder_email": "placeholder_cust@example.invalid",
        "staff_id": 910001,
        "staff_email": "auth_staff@example.invalid",
    }


# --- 1-4: Password hashing & verification ---


def test_password_hashing_and_verification() -> None:
    pw = "StrongTestPass!2026"
    h1 = hash_password(pw)
    h2 = hash_password(pw)
    assert h1.startswith("$argon2")
    assert h1 != pw
    assert h1 != h2  # unique random salts
    assert verify_password(pw, h1) is True
    assert verify_password("WrongPass!2026", h1) is False
    with pytest.raises(ValueError):
        hash_password("")


@pytest.mark.parametrize(
    "bad_hash",
    [
        None,
        "",
        "FAKE_NOT_A_REAL_PASSWORD_HASH",
        "not-an-argon2-hash",
        "$argon2id$corrupted",
    ],
)
def test_placeholder_and_malformed_hashes_rejected(bad_hash: str | None) -> None:
    assert verify_password("any-password", bad_hash) is False


# --- 5-10: JWT creation & validation ---


def test_jwt_create_and_decode(jwt_secret: str) -> None:
    token = create_access_token(user_id=42, role="customer", email="User@Example.com")
    raw = jwt.decode(token, jwt_secret, algorithms=["HS256"])
    assert raw["sub"] == "42"
    assert isinstance(raw["sub"], str)
    assert raw["role"] == "customer"
    assert raw["email"] == "user@example.com"
    assert "iat" in raw and "exp" in raw

    payload = decode_access_token(token)
    assert payload.user_id == 42
    assert payload.role == "customer"
    assert payload.email == "user@example.com"


def test_jwt_expiration_rejected(jwt_secret: str) -> None:
    token = create_access_token(
        user_id=42,
        role="customer",
        email="user@example.com",
        expires_delta=timedelta(seconds=-10),
    )
    with pytest.raises(TokenError):
        decode_access_token(token)


def test_jwt_invalid_signature_rejected(jwt_secret: str) -> None:
    other_secret = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    forged = jwt.encode(
        {
            "sub": "42",
            "role": "customer",
            "email": "user@example.com",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        },
        other_secret,
        algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_access_token(forged)


def test_jwt_wrong_algorithm_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    hs384_secret = secrets.token_urlsafe(48)
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr(hs384_secret))
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    now = datetime.now(timezone.utc)
    token_hs384 = jwt.encode(
        {
            "sub": "42",
            "role": "staff",
            "email": "staff@example.com",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        },
        hs384_secret,
        algorithm="HS384",
    )
    with pytest.raises(TokenError):
        decode_access_token(token_hs384)


@pytest.mark.parametrize("missing_claim", ["sub", "role", "email", "iat", "exp"])
def test_jwt_missing_required_claims_rejected(jwt_secret: str, missing_claim: str) -> None:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "42",
        "role": "customer",
        "email": "user@example.com",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    claims.pop(missing_claim)
    token = jwt.encode(claims, jwt_secret, algorithm="HS256")
    with pytest.raises(TokenError):
        decode_access_token(token)


def test_jwt_invalid_role_rejected(jwt_secret: str) -> None:
    with pytest.raises(ValueError):
        create_access_token(user_id=1, role="admin", email="admin@example.com")

    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "1",
            "role": "admin",
            "email": "admin@example.com",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        },
        jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_access_token(token)


# --- Configuration validation ---


def test_config_app_today_and_jwt_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    s_default = Settings(_env_file=None, EVAL_REFERENCE_DATE="2026-12-01")
    assert s_default.app_today == date(2026, 12, 1)

    s_override = Settings(_env_file=None, EVAL_REFERENCE_DATE="2026-12-01", APP_TODAY="2026-12-10")
    assert s_override.app_today == date(2026, 12, 10)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, APP_TODAY="not-a-date")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_algorithm="HS384")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_expire_minutes=0)

    s_no_jwt = Settings(_env_file=None, jwt_secret_key=None)
    with pytest.raises(RuntimeError):
        s_no_jwt.require_jwt_secret()

    s_placeholder = Settings(_env_file=None, jwt_secret_key=SecretStr("CHANGE_ME_PLACEHOLDER"))
    with pytest.raises(RuntimeError):
        s_placeholder.require_jwt_secret()

    s_short = Settings(_env_file=None, jwt_secret_key=SecretStr("too-short-secret"))
    with pytest.raises(RuntimeError):
        s_short.require_jwt_secret()


# --- 11-17: Auth API & role-separation tests (real customer_recovery_test DB) ---


def test_customer_and_staff_login_and_me(
    auth_client: TestClient,
    test_db_tx: psycopg.Connection,
) -> None:
    users = _seed_auth_users(
        test_db_tx,
        customer_pw="CustPass!123",
        staff_pw="StaffPass!456",
    )

    # Customer login
    c_resp = auth_client.post(
        "/auth/customer/login",
        json={"email": users["customer_email"], "password": "CustPass!123"},
    )
    assert c_resp.status_code == 200
    c_body = c_resp.json()
    assert c_body["token_type"] == "bearer"
    assert "password_hash" not in c_body["user"]
    assert c_body["user"] == {
        "id": users["customer_id"],
        "role": "customer",
        "email": users["customer_email"],
        "name": "Test Customer",
    }

    # Staff login
    s_resp = auth_client.post(
        "/auth/staff/login",
        json={"email": users["staff_email"], "password": "StaffPass!456"},
    )
    assert s_resp.status_code == 200
    s_body = s_resp.json()
    assert s_body["token_type"] == "bearer"
    assert "password_hash" not in s_body["user"]
    assert s_body["user"] == {
        "id": users["staff_id"],
        "role": "staff",
        "email": users["staff_email"],
        "name": "Test Staff",
    }

    # GET /auth/me for customer and staff
    me_c = auth_client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {c_body['access_token']}"},
    )
    assert me_c.status_code == 200
    assert me_c.json() == c_body["user"]

    me_s = auth_client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {s_body['access_token']}"},
    )
    assert me_s.status_code == 200
    assert me_s.json() == s_body["user"]

    # Cross-role login rejected with identical generic 401
    cross_1 = auth_client.post(
        "/auth/staff/login",
        json={"email": users["customer_email"], "password": "CustPass!123"},
    )
    cross_2 = auth_client.post(
        "/auth/customer/login",
        json={"email": users["staff_email"], "password": "StaffPass!456"},
    )
    assert cross_1.status_code == 401
    assert cross_2.status_code == 401
    assert cross_1.json()["detail"] == "Invalid email or password."
    assert cross_2.json()["detail"] == "Invalid email or password."


def test_invalid_credentials_and_placeholder_hash_return_generic_401(
    auth_client: TestClient,
    test_db_tx: psycopg.Connection,
) -> None:
    users = _seed_auth_users(
        test_db_tx,
        customer_pw="CustPass!123",
        staff_pw="StaffPass!456",
    )

    bad_pw = auth_client.post(
        "/auth/customer/login",
        json={"email": users["customer_email"], "password": "WrongPassword!"},
    )
    missing_email = auth_client.post(
        "/auth/customer/login",
        json={"email": "nobody@example.invalid", "password": "WrongPassword!"},
    )
    placeholder = auth_client.post(
        "/auth/customer/login",
        json={"email": users["placeholder_email"], "password": "FAKE_NOT_A_REAL_PASSWORD_HASH"},
    )
    for resp in (bad_pw, missing_email, placeholder):
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid email or password."


def test_placeholder_and_malformed_hashes_use_dummy_verify_path(
    auth_client: TestClient,
    test_db_tx: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.api import auth as auth_api
    from backend.app.auth import security as sec

    users = _seed_auth_users(
        test_db_tx,
        customer_pw="CustPass!123",
        staff_pw="StaffPass!456",
    )
    with test_db_tx.cursor() as cur:
        cur.execute(
            """
            INSERT INTO customers (id, name, email, password_hash)
            VALUES (910003, 'Malformed Customer', 'malformed_cust@example.invalid', '$argon2id$corrupted');
            """
        )

    dummy_calls: list[str] = []
    real_verify = sec.verify_password

    def spy_verify(password: str, password_hash: str | None) -> bool:
        if password_hash == auth_api._DUMMY_HASH:
            dummy_calls.append("dummy")
        return real_verify(password, password_hash)

    monkeypatch.setattr(sec, "verify_password", spy_verify)
    monkeypatch.setattr(auth_api, "verify_password", spy_verify)

    # 1. Placeholder hash triggers dummy verify
    dummy_calls.clear()
    r1 = auth_client.post(
        "/auth/customer/login",
        json={"email": users["placeholder_email"], "password": "SomePassword!1"},
    )
    assert r1.status_code == 401
    assert r1.json()["detail"] == "Invalid email or password."
    assert dummy_calls == ["dummy"]

    # 2. Malformed $argon2id$ hash triggers dummy verify
    dummy_calls.clear()
    r2 = auth_client.post(
        "/auth/customer/login",
        json={"email": "malformed_cust@example.invalid", "password": "SomePassword!1"},
    )
    assert r2.status_code == 401
    assert r2.json()["detail"] == "Invalid email or password."
    assert dummy_calls == ["dummy"]

    # 3. Ordinary wrong password on valid hash does NOT trigger extra dummy verify
    dummy_calls.clear()
    r3 = auth_client.post(
        "/auth/customer/login",
        json={"email": users["customer_email"], "password": "WrongPassword!"},
    )
    assert r3.status_code == 401
    assert r3.json()["detail"] == "Invalid email or password."
    assert dummy_calls == []


def test_me_rejects_missing_expired_and_nonexistent_user_tokens(
    auth_client: TestClient,
    test_db_tx: psycopg.Connection,
) -> None:
    users = _seed_auth_users(
        test_db_tx,
        customer_pw="CustPass!123",
        staff_pw="StaffPass!456",
    )

    assert auth_client.get("/auth/me").status_code == 401

    expired = create_access_token(
        user_id=users["customer_id"],
        role="customer",
        email=users["customer_email"],
        expires_delta=timedelta(seconds=-5),
    )
    assert (
        auth_client.get("/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code
        == 401
    )

    ghost = create_access_token(
        user_id=999999,
        role="customer",
        email="deleted@example.invalid",
    )
    assert (
        auth_client.get("/auth/me", headers={"Authorization": f"Bearer {ghost}"}).status_code
        == 401
    )


def test_customer_and_staff_role_separation(
    test_db_tx: psycopg.Connection,
    jwt_secret: str,
) -> None:
    users = _seed_auth_users(
        test_db_tx,
        customer_pw="CustPass!123",
        staff_pw="StaffPass!456",
    )

    # Probe app verifies role dependencies in isolation without adding production endpoints
    probe = FastAPI()

    def override_get_db() -> Iterator[psycopg.Connection]:
        yield test_db_tx

    @contextmanager
    def override_conn_ctx() -> Iterator[_SavepointLookupConn]:
        yield _SavepointLookupConn(test_db_tx)

    probe.dependency_overrides[get_db] = override_get_db
    probe.dependency_overrides[get_db_factory] = lambda: override_conn_ctx

    @probe.get("/only-customer")
    def only_customer(user: AuthenticatedUser = Depends(require_customer)) -> dict:
        return {"id": user.id, "role": user.role}

    @probe.get("/only-staff")
    def only_staff(user: AuthenticatedUser = Depends(require_staff)) -> dict:
        return {"id": user.id, "role": user.role}

    client = TestClient(probe)
    cust_tok = create_access_token(users["customer_id"], "customer", users["customer_email"])
    staff_tok = create_access_token(users["staff_id"], "staff", users["staff_email"])

    assert (
        client.get("/only-customer", headers={"Authorization": f"Bearer {cust_tok}"}).status_code
        == 200
    )
    assert (
        client.get("/only-customer", headers={"Authorization": f"Bearer {staff_tok}"}).status_code
        == 403
    )
    assert (
        client.get("/only-staff", headers={"Authorization": f"Bearer {staff_tok}"}).status_code
        == 200
    )
    assert (
        client.get("/only-staff", headers={"Authorization": f"Bearer {cust_tok}"}).status_code
        == 403
    )


def test_get_db_rolls_back_on_error_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class FakeConn:
        def rollback(self) -> None:
            events.append("rollback")

        def close(self) -> None:
            events.append("close")

    def fake_connect(*args, **kwargs):
        assert kwargs.get("autocommit") is False
        events.append("connect")
        return FakeConn()

    monkeypatch.setattr(psycopg, "connect", fake_connect)

    gen = get_db()
    _conn = next(gen)
    with pytest.raises(RuntimeError, match="boom"):
        gen.throw(RuntimeError("boom"))

    assert events == ["connect", "rollback", "close"]


def test_get_current_user_rolls_back_and_closes_before_returning(jwt_secret: str) -> None:
    events: list[str] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql: str, params: tuple) -> None:
            events.append("execute")

        def fetchone(self) -> tuple:
            events.append("fetchone")
            return (42, "user@example.com", "Test User")

    class FakeConn:
        def cursor(self) -> FakeCursor:
            return FakeCursor()

        def rollback(self) -> None:
            events.append("rollback")

        def close(self) -> None:
            events.append("close")

    @contextmanager
    def fake_factory():
        events.append("open")
        conn = FakeConn()
        try:
            yield conn
        finally:
            conn.close()

    token = create_access_token(user_id=42, role="customer", email="user@example.com")
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    user = get_current_user(credentials=creds, conn_factory=fake_factory)
    events.append("returned")

    assert user == AuthenticatedUser(
        id=42,
        role="customer",
        email="user@example.com",
        name="Test User",
    )
    assert events == ["open", "execute", "fetchone", "rollback", "close", "returned"]


def test_get_current_user_skips_db_for_missing_or_invalid_token(jwt_secret: str) -> None:
    opened = {"count": 0}

    @contextmanager
    def counting_factory():
        opened["count"] += 1
        raise AssertionError("DB connection should not be opened for invalid/missing token")
        yield  # pragma: no cover

    with pytest.raises(Exception) as exc1:
        get_current_user(credentials=None, conn_factory=counting_factory)
    assert exc1.value.status_code == 401

    bad_creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="not-a-jwt")
    with pytest.raises(Exception) as exc2:
        get_current_user(credentials=bad_creds, conn_factory=counting_factory)
    assert exc2.value.status_code == 401

    assert opened["count"] == 0
