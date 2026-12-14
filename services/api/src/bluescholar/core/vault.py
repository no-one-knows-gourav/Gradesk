"""Secrets: envelope encryption for BYOK LLM keys and HMAC for QR cover sheets.

Each credential gets a fresh 256-bit data key (DEK). The key is encrypted with
the DEK (AES-256-GCM) and the DEK is wrapped with the master key (AES-256-GCM).
On Supabase the master key lives in Vault / the Render secret store; it never
reaches the database. Plaintext keys exist only in memory for one call.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from bluescholar.config import get_settings


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, sealed: bytes, aad: bytes) -> bytes:
    return AESGCM(key).decrypt(sealed[:12], sealed[12:], aad)


def encrypt_api_key(institution_id: uuid.UUID, api_key: str) -> tuple[bytes, bytes, str]:
    """Returns (key_ciphertext, wrapped_dek, last4)."""
    aad = str(institution_id).encode()
    dek = AESGCM.generate_key(bit_length=256)
    ciphertext = _seal(dek, api_key.encode(), aad)
    wrapped = _seal(get_settings().master_key_bytes, dek, aad)
    return ciphertext, wrapped, api_key[-4:].rjust(4, "*")


def decrypt_api_key(institution_id: uuid.UUID, key_ciphertext: bytes, wrapped_dek: bytes) -> str:
    aad = str(institution_id).encode()
    dek = _open(get_settings().master_key_bytes, bytes(wrapped_dek), aad)
    return _open(dek, bytes(key_ciphertext), aad).decode()


# ---------------------------------------------------------------- QR cover sheets
COVER_PREFIX = "BS1"
PAGE_PREFIX = "BSP"


def _sig(exam_id: uuid.UUID, student_id: uuid.UUID) -> str:
    mac = hmac.new(get_settings().qr_key_bytes, f"{exam_id}|{student_id}".encode(), hashlib.sha256)
    return mac.hexdigest()[:20]


def cover_token(exam_id: uuid.UUID, student_id: uuid.UUID) -> str:
    return f"{COVER_PREFIX}|{exam_id}|{student_id}|{_sig(exam_id, student_id)}"


def page_token(exam_id: uuid.UUID, page_no: int) -> str:
    return f"{PAGE_PREFIX}|{exam_id}|{page_no}"


def parse_cover(token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """Returns (exam_id, student_id) when the signature is valid, else None."""
    parts = token.split("|")
    if len(parts) != 4 or parts[0] != COVER_PREFIX:
        return None
    try:
        exam_id, student_id = uuid.UUID(parts[1]), uuid.UUID(parts[2])
    except ValueError:
        return None
    return (exam_id, student_id) if hmac.compare_digest(parts[3], _sig(exam_id, student_id)) else None


def parse_page(token: str) -> tuple[uuid.UUID, int] | None:
    parts = token.split("|")
    if len(parts) != 3 or parts[0] != PAGE_PREFIX:
        return None
    try:
        return uuid.UUID(parts[1]), int(parts[2])
    except ValueError:
        return None
