"""Server-sent progress events for a grading run (polls the database every 2 s)."""

from __future__ import annotations

import asyncio
import json
import uuid

from fastapi import APIRouter, Request
from sse_starlette.sse import EventSourceResponse

from bluescholar.api.v1.deps import A, PC, F, require
from bluescholar.core.db import RequestContext
from bluescholar.domain.grading import service

router = APIRouter(tags=["grading"])


@router.get("/exams/{exam_id:uuid}/grading/events")
async def events(request: Request, exam_id: uuid.UUID, ctx: RequestContext = require(A, PC, F)):  # noqa: ANN201
    db = request.app.state.db

    async def gen():  # noqa: ANN202
        last = None
        while not await request.is_disconnected():
            async with db.tx(ctx) as conn:
                p = await service.progress(conn, exam_id)
            data = json.dumps(p, default=str)
            if data != last:
                yield {"event": "progress", "data": data}
                last = data
            if p.get("run") is None or p["run"]["status"] in ("done", "failed"):
                yield {"event": "done", "data": data}
                return
            await asyncio.sleep(2)

    return EventSourceResponse(gen())
