"""Booklet PDF download (step 05)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from bluescholar.api.v1.deps import ANY, require, tx
from bluescholar.core.db import RequestContext, enqueue_job
from bluescholar.core.errors import ApiError
from bluescholar.core.storage import signed_url
from bluescholar.domain.exams import service

router = APIRouter(tags=["booklets"])


@router.get("/exams/{exam_id:uuid}/booklets.pdf")
async def booklets(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(*ANY)):  # noqa: ANN201
    async with tx(request, ctx) as conn:
        blob = await service.booklet_blob(conn, exam_id)
        if blob is None:
            raise ApiError(409, "Not ready", "booklets are generated after the exam is locked; try again shortly")
        return RedirectResponse(await signed_url(conn, blob), status_code=307)


@router.post("/exams/{exam_id:uuid}/booklets:regenerate", status_code=202)
async def regenerate(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        await service.get_exam(conn, exam_id)
        return {"job_id": await enqueue_job(conn, "generate_booklets", {"exam_id": exam_id},
                                            f"generate_booklets:{exam_id}:{uuid.uuid4()}")}
