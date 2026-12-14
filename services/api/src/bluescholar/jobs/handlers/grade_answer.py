"""Job `grade_answer`."""

from bluescholar.domain.grading.service import grade_answer
from bluescholar.jobs.registry import job


@job("grade_answer")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await grade_answer(db, job_row)
