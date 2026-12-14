"""Stage 2: estimate, start, pause and resume grading runs (API side) and the
grade_answer job (worker side) that runs the LangGraph grading graph and
persists raw passes + the combined verdict. AI output is never a final mark."""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal

from bluescholar.ai.gateway.errors import BudgetExceeded, InvalidKey, NoCredential, QuotaExhausted
from bluescholar.ai.graphs.common.nodes import GraphDeps, run_config
from bluescholar.ai.graphs.grading.graph import graph as grading_graph
from bluescholar.core.db import Conn, Database, RequestContext, enqueue_job, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.errors import conflict, not_found

log = logging.getLogger(__name__)

TEXT_TOKENS, IMAGE_TOKENS, OUTPUT_TOKENS = 1500, 1100, 450
GRADABLE_STATES = ("intake", "grading", "review")


async def _settings(conn: Conn, institution_id: uuid.UUID) -> dict:
    return await fetch_val(conn, "select settings from core.institution where id = %s", (institution_id,)) or {}


def _passes_for(max_marks: Decimal, dual: bool, settings: dict) -> int:
    if not dual:
        return 1
    if max_marks <= 2 and settings.get("dual_pass_small") is False:
        return 1
    return 2


async def estimate(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, question_id: uuid.UUID | None = None,
                   dual_pass: bool | None = None) -> dict:
    """answers x passes x expected tokens x the price per million tokens the admin entered."""
    settings = await _settings(conn, ctx.institution_id)
    dual = settings.get("dual_pass_default", True) if dual_pass is None else dual_pass
    cred = await fetch_one(conn, "select credential_id as id, provider, default_model from platform.active_llm_model")
    rows = await fetch_all(conn, """select q.max_marks, cardinality(a.crop_blob_ids) as images from intake.answer a
                                     join intake.script s on s.id = a.script_id join assessment.question q on q.id = a.question_id
                                    where s.exam_id = %s and a.attempted and a.state in ('ready','grading')
                                      and (%s::uuid is null or a.question_id = %s)""", (exam_id, question_id, question_id))
    calls = sum(_passes_for(r["max_marks"], dual, settings) for r in rows)
    in_tok = sum((TEXT_TOKENS + IMAGE_TOKENS * r["images"]) * _passes_for(r["max_marks"], dual, settings) for r in rows)
    out_tok = calls * OUTPUT_TOKENS
    price = None
    if cred:
        price = await fetch_one(conn, """select input_per_mtok_inr, output_per_mtok_inr from platform.current_llm_price
                                          where provider = %s and model = %s""", (cred["provider"], cred["default_model"]))
    cost = ((Decimal(in_tok) * price["input_per_mtok_inr"] + Decimal(out_tok) * price["output_per_mtok_inr"])
            / Decimal(1_000_000)) if price else None
    budget = await fetch_one(conn, "select monthly_cap_inr, month_spent_inr from platform.budget_status")
    cap = budget["monthly_cap_inr"] if budget else None
    return {"answers": len(rows), "calls": calls, "dual_pass": dual, "input_tokens": in_tok, "output_tokens": out_tok,
            "model": cred["default_model"] if cred else None,
            "estimated_cost_inr": str(cost.quantize(Decimal("0.01"))) if cost is not None else None,
            "price_missing": cred is not None and price is None,
            "month_spent_inr": str(budget["month_spent_inr"]) if budget else "0",
            "monthly_cap_inr": str(cap) if cap is not None else None}


async def start(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, body: dict) -> dict:
    exam = await fetch_one(conn, "select id, state, grading_mode from assessment.exam where id = %s", (exam_id,))
    if exam is None:
        raise not_found("exam")
    if exam["state"] not in GRADABLE_STATES:
        raise conflict(f"grading starts after intake (exam is {exam['state']})")
    if exam["grading_mode"] != "ai_assisted":
        raise conflict("this exam is graded manually")
    if await fetch_val(conn, "select 1 from grading.grading_run where exam_id = %s and status in ('queued','running')",
                       (exam_id,)):
        raise conflict("a grading run is already in progress; pause it or wait")
    cred = await fetch_one(conn, "select credential_id as id, default_model from platform.active_llm_model")
    if cred is None:
        raise conflict("no active LLM key: a college admin must add one under settings")
    question_id = body.get("question_id")
    kind = body.get("kind", "full")
    est = await estimate(conn, ctx, exam_id, question_id, body.get("dual_pass"))
    if kind == "regrade":
        await conn.execute("""update intake.answer a set state = 'ready' from intake.script s
                               where s.id = a.script_id and s.exam_id = %s and a.state = 'suggested'
                                 and (%s::uuid is null or a.question_id = %s)""", (exam_id, question_id, question_id))
    run = await fetch_one(
        conn, """insert into grading.grading_run (institution_id, exam_id, question_id, kind, credential_id, model,
                                                  dual_pass, estimated_cost_inr, status, started_by, started_at)
                 values (%s, %s, %s, %s, %s, %s, %s, %s, 'running', %s, now()) returning *""",
        (ctx.institution_id, exam_id, question_id, kind, cred["id"], body.get("model") or cred["default_model"],
         est["dual_pass"], est["estimated_cost_inr"], ctx.user_id))
    if exam["state"] != "grading":
        await conn.execute("update assessment.exam set state = 'grading' where id = %s", (exam_id,))
    n = await _enqueue_ready(conn, exam_id, run["id"], question_id)
    return {"run": run, "answers_queued": n, "estimate": est}


