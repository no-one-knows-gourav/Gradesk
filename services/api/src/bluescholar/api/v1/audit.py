"""Audit log (read only)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, PC, require, tx
from bluescholar.core.db import RequestContext, fetch_all

router = APIRouter(tags=["audit"])


@router.get("/audit-events")
async def events(request: Request, entity_id: uuid.UUID | None = None, action: str | None = None,
                 before_id: int | None = None, limit: int = 100, ctx: RequestContext = require(A, PC)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, """select id, occurred_at, actor_user_id, actor_role, action, entity_table, entity_id,
                                               before, after, reason, request_id
                                          from platform.audit_event
                                         where (%s::uuid is null or entity_id = %s) and (%s::text is null or action like %s || '%%')
                                           and (%s::bigint is null or id < %s)
                                         order by id desc limit %s""",
                               (entity_id, entity_id, action, action, before_id, before_id, min(limit, 500)))
