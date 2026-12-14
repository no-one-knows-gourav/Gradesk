"""Review queue and AI suggestions (step 13)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, PC, F, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.review import service

router = APIRouter(tags=["review"])
R = (A, PC, F)


@router.get("/exams/{exam_id:uuid}/review")
async def queue(request: Request, exam_id: uuid.UUID, question_id: uuid.UUID | None = None, tier: str | None = None,
                flag: str | None = None, status: str | None = None, cursor: str | None = None, limit: int = 50,
                ctx: RequestContext = require(*R)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.review_queue(conn, exam_id, question_id, tier, flag, status, cursor, min(limit, 200))


@router.get("/answers/{answer_id:uuid}/suggestions")
async def suggestions(request: Request, answer_id: uuid.UUID, ctx: RequestContext = require(*R)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.suggestions(conn, answer_id)
