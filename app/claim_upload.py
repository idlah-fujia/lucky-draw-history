"""Validate designer proof uploads by size, count, and magic bytes."""

from __future__ import annotations

import secrets
from typing import Iterable

MAX_FILES = 5
MAX_BYTES = 10 * 1024 * 1024

_JPEG = b"\xff\xd8\xff"
_PNG = b"\x89PNG\r\n\x1a\n"
_PDF = b"%PDF"
_HEIC_BRANDS = {b"heic", b"heix", b"heif", b"mif1", b"msf1", b"hevc", b"hevx"}


class UploadError(ValueError):
    pass


def sniff_proof(data: bytes) -> tuple[str, str] | None:
    if not data:
        return None
    if data.startswith(_JPEG):
        return "image/jpeg", ".jpg"
    if data.startswith(_PNG):
        return "image/png", ".png"
    if data.startswith(_PDF):
        return "application/pdf", ".pdf"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in _HEIC_BRANDS or data[8:12].lower() in _HEIC_BRANDS:
            return "image/heic", ".heic"
        # Some HEIC files list compatible brands after the major brand.
        window = data[8:min(len(data), 64)]
        if any(marker in window for marker in _HEIC_BRANDS):
            return "image/heic", ".heic"
    return None


def new_proof_key(suffix: str) -> str:
    return secrets.token_hex(16) + suffix


def validate_uploads(files: Iterable[tuple[str, bytes]]) -> list[dict[str, str | bytes]]:
    items = list(files)
    if not items:
        raise UploadError("Upload at least one photo or PDF of the deposit or contract.")
    if len(items) > MAX_FILES:
        raise UploadError("Upload at most 5 files.")
    accepted: list[dict[str, str | bytes]] = []
    for _name, data in items:
        if len(data) > MAX_BYTES:
            raise UploadError("Each file must be 10 MB or smaller.")
        kind = sniff_proof(data)
        if kind is None:
            raise UploadError("Use a JPG, PNG, HEIC, WEBP, or PDF file.")
        mime, suffix = kind
        accepted.append(
            {
                "key": new_proof_key(suffix),
                "mime": mime,
                "suffix": suffix,
                "data": data,
            }
        )
    return accepted
