"""Job `extract_paper` (step 02): the paper graph turns uploaded paper pages or
pasted text into a draft question tree, saved for faculty to correct."""

from __future__ import annotations

import uuid

from bluescholar.ai.graphs.common.nodes import GraphDeps, run_config
from bluescholar.ai.graphs.paper_extract.graph import graph
from bluescholar.core.db import Database, RequestContext, fetch_all, fetch_val
from bluescholar.domain.exams import service as exams
from bluescholar.jobs.registry import PermanentJobError, job


@job("extract_paper")
async def handle(job_row: dict, db: Database) -> None:
    inst = job_row["institution_id"]
    p = job_row["payload"]
    exam_id = uuid.UUID(str(p["exam_id"]))
    deps = GraphDeps(db, inst, job_row["id"], exam_id)
    out = await graph.ainvoke({"text": p.get("text"), "page_blob_ids": [str(b) for b in p.get("page_blob_ids") or []]},
                              run_config(deps))
    if out.get("status") != "ok" or not out.get("tree"):
        raise PermanentJobError("; ".join(out.get("problems") or ["extraction failed"]))
    ctx = RequestContext.system(inst)
    async with db.tx(ctx, pool="worker") as conn:
        offering = await fetch_val(conn, "select offering_id from assessment.exam where id = %s", (exam_id,))
        known = {r["code"].upper() for r in await fetch_all(
            conn, """select co.code from academic.course_outcome co join academic.offering o on o.course_id = co.course_id
                      where o.id = %s""", (offering,))}

        def clean(nodes: list[dict]) -> list[dict]:
            for n in nodes:
                n["cos"] = [c for c in n.get("cos") or [] if str(c).upper() in known]
                n["children"] = clean(n.get("children") or [])
            return nodes

        tree = out["tree"]
        tree["questions"] = clean(tree.get("questions") or [])
        await exams.put_paper(conn, ctx, exam_id, tree)
