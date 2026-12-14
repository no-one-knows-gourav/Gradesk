"""FastAPI app: mounts /v1 routers and starts the in-process job runner."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from bluescholar.api.v1.router import router as v1
from bluescholar.config import Settings, get_settings
from bluescholar.core import errors
from bluescholar.core import logging as app_logging
from bluescholar.core.db import Database
from bluescholar.core.idempotency import IdempotencyMiddleware

log = logging.getLogger(__name__)


def make_db(settings: Settings) -> Database:
    return Database(settings.database_url_api, settings.worker_dsn, settings.reporting_dsn,
                    api_max=settings.db_pool_max, worker_max=max(4, settings.job_concurrency + 2))


def create_app(settings: Settings | None = None, *, run_jobs: bool | None = None) -> FastAPI:
    settings = settings or get_settings()
    run_jobs = settings.run_jobs_in_api if run_jobs is None else run_jobs

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        import bluescholar.jobs.handlers  # noqa: F401  (registers handlers)
        from bluescholar.ai.gateway import slots
        from bluescholar.jobs.runner import JobRunner

        db = make_db(settings)
        await db.open()
        app.state.db = db
        runner_task = None
        if run_jobs:
            runner = JobRunner(db, concurrency=settings.job_concurrency)
            app.state.runner = runner
            runner_task = asyncio.create_task(runner.run())
        try:
            yield
        finally:
            if runner_task:
                app.state.runner.stop()
                await runner_task
            await slots.close()
            await db.close()

    app = FastAPI(title="BlueScholar API", version="1.0.0", lifespan=lifespan,
                  openapi_url="/v1/openapi.json", docs_url="/v1/docs", redoc_url=None)
    app.add_middleware(IdempotencyMiddleware)
    app.add_middleware(app_logging.RequestIdMiddleware)
    errors.install(app)
    app.include_router(v1)

    @app.get("/healthz", tags=["health"])
    async def health() -> dict:
        async with app.state.db.tx(None) as conn:
            await conn.execute("select 1")
        return {"ok": True, "llm_fake": settings.llm_fake, "jobs_in_process": run_jobs}

    return app


def app_factory() -> FastAPI:
    app_logging.configure(json_logs=get_settings().env == "prod")
    return create_app()
