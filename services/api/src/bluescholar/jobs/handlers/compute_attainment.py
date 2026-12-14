"""Job `compute_attainment`."""

from bluescholar.domain.attainment.service import compute_attainment
from bluescholar.jobs.registry import job


@job("compute_attainment")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await compute_attainment(db, job_row)
