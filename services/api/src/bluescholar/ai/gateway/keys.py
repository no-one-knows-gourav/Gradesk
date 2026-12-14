"""Load the college's active credential and build its provider adapter.
The plaintext key lives only inside the returned adapter, for one call."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from bluescholar.ai.gateway.adapters.base import Adapter
from bluescholar.ai.gateway.errors import NoCredential
from bluescholar.config import get_settings
from bluescholar.core.db import Conn, fetch_one
from bluescholar.core.vault import decrypt_api_key


@dataclass
class Credential:
    id: uuid.UUID
    provider: str
    default_model: str


async def load(conn: Conn, institution_id: uuid.UUID, credential_id: uuid.UUID | None = None
               ) -> tuple[Credential, Adapter]:
    row = await fetch_one(
        conn,
        """select id, provider, default_model, key_ciphertext, wrapped_dek from platform.llm_credential
            where institution_id = %s and (id = %s or (%s::uuid is null and status = 'active'))""",
        (institution_id, credential_id, credential_id))
    if row is None:
        raise NoCredential("no active LLM key for this college; an admin must add one in settings")
    cred = Credential(row["id"], row["provider"], row["default_model"])
    return cred, adapter_for(cred.provider, institution_id, row["key_ciphertext"], row["wrapped_dek"])


def adapter_for(provider: str, institution_id: uuid.UUID, ciphertext: bytes, wrapped: bytes) -> Adapter:
    if get_settings().llm_fake:
        from bluescholar.ai.gateway.adapters.fake import FakeAdapter
        return FakeAdapter()
    key = decrypt_api_key(institution_id, ciphertext, wrapped)
    return make_adapter(provider, key)


def make_adapter(provider: str, api_key: str) -> Adapter:
    if get_settings().llm_fake:
        from bluescholar.ai.gateway.adapters.fake import FakeAdapter
        return FakeAdapter()
    if provider == "openai":
        from bluescholar.ai.gateway.adapters.openai import OpenAIAdapter
        return OpenAIAdapter(api_key)
    if provider == "anthropic":
        from bluescholar.ai.gateway.adapters.anthropic import AnthropicAdapter
        return AnthropicAdapter(api_key)
    if provider == "google":
        from bluescholar.ai.gateway.adapters.google import GoogleAdapter
        return GoogleAdapter(api_key)
    raise ValueError(f"unknown provider {provider}")
