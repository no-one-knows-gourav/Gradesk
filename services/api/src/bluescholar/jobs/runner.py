"""In-process job runner (free tier: same container as the API).

Loop: claim up to N queued jobs with ``platform.claim_jobs`` (FOR UPDATE SKIP
LOCKED), run each handler concurrently with a lease heartbeat, then
``platform.finish_job`` (retry with backoff + jitter, or fail). A periodic
maintenance tick reaps expired leases and runs the purge/retention functions
in case pg_cron is not enabled. After the paid upgrade the same module runs as
separate intake / grading / export services by passing ``types``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from collections.abc import Iterable

from bluescholar.core.db import Database
from bluescholar.jobs.registry import PermanentJobError, handler_for, registered_types

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 60
MAINTENANCE_SECONDS = 300


class JobRunner:
    def __init__(self, db: Database, *, concurrency: int = 8, types: Iterable[str] | None = None,
                 poll_seconds: float = 1.0) -> None:
        self.db = db
        self.concurrency = concurrency
        self.types = list(types) if types else None
        self.poll_seconds = poll_seconds
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._sem = asyncio.Semaphore(concurrency)
        self._stop = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()

    async def run(self) -> None:
        log.info("job runner %s started; types=%s", self.worker_id, self.types or registered_types())
        last_maintenance = 0.0
        while not self._stop.is_set():
            if time.monotonic() - last_maintenance > MAINTENANCE_SECONDS:
                await self._maintenance()
                last_maintenance = time.monotonic()

            free = self.concurrency - len(self._tasks)
            jobs = await self.db.claim_jobs(self.worker_id, self.types or registered_types(), free) if free else []
            for job in jobs:
                task = asyncio.create_task(self._execute(job))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            if not jobs:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_seconds)
                except TimeoutError:
                    pass

        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        log.info("job runner %s stopped", self.worker_id)

    async def drain(self, *, idle_rounds: int = 2, timeout: float = 600) -> int:
        """Run claimed jobs inline until the queue stays empty (CLI / demo / tests).
        Returns the number of jobs executed."""
        done, idle, start = 0, 0, time.monotonic()
        await self._maintenance()
        while idle < idle_rounds and time.monotonic() - start < timeout:
            jobs = await self.db.claim_jobs(self.worker_id, self.types or registered_types(), self.concurrency)
            if not jobs:
                idle += 1
                await asyncio.sleep(0.2)
                continue
            idle = 0
            await asyncio.gather(*(self._execute(j) for j in jobs))
            done += len(jobs)
        return done

    def stop(self) -> None:
        self._stop.set()

    async def _execute(self, job: dict) -> None:
        handler = handler_for(job["type"])
        if handler is None:
            await self.db.finish_job(job["id"], self.worker_id, False, f"no handler for {job['type']}", False)
            return

        heartbeat = asyncio.create_task(self._heartbeat(job["id"]))
        try:
            async with self._sem:
                await handler(job, self.db)
        except PermanentJobError as exc:
            await self.db.finish_job(job["id"], self.worker_id, False, str(exc), retryable=False)
            log.warning("job %s %s failed permanently: %s", job["type"], job["id"], exc)
        except Exception as exc:  # noqa: BLE001 - every other error is retryable
            status = await self.db.finish_job(job["id"], self.worker_id, False, f"{type(exc).__name__}: {exc}")
            log.exception("job %s %s failed (%s)", job["type"], job["id"], status)
        else:
            await self.db.finish_job(job["id"], self.worker_id, True)
        finally:
            heartbeat.cancel()

    async def _heartbeat(self, job_id) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            if not await self.db.heartbeat(job_id, self.worker_id):
                log.warning("lost lease on job %s", job_id)
                return

    async def _maintenance(self) -> None:
        try:
            async with self.db.tx(None, pool="worker") as conn:
                await conn.execute("select platform.reap_stale_jobs()")
                await conn.execute("select platform.purge_idempotency_keys()")
                await conn.execute("select platform.maintain_partitions()")
        except Exception:  # noqa: BLE001
            log.exception("maintenance tick failed")
