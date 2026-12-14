"""Upload -> parse (job) -> preview -> commit, shared by every import kind.

The API stores the file and creates the import_job; the worker parses and
validates it into ``preview`` (planned creates/updates/errors); the API commits
in one transaction. Parameters (program, term, exam) travel in preview.params.
"""

from __future__ import annotations

import logging
import uuid

from bluescholar.core.db import Conn, Database, RequestContext, enqueue_job, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.errors import conflict, not_found, unprocessable
from bluescholar.core.storage import read_blob, store_blob
from bluescholar.domain.accreditation import service as accreditation
from bluescholar.domain.imports import tabular
from bluescholar.domain.roster import service as roster

log = logging.getLogger(__name__)

JOB_TYPE = {"accreditation": "import_accreditation", "roster": "import_roster",
            "external_marks": "import_external_marks"}
MIME = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".csv": "text/csv"}


async def create(conn: Conn, ctx: RequestContext, kind: str, filename: str, data: bytes, params: dict,
                 profile_id: uuid.UUID | None = None) -> dict:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in MIME:
        raise unprocessable("upload an .xlsx or .csv file")
    blob_id = await store_blob(conn, ctx.institution_id, "import_file", data, MIME[ext], ext)
    job_id = await fetch_val(
        conn, """insert into academic.import_job (institution_id, kind, profile_id, blob_id, preview)
                 values (%s, %s, %s, %s, %s) returning id""",
        (ctx.institution_id, kind, profile_id, blob_id, jsonb({"params": {**params, "filename": filename}})))
    await enqueue_job(conn, JOB_TYPE[kind], {"import_id": job_id}, f"{JOB_TYPE[kind]}:{job_id}")
    return {"id": job_id, "status": "uploaded"}


async def get(conn: Conn, import_id: uuid.UUID) -> dict:
    row = await fetch_one(conn, "select * from academic.import_job where id = %s", (import_id,))
    if row is None:
        raise not_found("import")
    return row


# ------------------------------------------------------------------ worker side
async def parse(db: Database, job: dict) -> None:
    ctx = RequestContext.system(job["institution_id"], None)
    import_id = uuid.UUID(job["payload"]["import_id"])
    async with db.tx(ctx, pool="worker") as conn:
        imp = await get(conn, import_id)
        if imp["status"] not in ("uploaded", "failed"):
            return
        data = await read_blob(conn, imp["blob_id"])
        params = imp["preview"]["params"]
        sheets = tabular.read(data, params["filename"])
        mapping = None
        if imp["profile_id"]:
            mapping = await fetch_val(conn, "select mapping from academic.import_profile where id = %s",
                                      (imp["profile_id"],))
        settings = await fetch_val(conn, "select settings from core.institution where id = %s", (ctx.institution_id,))

    errors: list = []
    if imp["kind"] == "accreditation":
        mapping = params.get("mapping") or mapping or accreditation.detect(sheets)
        missing = accreditation.missing_roles(mapping)
        if missing:
            mapping = await _llm_mapping(db, job, sheets, mapping) or mapping
        data_n, errs = accreditation.normalise(sheets, mapping)
        async with db.tx(ctx, pool="worker") as conn:
            preview = await accreditation.preview(conn, uuid.UUID(params["program_id"]), data_n)
        preview["errors"] = errs + preview["errors"]
        preview["mapping"] = mapping
        preview["missing_roles"] = accreditation.missing_roles(mapping)
    elif imp["kind"] == "roster":
        if not sheets:
            preview, errors = {"errors": [{"error": "no table found in the file"}]}, []
        else:
            async with db.tx(ctx, pool="worker") as conn:
                known = {r["code"] for r in await fetch_all(
                    conn, "select upper(code::text) as code from academic.course where program_id = %s",
                    (params["program_id"],))}
                rows, errors = roster.normalise(sheets[0], (settings or {}).get("roll_no_pattern"), known)
                preview = await roster.preview(conn, uuid.UUID(params["program_id"]), uuid.UUID(params["term_id"]), rows)
            preview["errors"] = errors
    else:
        rows, errors = roster.normalise_external(sheets[0]) if sheets else ([], [{"error": "no table found"}])
        async with db.tx(ctx, pool="worker") as conn:
            preview = await roster.preview_external(conn, uuid.UUID(params["exam_id"]), rows)
        preview["errors"] = errors + preview["errors"]

    preview["params"] = params
    status = "validated" if not preview["errors"] else "failed"
    async with db.tx(ctx, pool="worker") as conn:
        await conn.execute("update academic.import_job set status = %s, preview = %s, errors = %s where id = %s",
                           (status, jsonb(preview), jsonb(preview["errors"]), import_id))


async def _llm_mapping(db: Database, job: dict, sheets: list, current: dict) -> dict | None:
    """Ask the mapping_suggest graph (headers only). Any failure keeps the heuristic mapping."""
    from bluescholar.ai.graphs.common.nodes import GraphDeps, run_config
    from bluescholar.ai.graphs.mapping_suggest.graph import graph

    try:
        out = await graph.ainvoke({"sheets": [s.info() for s in sheets]},
                                  run_config(GraphDeps(db, job["institution_id"], job_id=job["id"])))
    except Exception as exc:  # noqa: BLE001 - LLM is a convenience here, never a blocker
        log.info("mapping suggestion unavailable: %s", exc)
        return None
    if out.get("status") != "ok":
        return None
    by_sheet = {m["sheet"]: m for m in current["sheets"]}
    for m in out["suggestion"]["sheets"]:
        if by_sheet.get(m["sheet"], {}).get("role") in (None, "ignore"):
            by_sheet[m["sheet"]] = {**m, "suggested_by": "llm"}
    return {"sheets": list(by_sheet.values())}


# ------------------------------------------------------------------ commit (API, one transaction)
async def commit(conn: Conn, ctx: RequestContext, import_id: uuid.UUID, options: dict) -> dict:
    imp = await fetch_one(conn, "select * from academic.import_job where id = %s for update", (import_id,))
    if imp is None:
        raise not_found("import")
    if imp["status"] == "committed":
        raise conflict("this import was already committed")
    if imp["status"] != "validated":
        raise conflict(f"import is {imp['status']}; fix the errors and upload again", errors=imp["errors"])
    p = imp["preview"]
    if imp["kind"] == "accreditation":
        result = await accreditation.commit(conn, ctx.institution_id, uuid.UUID(p["params"]["program_id"]), p["data"],
                                            import_id, bool(options.get("activate_matrix")))
        mapping = p.get("mapping")
    elif imp["kind"] == "roster":
        result = await roster.commit(conn, ctx.institution_id, p["data"])
        mapping = None
    else:
        result = await roster.commit_external(conn, ctx.institution_id, uuid.UUID(p["exam_id"]), p["data"], import_id)
        mapping = None
    if options.get("save_profile_as") and mapping:
        await conn.execute(
            """insert into academic.import_profile (institution_id, kind, name, mapping) values (%s, %s, %s, %s)
               on conflict (institution_id, kind, name) do update set mapping = excluded.mapping""",
            (ctx.institution_id, imp["kind"], options["save_profile_as"], jsonb(mapping)))
    await conn.execute("update academic.import_job set status = 'committed', committed_at = now() where id = %s",
                       (import_id,))
    return {"id": import_id, "status": "committed", **result}
