"""Final marks: the only writer (step 13). If-Match carries row_version."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Header, Request, Response

from bluescholar.api.v1.deps import PC, F, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.review import service

router = APIRouter(tags=["final-marks"])


@router.put("/answers/{answer_id:uuid}/final-mark")
async def put_final(request: Request, response: Response, answer_id: uuid.UUID, body: dict,
                    if_match: str | None = Header(None), ctx: RequestContext = require(PC, F)) -> dict:
    version = int(if_match.strip('W/"')) if if_match else None
    async with tx(request, ctx) as conn:
        row = await service.set_final_mark(conn, ctx, answer_id, body, version)
    response.headers["ETag"] = f'"{row["row_version"]}"'
    return row


@router.get("/questions/{question_id:uuid}/bulk-accept:sample")
async def sample(request: Request, question_id: uuid.UUID, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return {"answer_ids": await service.accept_sample(conn, question_id)}


@router.post("/questions/{question_id:uuid}:bulk-accept")
async def bulk_accept(request: Request, question_id: uuid.UUID, body: dict, ctx: RequestContext = require(PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.bulk_accept(conn, ctx, question_id,
                                         [uuid.UUID(str(a)) for a in body.get("confirmed_answer_ids") or []])
