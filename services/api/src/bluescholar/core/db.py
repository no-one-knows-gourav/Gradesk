"""Database access: connection pools and per-transaction tenant context.

Every query runs inside a transaction that first sets the request context
(``app.institution_id``, ``app.user_id``, ``app.roles``) with ``set_config(...,
true)`` — the transaction-local equivalent of ``SET LOCAL``. Row-level security
policies read those values through ``app.tenant()``, ``app.uid()`` and
``app.has_role()``, so a query that forgets a WHERE clause still cannot read
another college's rows.

Two pools, one per database role (see "Data layer.md" -> Access model):

* ``api``    -> logs in as a member of ``bs_api``    (FastAPI routes)
* ``worker`` -> logs in as a member of ``bs_worker`` (job runner, LangGraph graphs)

On the free tier both pools live in the same Render process.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum

from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

Conn = AsyncConnection


class AppRole(StrEnum):
    COLLEGE_ADMIN = "college_admin"
    PROGRAM_COORDINATOR = "program_coordinator"
    FACULTY = "faculty"
    EXAM_CELL = "exam_cell"


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Who is acting, for which college. Built from the verified Supabase JWT
    via ``core.resolve_caller`` (users) or from a claimed job row (workers)."""

    institution_id: uuid.UUID | None
    user_id: uuid.UUID | None = None
    roles: frozenset[AppRole] = field(default_factory=frozenset)
    request_id: uuid.UUID | None = None
    ip: str | None = None
    acting_role: AppRole | None = None  # recorded on audit rows when a user holds several roles

    @classmethod
    def system(cls, institution_id: uuid.UUID, request_id: uuid.UUID | None = None) -> RequestContext:
        """Worker context: tenant only, no user, no roles."""
        return cls(institution_id=institution_id, request_id=request_id)

    @classmethod
    def reporting(cls, institution_id: uuid.UUID) -> RequestContext:
        """Tenant-wide read context for the bs_reporting pool (admin-scoped reads)."""
        return cls(institution_id=institution_id, roles=frozenset({AppRole.COLLEGE_ADMIN}))

    def has(self, *roles: AppRole) -> bool:
        return bool(self.roles.intersection(roles))


_CONTEXT_SQL = """
select set_config('app.institution_id', %(institution_id)s, true),
       set_config('app.user_id',        %(user_id)s,        true),
       set_config('app.roles',          %(roles)s,          true),
       set_config('app.request_id',     %(request_id)s,     true),
       set_config('app.ip',             %(ip)s,             true),
       set_config('app.acting_role',    %(acting_role)s,    true)
"""


def _context_params(ctx: RequestContext | None) -> dict[str, str]:
    def s(v: object | None) -> str:
        return "" if v is None else str(v)

    if ctx is None:
        return dict.fromkeys(("institution_id", "user_id", "roles", "request_id", "ip", "acting_role"), "")
    return {
        "institution_id": s(ctx.institution_id),
        "user_id": s(ctx.user_id),
        "roles": ",".join(sorted(r.value for r in ctx.roles)),
        "request_id": s(ctx.request_id),
        "ip": s(ctx.ip),
        "acting_role": s(ctx.acting_role.value if ctx.acting_role else None),
    }


