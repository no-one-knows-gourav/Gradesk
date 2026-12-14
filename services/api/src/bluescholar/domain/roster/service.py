"""Module 2: roster import (students + enrolments) and step 15 external marks.

Accepted roster shapes:
  long: one row per enrolment   -> roll_no, name, course_code, section[, email]
  wide: one row per student     -> roll_no, name[, section, email], then one column per course code (Y/1/x = enrolled)
Students upsert on (institution, roll_no); enrolment changes show as a diff before commit.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from bluescholar.core.db import Conn, fetch_all, fetch_one
from bluescholar.domain.imports.tabular import Sheet, match_columns, norm

YES = {"y", "yes", "1", "x", "✓", "true"}


def normalise(sheet: Sheet, roll_pattern: str | None, known_courses: set[str]) -> tuple[list[dict], list[dict]]:
    cols = match_columns(sheet.headers, ["roll_no", "name", "course_code", "section", "email"])
    errors: list[dict] = []
    rows: list[dict] = []
    if "roll_no" not in cols or "name" not in cols:
        return [], [{"error": "need roll number and name columns", "headers": sheet.headers}]
    wide_courses = [h for h in sheet.headers if h.upper() in known_courses and h not in cols.values()]
    for i, r in enumerate(sheet.rows, start=sheet.header_row + 1):
        roll = r[cols["roll_no"]].strip().upper()
        if not roll:
            continue
        if roll_pattern and not re.fullmatch(roll_pattern, roll):
            errors.append({"row": i, "error": f"roll number {roll} does not match {roll_pattern}"})
            continue
        base = {"roll_no": roll, "name": r[cols["name"]].strip(), "row": i,
                "section": r.get(cols.get("section", ""), "").strip() or "A",
                "email": r.get(cols.get("email", ""), "").strip() or None}
        if "course_code" in cols:
            course = r[cols["course_code"]].strip().upper()
            if course not in known_courses:
                errors.append({"row": i, "error": f"unknown course code {course}"})
                continue
            rows.append({**base, "course_code": course})
        else:
            for h in wide_courses:
                if (r.get(h) or "").strip().lower() in YES:
                    rows.append({**base, "course_code": h.upper()})
    dupes = defaultdict(set)
    for r in rows:
        dupes[r["roll_no"]].add(r["name"])
    errors += [{"error": f"roll number {k} has different names: {sorted(v)}"} for k, v in dupes.items() if len(v) > 1]
    return rows, errors


async def preview(conn: Conn, program_id: uuid.UUID, term_id: uuid.UUID, rows: list[dict]) -> dict:
    existing = {r["roll_no"]: r for r in await fetch_all(
        conn, "select id, roll_no::text, full_name from academic.student")}
    offerings = {(r["code"], r["section"]): r["id"] for r in await fetch_all(
        conn, """select o.id, upper(c.code::text) as code, o.section from academic.offering o
                 join academic.course c on c.id = o.course_id where o.term_id = %s and c.program_id = %s""",
        (term_id, program_id))}
    current = defaultdict(set)
    for r in await fetch_all(conn, """select e.offering_id, s.roll_no::text from academic.enrolment e
                                       join academic.student s on s.id = e.student_id
                                       join academic.offering o on o.id = e.offering_id
                                      where o.term_id = %s and e.status = 'enrolled'""", (term_id,)):
        current[r["offering_id"]].add(r["roll_no"])
    wanted = defaultdict(set)
    missing_offerings = set()
    for r in rows:
        oid = offerings.get((r["course_code"], r["section"])) or offerings.get((r["course_code"], "A"))
        if oid is None:
            missing_offerings.add(f"{r['course_code']}-{r['section']}")
            continue
        wanted[oid].add(r["roll_no"])
    students = {r["roll_no"]: r for r in rows}
    return {
        "students": {"create": sorted(set(students) - set(existing)),
                     "update": sorted(k for k in students if k in existing and existing[k]["full_name"] != students[k]["name"])},
        "enrolments": {str(o): {"added": sorted(wanted[o] - current[o]), "removed": sorted(current[o] - wanted[o])}
                       for o in set(wanted) | set(current)},
        "offerings_to_create": sorted(missing_offerings),
        "data": {"rows": rows, "program_id": str(program_id), "term_id": str(term_id)},
    }


async def commit(conn: Conn, institution_id: uuid.UUID, data: dict, create_offerings: bool = True) -> dict:
    program_id, term_id = uuid.UUID(data["program_id"]), uuid.UUID(data["term_id"])
    rows = data["rows"]
    for r in {r["roll_no"]: r for r in rows}.values():
        await conn.execute(
            """insert into academic.student (institution_id, program_id, roll_no, full_name, email, section)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (institution_id, roll_no) do update set full_name = excluded.full_name,
                 email = coalesce(excluded.email, academic.student.email), section = excluded.section""",
            (institution_id, program_id, r["roll_no"], r["name"], r["email"], r["section"]))
    courses = {r["code"]: r["id"] for r in await fetch_all(
        conn, "select id, upper(code::text) as code from academic.course where program_id = %s", (program_id,))}
    ids = {r["roll_no"]: r["id"] for r in await fetch_all(conn, "select id, roll_no::text from academic.student")}
    offering_cache: dict[tuple[str, str], uuid.UUID] = {}
    created = 0
    wanted = defaultdict(set)
    for r in rows:
        key = (r["course_code"], r["section"])
        if key not in offering_cache:
            row = await fetch_one(conn, "select id from academic.offering where course_id = %s and term_id = %s and section = %s",
                                  (courses[r["course_code"]], term_id, r["section"]))
            if row is None and create_offerings:
                row = await fetch_one(conn, """insert into academic.offering (institution_id, course_id, term_id, section, status)
                                               values (%s, %s, %s, %s, 'running') returning id""",
                                      (institution_id, courses[r["course_code"]], term_id, r["section"]))
            if row is None:
                continue
            offering_cache[key] = row["id"]
        oid = offering_cache[key]
        wanted[oid].add(ids[r["roll_no"]])
        n = await conn.execute(
            """insert into academic.enrolment (institution_id, offering_id, student_id) values (%s, %s, %s)
               on conflict (offering_id, student_id) do update set status = 'enrolled'
               where academic.enrolment.status <> 'enrolled'""", (institution_id, oid, ids[r["roll_no"]]))
        created += n.rowcount
    dropped = 0
    for oid, students in wanted.items():
        cur = await conn.execute("""update academic.enrolment set status = 'dropped'
                                     where offering_id = %s and status = 'enrolled' and not (student_id = any(%s))""",
                                 (oid, list(students)))
        dropped += cur.rowcount
    return {"enrolments_added": created, "enrolments_dropped": dropped, "offerings": len(offering_cache)}


# ------------------------------------------------------------------ external marks (step 15)
def normalise_external(sheet: Sheet) -> tuple[list[dict], list[dict]]:
    cols = match_columns(sheet.headers, ["roll_no", "question", "marks"])
    errors, rows = [], []
    if "roll_no" not in cols:
        return [], [{"error": "need a roll number column"}]
    question_cols = [h for h in sheet.headers if h not in cols.values() and norm(h) not in ("name", "student_name")]
    for i, r in enumerate(sheet.rows, start=sheet.header_row + 1):
        roll = r[cols["roll_no"]].strip().upper()
        if not roll:
            continue
        pairs = ([(r.get(cols["question"], "").strip() or None, r.get(cols["marks"], ""))] if "question" in cols
                 else [(None if norm(h) in ("total", "marks") else h, r[h]) for h in question_cols]
                 if question_cols else [(None, r.get(cols.get("marks", ""), ""))])
        for label, value in pairs:
            value = (value or "").strip()
            if value in ("", "-"):
                continue
            if value.upper() in ("AB", "ABSENT"):
                rows.append({"roll_no": roll, "question": label, "absent": True, "row": i})
                continue
            try:
                rows.append({"roll_no": roll, "question": None if (label or "").upper() == "TOTAL" else label,
                             "marks": str(Decimal(value)), "row": i})
            except InvalidOperation:
                errors.append({"row": i, "error": f"marks '{value}' is not a number"})
    return rows, errors


async def preview_external(conn: Conn, exam_id: uuid.UUID, rows: list[dict]) -> dict:
    exam = await fetch_one(conn, "select id, offering_id, max_marks, kind from assessment.exam where id = %s", (exam_id,))
    enrolled = {r["roll_no"]: r["id"] for r in await fetch_all(
        conn, """select s.id, s.roll_no::text from academic.enrolment e join academic.student s on s.id = e.student_id
                  where e.offering_id = %s and e.status = 'enrolled'""", (exam["offering_id"],))}
    leaves = {r["label"]: r for r in await fetch_all(
        conn, "select id, label, max_marks from assessment.question where exam_id = %s and is_leaf", (exam_id,))}
    errors, ok = [], []
    for r in rows:
        if r["roll_no"] not in enrolled:
            errors.append({"row": r["row"], "error": f"{r['roll_no']} is not enrolled in this course"})
            continue
        if r.get("absent"):
            continue
        mx = exam["max_marks"]
        if r["question"]:
            q = leaves.get(r["question"])
            if q is None:
                errors.append({"row": r["row"], "error": f"unknown question {r['question']}"})
                continue
            mx = q["max_marks"]
        if Decimal(r["marks"]) > mx or Decimal(r["marks"]) < 0:
            errors.append({"row": r["row"], "error": f"marks {r['marks']} outside 0..{mx}"})
            continue
        ok.append({**r, "student_id": str(enrolled[r["roll_no"]]),
                   "question_id": str(leaves[r["question"]]["id"]) if r["question"] else None})
    return {"exam_id": str(exam_id), "rows": len(ok), "errors": errors,
            "missing_students": sorted(set(enrolled) - {r["roll_no"] for r in rows}), "data": {"rows": ok}}


async def commit_external(conn: Conn, institution_id: uuid.UUID, exam_id: uuid.UUID, data: dict,
                          import_job_id: uuid.UUID) -> dict:
    for r in data["rows"]:
        await conn.execute(
            """insert into grading.external_mark (institution_id, exam_id, student_id, question_id, marks, import_job_id)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (exam_id, student_id, question_id) do update set marks = excluded.marks,
                 import_job_id = excluded.import_job_id""",
            (institution_id, exam_id, r["student_id"], r["question_id"], r["marks"], import_job_id))
    return {"marks": len(data["rows"])}
