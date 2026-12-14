"""Exports (step 19): marks sheet, CO / PO attainment and program summary as
xlsx or pdf. Built by the `build_export` job from published final marks and the
current attainment snapshot, read through the bs_reporting pool."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime, timedelta

from openpyxl import Workbook, load_workbook

from bluescholar.core.db import Conn, Database, RequestContext, enqueue_job, fetch_all, fetch_one, jsonb
from bluescholar.core.errors import not_found, unprocessable
from bluescholar.core.storage import EXPORT_TTL, signed_url, store_blob, read_blob
from bluescholar.domain.attainment import service as attainment
from bluescholar.reports.pdf import table_pdf

KINDS = {"marks_sheet", "co_attainment", "po_attainment", "program_summary"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def request(conn: Conn, ctx: RequestContext, kind: str, fmt: str, scope: dict) -> dict:
    if kind not in KINDS or fmt not in ("xlsx", "pdf"):
        raise unprocessable("unknown export kind or format")
    if kind == "program_summary" and not scope.get("program_id"):
        raise unprocessable("program_summary needs scope.program_id")
    if kind != "program_summary" and not scope.get("offering_id"):
        raise unprocessable(f"{kind} needs scope.offering_id")
    if kind == "marks_sheet" and not scope.get("exam_id"):
        raise unprocessable("marks_sheet needs scope.exam_id")
    row = await fetch_one(conn, """insert into platform.export_file (institution_id, kind, format, scope, offering_id)
                                   values (%s, %s, %s, %s, %s) returning *""",
                          (ctx.institution_id, kind, fmt, jsonb(scope), scope.get("offering_id")))
    await enqueue_job(conn, "build_export", {"export_id": row["id"]}, f"build_export:{row['id']}")
    return row


async def get(conn: Conn, export_id: uuid.UUID) -> dict:
    row = await fetch_one(conn, "select * from platform.export_file where id = %s", (export_id,))
    if row is None:
        raise not_found("export")
    out = dict(row)
    out["url"] = (await signed_url(conn, row["blob_id"], EXPORT_TTL)
                  if row["status"] == "ready" and row["blob_id"] else None)
    return out


# --------------------------------------------------------------------------- builders
async def _marks_sheet(conn: Conn, scope: dict) -> tuple[str, list[str], list[str], list[list], dict]:
    exam = await fetch_one(conn, """select e.*, c.code as course_code, c.name as course_name from assessment.exam e
                                     join academic.offering o on o.id = e.offering_id join academic.course c on c.id = o.course_id
                                    where e.id = %s""", (scope["exam_id"],))
    if exam is None:
        raise not_found("exam")
    qs = await fetch_all(conn, "select id, label from assessment.question where exam_id = %s and is_leaf order by sort_order, label",
                         (exam["id"],))
    rows = await fetch_all(conn, """
        select st.roll_no, st.full_name, s.is_absent, a.question_id, f.marks
          from intake.script s join academic.student st on st.id = s.student_id
          left join intake.answer a on a.script_id = s.id
          left join grading.final_mark f on f.answer_id = a.id
         where s.exam_id = %s order by st.roll_no""", (exam["id"],))
    by_student: dict[str, dict] = {}
    for r in rows:
        d = by_student.setdefault(r["roll_no"], {"name": r["full_name"], "absent": r["is_absent"], "m": {}})
        if r["question_id"]:
            d["m"][str(r["question_id"])] = r["marks"]
    cols = ["Roll no", "Name"] + [q["label"] for q in qs] + ["Total"]
    table = []
    for roll, d in by_student.items():
        if d["absent"]:
            table.append([roll, d["name"]] + ["AB"] * len(qs) + ["AB"])
            continue
        vals = [d["m"].get(str(q["id"])) for q in qs]
        table.append([roll, d["name"]] + [float(v) if v is not None else "" for v in vals]
                     + [float(sum(v for v in vals if v is not None))])
    title = f"Marks sheet: {exam['course_code']} {exam['course_name']} / {exam['name']}"
    return title, [f"Max marks {exam['max_marks']}", f"State: {exam['state']}"], cols, table, {"exam": exam}


async def _co(conn: Conn, scope: dict):
    a = await attainment.get_attainment(conn, uuid.UUID(str(scope["offering_id"])))
    cols = ["CO", "Direct", "Indirect", "Final", "Below target", "Action taken"]
    rows = [[c["code"], float(c["direct"]), "" if c["indirect"] is None else float(c["indirect"]), float(c["final"]),
             "yes" if c["below_target"] else "", c["action_text"] or ""] for c in a["cos"]]
    snap = a["snapshot"]
    return "CO attainment", [f"Snapshot {snap['id']} ({snap['created_at']:%Y-%m-%d})" if snap else "No snapshot"], cols, rows, \
        {"snapshot_id": snap["id"] if snap else None}


async def _po(conn: Conn, scope: dict):
    a = await attainment.get_attainment(conn, uuid.UUID(str(scope["offering_id"])))
    cols = ["Outcome", "Kind", "Value", "Contributing COs"]
    rows = [[p["code"], p["kind"], float(p["value"]), p["contributing_cos"]] for p in a["pos"]]
    snap = a["snapshot"]
    return "PO / PSO attainment", [], cols, rows, {"snapshot_id": snap["id"] if snap else None}


async def _program(conn: Conn, scope: dict):
    rows = await attainment.program_summary(conn, uuid.UUID(str(scope["program_id"])))
    return ("Program outcome summary", [], ["Outcome", "Kind", "Mean value", "Courses"],
            [[r["code"], r["kind"], float(r["value"]), r["courses"]] for r in rows], {})


BUILDERS = {"marks_sheet": _marks_sheet, "co_attainment": _co, "po_attainment": _po, "program_summary": _program}


def to_xlsx(title: str, header: list[str], cols: list[str], rows: list[list], template: bytes | None = None) -> bytes:
    if template:
        # College template: fill the first sheet below its existing content, keeping its header block.
        wb = load_workbook(io.BytesIO(template))
        ws = wb.worksheets[0]
        start = ws.max_row + 1
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Export"
        ws.append([title])
        for h in header:
            ws.append([h])
        ws.append([])
        start = ws.max_row + 1
    for i, c in enumerate(cols, 1):
        ws.cell(start, i, c)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def build_export(db: Database, job: dict) -> None:
    inst = job["institution_id"]
    export_id = uuid.UUID(str(job["payload"]["export_id"]))
    async with db.tx(RequestContext.reporting(inst), pool="reporting") as conn:
        ex = await fetch_one(conn, "select * from platform.export_file where id = %s", (export_id,))
        if ex is None or ex["status"] != "queued":
            return
        inst_name = (await fetch_one(conn, "select name from core.institution where id = %s", (inst,)) or {}).get("name", "")
        title, header, cols, rows, meta = await BUILDERS[ex["kind"]](conn, ex["scope"])
        template = None
        if ex["format"] == "xlsx" and ex["scope"].get("template_profile_id"):
            prof = await fetch_one(conn, "select * from academic.import_profile where id = %s",
                                   (ex["scope"]["template_profile_id"],))
            if prof and (prof.get("mapping") or {}).get("template_blob_id"):
                template = await read_blob(conn, prof["mapping"]["template_blob_id"])
    header = [inst_name, *header]
    if ex["format"] == "xlsx":
        data, ct, ext = to_xlsx(title, header, cols, rows, template), XLSX, ".xlsx"
    else:
        data, ct, ext = table_pdf(title, header, cols, [[str(v) for v in r] for r in rows],
                                  ["Faculty: ____________________", "HoD: ____________________"]), "application/pdf", ".pdf"
    async with db.tx(RequestContext.system(inst), pool="worker") as conn:
        blob = await store_blob(conn, inst, "export_file", data, ct, ext, contains_pii=ex["kind"] == "marks_sheet")
        await conn.execute("""update platform.export_file set status = 'ready', blob_id = %s, snapshot_id = %s,
                                     expires_at = %s where id = %s""",
                           (blob, meta.get("snapshot_id"), datetime.now(UTC) + timedelta(hours=24), export_id))
