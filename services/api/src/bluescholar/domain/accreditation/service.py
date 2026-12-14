"""Module 1: accreditation setup by import (upload -> map -> preview -> commit).

Mapping shape (also saved as an import_profile and produced by the LLM
mapping_suggest graph from headers only):
    {"sheets": [{"sheet": "COs", "role": "cos", "columns": {"course_code": "Course", "code": "CO", ...}}]}
Roles: outcomes, courses, cos, matrix. The matrix sheet has course_code, co_code
and one column per PO/PSO code holding blank, '-', 1, 2 or 3.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter

from bluescholar.core.db import Conn, fetch_all, fetch_one, fetch_val
from bluescholar.domain.imports.tabular import Sheet, match_columns, norm

ROLE_FIELDS = {
    "outcomes": ["code", "kind", "statement"],
    "courses": ["code", "name", "semester", "credits", "course_type"],
    "cos": ["course_code", "co_code", "statement", "bloom_level"],
    "matrix": ["course_code", "co_code"],
}
PO_RE = re.compile(r"^(PO|PSO)\s*-?\s*(\d+)$", re.I)
CO_RE = re.compile(r"^(CO\s*\d+|[A-Z]{1,4}\d{2,4}\.\d+)$", re.I)


def po_code(header: str) -> str | None:
    m = PO_RE.match(header.strip())
    return f"{m.group(1).upper()}{int(m.group(2))}" if m else None


def detect(sheets: list[Sheet]) -> dict:
    """Score each sheet on header patterns (PO1, PSO1, CO codes, cells with -,1,2,3)."""
    out = []
    for s in sheets:
        heads = [norm(h) for h in s.headers]
        po_cols = [h for h in s.headers if po_code(h)]
        scores = Counter()
        if len(po_cols) >= 2:
            scores["matrix"] += 3 + len(po_cols)
            cells = [r[h] for r in s.rows[:30] for h in po_cols]
            if cells and all(c in ("", "-", "1", "2", "3") for c in cells):
                scores["matrix"] += 3
        if any(h in ("co", "co_code", "co_no") for h in heads):
            scores["cos"] += 3
        if any(CO_RE.match(r.get(s.headers[0], "")) for r in s.rows[:10]):
            scores["cos"] += 1
        if "statement" in heads or "description" in heads:
            scores["outcomes"] += 1
            scores["cos"] += 1
        if any(po_code(r.get(h, "")) for r in s.rows[:10] for h in s.headers[:1]):
            scores["outcomes"] += 3
        if "semester" in heads or "sem" in heads or "credits" in heads:
            scores["courses"] += 3
        if scores.get("matrix", 0) >= 5:
            role = "matrix"
        elif scores:
            role = scores.most_common(1)[0][0]
        else:
            role = "ignore"
        cols = match_columns(s.headers, ROLE_FIELDS.get(role, []))
        if role == "cos" and "code" not in cols and "co_code" in cols:
            pass
        out.append({"sheet": s.name, "role": role, "header_row": s.header_row, "columns": cols})
    return {"sheets": out}


def missing_roles(mapping: dict) -> list[str]:
    have = {m["role"] for m in mapping["sheets"]}
    return [r for r in ("outcomes", "courses", "cos", "matrix") if r not in have]


def normalise(sheets: list[Sheet], mapping: dict) -> tuple[dict, list[dict]]:
    """Apply the mapping. Returns (data, errors). Row numbers are spreadsheet rows."""
    by_name = {s.name: s for s in sheets}
    data: dict[str, list] = {"outcomes": [], "courses": [], "cos": [], "matrix": []}
    errors: list[dict] = []
    for m in mapping["sheets"]:
        s = by_name.get(m["sheet"])
        if s is None or m["role"] not in data:
            continue
        cols = m.get("columns", {})
        for i, r in enumerate(s.rows, start=s.header_row + 1):
            get = lambda f: r.get(cols.get(f, ""), "").strip()  # noqa: E731
            where = {"sheet": s.name, "row": i}
            if m["role"] == "outcomes":
                code = po_code(get("code")) or get("code").upper()
                if not code:
                    continue
                kind = (get("kind") or ("pso" if code.startswith("PSO") else "po")).lower()
                data["outcomes"].append({"code": code, "kind": "pso" if "pso" in kind else "po",
                                         "statement": get("statement"), **where})
            elif m["role"] == "courses":
                if not get("code"):
                    continue
                sem = get("semester")
                data["courses"].append({"code": get("code").upper(), "name": get("name") or get("code"),
                                        "semester": int(sem) if sem.isdigit() else None,
                                        "credits": get("credits") or None,
                                        "course_type": (get("course_type") or "theory").lower(), **where})
            elif m["role"] == "cos":
                code = get("co_code") or get("code")
                if not code:
                    continue
                bl = get("bloom_level").upper().lstrip("L")
                data["cos"].append({"course_code": get("course_code").upper(), "code": code.upper().replace(" ", ""),
                                    "statement": get("statement"), "bloom_level": int(bl) if bl.isdigit() else None,
                                    **where})
            else:
                course, co = get("course_code").upper(), (get("co_code") or "").upper().replace(" ", "")
                if not co:
                    continue
                for h in s.headers:
                    pc = po_code(h)
                    if not pc:
                        continue
                    v = (r.get(h) or "").strip()
                    if v in ("", "-"):
                        continue
                    if v not in ("1", "2", "3"):
                        errors.append({**where, "error": f"matrix value '{v}' for {co}/{pc} must be blank, -, 1, 2 or 3"})
                        continue
                    data["matrix"].append({"course_code": course, "co_code": co, "outcome_code": pc,
                                           "strength": int(v), **where})
    return data, errors


def validate(data: dict) -> tuple[list[dict], list[dict]]:
    errors, warnings = [], []
    for key, label in (("outcomes", "code"), ("courses", "code")):
        dup = [c for c, n in Counter(x[label] for x in data[key]).items() if n > 1]
        errors += [{"error": f"duplicate {key[:-1]} code {d}"} for d in dup]
    dup_cos = [c for c, n in Counter((x["course_code"], x["code"]) for x in data["cos"]).items() if n > 1]
    errors += [{"error": f"duplicate CO {c[1]} in course {c[0]}"} for c in dup_cos]
    errors += [{"sheet": c["sheet"], "row": c["row"], "error": f"CO {c['code']} has no statement"}
               for c in data["cos"] if not c["statement"]]
    courses = {c["code"] for c in data["courses"]}
    errors += [{"sheet": c["sheet"], "row": c["row"], "error": f"CO {c['code']} refers to unknown course {c['course_code']}"}
               for c in data["cos"] if courses and c["course_code"] not in courses]
    mapped_cos = {(m["course_code"], m["co_code"]) for m in data["matrix"]}
    mapped_pos = {m["outcome_code"] for m in data["matrix"]}
    warnings += [{"warning": f"CO {c['code']} ({c['course_code']}) is mapped to no PO"}
                 for c in data["cos"] if (c["course_code"], c["code"]) not in mapped_cos]
    warnings += [{"warning": f"{o['code']} has no CO mapped to it"} for o in data["outcomes"]
                 if o["code"] not in mapped_pos]
    known_po = {o["code"] for o in data["outcomes"]}
    errors += [{"sheet": m["sheet"], "row": m["row"], "error": f"matrix column {m['outcome_code']} is not a defined PO/PSO"}
               for m in data["matrix"] if known_po and m["outcome_code"] not in known_po]
    return errors, warnings


async def preview(conn: Conn, program_id: uuid.UUID, data: dict) -> dict:
    existing_o = {r["code"] for r in await fetch_all(conn, "select code from academic.outcome where program_id = %s",
                                                     (program_id,))}
    existing_c = {r["code"].upper() for r in await fetch_all(
        conn, "select code::text from academic.course where program_id = %s", (program_id,))}
    errors, warnings = validate(data)
    return {
        "program_id": str(program_id),
        "outcomes": {"create": sorted({o["code"] for o in data["outcomes"]} - existing_o),
                     "update": sorted({o["code"] for o in data["outcomes"]} & existing_o)},
        "courses": {"create": sorted({c["code"] for c in data["courses"]} - existing_c),
                    "update": sorted({c["code"] for c in data["courses"]} & existing_c)},
        "cos": len(data["cos"]),
        "matrix_cells": len(data["matrix"]),
        "errors": errors,
        "warnings": warnings,
        "data": data,
    }


async def commit(conn: Conn, institution_id: uuid.UUID, program_id: uuid.UUID, data: dict,
                 import_job_id: uuid.UUID, activate_matrix: bool = False) -> dict:
    """One transaction: upsert on (program, code); a new draft matrix version gets the cells."""
    for o in data["outcomes"]:
        await conn.execute(
            """insert into academic.outcome (institution_id, program_id, kind, code, statement, sort_order)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (program_id, code) do update set statement = excluded.statement, kind = excluded.kind,
                 archived_at = null""",
            (institution_id, program_id, o["kind"], o["code"], o["statement"] or o["code"],
             int(re.sub(r"\D", "", o["code"]) or 0) + (100 if o["kind"] == "pso" else 0)))
    for c in data["courses"]:
        await conn.execute(
            """insert into academic.course (institution_id, program_id, code, name, semester, credits, course_type)
               values (%s, %s, %s, %s, %s, %s, %s)
               on conflict (program_id, code) do update set name = excluded.name, semester = excluded.semester,
                 credits = excluded.credits, archived_at = null""",
            (institution_id, program_id, c["code"], c["name"], c["semester"], c["credits"],
             c["course_type"] if c["course_type"] in ("theory", "lab", "project") else "theory"))
    course_ids = {r["code"].upper(): r["id"] for r in await fetch_all(
        conn, "select id, code::text from academic.course where program_id = %s", (program_id,))}
    for i, co in enumerate(data["cos"]):
        cid = course_ids.get(co["course_code"])
        if cid is None:
            continue
        await conn.execute(
            """insert into academic.course_outcome (institution_id, course_id, code, statement, bloom_level, sort_order)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (course_id, code) do update set statement = excluded.statement,
                 bloom_level = excluded.bloom_level, archived_at = null""",
            (institution_id, cid, co["code"], co["statement"], co["bloom_level"], i))

    version_id = None
    if data["matrix"]:
        version_no = await fetch_val(conn, "select coalesce(max(version_no), 0) + 1 from academic.matrix_version "
                                           "where program_id = %s", (program_id,))
        version_id = await fetch_val(
            conn, """insert into academic.matrix_version (institution_id, program_id, version_no, source_import_id)
                     values (%s, %s, %s, %s) returning id""", (institution_id, program_id, version_no, import_job_id))
        cos = {(r["course_code"], r["code"]): r["id"] for r in await fetch_all(
            conn, """select co.id, c.code::text as course_code, co.code from academic.course_outcome co
                     join academic.course c on c.id = co.course_id where c.program_id = %s""", (program_id,))}
        outs = {r["code"]: r["id"] for r in await fetch_all(
            conn, "select id, code from academic.outcome where program_id = %s", (program_id,))}
        for m in data["matrix"]:
            co_id = cos.get((m["course_code"], m["co_code"]))
            if co_id is None and len({k[0] for k in cos}) == 1:
                co_id = next((v for k, v in cos.items() if k[1] == m["co_code"]), None)
            if co_id and m["outcome_code"] in outs:
                await conn.execute(
                    """insert into academic.co_po_map (institution_id, matrix_version_id, course_outcome_id, outcome_id, strength)
                       values (%s, %s, %s, %s, %s) on conflict do nothing""",
                    (institution_id, version_id, co_id, outs[m["outcome_code"]], m["strength"]))
        if activate_matrix:
            await conn.execute("select academic.activate_matrix_version(%s)", (version_id,))
    return {"matrix_version_id": str(version_id) if version_id else None}


async def matrix(conn: Conn, program_id: uuid.UUID, version_no: int | None) -> dict:
    mv = await fetch_one(conn, """select * from academic.matrix_version where program_id = %s
                                   and (version_no = %s or (%s::int is null and status = 'active'))
                                   order by version_no desc limit 1""", (program_id, version_no, version_no))
    if mv is None:
        return {"version": None, "cells": []}
    cells = await fetch_all(conn, """select c.code::text as course_code, co.code as co_code, o.code as outcome_code, m.strength
                                      from academic.co_po_map m
                                      join academic.course_outcome co on co.id = m.course_outcome_id
                                      join academic.course c on c.id = co.course_id
                                      join academic.outcome o on o.id = m.outcome_id
                                     where m.matrix_version_id = %s order by 1, 2, 3""", (mv["id"],))
    return {"version": {"id": mv["id"], "version_no": mv["version_no"], "status": mv["status"]}, "cells": cells}
