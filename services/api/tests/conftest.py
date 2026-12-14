"""Shared fixtures. Integration tests need a migrated + seeded database whose
DSNs are in the environment (see services/api/README.md); they are skipped otherwise."""

from __future__ import annotations

import os

import pytest

SEED = {
    "admin": "00000000-0000-7000-8000-00000000a001",
    "hod": "00000000-0000-7000-8000-00000000a002",
    "faculty": "00000000-0000-7000-8000-00000000a003",
    "examcell": "00000000-0000-7000-8000-00000000a004",
    "unassigned": "00000000-0000-7000-8000-00000000a005",
    "admin_b": "00000000-0000-7000-8000-00000000b001",
}
OFFERING_A = "00000000-0000-7000-8000-0000000000ab"


def has_db() -> bool:
    return bool(os.environ.get("DATABASE_URL_API")) and os.environ.get("BS_INTEGRATION") == "1"


@pytest.fixture
async def client():
    if not has_db():
        pytest.skip("set BS_INTEGRATION=1 and DATABASE_URL_* to run integration tests")
    import httpx

    from bluescholar.config import reset_settings
    from bluescholar.main import create_app

    reset_settings(dev_auth=True, llm_fake=True)
    app = create_app(run_jobs=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            c.app = app
            yield c


def as_(who: str) -> dict:
    return {"X-Dev-User": SEED[who]}
