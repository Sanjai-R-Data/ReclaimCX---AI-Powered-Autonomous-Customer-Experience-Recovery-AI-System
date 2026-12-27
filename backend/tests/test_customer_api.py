"""Customer API and photo-upload security tests (Stage 2).

All database-backed tests connect exclusively to TEST_DATABASE_URL
(asserting current_database() == 'customer_recovery_test'). Committed test rows
are deleted in fixture teardown so the test database remains clean (0 rows).
All file uploads are isolated inside pytest's tmp_path directory.
"""

from __future__ import annotations

import secrets
import struct
import zlib
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr

from backend.app.auth import create_access_token, hash_password
from backend.app.config import settings
from backend.app.db import get_db
from backend.app.main import app
from backend.app.services import uploads as uploads_module


def _make_valid_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(255, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


def _make_valid_jpeg() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(0, 255, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_valid_webp() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(0, 0, 255)).save(buf, format="WEBP")
    return buf.getvalue()


def _make_png_without_idat() -> bytes:
    def chunk(ctype: bytes, cdata: bytes) -> bytes:
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def _make_webp_with_garbage_payload() -> bytes:
    vp8l_payload = b"INVALID_VP8L_BYTES"
    vp8l_chunk = b"VP8L" + struct.pack("<I", len(vp8l_payload)) + vp8l_payload
    riff_body = b"WEBP" + vp8l_chunk
    return b"RIFF" + struct.pack("<I", len(riff_body)) + riff_body


def _make_png_exact_size(target_bytes: int) -> bytes:
    """Build a genuinely decodable PNG whose exact byte length equals target_bytes."""
    base = _make_valid_png()
    assert len(base) < target_bytes
    # Insert a valid tEXt chunk right before the 12-byte IEND chunk
    iend = base[-12:]
    prefix = base[:-12]
    overhead = 12 + 2  # len(4) + type(4) + crc(4) + b"k\x00"(2)
    payload_len = target_bytes - len(base) - overhead
    assert payload_len >= 0
    cdata = b"k\x00" + (b"a" * payload_len)
    crc = zlib.crc32(b"tEXt" + cdata) & 0xFFFFFFFF
    text_chunk = struct.pack(">I", len(cdata)) + b"tEXt" + cdata + struct.pack(">I", crc)
    result = prefix + text_chunk + iend
    assert len(result) == target_bytes
    return result


def _make_oversized_pixel_png() -> bytes:
    """Solid 5001x5001 1-bit PNG (> 25M pixels, compresses well under 5 MB)."""
    buf = BytesIO()
    Image.new("1", (5001, 5001), color=0).save(buf, format="PNG")
    data = buf.getvalue()
    assert len(data) < uploads_module.MAX_PHOTO_BYTES
    return data


@pytest.fixture
def test_db_dsn() -> str:
    if settings.test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not configured; skipping customer API tests.")
    dsn = settings.test_database_url.get_secret_value()
    if "CHANGE_ME" in dsn:
        pytest.skip("TEST_DATABASE_URL still uses CHANGE_ME; skipping customer API tests.")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database();")
            db_name = cur.fetchone()[0]
            assert db_name == "customer_recovery_test", (
                f"Refusing to run customer API tests against non-test DB: {db_name!r}"
            )
    return dsn


@pytest.fixture
def customer_env(
    test_db_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict]:
    secret = secrets.token_urlsafe(32)
    upload_dir = tmp_path / "complaints"
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr(secret))
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    monkeypatch.setattr(settings, "upload_dir", upload_dir)
    monkeypatch.setattr(settings, "app_today_override", "2026-12-01")

    def override_get_db() -> Iterator[psycopg.Connection]:
        conn = psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False)
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # Seed isolated fixture records in customer_recovery_test (IDs 920001..920010)
    with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
        with conn.cursor() as cur:
            pw_hash = hash_password("TestPass!2026")
            cur.execute(
                """
                INSERT INTO customers (id, name, email, password_hash)
                VALUES (920001, 'Customer One', 'cust1_s2@example.invalid', %s),
                       (920002, 'Customer Two', 'cust2_s2@example.invalid', %s);
                """,
                (pw_hash, pw_hash),
            )
            cur.execute(
                """
                INSERT INTO staff (id, name, email, password_hash)
                VALUES (920001, 'Staff One', 'staff1_s2@example.invalid', %s);
                """,
                (pw_hash,),
            )
            cur.execute(
                """
                INSERT INTO products (id, name, price, stock)
                VALUES (920001, 'USB-C Hub', 999.50, 10),
                       (920002, 'Laptop Stand', 1499.00, 5);
                """
            )
            cur.execute(
                """
                INSERT INTO orders (id, customer_id, status, ordered_at, promised_date, delivered_at)
                VALUES
                    (920001, 920001, 'delivered', '2026-11-20T10:00:00+00:00', '2026-11-24', '2026-11-26T10:00:00+00:00'),
                    (920002, 920002, 'shipped',   '2026-11-25T10:00:00+00:00', '2026-11-29', NULL);
                """
            )
            cur.execute(
                """
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES
                    (920001, 920001, 920001, 2, 999.50),
                    (920002, 920002, 920002, 1, 1499.00);
                """
            )
            cur.execute(
                """
                INSERT INTO complaints (id, customer_id, order_id, order_item_id, message, complaint_type, status, created_at)
                VALUES
                    (920001, 920001, 920001, 920001, 'Order 1 delayed', 'delayed', 'open', '2026-11-27T09:00:00+00:00'),
                    (920002, 920002, 920002, 920002, 'Order 2 delayed', 'delayed', 'open', '2026-11-28T09:00:00+00:00');
                """
            )
        conn.commit()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield {
            "client": TestClient(app),
            "dsn": test_db_dsn,
            "upload_dir": upload_dir,
            "cust1_token": create_access_token(920001, "customer", "cust1_s2@example.invalid"),
            "cust2_token": create_access_token(920002, "customer", "cust2_s2@example.invalid"),
            "staff_token": create_access_token(920001, "staff", "staff1_s2@example.invalid"),
        }
    finally:
        app.dependency_overrides.pop(get_db, None)
        with psycopg.connect(test_db_dsn, connect_timeout=5, autocommit=False) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM audit_log;")
                cur.execute("DELETE FROM feedback;")
                cur.execute("DELETE FROM recovery_actions;")
                cur.execute("DELETE FROM complaints;")
                cur.execute("DELETE FROM refunds;")
                cur.execute("DELETE FROM payments;")
                cur.execute("DELETE FROM order_items;")
                cur.execute("DELETE FROM orders;")
                cur.execute("DELETE FROM products;")
                cur.execute("DELETE FROM customers;")
                cur.execute("DELETE FROM staff;")
                # Reset sequences back to clean empty-table baseline
                for tbl in (
                    "customers",
                    "staff",
                    "products",
                    "orders",
                    "order_items",
                    "payments",
                    "refunds",
                    "policy_rules",
                    "complaints",
                    "recovery_actions",
                    "feedback",
                    "audit_log",
                ):
                    cur.execute("SELECT pg_get_serial_sequence(%s, 'id');", (tbl,))
                    seq = cur.fetchone()[0]
                    cur.execute(f"SELECT setval('{seq}', 1, false);")
            conn.commit()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- 1-4: Orders & complaints listing isolation ---


