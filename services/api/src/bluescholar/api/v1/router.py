"""All /v1 routes."""

from fastapi import APIRouter

from bluescholar.api.v1 import (
    accreditation, attainment, audit, booklets, calibration, events, exams, exports, files, final_marks, grading,
    imports, intake, jobs, review, roster, rubrics, settings, usage, users,
)

router = APIRouter(prefix="/v1")
for m in (users, accreditation, roster, imports, exams, rubrics, booklets, intake, grading, events, review,
          final_marks, calibration, attainment, exports, settings, usage, audit, jobs, files):
    router.include_router(m.router)
