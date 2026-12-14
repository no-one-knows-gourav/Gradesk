"""CO / PO attainment (steps 17-18)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, ACADEMIC, PC, F, require, tx
from bluescholar.core.db import RequestContext, fetch_all
from bluescholar.domain.attainment import service

router = APIRouter(tags=["attainment"])


@router.get("/offerings/{offering_id:uuid}/attainment")
async def get(request: Request, offering_id: uuid.UUID, snapshot_id: uuid.UUID | None = None,
              ctx: RequestContext = require(*ACADEMIC)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.get_attainment(conn, offering_id, snapshot_id)


@router.post("/offerings/{offering_id:uuid}/attainment:recompute", status_code=202)
async def recompute(request: Request, offering_id: uuid.UUID, ctx: RequestContext = require(*ACADEMIC)) -> dict:
    async with tx(request, ctx) as conn:
        return {"job_id": await service.recompute(conn, offering_id)}


@router.put("/offerings/{offering_id:uuid}/indirect-attainment")
async def indirect(request: Request, offering_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        await service.put_indirect(conn, ctx, offering_id, body.get("values") or {}, body.get("source"))
    return {"ok": True}


@router.put("/offerings/{offering_id:uuid}/co-actions")
async def actions(request: Request, offering_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        await service.put_actions(conn, ctx, offering_id, body.get("actions") or {})
    return {"ok": True}


@router.get("/programs/{program_id:uuid}/attainment-config")
async def get_config(request: Request, program_id: uuid.UUID, ctx: RequestContext = require(*ACADEMIC)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, "select * from attainment.attainment_config where program_id = %s and is_current",
                               (program_id,))


@router.put("/programs/{program_id:uuid}/attainment-config")
async def put_config(request: Request, program_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.put_config(conn, ctx, program_id, body)


@router.get("/programs/{program_id:uuid}/attainment")
async def program(request: Request, program_id: uuid.UUID, ctx: RequestContext = require(*ACADEMIC)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await service.program_summary(conn, program_id)
