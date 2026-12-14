"""Shared route helpers: a transaction under the caller's RLS context."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Request

from bluescholar.core.auth import CurrentUser, require  # noqa: F401  (re-exported)
from bluescholar.core.db import AppRole, RequestContext

A, PC, F, EC = AppRole.COLLEGE_ADMIN, AppRole.PROGRAM_COORDINATOR, AppRole.FACULTY, AppRole.EXAM_CELL
ACADEMIC = (A, PC, F)          # people who see marks
ANY = (A, PC, F, EC)


@asynccontextmanager
async def tx(request: Request, ctx: RequestContext):
    async with request.app.state.db.tx(ctx) as conn:
        yield conn