def test_customer_gets_only_own_orders(customer_env: dict) -> None:
    client = customer_env["client"]
    resp = client.get("/customer/orders", headers=_auth_header(customer_env["cust1_token"]))
    assert resp.status_code == 200
    orders = resp.json()
    assert len(orders) == 1
    assert orders[0]["id"] == 920001
    assert orders[0]["status"] == "delivered"
    assert orders[0]["items"] == [
        {
            "id": 920001,
            "product_id": 920001,
            "product_name": "USB-C Hub",
            "quantity": 2,
            "unit_price": "999.50",
        }
    ]
    assert all(o["id"] != 920002 for o in orders)


def test_customer_gets_only_own_complaints(customer_env: dict) -> None:
    client = customer_env["client"]
    resp = client.get("/customer/complaints", headers=_auth_header(customer_env["cust1_token"]))
    assert resp.status_code == 200
    complaints = resp.json()
    assert len(complaints) == 1
    assert complaints[0]["id"] == 920001
    assert complaints[0]["order_id"] == 920001
    assert complaints[0]["has_photo"] is False
    assert "photo_path" not in complaints[0]
    assert all(c["id"] != 920002 for c in complaints)


# --- 5-8: Complaint creation validation & ownership ---


def test_submit_valid_complaint_without_photo(customer_env: dict) -> None:
    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "order_item_id": "920001",
            "message": "My package arrived late.",
            "complaint_type": "delayed",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["order_id"] == 920001
    assert body["order_item_id"] == 920001
    assert body["complaint_type"] == "delayed"
    # Order 920001 already has a live complaint on item 920001 and no payment row,
    # so Stage 3 deterministic policy integration routes this complaint to awaiting_human.
    assert body["status"] == "awaiting_human"
    assert body["has_photo"] is False
    assert "photo_path" not in body
    assert body["created_at"].startswith("2026-12-01")


