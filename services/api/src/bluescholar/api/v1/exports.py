"""Exports (step 19)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import ACADEMIC, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.exports import service

router = APIRouter(tags=["exports"])


@router.post("/exports", status_code=202)
async def create(request: Request, body: dict, ctx: RequestContext = require(*ACADEMIC)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.request(conn, ctx, body["kind"], body.get("format", "xlsx"), body.get("scope") or {})


@router.get("/exports/{export_id:uuid}")
async def get(request: Request, export_id: uuid.UUID, ctx: RequestContext = require(*ACADEMIC)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.get(conn, export_id)