class Database:
    """Owns the api and worker pools. Create once at startup (see main.py)."""

    def __init__(self, api_dsn: str, worker_dsn: str, reporting_dsn: str | None = None, *,
                 api_max: int = 10, worker_max: int = 10) -> None:
        # The context is transaction-local (set_config(..., true)), so this is
        # safe behind Supabase's transaction pooler (port 6543) as well as a
        # direct/session connection. Prepared statements are disabled because
        # the transaction pooler cannot keep them across transactions.
        kwargs = {"autocommit": False, "prepare_threshold": None, "row_factory": dict_row}
        self.api = AsyncConnectionPool(api_dsn, min_size=1, max_size=api_max, kwargs=kwargs, open=False,
                                       name="bs_api")
        self.worker = AsyncConnectionPool(worker_dsn, min_size=1, max_size=worker_max, kwargs=kwargs, open=False,
                                          name="bs_worker")
        # bs_reporting: read-only, role-scoped; used by workers that must read final
        # marks (attainment, exports), which bs_worker is deliberately denied.
        self.reporting = AsyncConnectionPool(reporting_dsn or worker_dsn, min_size=0, max_size=4, kwargs=kwargs,
                                             open=False, name="bs_reporting")

    async def open(self) -> None:
        await self.api.open(wait=True)
        await self.reporting.open(wait=False)
        await self.worker.open(wait=True)   # last: tx() treats an open worker pool as "all open"

    async def close(self) -> None:
        await self.api.close()
        await self.worker.close()
        await self.reporting.close()

    @asynccontextmanager
    async def tx(self, ctx: RequestContext | None, *, pool: str = "api") -> AsyncIterator[AsyncConnection]:
        """One transaction with the request context applied.

        Commit on success, roll back on any exception. Pass ``ctx=None`` only
        for the pre-tenant calls (``core.resolve_caller``, ``platform.claim_jobs``),
        which are SECURITY DEFINER functions with their own narrow access.
        """
        if not self.worker._opened:   # lazily opened (LangSmith Studio / scripts)
            import asyncio

            lock = self.__dict__.setdefault("_open_lock", asyncio.Lock())
            async with lock:
                if not self.worker._opened:
                    await self.open()
        p = {"api": self.api, "worker": self.worker, "reporting": self.reporting}[pool]
        async with p.connection() as conn, conn.transaction():
            await conn.execute(_CONTEXT_SQL, _context_params(ctx))
            yield conn

    # ------------------------------------------------------------------ identity
    async def resolve_caller(self, auth_user_id: uuid.UUID, email: str, request_id: uuid.UUID | None = None,
                             ip: str | None = None) -> RequestContext | None:
        """Map a verified Supabase JWT to a RequestContext. Returns None when the
        user is unknown, disabled, or their college is suspended."""
        async with self.tx(None) as conn:
            cur = await conn.execute("select * from core.resolve_caller(%s, %s)", (auth_user_id, email))
            row = await cur.fetchone()
        if not row or row["status"] != "active" or row["institution_status"] == "suspended":
            return None
        roles = frozenset(AppRole(r) for r in (row["roles"] or "").split(",") if r)
        return RequestContext(row["institution_id"], row["user_id"], roles, request_id, ip)

    async def resolve_user(self, user_id: uuid.UUID, request_id: uuid.UUID | None = None,
                           ip: str | None = None) -> RequestContext | None:
        """Dev/CLI sign-in by app_user id (only reachable when DEV_AUTH is on)."""
        async with self.tx(None) as conn:
            row = await fetch_one(conn, "select * from core.resolve_user(%s)", (user_id,))
        if not row or row["status"] != "active" or row["institution_status"] == "suspended":
            return None
        roles = frozenset(AppRole(r) for r in (row["roles"] or "").split(",") if r)
        return RequestContext(row["institution_id"], row["user_id"], roles, request_id, ip)

    # ------------------------------------------------------------------ jobs
    async def enqueue(self, ctx: RequestContext, job_type: str, payload: dict, idempotency_key: str, *,
                      priority: int = 100, max_attempts: int = 3) -> uuid.UUID | None:
        """Enqueue in the caller's transaction scope; returns None if the key already exists."""
        async with self.tx(ctx) as conn:
            cur = await conn.execute(
                "select platform.enqueue_job(%s, %s, %s, %s::smallint, %s::smallint) as id",
                (job_type, jsonb(payload), idempotency_key, priority, max_attempts),
            )
            return (await cur.fetchone())["id"]

    async def claim_jobs(self, worker_id: str, types: Iterable[str] | None, limit: int) -> list[dict]:
        async with self.tx(None, pool="worker") as conn:
            cur = await conn.execute("select * from platform.claim_jobs(%s, %s, %s)",
                                     (worker_id, list(types) if types else None, limit))
            return await cur.fetchall()

    async def finish_job(self, job_id: uuid.UUID, worker_id: str, ok: bool, error: str | None = None,
                         retryable: bool = True) -> str:
        async with self.tx(None, pool="worker") as conn:
            cur = await conn.execute("select platform.finish_job(%s, %s, %s, %s, %s) as status",
                                     (job_id, worker_id, ok, error, retryable))
            return (await cur.fetchone())["status"]

    async def heartbeat(self, job_id: uuid.UUID, worker_id: str) -> bool:
        async with self.tx(None, pool="worker") as conn:
            cur = await conn.execute("select platform.heartbeat_job(%s, %s) as ok", (job_id, worker_id))
            row = await cur.fetchone()
            return bool(row and row["ok"])


# ---------------------------------------------------------------------- query helpers
async def fetch_all(conn: AsyncConnection, sql: str, params: Any = None) -> list[dict[str, Any]]:
    cur = await conn.execute(sql, params)
    return await cur.fetchall()


async def fetch_one(conn: AsyncConnection, sql: str, params: Any = None) -> dict[str, Any] | None:
    cur = await conn.execute(sql, params)
    return await cur.fetchone()


async def fetch_val(conn: AsyncConnection, sql: str, params: Any = None) -> Any:
    row = await fetch_one(conn, sql, params)
    return None if row is None else next(iter(row.values()))


async def execute(conn: AsyncConnection, sql: str, params: Any = None) -> int:
    cur = await conn.execute(sql, params)
    return cur.rowcount


async def enqueue_job(conn: AsyncConnection, job_type: str, payload: dict, key: str, *,
                      priority: int = 100, max_attempts: int = 3) -> uuid.UUID | None:
    """Enqueue inside the caller's transaction (commits with the business write)."""
    return await fetch_val(
        conn, "select platform.enqueue_job(%s, %s, %s, %s::smallint, %s::smallint)",
        (job_type, Jsonb(_jsonable(payload)), key, priority, max_attempts))


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def jsonb(v: Any) -> Jsonb:
    return Jsonb(_jsonable(v))