def test_cannot_submit_complaint_for_another_customers_order(customer_env: dict) -> None:
    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920002",
            "message": "Trying to complain about someone else's order.",
            "complaint_type": "delayed",
        },
    )
    assert resp.status_code == 404


def test_invalid_order_item_association_rejected(customer_env: dict) -> None:
    client = customer_env["client"]
    # Order 920001 belongs to cust1, item 920002 belongs to order 920002
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "order_item_id": "920002",
            "message": "Mismatched item.",
            "complaint_type": "wrong_item",
        },
    )
    assert resp.status_code == 404


@pytest.mark.parametrize(
    "bad_data",
    [
        {"message": "Missing order_id", "complaint_type": "delayed"},
        {"order_id": "920001", "complaint_type": "delayed"},
        {"order_id": "920001", "message": "   ", "complaint_type": "delayed"},
        {"order_id": "920001", "message": "Bad type", "complaint_type": "billing_error"},
    ],
)
def test_missing_or_invalid_required_fields_rejected(customer_env: dict, bad_data: dict) -> None:
    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data=bad_data,
    )
    assert resp.status_code == 422


# --- 9-10: Auth & role enforcement ---


def test_unauthenticated_and_staff_tokens_rejected(customer_env: dict) -> None:
    client = customer_env["client"]

    # Unauthenticated -> 401
    assert client.get("/customer/orders").status_code == 401
    assert client.get("/customer/complaints").status_code == 401
    assert (
        client.post(
            "/customer/complaints",
            data={"order_id": "920001", "message": "Hello", "complaint_type": "delayed"},
        ).status_code
        == 401
    )

    # Staff token -> 403
    staff_h = _auth_header(customer_env["staff_token"])
    assert client.get("/customer/orders", headers=staff_h).status_code == 403
    assert client.get("/customer/complaints", headers=staff_h).status_code == 403
    assert (
        client.post(
            "/customer/complaints",
            headers=staff_h,
            data={"order_id": "920001", "message": "Hello", "complaint_type": "delayed"},
        ).status_code
        == 403
    )


# --- 11-14: Photo uploads (valid formats, size limit, spoofing, malformed) ---


@pytest.mark.parametrize(
    ("client_name", "mime", "content", "expected_ext"),
    [
        ("../../evil.exe", "image/jpeg", _make_valid_jpeg(), ".jpg"),
        ("damage_photo.png", "image/png", _make_valid_png(), ".png"),
        ("broken.webp", "image/webp", _make_valid_webp(), ".webp"),
    ],
)
def test_valid_jpeg_png_webp_uploads_succeed_with_safe_filename(
    customer_env: dict,
    client_name: str,
    mime: str,
    content: bytes,
    expected_ext: str,
) -> None:
    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "order_item_id": "920001",
            "message": "Item arrived damaged.",
            "complaint_type": "damaged",
        },
        files={"photo": (client_name, content, mime)},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["has_photo"] is True
    assert "photo_path" not in body

    # Check DB stores safe relative server-generated path
    with psycopg.connect(customer_env["dsn"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT photo_path FROM complaints WHERE id = %s;", (body["id"],))
            stored_rel = cur.fetchone()[0]
    assert stored_rel.startswith("complaints/")
    assert stored_rel.endswith(expected_ext)
    assert ".." not in stored_rel
    assert "evil" not in stored_rel
    stored_file = customer_env["upload_dir"] / Path(stored_rel).name
    assert stored_file.exists()
    assert stored_file.read_bytes() == content


def test_exact_5mb_valid_png_accepted(customer_env: dict) -> None:
    client = customer_env["client"]
    exact_5mb = _make_png_exact_size(uploads_module.MAX_PHOTO_BYTES)
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "order_item_id": "920001",
            "message": "Exact 5 MB valid photo.",
            "complaint_type": "damaged",
        },
        files={"photo": ("exact_5mb.png", exact_5mb, "image/png")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["has_photo"] is True
    stored_files = list(customer_env["upload_dir"].iterdir())
    assert len(stored_files) == 1
    assert stored_files[0].stat().st_size == uploads_module.MAX_PHOTO_BYTES


def test_oversized_upload_rejected(customer_env: dict) -> None:
    client = customer_env["client"]
    oversized = _make_png_exact_size(uploads_module.MAX_PHOTO_BYTES + 1)
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "message": "Too large photo.",
            "complaint_type": "damaged",
        },
        files={"photo": ("huge.png", oversized, "image/png")},
    )
    assert resp.status_code == 400
    assert not customer_env["upload_dir"].exists() or list(customer_env["upload_dir"].iterdir()) == []


