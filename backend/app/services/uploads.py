"""Secure private image upload validation and storage for damage claims (FR-10).

Supports JPEG, PNG, and WebP up to 5 MB and 25 million pixels. Uses Pillow to
inspect the format allowlist, verify container integrity, and fully decode
pixel data (never trusts client filename or Content-Type alone). Generates
random server-side filenames and prevents path traversal.
"""

from __future__ import annotations

import logging
import os
import struct
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError

from backend.app.config import settings

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_PIXELS = 25_000_000  # 25 million pixels
_READ_CHUNK_BYTES = 64 * 1024

_FORMAT_MAP: dict[str, tuple[str, str]] = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}
_ALLOWED_FORMATS = tuple(_FORMAT_MAP.keys())


class UploadValidationError(ValueError):
    """Raised when an uploaded photo fails size, format, dimension, or integrity checks."""


@dataclass(frozen=True)
class StoredPhoto:
    relative_path: str
    absolute_path: Path
    media_type: str
    size_bytes: int


def _check_dimensions(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise UploadValidationError("Uploaded photo has invalid image dimensions.")
    if width * height > MAX_IMAGE_PIXELS:
        raise UploadValidationError("Uploaded photo exceeds the 25 million pixel limit.")


def detect_and_validate_image(
    data: bytes,
    *,
    declared_content_type: str | None = None,
) -> tuple[str, str]:
    """Validate actual image bytes with Pillow and return (extension, media_type)."""
    if not data:
        raise UploadValidationError("Uploaded photo is empty.")
    if len(data) > MAX_PHOTO_BYTES:
        raise UploadValidationError("Uploaded photo exceeds the 5 MB size limit.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)

            # Pass 1: identify format against strict allowlist, check dimensions, verify()
            with Image.open(BytesIO(data), formats=_ALLOWED_FORMATS) as img:
                detected_format = img.format
                if detected_format not in _FORMAT_MAP:
                    raise UploadValidationError(
                        "Unsupported image format. Only JPEG, PNG, and WebP images are allowed."
                    )
                width, height = img.size
                _check_dimensions(width, height)
                img.verify()

            # Pass 2: reopen after verify() and fully decode pixel data with load()
            with Image.open(BytesIO(data), formats=_ALLOWED_FORMATS) as img:
                if img.format != detected_format:
                    raise UploadValidationError("Uploaded image format could not be verified.")
                width, height = img.size
                _check_dimensions(width, height)
                img.load()
    except UploadValidationError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise UploadValidationError(
            "Uploaded photo exceeds the 25 million pixel limit."
        ) from exc
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        IndexError,
        EOFError,
        struct.error,
    ) as exc:
        raise UploadValidationError(
            "Unsupported or malformed image file. Only valid JPEG, PNG, and WebP images are allowed."
        ) from exc

    ext, media_type = _FORMAT_MAP[detected_format]
    if declared_content_type is not None:
        normalized_mime = declared_content_type.split(";", 1)[0].strip().lower()
        if normalized_mime and normalized_mime != "application/octet-stream":
            if normalized_mime != media_type:
                raise UploadValidationError(
                    "Uploaded image format does not match the declared Content-Type."
                )

    return ext, media_type


async def read_upload_limited(upload: UploadFile) -> bytes:
    """Read an uploaded file in chunks, aborting immediately past MAX_PHOTO_BYTES."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_PHOTO_BYTES:
            raise UploadValidationError("Uploaded photo exceeds the 5 MB size limit.")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise UploadValidationError("Uploaded photo is empty.")
    return data


def store_validated_image(
    data: bytes,
    *,
    declared_content_type: str | None = None,
    base_dir: Path | None = None,
) -> StoredPhoto:
    """Validate image bytes and write them under a private server-generated filename."""
    ext, media_type = detect_and_validate_image(
        data,
        declared_content_type=declared_content_type,
    )

    target_dir = (base_dir or settings.upload_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{uuid4().hex}.{ext}"
    dest = (target_dir / filename).resolve()
    try:
        dest.relative_to(target_dir)
    except ValueError as exc:
        raise UploadValidationError("Invalid upload destination path.") from exc

    # Exclusive create ensures we never overwrite an existing file
    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        file_obj = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        remove_stored_photo(dest)
        raise

    try:
        with file_obj as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        remove_stored_photo(dest)
        raise

    return StoredPhoto(
        relative_path=f"complaints/{filename}",
        absolute_path=dest,
        media_type=media_type,
        size_bytes=len(data),
    )


def remove_stored_photo(path: Path | None) -> None:
    """Best-effort removal of a stored photo on transaction failure."""
    if path is None:
        return
    try:
        if path.exists():
            path.unlink()
    except OSError as exc:
        logger.warning("Failed to remove orphaned upload file (error_type=%s)", type(exc).__name__)
