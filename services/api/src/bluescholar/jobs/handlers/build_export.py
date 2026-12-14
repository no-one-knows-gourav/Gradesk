"""Job `build_export`."""

from bluescholar.domain.exports.service import build_export
from bluescholar.jobs.registry import job


@job("build_export")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await build_export(db, job_row)
