"""Job `rasterize_batch`."""

from bluescholar.intake.pipeline import rasterize_batch
from bluescholar.jobs.registry import job


@job("rasterize_batch")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await rasterize_batch(db, job_row)
