"""Exams, papers, lock, publish (Module 3)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import ACADEMIC, ANY, PC, A, F, require, tx
from bluescholar.core.db import RequestContext, fetch_all
from bluescholar.domain.exams import service

router = APIRouter(tags=["exams"])


@router.get("/offerings/{offering_id:uuid}/exams")
async def list_exams(request: Request, offering_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, "select * from assessment.exam where offering_id = %s order by exam_date nulls last, created_at",
                               (offering_id,))


@router.post("/offerings/{offering_id:uuid}/exams", status_code=201)
async def create_exam(request: Request, offering_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.create_exam(conn, ctx, offering_id, body)


@router.get("/exams/{exam_id:uuid}")
async def get_exam(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.get_exam(conn, exam_id)


@router.get("/exams/{exam_id:uuid}/paper")
async def get_paper(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.paper(conn, exam_id)


@router.put("/exams/{exam_id:uuid}/paper")
async def put_paper(request: Request, exam_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.put_paper(conn, ctx, exam_id, body)


@router.post("/exams/{exam_id:uuid}/paper:extract", status_code=202)
async def extract(request: Request, exam_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.request_extract(conn, ctx, exam_id, body.get("text"), body.get("page_blob_ids") or [])


@router.post("/exams/{exam_id:uuid}:lock")
async def lock(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(PC)) -> dict:
    async with tx(request, ctx) as conn:
        # the lock trigger (0010) enqueues generate_booklets in the same transaction
        return await service.lock(conn, exam_id)


@router.post("/exams/{exam_id:uuid}:publish")
async def publish(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(PC)) -> dict:
    async with tx(request, ctx) as conn:
        # the publish trigger (0010) enqueues compute_attainment in the same transaction
        return await service.publish(conn, exam_id)
