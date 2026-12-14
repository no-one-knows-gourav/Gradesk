from __future__ import annotations

import base64
import json

import openai

from bluescholar.ai.gateway.adapters.base import ProviderRequest, ProviderResponse, json_schema
from bluescholar.ai.gateway.errors import InvalidKey, ProviderError, QuotaExhausted, RateLimited


class OpenAIAdapter:
    def __init__(self, api_key: str) -> None:
        self.client = openai.AsyncOpenAI(api_key=api_key, max_retries=0)

    async def complete(self, req: ProviderRequest) -> ProviderResponse:
        content: list[dict] = [{"type": "text", "text": req.user}]
        for img in req.images:
            url = f"data:{img.mime};base64,{base64.b64encode(img.data).decode()}"
            content.append({"type": "image_url", "image_url": {"url": url, "detail": "high"}})
        try:
            resp = await self.client.chat.completions.create(
                model=req.model, temperature=req.temperature, max_tokens=req.max_tokens, timeout=req.timeout,
                messages=[{"role": "system", "content": req.system}, {"role": "user", "content": content}],
                response_format={"type": "json_schema", "json_schema": {
                    "name": req.schema.__name__, "schema": json_schema(req.schema)}},
            )
        except openai.AuthenticationError as exc:
            raise InvalidKey(str(exc)) from exc
        except openai.RateLimitError as exc:
            if "insufficient_quota" in str(exc):
                raise QuotaExhausted(str(exc)) from exc
            raise RateLimited(str(exc)) from exc
        except openai.APIError as exc:
            raise ProviderError(str(exc)) from exc
        text = resp.choices[0].message.content or "{}"
        usage = resp.usage
        return ProviderResponse(json.loads(text), usage.prompt_tokens if usage else 0,
                                usage.completion_tokens if usage else 0)