def test_image_exceeding_25_million_pixels_rejected(customer_env: dict) -> None:
    client = customer_env["client"]
    huge_dims_png = _make_oversized_pixel_png()
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "message": "Excessive pixel dimensions.",
            "complaint_type": "damaged",
        },
        files={"photo": ("bomb.png", huge_dims_png, "image/png")},
    )
    assert resp.status_code == 400
    assert "25 million pixel" in resp.json()["detail"].lower()
    assert not customer_env["upload_dir"].exists() or list(customer_env["upload_dir"].iterdir()) == []


@pytest.mark.parametrize(
    ("name", "mime", "content"),
    [
        ("doc.pdf", "application/pdf", b"%PDF-1.7 fake pdf"),
        ("anim.gif", "image/gif", b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"),
        ("spoofed.jpg", "image/jpeg", b"not really a jpeg file at all"),
        ("spoofed.png", "image/png", b"<?php echo 'hack'; ?>"),
        ("png_no_idat.png", "image/png", _make_png_without_idat()),
        ("webp_bad_payload.webp", "image/webp", _make_webp_with_garbage_payload()),
        ("mismatch_png_as_jpg.jpg", "image/jpeg", _make_valid_png()),
        ("mismatch_jpg_as_png.png", "image/png", _make_valid_jpeg()),
        ("truncated.jpg", "image/jpeg", _make_valid_jpeg()[:-10]),
        ("truncated.png", "image/png", _make_valid_png()[:-12]),
        ("corrupted_png.png", "image/png", _make_valid_png()[:-20] + b"\xff\xff\xff\xff" + _make_valid_png()[-16:]),
        ("bad_webp.webp", "image/webp", b"RIFF\x10\x00\x00\x00WEBPbad!12345678"),
        ("empty.jpg", "image/jpeg", b""),
    ],
)
def test_unsupported_spoofed_malformed_and_empty_uploads_rejected(
    customer_env: dict,
    name: str,
    mime: str,
    content: bytes,
) -> None:
    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "message": "Bad upload test.",
            "complaint_type": "damaged",
        },
        files={"photo": (name, content, mime)},
    )
    assert resp.status_code == 400
    assert not customer_env["upload_dir"].exists() or list(customer_env["upload_dir"].iterdir()) == []


# --- 15: No orphaned files when DB write fails ---


def test_failed_db_insert_removes_uploaded_file(
    customer_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.api import customer as customer_api

    def boom(*args, **kwargs):
        raise psycopg.OperationalError("simulated db error")

    monkeypatch.setattr(customer_api, "create_complaint", boom)

    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "order_id": "920001",
            "order_item_id": "920001",
            "message": "Should roll back and delete file.",
            "complaint_type": "damaged",
        },
        files={"photo": ("valid.png", _make_valid_png(), "image/png")},
    )
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not save complaint."
    # Upload directory must have zero leftover files
    assert list(customer_env["upload_dir"].iterdir()) == []


# --- 16: Customer identity cannot be overridden ---


def test_customer_id_override_rejected(customer_env: dict) -> None:
    client = customer_env["client"]
    resp = client.post(
        "/customer/complaints",
        headers=_auth_header(customer_env["cust1_token"]),
        data={
            "customer_id": "920002",
            "order_id": "920001",
            "message": "Attempted spoofing.",
            "complaint_type": "delayed",
        },
    )
    assert resp.status_code == 422
    assert "customer_id" in resp.json()["detail"].lower()


def test_uploads_are_not_served_statically(customer_env: dict) -> None:
    client = customer_env["client"]
    assert client.get("/uploads/complaints/anything.png").status_code == 404
