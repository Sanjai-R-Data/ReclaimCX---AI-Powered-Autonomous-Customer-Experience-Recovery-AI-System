"""Focused CORS configuration tests for the local React dev origin."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.main import ALLOWED_CORS_ORIGINS, app


def test_cors_exact_allowed_origin_only() -> None:
    assert ALLOWED_CORS_ORIGINS == ["http://localhost:5173"]
    assert "*" not in ALLOWED_CORS_ORIGINS


def test_cors_preflight_allows_localhost_5173() -> None:
    client = TestClient(app)
    resp = client.options(
        "/customer/complaints",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert resp.headers.get("access-control-allow-credentials") != "true"
    allowed_methods = {m.strip().upper() for m in resp.headers.get("access-control-allow-methods", "").split(",")}
    assert {"GET", "POST", "OPTIONS"}.issubset(allowed_methods)
    allowed_headers = {h.strip().lower() for h in resp.headers.get("access-control-allow-headers", "").split(",")}
    assert {"authorization", "content-type"}.issubset(allowed_headers)


def test_cors_preflight_rejects_disallowed_origin() -> None:
    client = TestClient(app)
    resp = client.options(
        "/customer/complaints",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert resp.status_code == 400
    assert "access-control-allow-origin" not in resp.headers


def test_cors_actual_request_headers() -> None:
    client = TestClient(app)
    r_ok = client.get("/auth/me", headers={"Origin": "http://localhost:5173"})
    assert r_ok.headers.get("access-control-allow-origin") == "http://localhost:5173"

    r_bad = client.get("/auth/me", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r_bad.headers
