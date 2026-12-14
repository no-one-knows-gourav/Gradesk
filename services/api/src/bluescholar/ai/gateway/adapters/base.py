"""Provider adapter interface. One adapter per provider; a model change is a setting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel


@dataclass
class ImageInput:
    data: bytes
    mime: str = "image/webp"


@dataclass
class ProviderRequest:
    model: str
    system: str
    user: str
    schema: type[BaseModel]
    images: list[ImageInput] = field(default_factory=list)
    temperature: float = 0.0
    max_tokens: int = 4096
    timeout: float = 120.0


@dataclass
class ProviderResponse:
    output: Any            # dict (parsed JSON) or str (raw JSON text)
    input_tokens: int = 0
    output_tokens: int = 0


class Adapter(Protocol):
    async def complete(self, req: ProviderRequest) -> ProviderResponse: ...


def json_schema(model: type[BaseModel]) -> dict:
    """Inline $defs so every provider accepts the schema."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)
