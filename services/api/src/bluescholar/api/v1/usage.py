"""LLM usage and spend (Module 7)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, PC, require, tx
from bluescholar.core.db import RequestContext, fetch_all

router = APIRouter(tags=["usage"])


@router.get("/usage")
async def usage(request: Request, month: str | None = None, ctx: RequestContext = require(A, PC)) -> dict:
    async with tx(request, ctx) as conn:
        params = (month, month)
        where = "created_at >= coalesce(%s::date, date_trunc('month', now())) and created_at < coalesce(%s::date, date_trunc('month', now())) + interval '1 month'"
        by_purpose = await fetch_all(conn, f"""select purpose, model, status, count(*) as calls, sum(input_tokens) as input_tokens,
                                                    sum(output_tokens) as output_tokens, sum(cost_inr) as cost_inr
                                               from platform.llm_usage where {where} group by 1, 2, 3 order by 1, 2""", params)
        by_exam = await fetch_all(conn, f"""select exam_id, count(*) as calls, sum(cost_inr) as cost_inr from platform.llm_usage
                                             where {where} and exam_id is not null group by 1 order by 3 desc limit 50""", params)
        return {"by_purpose": by_purpose, "by_exam": by_exam}