async def _enqueue_ready(conn: Conn, exam_id: uuid.UUID, run_id: uuid.UUID, question_id: uuid.UUID | None) -> int:
    rows = await fetch_all(conn, """select a.id from intake.answer a join intake.script s on s.id = a.script_id
                                     where s.exam_id = %s and a.state = 'ready' and a.attempted
                                       and (%s::uuid is null or a.question_id = %s)""", (exam_id, question_id, question_id))
    tag = uuid.uuid4().hex[:8]
    for r in rows:
        await enqueue_job(conn, "grade_answer", {"answer_id": r["id"], "grading_run_id": run_id},
                          f"grade_answer:{r['id']}:{run_id}:{tag}", max_attempts=5)
    return len(rows)


async def pause(conn: Conn, exam_id: uuid.UUID, reason: str = "manual") -> dict:
    rows = await fetch_all(conn, """update grading.grading_run set status = 'paused', pause_reason = %s
                                     where exam_id = %s and status in ('queued','running') returning id""",
                           (reason, exam_id))
    return {"paused_runs": [r["id"] for r in rows]}


async def resume(conn: Conn, exam_id: uuid.UUID) -> dict:
    run = await fetch_one(conn, """select * from grading.grading_run where exam_id = %s and status = 'paused'
                                    order by created_at desc limit 1""", (exam_id,))
    if run is None:
        raise conflict("no paused run")
    if not await fetch_val(conn, "select 1 from platform.active_llm_model"):
        raise conflict("no active LLM key: fix the key before resuming")
    await conn.execute("update grading.grading_run set status = 'running', pause_reason = null where id = %s", (run["id"],))
    n = await _enqueue_ready(conn, exam_id, run["id"], run["question_id"])
    return {"run_id": run["id"], "answers_queued": n}


async def runs(conn: Conn, exam_id: uuid.UUID) -> list[dict]:
    return await fetch_all(conn, """select r.*, (select coalesce(sum(u.cost_inr), 0) from platform.llm_usage u
                                                 where u.exam_id = r.exam_id and u.created_at >= r.created_at) as cost_so_far_inr
                                     from grading.grading_run r where r.exam_id = %s order by r.created_at desc""", (exam_id,))


