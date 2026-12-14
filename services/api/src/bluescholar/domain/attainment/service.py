"""Stage 5: load inputs from final marks only, run the engine, write an
immutable snapshot (step 17); config, indirect input and gap actions (18)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal

from bluescholar.core.db import Conn, Database, RequestContext, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.errors import conflict, not_found
from bluescholar.domain.attainment import engine


async def effective_config(conn: Conn, offering_id: uuid.UUID) -> dict:
    row = await fetch_one(conn, """
        select ac.* from attainment.attainment_config ac
          join academic.offering o on o.id = %s join academic.course c on c.id = o.course_id
         where ac.program_id = c.program_id and ac.is_current and (ac.offering_id = o.id or ac.offering_id is null)
         order by ac.offering_id nulls last limit 1""", (offering_id,))
    return row


async def load_inputs(conn: Conn, offering_id: uuid.UUID) -> tuple[engine.Inputs, dict, uuid.UUID]:
    off = await fetch_one(conn, """select o.*, c.program_id, c.id as course_id from academic.offering o
                                    join academic.course c on c.id = o.course_id where o.id = %s""", (offering_id,))
    if off is None:
        raise not_found("offering")
    cfg_row = await effective_config(conn, offering_id)
    if cfg_row is None:
        raise conflict("no attainment configuration for this program")
    matrix_version = off["matrix_version_id"] or await fetch_val(
        conn, "select id from academic.matrix_version where program_id = %s and status = 'active'", (off["program_id"],))
    if matrix_version is None:
        raise conflict("no CO-PO matrix: activate a matrix version first")
    cfg = engine.Config(cfg_row["method"], cfg_row["target_pct"], tuple(cfg_row["level_cutoffs"]),
                        cfg_row["internal_weight"], cfg_row["external_weight"], cfg_row["direct_weight"],
                        cfg_row["absent_policy"])  # noqa
    cfg = engine.Config(cfg.method, cfg.target_pct, tuple(Decimal(x) for x in cfg_row["level_cutoffs"]),
                        cfg.internal_weight, cfg.external_weight, cfg.direct_weight, cfg.absent_policy)

    exams_rows = await fetch_all(conn, """select * from assessment.exam where offering_id = %s and state = 'published'
                                           order by exam_date nulls last, created_at""", (offering_id,))
    exams: list[engine.Exam] = []
    marks: list[engine.Mark] = []
    participants: dict[str, set[str]] = defaultdict(set)
    absent: dict[str, set[str]] = defaultdict(set)
    enrolled = {str(r["student_id"]) for r in await fetch_all(
        conn, "select student_id from academic.enrolment where offering_id = %s and status = 'enrolled'", (offering_id,))}
    for e in exams_rows:
        eid = str(e["id"])
        qs = await fetch_all(conn, """select q.id, q.max_marks, coalesce(json_object_agg(qc.course_outcome_id, qc.weight)
                                             filter (where qc.course_outcome_id is not null), '{}') as cos
                                        from assessment.question q left join assessment.question_co qc on qc.question_id = q.id
                                       where q.exam_id = %s and q.is_leaf group by q.id, q.max_marks""", (e["id"],))
        questions = [engine.Question(str(q["id"]), q["max_marks"], {k: Decimal(str(v)) for k, v in q["cos"].items()})
                     for q in qs]
        ext = await fetch_all(conn, "select student_id, question_id, marks from grading.external_mark where exam_id = %s",
                              (e["id"],))
        total_only = e["kind"] == "external" and bool(ext) and all(r["question_id"] is None for r in ext)
        exams.append(engine.Exam(eid, e["name"], e["kind"], e["weight"], e["max_marks"], questions, total_only))
        if ext:
            for r in ext:
                marks.append(engine.Mark(eid, str(r["student_id"]), str(r["question_id"]) if r["question_id"] else None,
                                         r["marks"]))
                participants[eid].add(str(r["student_id"]))
        else:
            for r in await fetch_all(conn, """
                    select s.student_id, a.question_id, a.attempted, f.marks
                      from intake.answer a join intake.script s on s.id = a.script_id
                      left join grading.final_mark f on f.answer_id = a.id
                     where s.exam_id = %s and s.student_id is not null and not s.is_absent""", (e["id"],)):
                sid = str(r["student_id"])
                participants[eid].add(sid)
                if r["attempted"] and r["marks"] is None:
                    continue  # unfinalised answers never count (publish blocks this anyway)
                marks.append(engine.Mark(eid, sid, str(r["question_id"]), r["marks"] or Decimal(0), r["attempted"]))
        absent[eid] = enrolled - participants[eid]

    cos = [(str(r["id"]), r["code"]) for r in await fetch_all(
        conn, "select id, code from academic.course_outcome where course_id = %s and archived_at is null order by sort_order, code",
        (off["course_id"],))]
    outs = [(str(r["id"]), r["code"]) for r in await fetch_all(
        conn, "select id, code from academic.outcome where program_id = %s order by sort_order, code", (off["program_id"],))]
    mtx = {(str(r["course_outcome_id"]), str(r["outcome_id"])): r["strength"] for r in await fetch_all(
        conn, "select course_outcome_id, outcome_id, strength from academic.co_po_map where matrix_version_id = %s",
        (matrix_version,))}
    indirect = {str(r["course_outcome_id"]): r["value"] for r in await fetch_all(
        conn, "select course_outcome_id, value from attainment.indirect_attainment where offering_id = %s", (offering_id,))}
    return (engine.Inputs(cfg, exams, marks, dict(participants), dict(absent), cos, outs, mtx, indirect),
            cfg_row, matrix_version)


async def compute_attainment(db: Database, job: dict) -> None:
    ctx = RequestContext.system(job["institution_id"])
    offering_id = uuid.UUID(str(job["payload"]["offering_id"]))
    trigger = job["payload"].get("trigger", "manual")
    async with db.tx(RequestContext.reporting(job["institution_id"]), pool="reporting") as conn:
        inp, cfg_row, matrix_version = await load_inputs(conn, offering_id)
    if not inp.exams:
        return
    res = engine.compute(inp)
    async with db.tx(ctx, pool="worker") as conn:
        # one writer per offering at a time (publish + mark-edit jobs can overlap)
        await conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"attainment:{offering_id}",))
        current = await fetch_one(conn, "select id, inputs_hash, config_id, matrix_version_id from attainment.snapshot "
                                        "where offering_id = %s and is_current", (offering_id,))
        if (current and bytes(current["inputs_hash"]) == res.inputs_hash and current["config_id"] == cfg_row["id"]
                and current["matrix_version_id"] == matrix_version and trigger != "manual"):
            return  # nothing changed
        await conn.execute("update attainment.snapshot set is_current = false where offering_id = %s and is_current",
                           (offering_id,))
        snap = await fetch_val(
            conn, """insert into attainment.snapshot (institution_id, offering_id, config_id, matrix_version_id, inputs_hash,
                                                      trigger, detail)
                     values (%s, %s, %s, %s, %s, %s, %s) returning id""",
            (ctx.institution_id, offering_id, cfg_row["id"], matrix_version, res.inputs_hash,
             trigger if trigger in ("publish", "mark_edit", "config_change", "matrix_change", "manual") else "manual",
             jsonb(res.detail)))
        q2 = Decimal("0.01")
        for c in res.co:
            await conn.execute(
                """insert into attainment.co_result (institution_id, offering_id, snapshot_id, course_outcome_id, per_exam, direct,
                                                     indirect, final, below_target)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (ctx.institution_id, offering_id, snap, c.co_id, jsonb(c.per_exam), c.direct.quantize(q2),
                 c.indirect.quantize(q2) if c.indirect is not None else None, c.final.quantize(q2), c.below_target))
        for p in res.po:
            await conn.execute("""insert into attainment.po_result (institution_id, offering_id, snapshot_id, outcome_id, value, contributing_cos)
                                  values (%s, %s, %s, %s, %s, %s)""",
                               (ctx.institution_id, offering_id, snap, p.outcome_id, p.value.quantize(q2), p.contributing_cos))
        await conn.execute("update academic.offering set needs_recompute = false where id = %s and needs_recompute",
                           (offering_id,))


