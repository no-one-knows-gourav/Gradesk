from __future__ import annotations

import json

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from bluescholar.ai.gateway.adapters.base import ProviderRequest, ProviderResponse, json_schema
from bluescholar.ai.gateway.errors import InvalidKey, ProviderError, QuotaExhausted, RateLimited


class GoogleAdapter:
    def __init__(self, api_key: str) -> None:
        self.client = genai.Client(api_key=api_key)

    async def complete(self, req: ProviderRequest) -> ProviderResponse:
        parts = [types.Part.from_bytes(data=img.data, mime_type=img.mime) for img in req.images]
        parts.append(types.Part.from_text(text=req.user))
        config = types.GenerateContentConfig(
            system_instruction=req.system, temperature=req.temperature, max_output_tokens=req.max_tokens,
            response_mime_type="application/json", response_json_schema=json_schema(req.schema),
        )
        try:
            resp = await self.client.aio.models.generate_content(model=req.model, contents=parts, config=config)
        except genai_errors.ClientError as exc:
            if exc.code in (401, 403):
                raise InvalidKey(str(exc)) from exc
            if exc.code == 429:
                raise (QuotaExhausted if "quota" in str(exc).lower() and "day" in str(exc).lower()
                       else RateLimited)(str(exc)) from exc
            raise ProviderError(str(exc)) from exc
        except genai_errors.APIError as exc:
            raise ProviderError(str(exc)) from exc
        meta = resp.usage_metadata
        return ProviderResponse(json.loads(resp.text or "{}"),
                                (meta.prompt_token_count or 0) if meta else 0,
                                (meta.candidates_token_count or 0) if meta else 0)
