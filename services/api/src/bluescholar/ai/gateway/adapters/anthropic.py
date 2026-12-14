from __future__ import annotations

import base64

import anthropic

from bluescholar.ai.gateway.adapters.base import ProviderRequest, ProviderResponse, json_schema
from bluescholar.ai.gateway.errors import InvalidKey, ProviderError, QuotaExhausted, RateLimited


class AnthropicAdapter:
    """Structured output through a forced tool call."""

    def __init__(self, api_key: str) -> None:
        self.client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=0)

    async def complete(self, req: ProviderRequest) -> ProviderResponse:
        content: list[dict] = [
            {"type": "image", "source": {"type": "base64", "media_type": img.mime,
                                         "data": base64.b64encode(img.data).decode()}}
            for img in req.images
        ]
        content.append({"type": "text", "text": req.user})
        tool = {"name": "submit", "description": f"Return the {req.schema.__name__}",
                "input_schema": json_schema(req.schema)}
        try:
            resp = await self.client.messages.create(
                model=req.model, max_tokens=req.max_tokens, temperature=req.temperature, system=req.system,
                messages=[{"role": "user", "content": content}], tools=[tool],
                tool_choice={"type": "tool", "name": "submit"}, timeout=req.timeout,
            )
        except anthropic.AuthenticationError as exc:
            raise InvalidKey(str(exc)) from exc
        except anthropic.PermissionDeniedError as exc:
            raise QuotaExhausted(str(exc)) from exc
        except anthropic.RateLimitError as exc:
            raise RateLimited(str(exc)) from exc
        except anthropic.APIError as exc:
            raise ProviderError(str(exc)) from exc
        block = next((b for b in resp.content if b.type == "tool_use"), None)
        if block is None:
            raise ProviderError("model did not call the submit tool")
        return ProviderResponse(block.input, resp.usage.input_tokens, resp.usage.output_tokens)