async def get_attainment(conn: Conn, offering_id: uuid.UUID, snapshot_id: uuid.UUID | None = None) -> dict:
    snap = await fetch_one(conn, """select id, created_at, trigger, config_id, matrix_version_id, encode(inputs_hash, 'hex') as inputs_hash
                                     from attainment.snapshot where offering_id = %s
                                      and (id = %s or (%s::uuid is null and is_current))""",
                           (offering_id, snapshot_id, snapshot_id))
    if snap is None:
        return {"offering_id": offering_id, "snapshot": None, "cos": [], "pos": []}
    cos = await fetch_all(conn, """select co.code, co.statement, r.course_outcome_id, r.per_exam, r.direct, r.indirect, r.final,
                                          r.below_target, a.action_text
                                     from attainment.co_result r join academic.course_outcome co on co.id = r.course_outcome_id
                                     left join attainment.co_action a on a.offering_id = %s and a.course_outcome_id = r.course_outcome_id
                                    where r.snapshot_id = %s order by co.sort_order, co.code""", (offering_id, snap["id"]))
    pos = await fetch_all(conn, """select o.code, o.kind, r.outcome_id, r.value, r.contributing_cos from attainment.po_result r
                                     join academic.outcome o on o.id = r.outcome_id where r.snapshot_id = %s
                                    order by o.sort_order, o.code""", (snap["id"],))
    return {"offering_id": offering_id, "snapshot": snap, "cos": cos, "pos": pos}


