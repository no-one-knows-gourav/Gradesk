"""Job `generate_booklets` (step 05): one signed cover QR per enrolled student,
then a single print-ready PDF. Names are printed for the invigilator; they
never reach an LLM (the cover page is excluded from every model call)."""

from __future__ import annotations

import uuid

from bluescholar.config import get_settings
from bluescholar.core import vault
from bluescholar.core.db import Database, RequestContext, fetch_all, fetch_one
from bluescholar.core.storage import get_storage, register_blob
from bluescholar.domain.exams import service as exams
from bluescholar.intake.pipeline import question_layout
from bluescholar.jobs.registry import job
from bluescholar.reports import booklet


@job("generate_booklets")
async def handle(job_row: dict, db: Database) -> None:
    inst = job_row["institution_id"]
    exam_id = uuid.UUID(str(job_row["payload"]["exam_id"]))
    ctx = RequestContext.system(inst)
    async with db.tx(ctx, pool="worker") as conn:
        exam = dict(await exams.get_exam(conn, exam_id))
        exam["institution_name"] = (await fetch_one(conn, "select name from core.institution where id = %s", (inst,)))["name"]
        students = await fetch_all(conn, """select s.id, s.roll_no::text as roll_no, s.full_name
                                              from academic.enrolment e join academic.student s on s.id = e.student_id
                                             where e.offering_id = %s and e.status = 'enrolled' order by s.roll_no""",
                                   (exam["offering_id"],))
        tokens = {}
        for st in students:
            tok = vault.cover_token(exam_id, st["id"])
            await conn.execute("""insert into assessment.cover_sheet (institution_id, exam_id, student_id, qr_token)
                                  values (%s, %s, %s, %s) on conflict do nothing""",
                               (inst, exam_id, st["id"], tok))
            tokens[str(st["id"])] = (await fetch_one(
                conn, "select qr_token from assessment.cover_sheet where exam_id = %s and student_id = %s",
                (exam_id, st["id"])))["qr_token"]
        labels, _ = await question_layout(conn, exam_id)
    pdf = booklet.render(exam, students, labels, get_settings().booklet_pages, tokens,
                         lambda n: vault.page_token(exam_id, n))
    key = f"{inst}/booklet_pdf/{exam_id}-{uuid.uuid4()}.pdf"
    await get_storage().put(key, pdf, "application/pdf")
    async with db.tx(ctx, pool="worker") as conn:
        await register_blob(conn, inst, "booklet_pdf", key, "application/pdf", len(pdf), contains_pii=True)
