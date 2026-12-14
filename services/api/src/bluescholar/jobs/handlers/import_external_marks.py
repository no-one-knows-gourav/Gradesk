"""Job `import_external_marks`."""

from bluescholar.domain.imports.service import parse
from bluescholar.jobs.registry import job


@job("import_external_marks")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await parse(db, job_row)
