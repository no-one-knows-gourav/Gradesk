"""Job `draft_rubric` (step 02): the rubric graph drafts criteria that sum to
the question's marks; the draft is saved as a new rubric version (`ai_draft`)."""

from __future__ import annotations

import uuid

from bluescholar.ai.graphs.common.nodes import GraphDeps, run_config
from bluescholar.ai.graphs.rubric_draft.graph import graph
from bluescholar.core.db import Database, RequestContext, fetch_all, fetch_one
from bluescholar.domain.exams import service as exams
from bluescholar.jobs.registry import PermanentJobError, job


@job("draft_rubric")
async def handle(job_row: dict, db: Database) -> None:
    inst = job_row["institution_id"]
    qid = uuid.UUID(str(job_row["payload"]["question_id"]))
    ctx = RequestContext.system(inst)
    async with db.tx(ctx, pool="worker") as conn:
        q = await fetch_one(conn, """select q.label, q.body, q.max_marks, q.bloom_level, q.exam_id, i.settings
                                       from assessment.question q join core.institution i on i.id = q.institution_id
                                      where q.id = %s""", (qid,))
        if q is None:
            raise PermanentJobError("question not found")
        cos = await fetch_all(conn, """select co.code, co.statement from assessment.question_co qc
                                         join academic.course_outcome co on co.id = qc.course_outcome_id
                                        where qc.question_id = %s""", (qid,))
    deps = GraphDeps(db, inst, job_row["id"], q["exam_id"], qid)
    out = await graph.ainvoke({
        "question": {"label": q["label"], "body": q["body"] or "", "max_marks": float(q["max_marks"]),
                     "bloom_level": q["bloom_level"]},
        "cos": cos, "model_answer": job_row["payload"].get("model_answer") or "",
        "step": float((q["settings"] or {}).get("mark_step", 0.5)), "attempts": 0}, run_config(deps))
    if out.get("status") != "ok":
        raise PermanentJobError(out.get("feedback") or "rubric draft failed validation")
    async with db.tx(ctx, pool="worker") as conn:
        await exams.save_rubric(conn, ctx, qid, out["rubric"], source="ai_draft", llm_usage_id=out.get("usage_id"))
