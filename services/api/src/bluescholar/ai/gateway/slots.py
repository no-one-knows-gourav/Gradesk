"""Per-college in-flight call limit (default 8), counted in Postgres so every
worker process shares it: slot i of college c = advisory lock (hash(c), i).
Each held slot keeps one autocommit connection from a small dedicated pool."""

from __future__ import annotations

import asyncio
import random
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg_pool import AsyncConnectionPool

from bluescholar.config import get_settings

_pool: AsyncConnectionPool | None = None


async def _get_pool() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        s = get_settings()
        _pool = AsyncConnectionPool(s.worker_dsn, min_size=0, max_size=s.llm_max_in_flight * 2 + 2,
                                    kwargs={"autocommit": True, "prepare_threshold": None}, open=False,
                                    name="llm_slots")
        await _pool.open()
    return _pool


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


@asynccontextmanager
async def slot(institution_id: uuid.UUID, limit: int | None = None, timeout: float = 600) -> AsyncIterator[int]:
    limit = limit or get_settings().llm_max_in_flight
    pool = await _get_pool()
    key = f"llm:{institution_id}"
    deadline = asyncio.get_running_loop().time() + timeout
    async with pool.connection() as conn:
        while True:
            for i in random.sample(range(limit), limit):
                cur = await conn.execute("select pg_try_advisory_lock(hashtext(%s), %s)", (key, i))
                if (await cur.fetchone())[0]:
                    try:
                        yield i
                    finally:
                        await conn.execute("select pg_advisory_unlock(hashtext(%s), %s)", (key, i))
                    return
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError("no free LLM slot")
            await asyncio.sleep(0.2 + random.random() * 0.3)
