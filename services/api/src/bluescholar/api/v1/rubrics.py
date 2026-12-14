"""Rubrics: AI draft, faculty edit, approve (step 02)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, PC, F, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.exams import service

router = APIRouter(tags=["rubrics"])
AUTHORS = (A, PC, F)


@router.get("/questions/{question_id:uuid}/rubrics")
async def list_rubrics(request: Request, question_id: uuid.UUID, ctx: RequestContext = require(*AUTHORS)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await service.rubrics(conn, question_id)


@router.post("/questions/{question_id:uuid}/rubrics:draft", status_code=202)
async def draft(request: Request, question_id: uuid.UUID, body: dict | None = None,
                ctx: RequestContext = require(*AUTHORS)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.request_rubric_draft(conn, ctx, question_id, (body or {}).get("model_answer"))


@router.post("/questions/{question_id:uuid}/rubrics", status_code=201)
async def save(request: Request, question_id: uuid.UUID, body: dict, ctx: RequestContext = require(*AUTHORS)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.save_rubric(conn, ctx, question_id, body)


@router.post("/rubrics/{rubric_id:uuid}:approve")
async def approve(request: Request, rubric_id: uuid.UUID, ctx: RequestContext = require(*AUTHORS)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.approve_rubric(conn, ctx, rubric_id)
