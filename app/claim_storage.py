"""Durable proof storage. R2 is used when configured; local disk is a non-durable fallback."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent


class ProofStore(Protocol):
    mode: str

    def save(self, key: str, data: bytes, content_type: str) -> None: ...

    def read(self, key: str) -> tuple[bytes, str] | None: ...


def r2_configured() -> bool:
    return bool(
        os.environ.get("R2_ACCOUNT_ID", "").strip()
        and os.environ.get("R2_ACCESS_KEY_ID", "").strip()
        and os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
        and os.environ.get("R2_BUCKET", "").strip()
    )


def _safe_key(key: str) -> str:
    text = (key or "").strip()
    if not text or "/" in text or "\\" in text or text in {".", ".."}:
        raise ValueError("invalid proof key")
    return text


class LocalProofStore:
    mode = "local"

    def __init__(self, directory: Path | None = None) -> None:
        raw = os.environ.get("CLAIM_UPLOAD_DIR", "").strip()
        self.directory = Path(raw) if raw else (directory or (ROOT / "data" / "claim-uploads"))
        logger.warning("claim proof storage is using local disk; files are not durable across deploys")

    def _path(self, key: str) -> Path:
        return self.directory / _safe_key(key)

    def save(self, key: str, data: bytes, content_type: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self._path(key)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        target.with_suffix(target.suffix + ".meta").write_text(content_type, encoding="utf-8")

    def read(self, key: str) -> tuple[bytes, str] | None:
        target = self._path(key)
        if not target.is_file():
            return None
        content_type = "application/octet-stream"
        meta = target.with_suffix(target.suffix + ".meta")
        if meta.is_file():
            content_type = meta.read_text(encoding="utf-8").strip() or content_type
        return target.read_bytes(), content_type


def _sign(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _aws_sig_headers(
    *,
    method: str,
    host: str,
    canonical_uri: str,
    payload: bytes,
    content_type: str,
    access_key: str,
    secret_key: str,
    region: str = "auto",
    service: str = "s3",
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()
    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if content_type:
        headers["content-type"] = content_type
    signed_names = ";".join(sorted(headers))
    canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
    canonical_request = "\n".join(
        [method, canonical_uri, "", canonical_headers, signed_names, payload_hash]
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _sign(
        _sign(_sign(_sign(("AWS4" + secret_key).encode("utf-8"), date_stamp), region), service),
        "aws4_request",
    )
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_names}, Signature={signature}"
    )
    return headers


class R2ProofStore:
    mode = "r2"

    def __init__(self) -> None:
        self.account = os.environ["R2_ACCOUNT_ID"].strip()
        self.access_key = os.environ["R2_ACCESS_KEY_ID"].strip()
        self.secret_key = os.environ["R2_SECRET_ACCESS_KEY"].strip()
        self.bucket = os.environ["R2_BUCKET"].strip()
        self.host = f"{self.account}.r2.cloudflarestorage.com"

    def _uri(self, key: str) -> str:
        return "/" + quote(self.bucket, safe="") + "/claims/" + quote(_safe_key(key), safe="")

    def save(self, key: str, data: bytes, content_type: str) -> None:
        uri = self._uri(key)
        headers = _aws_sig_headers(
            method="PUT",
            host=self.host,
            canonical_uri=uri,
            payload=data,
            content_type=content_type,
            access_key=self.access_key,
            secret_key=self.secret_key,
        )
        response = httpx.put(f"https://{self.host}{uri}", content=data, headers=headers, timeout=30.0)
        if response.status_code >= 300:
            raise RuntimeError("proof upload failed")

    def read(self, key: str) -> tuple[bytes, str] | None:
        uri = self._uri(key)
        headers = _aws_sig_headers(
            method="GET",
            host=self.host,
            canonical_uri=uri,
            payload=b"",
            content_type="",
            access_key=self.access_key,
            secret_key=self.secret_key,
        )
        response = httpx.get(f"https://{self.host}{uri}", headers=headers, timeout=30.0)
        if response.status_code == 404:
            return None
        if response.status_code >= 300:
            raise RuntimeError("proof download failed")
        return response.content, response.headers.get("content-type") or "application/octet-stream"


_store: ProofStore | None = None


def reset_proof_store() -> None:
    global _store
    _store = None


def proof_store() -> ProofStore:
    global _store
    if _store is None:
        _store = R2ProofStore() if r2_configured() else LocalProofStore()
    return _store