# ====================================================================== worker
async def grade_answer(db: Database, job: dict) -> None:
    ctx = RequestContext.system(job["institution_id"])
    answer_id = uuid.UUID(job["payload"]["answer_id"])
    run_id = uuid.UUID(job["payload"]["grading_run_id"])
    async with db.tx(ctx, pool="worker") as conn:
        run = await fetch_one(conn, "select * from grading.grading_run where id = %s", (run_id,))
        a = await fetch_one(conn, """select a.*, s.exam_id, s.student_id from intake.answer a
                                      join intake.script s on s.id = a.script_id where a.id = %s""", (answer_id,))
        if run is None or a is None or run["status"] != "running" or a["state"] not in ("ready", "grading"):
            return
        q = await fetch_one(conn, """select q.id, q.label, q.body, q.max_marks, top.label as top_label,
                                            (select count(*) from assessment.question l
                                              where l.exam_id = q.exam_id and l.is_leaf and l.id <> q.id
                                                and l.parent_id is not distinct from q.parent_id) as siblings
                                       from assessment.question q left join assessment.question top on top.id = q.parent_id
                                      where q.id = %s""", (a["question_id"],))
        rubric = await fetch_one(conn, "select id, body from assessment.rubric where question_id = %s and status = 'approved'",
                                 (q["id"],))
        if rubric is None:
            await conn.execute("update intake.answer set state = 'ready' where id = %s", (answer_id,))
            log.warning("answer %s has no approved rubric; skipped", answer_id)
            return
        anchors = await fetch_all(conn, "select marks::float, coalesce(note, '') as note from assessment.rubric_anchor "
                                        "where rubric_id = %s limit 5", (rubric["id"],))
        student = await fetch_one(conn, "select roll_no::text, full_name from academic.student where id = %s",
                                  (a["student_id"],))
        settings = await _settings(conn, ctx.institution_id)
        await conn.execute("update intake.answer set state = 'grading' where id = %s", (answer_id,))

    dual = _passes_for(q["max_marks"], run["dual_pass"], settings) == 2
    state = {
        "answer_id": str(answer_id),
        "question": {"label": q["label"], "body": q["body"] or "", "max_marks": float(q["max_marks"])},
        "graded_label": q["label"] if q["siblings"] else None,
        "rubric_id": str(rubric["id"]), "rubric": rubric["body"], "anchors": anchors,
        "crop_blob_ids": [str(c) for c in dict.fromkeys(a["crop_blob_ids"] or [])],
        "dual_pass": dual,
        "forbidden_terms": [student["roll_no"], student["full_name"]] if student else [],
        "passes": [],
    }
    model = settings.get("small_question_model") if q["max_marks"] <= 2 and settings.get("small_question_model") else run["model"]
    deps = GraphDeps(db, ctx.institution_id, job_id=job["id"], exam_id=a["exam_id"], question_id=q["id"],
                     credential_id=run["credential_id"], model=model)
    try:
        out = await grading_graph.ainvoke(state, run_config(deps, f"grade:{answer_id}:{run_id}"))
    except (BudgetExceeded, InvalidKey, QuotaExhausted, NoCredential) as exc:
        reason = "budget_cap" if isinstance(exc, BudgetExceeded) else "invalid_key"
        async with db.tx(ctx, pool="worker") as conn:
            await conn.execute("update intake.answer set state = 'ready' where id = %s", (answer_id,))
            await conn.execute("update grading.grading_run set status = 'paused', pause_reason = %s where id = %s "
                               "and status = 'running'", (reason, run_id))
        log.warning("grading run %s paused: %s", run_id, exc)
        return
    except Exception:
        async with db.tx(ctx, pool="worker") as conn:
            await conn.execute("update intake.answer set state = 'ready' where id = %s and state = 'grading'", (answer_id,))
        raise

    async with db.tx(ctx, pool="worker") as conn:
        for p in out["passes"]:
            if p["status"] != "ok" or p["model"] == "none" and p["pass_no"] != 1:
                continue
            await conn.execute(
                """insert into grading.grade_suggestion (institution_id, answer_id, grading_run_id, rubric_id, pass_no, total,
                                                         criteria, transcript, reasoning, flags, self_confidence, model,
                                                         prompt_version, llm_usage_id)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing""",
                (ctx.institution_id, answer_id, run_id, rubric["id"], p["pass_no"], p["total"], jsonb(p["criteria"]),
                 p.get("transcript"), p.get("reasoning"), p["flags"], p["self_confidence"], p["model"],
                 p["prompt_version"], p.get("usage_id")))
        v = out["verdict"]
        await conn.execute("update grading.ai_verdict set is_current = false where answer_id = %s and is_current",
                           (answer_id,))
        await conn.execute(
            """insert into grading.ai_verdict (institution_id, answer_id, grading_run_id, suggested_total, suggested_criteria,
                                               tier, pass_gap, flags)
               values (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (ctx.institution_id, answer_id, run_id, v["suggested_total"], jsonb(v["suggested_criteria"]), v["tier"],
             v["pass_gap"], v["flags"]))
        await conn.execute("update intake.answer set state = 'suggested' where id = %s and state = 'grading'", (answer_id,))
        await finish_run_if_done(conn, run_id, a["exam_id"])


async def finish_run_if_done(conn: Conn, run_id: uuid.UUID, exam_id: uuid.UUID) -> None:
    # Serialise the "last answer" check across concurrent grade jobs: whoever takes the
    # lock second re-reads (READ COMMITTED) and sees the first job's committed answer.
    await conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"grading_run:{run_id}",))
    left = await fetch_val(conn, """select count(*) from intake.answer a join intake.script s on s.id = a.script_id
                                     where s.exam_id = %s and a.attempted and a.state in ('ready','grading')""", (exam_id,))
    if left:
        return
    cur = await conn.execute("""update grading.grading_run set status = 'done', finished_at = now()
                                 where id = %s and status = 'running'""", (run_id,))
    if cur.rowcount:
        await conn.execute("update assessment.exam set state = 'review' where id = %s and state = 'grading'", (exam_id,))


async def progress(conn: Conn, exam_id: uuid.UUID) -> dict:
    rows = await fetch_all(conn, """select a.state, count(*) as n from intake.answer a join intake.script s on s.id = a.script_id
                                     where s.exam_id = %s group by a.state""", (exam_id,))
    tiers = await fetch_all(conn, """select v.tier, count(*) as n from grading.ai_verdict v
                                      join intake.answer a on a.id = v.answer_id join intake.script s on s.id = a.script_id
                                     where s.exam_id = %s and v.is_current group by v.tier""", (exam_id,))
    run = await fetch_one(conn, "select id, status, pause_reason from grading.grading_run where exam_id = %s "
                                "order by created_at desc limit 1", (exam_id,))
    return {"answers": {r["state"]: r["n"] for r in rows}, "tiers": {r["tier"]: r["n"] for r in tiers}, "run": run}
