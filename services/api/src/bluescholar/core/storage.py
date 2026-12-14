"""Object storage behind short-lived signed URLs, plus the platform.blob registry.

Two backends:
* ``local``    — files under STORAGE_DIR; URLs are HMAC-signed tokens served by
                 ``/v1/files/{token}`` (dev, CLI, tests).
* ``supabase`` — Supabase Storage REST API with the service key (prod). The
                 service key is used for Storage only, never for the database.

Files never pass through the API in prod: browsers PUT/GET signed URLs directly.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from bluescholar.config import Settings, get_settings
from bluescholar.core.db import Conn, fetch_val

UPLOAD_TTL = 15 * 60
DOWNLOAD_TTL = 10 * 60
EXPORT_TTL = 24 * 3600


class Storage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...
    async def signed_get(self, key: str, ttl: int = DOWNLOAD_TTL) -> str: ...
    async def signed_put(self, key: str, ttl: int = UPLOAD_TTL) -> str: ...


# ---------------------------------------------------------------- local
@dataclass
class LocalStorage:
    root: Path
    base_url: str
    secret: bytes

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if not str(p).startswith(str(self.root.resolve())):
            raise ValueError("invalid object key")
        return p

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    async def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    async def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def sign(self, key: str, method: str, ttl: int) -> str:
        body = base64.urlsafe_b64encode(json.dumps({"k": key, "m": method, "e": int(time.time()) + ttl}).encode())
        mac = hmac.new(self.secret, body, hashlib.sha256).hexdigest()[:32]
        return f"{body.decode()}.{mac}"

    def verify(self, token: str, method: str) -> str | None:
        try:
            body, mac = token.rsplit(".", 1)
            if not hmac.compare_digest(mac, hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()[:32]):
                return None
            claims = json.loads(base64.urlsafe_b64decode(body))
        except (ValueError, json.JSONDecodeError):
            return None
        if claims["m"] != method or claims["e"] < time.time():
            return None
        return claims["k"]

    async def signed_get(self, key: str, ttl: int = DOWNLOAD_TTL) -> str:
        return f"{self.base_url}/v1/files/{self.sign(key, 'GET', ttl)}"

    async def signed_put(self, key: str, ttl: int = UPLOAD_TTL) -> str:
        return f"{self.base_url}/v1/files/{self.sign(key, 'PUT', ttl)}"


# ---------------------------------------------------------------- supabase
@dataclass
class SupabaseStorage:
    url: str
    service_key: str
    bucket: str

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=f"{self.url}/storage/v1", timeout=120,
                                 headers={"Authorization": f"Bearer {self.service_key}", "apikey": self.service_key})

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        async with self._client() as c:
            r = await c.post(f"/object/{self.bucket}/{key}", content=data,
                             headers={"Content-Type": content_type, "x-upsert": "true"})
            r.raise_for_status()

    async def get(self, key: str) -> bytes:
        async with self._client() as c:
            r = await c.get(f"/object/{self.bucket}/{key}")
            r.raise_for_status()
            return r.content

    async def delete(self, key: str) -> None:
        async with self._client() as c:
            r = await c.request("DELETE", f"/object/{self.bucket}", json={"prefixes": [key]})
            r.raise_for_status()

    async def signed_get(self, key: str, ttl: int = DOWNLOAD_TTL) -> str:
        async with self._client() as c:
            r = await c.post(f"/object/sign/{self.bucket}/{key}", json={"expiresIn": ttl})
            r.raise_for_status()
            return f"{self.url}/storage/v1{r.json()['signedURL']}"

    async def signed_put(self, key: str, ttl: int = UPLOAD_TTL) -> str:
        async with self._client() as c:
            r = await c.post(f"/object/upload/sign/{self.bucket}/{key}")
            r.raise_for_status()
            return f"{self.url}/storage/v1{r.json()['url']}"


_storage: Storage | None = None


def get_storage(settings: Settings | None = None) -> Storage:
    global _storage
    if _storage is None:
        s = settings or get_settings()
        if s.storage_backend == "supabase":
            if not (s.supabase_url and s.supabase_service_role_key):
                raise RuntimeError("STORAGE_BACKEND=supabase needs SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
            _storage = SupabaseStorage(s.supabase_url, s.supabase_service_role_key, s.storage_bucket)
        else:
            _storage = LocalStorage(s.storage_dir, s.public_base_url, s.master_key_bytes)
    return _storage


def reset_storage() -> None:
    global _storage
    _storage = None


# ---------------------------------------------------------------- blob registry
PII_KINDS = {"scan_pdf", "page_image", "answer_crop", "import_file", "booklet_pdf"}


def object_key(institution_id: uuid.UUID, kind: str, ext: str) -> str:
    return f"{institution_id}/{kind}/{uuid.uuid4()}{ext}"


async def register_blob(conn: Conn, institution_id: uuid.UUID, kind: str, key: str, content_type: str,
                        size: int | None = None, sha256: bytes | None = None,
                        contains_pii: bool | None = None) -> uuid.UUID:
    return await fetch_val(
        conn,
        """insert into platform.blob (institution_id, bucket, object_key, kind, content_type, byte_size, sha256, contains_pii)
           values (%s, %s, %s, %s, %s, %s, %s, %s) returning id""",
        (institution_id, get_settings().storage_bucket, key, kind, content_type, size, sha256,
         kind in PII_KINDS if contains_pii is None else contains_pii))


async def store_blob(conn: Conn, institution_id: uuid.UUID, kind: str, data: bytes, content_type: str,
                     ext: str | None = None, contains_pii: bool | None = None) -> uuid.UUID:
    """Upload bytes and register them, in the caller's transaction."""
    ext = ext or mimetypes.guess_extension(content_type) or ""
    key = object_key(institution_id, kind, ext)
    await get_storage().put(key, data, content_type)
    return await register_blob(conn, institution_id, kind, key, content_type, len(data),
                               hashlib.sha256(data).digest(), contains_pii)


async def read_blob(conn: Conn, blob_id: uuid.UUID) -> bytes:
    key = await fetch_val(conn, "select object_key from platform.blob where id = %s and deleted_at is null", (blob_id,))
    if key is None:
        raise FileNotFoundError(f"blob {blob_id}")
    return await get_storage().get(key)


async def signed_url(conn: Conn, blob_id: uuid.UUID, ttl: int = DOWNLOAD_TTL) -> str | None:
    key = await fetch_val(conn, "select object_key from platform.blob where id = %s and deleted_at is null", (blob_id,))
    return None if key is None else await get_storage().signed_get(key, ttl)
