"""Scan intake (steps 06-09): uploads, summary, exceptions, absentees."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, File, Request, UploadFile

from bluescholar.api.v1.deps import ANY, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.intake import service

router = APIRouter(tags=["intake"])


@router.post("/exams/{exam_id:uuid}/uploads", status_code=201)
async def create_uploads(request: Request, exam_id: uuid.UUID, body: dict, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await service.create_uploads(conn, ctx, exam_id, body.get("files") or [])


@router.post("/exams/{exam_id:uuid}/uploads:direct", status_code=202)
async def upload_direct(request: Request, exam_id: uuid.UUID, file: UploadFile = File(...),
                        ctx: RequestContext = require(*ANY)) -> dict:
    data = await file.read()
    async with tx(request, ctx) as conn:
        return await service.upload_direct(conn, ctx, exam_id, file.filename or "scan.pdf",
                                           file.content_type or "application/pdf", data)


@router.post("/uploads/{upload_id:uuid}:complete", status_code=202)
async def complete(request: Request, upload_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.complete(conn, ctx, upload_id)


@router.get("/exams/{exam_id:uuid}/intake")
async def summary(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.summary(conn, exam_id)


@router.get("/exams/{exam_id:uuid}/exceptions")
async def exceptions(request: Request, exam_id: uuid.UUID, status: str = "open",
                     ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await service.exceptions(conn, exam_id, status)


@router.post("/exceptions/{exception_id:uuid}:resolve")
async def resolve(request: Request, exception_id: uuid.UUID, body: dict, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.resolve(conn, ctx, exception_id, body)


@router.post("/exams/{exam_id:uuid}/absentees")
async def absentees(request: Request, exam_id: uuid.UUID, body: dict, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.mark_absent(conn, ctx, exam_id, [uuid.UUID(str(s)) for s in body.get("student_ids") or []])
