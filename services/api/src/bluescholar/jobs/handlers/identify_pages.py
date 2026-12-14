"""Job `identify_pages`."""

from bluescholar.intake.pipeline import identify_pages
from bluescholar.jobs.registry import job


@job("identify_pages")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await identify_pages(db, job_row)
