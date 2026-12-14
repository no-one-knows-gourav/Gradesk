"""Job `import_accreditation`."""

from bluescholar.domain.imports.service import parse
from bluescholar.jobs.registry import job


@job("import_accreditation")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await parse(db, job_row)
