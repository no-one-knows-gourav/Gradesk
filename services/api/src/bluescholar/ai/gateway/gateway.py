"""The single LLM gateway (AI workflow tech -> LLM gateway LLD).

Every LLM call in BlueScholar goes through ``call``, so budget, rate limits,
key handling, validation and metering are written once:

1. Check platform.usage_budget; at the cap raise BudgetExceeded.
2. Take one of the college's in-flight slots, counted in Postgres.
3. Read the college key and hold it in memory for this call only.
4. The caller passes a rendered, versioned prompt; images are fetched here.
5. Call the provider adapter at temperature 0 with the JSON schema.
6. Parse into the Pydantic model; a parse failure retries once, then `invalid`.
7. Insert a platform.llm_usage row (tokens, latency, cost — never content).
8. Release the slot. 429 backs off with jitter; 401 marks the key invalid.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError

from bluescholar.ai import tracing
from bluescholar.ai.gateway import budget, keys, metering, slots
from bluescholar.ai.gateway.adapters.base import ImageInput, ProviderRequest
from bluescholar.ai.gateway.errors import InvalidKey, ProviderError, QuotaExhausted, RateLimited
from bluescholar.ai.prompts.registry import RenderedPrompt
from bluescholar.config import get_settings
from bluescholar.core.db import Database, RequestContext, fetch_one

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

RATE_LIMIT_RETRIES = 4


class Purpose(StrEnum):
    MAPPING_SUGGEST = "mapping_suggest"
    PAPER_EXTRACT = "paper_extract"
    RUBRIC_DRAFT = "rubric_draft"
    GRADING_PASS = "grading_pass"
    PAGE_CLASSIFY = "page_classify"


BlobRef = uuid.UUID


@dataclass
class GatewayResult(Generic[T]):
    status: str                    # ok | invalid
    output: T | None
    model: str
    prompt_version: str
    usage_ids: list[uuid.UUID]
    cost_inr: Decimal
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


async def call(
    db: Database,
    institution_id: uuid.UUID,
    purpose: Purpose | str,
    prompt: RenderedPrompt,
    images: list[BlobRef | ImageInput],
    schema: type[T],
    job_id: uuid.UUID | None = None,
    exam_id: uuid.UUID | None = None,
    question_id: uuid.UUID | None = None,
    *,
    credential_id: uuid.UUID | None = None,
    model: str | None = None,
) -> GatewayResult[T]:
    settings = get_settings()
    ctx = RequestContext.system(institution_id)
    purpose = Purpose(purpose)

    # 1, 3, 4: budget, credential, images (short transaction; no connection held during the call)
    async with db.tx(ctx, pool="worker") as conn:
        await budget.check(conn, institution_id)
        cred, adapter = await keys.load(conn, institution_id, credential_id)
        prices = await metering.price(conn, institution_id, cred.provider, model or cred.default_model)
        image_inputs: list[ImageInput] = []
        for ref in images:
            if isinstance(ref, ImageInput):
                image_inputs.append(ref)
                continue
            row = await fetch_one(conn, "select object_key, content_type from platform.blob where id = %s", (ref,))
            if row is None:
                raise ProviderError(f"image blob {ref} not found")
            from bluescholar.core.storage import get_storage
            image_inputs.append(ImageInput(await get_storage().get(row["object_key"]), row["content_type"]))

    used_model = model or cred.default_model
    req = ProviderRequest(model=used_model, system=prompt.system, user=prompt.user, schema=schema,
                          images=image_inputs, timeout=settings.llm_timeout_seconds)
    usage_ids: list[uuid.UUID] = []
    total_cost = Decimal(0)

    async def meter(resp_in: int, resp_out: int, started: float, status: str, error: str | None) -> None:
        nonlocal total_cost
        c = metering.cost(resp_in, resp_out, prices)
        total_cost += c
        async with db.tx(ctx, pool="worker") as conn:
            usage_ids.append(await metering.record(
                conn, institution_id=institution_id, credential_id=cred.id, purpose=purpose.value, model=used_model,
                prompt_version=prompt.version_id, input_tokens=resp_in, output_tokens=resp_out,
                latency_ms=int((time.monotonic() - started) * 1000), cost_inr=c, status=status, error_code=error,
                job_id=job_id, exam_id=exam_id, question_id=question_id))

    async def mark_key(status: str) -> None:
        async with db.tx(ctx, pool="worker") as conn:
            await conn.execute("update platform.llm_credential set status = %s where id = %s", (status, cred.id))

    # 2, 5, 6, 7, 8
    last_error = None
    async with slots.slot(institution_id):
        for parse_attempt in range(2):
            for rl_attempt in range(RATE_LIMIT_RETRIES + 1):
                started = time.monotonic()
                try:
                    resp = await tracing.traced_llm_call(
                        adapter, req, provider=str(cred.provider), purpose=purpose.value,
                        prompt_version=prompt.version_id,
                        metadata={"institution_id": institution_id, "job_id": job_id, "exam_id": exam_id,
                                  "question_id": question_id, "attempt": parse_attempt + 1})
                    break
                except RateLimited as exc:
                    await meter(0, 0, started, "error", "rate_limited")
                    if rl_attempt == RATE_LIMIT_RETRIES:
                        raise
                    delay = exc.retry_after or min(60, 2 ** rl_attempt * 2) * (0.5 + random.random())
                    log.info("rate limited (%s), retrying in %.1fs", purpose, delay)
                    await asyncio.sleep(delay)
                except InvalidKey:
                    await meter(0, 0, started, "error", "invalid_key")
                    await mark_key("invalid")
                    raise
                except QuotaExhausted:
                    await meter(0, 0, started, "error", "quota")
                    raise
                except ProviderError as exc:
                    await meter(0, 0, started, "error", "provider_error")
                    raise ProviderError(str(exc)) from exc
            try:
                output = (schema.model_validate_json(resp.output) if isinstance(resp.output, (str, bytes))
                          else schema.model_validate(resp.output))
            except ValidationError as exc:
                last_error = f"schema validation failed: {exc.error_count()} errors"
                await meter(resp.input_tokens, resp.output_tokens, started, "error", "invalid_output")
                continue
            await meter(resp.input_tokens, resp.output_tokens, started, "ok", None)
            return GatewayResult("ok", output, used_model, prompt.version_id, usage_ids, total_cost)

    return GatewayResult("invalid", None, used_model, prompt.version_id, usage_ids, total_cost, last_error)


async def test_key(provider: str, model: str, api_key: str) -> tuple[bool, str]:
    """`POST /v1/settings/llm:test`: one tiny structured call, not metered against a college."""
    from bluescholar.ai.schemas import PageClass

    adapter = keys.make_adapter(provider, api_key)
    req = ProviderRequest(model=model, system="Reply with the JSON schema only.",
                          user="Return question_label null, is_continuation false, confidence 1.", schema=PageClass,
                          max_tokens=100, timeout=30)
    try:
        resp = await tracing.traced_llm_call(adapter, req, provider=provider, purpose="key_test",
                                             prompt_version="key_test")
        PageClass.model_validate(resp.output if not isinstance(resp.output, str) else __import__("json").loads(resp.output))
        return True, "ok"
    except InvalidKey as exc:
        return False, f"key rejected: {exc}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
