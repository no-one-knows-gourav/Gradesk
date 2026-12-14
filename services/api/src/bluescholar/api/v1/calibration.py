"""Calibration gate and rubric anchors (step 12)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import PC, F, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.review import service

router = APIRouter(tags=["calibration"])


@router.post("/questions/{question_id:uuid}/calibration:start")
async def start(request: Request, question_id: uuid.UUID, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.calibration_start(conn, question_id)


@router.post("/questions/{question_id:uuid}/calibration/grades")
async def grade(request: Request, question_id: uuid.UUID, body: dict, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.calibration_grade(conn, ctx, question_id, uuid.UUID(str(body["answer_id"])),
                                               Decimal(str(body["marks"])))


@router.get("/questions/{question_id:uuid}/calibration")
async def status(request: Request, question_id: uuid.UUID, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.calibration_status(conn, question_id)


@router.post("/questions/{question_id:uuid}/anchors", status_code=201)
async def anchor(request: Request, question_id: uuid.UUID, body: dict, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.add_anchor(conn, ctx, question_id, uuid.UUID(str(body["answer_id"])),
                                        Decimal(str(body["marks"])), body.get("note"))
