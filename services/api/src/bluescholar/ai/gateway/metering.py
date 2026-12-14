"""One platform.llm_usage row per provider call: tokens, latency, cost. Never prompts or responses."""

from __future__ import annotations

import uuid
from decimal import Decimal

from bluescholar.core.db import Conn, fetch_one, fetch_val


async def price(conn: Conn, institution_id: uuid.UUID, provider: str, model: str) -> tuple[Decimal, Decimal]:
    row = await fetch_one(
        conn,
        """select input_per_mtok_inr, output_per_mtok_inr from platform.llm_price
            where institution_id = %s and provider = %s and model = %s and effective_from <= current_date
              and archived_at is null
            order by effective_from desc limit 1""", (institution_id, provider, model))
    return (row["input_per_mtok_inr"], row["output_per_mtok_inr"]) if row else (Decimal(0), Decimal(0))


def cost(input_tokens: int, output_tokens: int, prices: tuple[Decimal, Decimal]) -> Decimal:
    return (Decimal(input_tokens) * prices[0] + Decimal(output_tokens) * prices[1]) / Decimal(1_000_000)


async def record(conn: Conn, *, institution_id: uuid.UUID, credential_id: uuid.UUID, purpose: str, model: str,
                 prompt_version: str, input_tokens: int, output_tokens: int, latency_ms: int, cost_inr: Decimal,
                 status: str, error_code: str | None, job_id: uuid.UUID | None, exam_id: uuid.UUID | None,
                 question_id: uuid.UUID | None) -> uuid.UUID:
    return await fetch_val(
        conn,
        """insert into platform.llm_usage (institution_id, credential_id, exam_id, question_id, job_id, purpose, model,
                                           prompt_version, input_tokens, output_tokens, latency_ms, cost_inr, status, error_code)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
        (institution_id, credential_id, exam_id, question_id, job_id, purpose, model, prompt_version,
         input_tokens, output_tokens, latency_ms, cost_inr, status, error_code))
