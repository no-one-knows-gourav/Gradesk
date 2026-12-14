"""Students and enrolments (roster imports go through /imports)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import ANY, require, tx
from bluescholar.core.db import RequestContext, fetch_all

router = APIRouter(tags=["roster"])


@router.get("/offerings/{offering_id:uuid}/students")
async def students(request: Request, offering_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, """select s.id, s.roll_no::text, s.full_name, e.status from academic.enrolment e
                                          join academic.student s on s.id = e.student_id
                                         where e.offering_id = %s order by s.roll_no""", (offering_id,))
