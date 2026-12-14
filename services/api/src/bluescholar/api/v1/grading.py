"""AI grading runs (steps 10-12): estimate, start, pause, resume, progress."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, PC, F, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.grading import service

router = APIRouter(tags=["grading"])
G = (A, PC, F)


@router.post("/exams/{exam_id:uuid}/grading:estimate")
async def estimate(request: Request, exam_id: uuid.UUID, body: dict | None = None, ctx: RequestContext = require(*G)) -> dict:
    body = body or {}
    async with tx(request, ctx) as conn:
        return await service.estimate(conn, ctx, exam_id, body.get("question_id"), body.get("dual_pass"))


@router.post("/exams/{exam_id:uuid}/grading:start", status_code=202)
async def start(request: Request, exam_id: uuid.UUID, body: dict | None = None, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.start(conn, ctx, exam_id, body or {})


@router.post("/exams/{exam_id:uuid}/grading:pause")
async def pause(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.pause(conn, exam_id)


@router.post("/exams/{exam_id:uuid}/grading:resume")
async def resume(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.resume(conn, exam_id)


@router.get("/exams/{exam_id:uuid}/grading")
async def progress(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(*G)) -> dict:
    async with tx(request, ctx) as conn:
        return {**await service.progress(conn, exam_id), "runs": await service.runs(conn, exam_id)}