async def program_summary(conn: Conn, program_id: uuid.UUID) -> list[dict]:
    """Program-level PO attainment = mean across courses' current snapshots."""
    return await fetch_all(conn, """
        select o.code, o.kind, round(avg(r.value), 2) as value, count(*) as courses
          from attainment.po_result r
          join attainment.snapshot s on s.id = r.snapshot_id and s.is_current
          join academic.outcome o on o.id = r.outcome_id
         where o.program_id = %s group by o.code, o.kind, o.sort_order order by o.sort_order, o.code""", (program_id,))


async def put_config(conn: Conn, ctx: RequestContext, program_id: uuid.UUID, body: dict) -> dict:
    """Versioned: a change inserts version+1, flips is_current and enqueues recomputes."""
    offering_id = body.get("offering_id")
    cur = await fetch_one(conn, """select * from attainment.attainment_config where program_id = %s
                                    and offering_id is not distinct from %s and is_current""", (program_id, offering_id))
    fields = ["method", "target_pct", "level_cutoffs", "internal_weight", "external_weight", "direct_weight", "absent_policy"]
    values = {f: body.get(f, cur[f] if cur else None) for f in fields}
    values = {k: v for k, v in values.items() if v is not None}
    if cur:
        await conn.execute("update attainment.attainment_config set is_current = false where id = %s", (cur["id"],))
    cols = ", ".join(values)
    row = await fetch_one(conn, f"""insert into attainment.attainment_config (institution_id, program_id, offering_id, version, {cols})
                                    values (%s, %s, %s, %s, {', '.join(['%s'] * len(values))}) returning *""",
                          (ctx.institution_id, program_id, offering_id, (cur["version"] + 1) if cur else 1, *values.values()))
    from bluescholar.core.db import enqueue_job
    for o in await fetch_all(conn, """select distinct s.offering_id from attainment.snapshot s
                                       join academic.offering o on o.id = s.offering_id join academic.course c on c.id = o.course_id
                                      where c.program_id = %s and s.is_current and (%s::uuid is null or s.offering_id = %s)""",
                             (program_id, offering_id, offering_id)):
        await enqueue_job(conn, "compute_attainment", {"offering_id": o["offering_id"], "trigger": "config_change"},
                          f"compute_attainment:{o['offering_id']}:cfg{row['id']}")
    return row


async def put_indirect(conn: Conn, ctx: RequestContext, offering_id: uuid.UUID, values: dict[str, float], source: str | None) -> None:
    for co, v in values.items():
        await conn.execute("""insert into attainment.indirect_attainment (institution_id, offering_id, course_outcome_id, value, source)
                              values (%s, %s, %s, %s, %s) on conflict (offering_id, course_outcome_id)
                              do update set value = excluded.value, source = excluded.source""",
                           (ctx.institution_id, offering_id, co, Decimal(str(v)), source))


async def put_actions(conn: Conn, ctx: RequestContext, offering_id: uuid.UUID, actions: dict[str, str]) -> None:
    for co, text in actions.items():
        await conn.execute("delete from attainment.co_action where offering_id = %s and course_outcome_id = %s", (offering_id, co))
        if text and text.strip():
            await conn.execute("""insert into attainment.co_action (institution_id, offering_id, course_outcome_id, action_text)
                                  values (%s, %s, %s, %s)""", (ctx.institution_id, offering_id, co, text.strip()))


async def recompute(conn: Conn, offering_id: uuid.UUID) -> uuid.UUID:
    from bluescholar.core.db import enqueue_job
    return await enqueue_job(conn, "compute_attainment", {"offering_id": offering_id, "trigger": "manual"},
                             f"compute_attainment:{offering_id}:manual:{uuid.uuid4()}")
