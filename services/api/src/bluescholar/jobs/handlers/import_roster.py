"""Job `import_roster`."""

from bluescholar.domain.imports.service import parse
from bluescholar.jobs.registry import job


@job("import_roster")
async def handle(job_row: dict, db) -> None:  # noqa: ANN001
    await parse(db, job_row)
