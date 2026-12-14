"""Background job status."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import ANY, require, tx
from bluescholar.core.db import RequestContext, fetch_one
from bluescholar.core.errors import not_found

router = APIRouter(tags=["jobs"])


@router.get("/jobs/{job_id:uuid}")
async def get_job(request: Request, job_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> dict:
    async with tx(request, ctx) as conn:
        row = await fetch_one(conn, """select id, type, status, attempts, max_attempts, last_error, created_at, finished_at
                                         from platform.job where id = %s""", (job_id,))
        if row is None:
            raise not_found("job")
        return row
