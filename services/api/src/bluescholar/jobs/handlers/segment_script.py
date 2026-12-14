"""Job `segment_script`."""

from bluescholar.intake.pipeline import segment_script
from bluescholar.jobs.registry import job


@job("segment_script")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await segment_script(db, job_row)
