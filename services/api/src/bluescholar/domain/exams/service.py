"""Module 3: exams, the question tree, CO tags, rubrics, lock, booklets, publish.

State rules (lock checks, who may lock/publish, frozen papers and rubrics) are
enforced by database triggers (migration 0010); this layer shapes requests and
turns them into the right writes.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from bluescholar.ai.schemas import Rubric
from bluescholar.core.db import Conn, RequestContext, enqueue_job, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.errors import conflict, not_found, unprocessable


async def get_exam(conn: Conn, exam_id: uuid.UUID) -> dict:
    exam = await fetch_one(conn, """select e.*, c.code::text as course_code, c.name as course_name, c.id as course_id
                                     from assessment.exam e join academic.offering o on o.id = e.offering_id
                                     join academic.course c on c.id = o.course_id where e.id = %s""", (exam_id,))
    if exam is None:
        raise not_found("exam")
    return exam


async def create_exam(conn: Conn, ctx: RequestContext, offering_id: uuid.UUID, body: dict) -> dict:
    return await fetch_one(
        conn, """insert into assessment.exam (institution_id, offering_id, name, kind, grading_mode, exam_date, max_marks, weight)
                 values (%s, %s, %s, %s, %s, %s, %s, %s) returning *""",
        (ctx.institution_id, offering_id, body["name"], body.get("kind", "internal"),
         body.get("grading_mode", "ai_assisted"), body.get("exam_date"), body["max_marks"], body.get("weight", 1)))


async def paper(conn: Conn, exam_id: uuid.UUID) -> dict:
    exam = await get_exam(conn, exam_id)
    qs = await fetch_all(conn, """select q.id, q.parent_id, q.label, q.body, q.max_marks, q.is_leaf, q.bloom_level,
                                         q.sort_order, cg.label as choice_group,
                                         (select r.status from assessment.rubric r where r.question_id = q.id
                                           order by r.version desc limit 1) as rubric_status,
                                         coalesce((select json_agg(json_build_object('co', co.code, 'weight', qc.weight))
                                                     from assessment.question_co qc
                                                     join academic.course_outcome co on co.id = qc.course_outcome_id
                                                    where qc.question_id = q.id), '[]') as cos
                                    from assessment.question q left join assessment.choice_group cg on cg.id = q.choice_group_id
                                   where q.exam_id = %s order by q.sort_order, q.label""", (exam_id,))
    groups = await fetch_all(conn, "select id, label, pick_n from assessment.choice_group where exam_id = %s", (exam_id,))
    problems = await fetch_all(conn, "select * from assessment.exam_lock_problems(%s)", (exam_id,))
    return {"exam": exam, "questions": qs, "choice_groups": groups, "lock_problems": problems}


async def put_paper(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, tree: dict) -> dict:
    """Replace the question tree, upserting by label so existing rubrics survive.

    tree = {"questions": [{"label", "body", "max_marks", "bloom_level", "cos": ["CO1"] | [{"code","weight"}],
                           "children": [...]}],
            "choice_groups": [{"label", "pick_n", "members": ["Q5", "Q6"]}], "max_marks": 50}
    """
    exam = await get_exam(conn, exam_id)
    if exam["state"] not in ("draft", "rubric_review"):
        raise conflict(f"the paper is locked (exam is {exam['state']})")
    cos = {r["code"].upper(): r["id"] for r in await fetch_all(
        conn, "select id, code from academic.course_outcome where course_id = %s and archived_at is null",
        (exam["course_id"],))}
    existing = {r["label"]: r for r in await fetch_all(
        conn, "select id, label, max_marks from assessment.question where exam_id = %s", (exam_id,))}

    flat: list[tuple[dict, str | None, int]] = []

    def walk(nodes: list[dict], parent: str | None) -> None:
        for n in nodes:
            flat.append((n, parent, len(flat)))
            walk(n.get("children") or [], n["label"])

    walk(tree.get("questions") or [], None)
    labels = [n["label"] for n, _, _ in flat]
    if len(labels) != len(set(labels)):
        raise unprocessable("question labels must be unique")
    for n, _, _ in flat:
        if not n.get("children") and n.get("max_marks") is None:
            raise unprocessable(f"leaf question {n['label']} needs max_marks")

    await conn.execute("delete from assessment.choice_group where exam_id = %s", (exam_id,))
    ids: dict[str, uuid.UUID] = {}
    # parents are inserted before their children because walk() is pre-order
    for n, parent, order in flat:
        is_parent = bool(n.get("children"))
        mx = None if is_parent else Decimal(str(n["max_marks"]))
        old = existing.get(n["label"])
        qid = await fetch_val(
            conn, """insert into assessment.question (institution_id, exam_id, parent_id, label, body, max_marks, bloom_level, sort_order)
                     values (%s, %s, %s, %s, %s, %s, %s, %s)
                     on conflict (exam_id, label) do update set parent_id = excluded.parent_id, body = excluded.body,
                       max_marks = case when assessment.question.is_leaf then excluded.max_marks else null end,
                       bloom_level = excluded.bloom_level, sort_order = excluded.sort_order
                     returning id""",
            (ctx.institution_id, exam_id, ids.get(parent) if parent else None, n["label"], n.get("body", ""), mx,
             n.get("bloom_level"), order))
        ids[n["label"]] = qid
        if old and not is_parent and old["max_marks"] is not None and Decimal(old["max_marks"]) != mx:
            # marks changed: the approved rubric no longer fits
            await conn.execute("update assessment.rubric set status = 'superseded' where question_id = %s "
                               "and status = 'approved'", (qid,))
        if not is_parent:
            await conn.execute("update assessment.question set max_marks = %s where id = %s and is_leaf", (mx, qid))
        await conn.execute("delete from assessment.question_co where question_id = %s", (qid,))
        tags = n.get("cos") or []
        tags = [t if isinstance(t, dict) else {"code": t} for t in tags]
        for t in tags:
            co = cos.get(t["code"].upper())
            if co is None:
                raise unprocessable(f"{t['code']} is not a CO of this course")
            weight = Decimal(str(t.get("weight", 1 / len(tags))))
            await conn.execute("insert into assessment.question_co (institution_id, question_id, course_outcome_id, weight) "
                               "values (%s, %s, %s, %s)", (ctx.institution_id, qid, co, round(weight, 3)))

    for old_label, old in existing.items():
        if old_label not in ids:
            if await fetch_val(conn, "select 1 from assessment.rubric where question_id = %s", (old["id"],)):
                raise conflict(f"question {old_label} has a rubric and cannot be removed; keep it in the paper")
            await conn.execute("delete from assessment.question where id = %s", (old["id"],))

    for g in tree.get("choice_groups") or []:
        gid = await fetch_val(conn, """insert into assessment.choice_group (institution_id, exam_id, label, pick_n)
                                       values (%s, %s, %s, %s) returning id""",
                              (ctx.institution_id, exam_id, g["label"], g["pick_n"]))
        for m in g["members"]:
            if m not in ids:
                raise unprocessable(f"choice group {g['label']} lists unknown question {m}")
            await conn.execute("update assessment.question set choice_group_id = %s where id = %s", (gid, ids[m]))
    if tree.get("max_marks") is not None:
        await conn.execute("update assessment.exam set max_marks = %s where id = %s", (tree["max_marks"], exam_id))
    return await paper(conn, exam_id)


async def request_extract(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, text: str | None,
                          page_blob_ids: list[uuid.UUID]) -> dict:
    exam = await get_exam(conn, exam_id)
    if exam["state"] not in ("draft", "rubric_review"):
        raise conflict("the paper is locked")
    job = await enqueue_job(conn, "extract_paper", {"exam_id": exam_id, "text": text, "page_blob_ids": page_blob_ids,
                                                    "requested_by": ctx.user_id},
                            f"extract_paper:{exam_id}:{uuid.uuid4()}", max_attempts=2)
    return {"job_id": job, "status": "queued"}


# ------------------------------------------------------------------ rubrics
async def request_rubric_draft(conn: Conn, ctx: RequestContext, question_id: uuid.UUID, model_answer: str | None) -> dict:
    q = await fetch_one(conn, "select id, is_leaf, max_marks from assessment.question where id = %s", (question_id,))
    if q is None:
        raise not_found("question")
    if not q["is_leaf"]:
        raise unprocessable("rubrics belong to leaf questions")
    job = await enqueue_job(conn, "draft_rubric", {"question_id": question_id, "model_answer": model_answer,
                                                   "requested_by": ctx.user_id},
                            f"draft_rubric:{question_id}:{uuid.uuid4()}", max_attempts=2)
    return {"job_id": job, "status": "queued"}


async def save_rubric(conn: Conn, ctx: RequestContext, question_id: uuid.UUID, body: dict,
                      source: str = "faculty", llm_usage_id: Any = None) -> dict:
    rubric = Rubric.model_validate(body)
    q = await fetch_one(conn, "select max_marks, is_leaf from assessment.question where id = %s", (question_id,))
    if q is None or not q["is_leaf"]:
        raise not_found("leaf question")
    latest = await fetch_one(conn, "select version, source from assessment.rubric where question_id = %s "
                                   "order by version desc limit 1", (question_id,))
    if latest and latest["source"] == "ai_draft" and source == "faculty":
        source = "edited_ai"
    return await fetch_one(
        conn, """insert into assessment.rubric (institution_id, question_id, version, body, total_marks, source, llm_usage_id)
                 values (%s, %s, %s, %s, %s, %s, %s) returning id, question_id, version, status, total_marks, source""",
        (ctx.institution_id, question_id, (latest["version"] + 1) if latest else 1, jsonb(rubric.model_dump()),
         Decimal(str(rubric.total)), source, llm_usage_id))


async def approve_rubric(conn: Conn, ctx: RequestContext, rubric_id: uuid.UUID) -> dict:
    r = await fetch_one(conn, "select * from assessment.rubric where id = %s for update", (rubric_id,))
    if r is None:
        raise not_found("rubric")
    if r["status"] != "draft":
        raise conflict(f"rubric is {r['status']}")
    await conn.execute("update assessment.rubric set status = 'superseded' where question_id = %s and status = 'approved'",
                       (r["question_id"],))
    row = await fetch_one(conn, "update assessment.rubric set status = 'approved' where id = %s "
                                "returning id, question_id, version, status, approved_at", (rubric_id,))
    exam_state = await fetch_val(conn, "select e.state from assessment.question q join assessment.exam e on e.id = q.exam_id "
                                       "where q.id = %s", (r["question_id"],))
    regrade = 0
    if exam_state in ("grading", "review", "finalised"):
        # a new version after grading started marks the affected answers for regrade
        cur = await conn.execute("""update intake.answer a set state = 'ready' where a.question_id = %s
                                      and a.state = 'suggested'""", (r["question_id"],))
        regrade = cur.rowcount
    return {**row, "answers_marked_for_regrade": regrade}


async def rubrics(conn: Conn, question_id: uuid.UUID) -> list[dict]:
    return await fetch_all(conn, "select * from assessment.rubric where question_id = %s order by version desc",
                           (question_id,))


# ------------------------------------------------------------------ state transitions
async def transition(conn: Conn, exam_id: uuid.UUID, to: str) -> dict:
    return await fetch_one(conn, "update assessment.exam set state = %s where id = %s returning id, state, locked_at, "
                                 "published_at, matrix_version_id", (to, exam_id))


async def lock(conn: Conn, exam_id: uuid.UUID) -> dict:
    await get_exam(conn, exam_id)
    row = await transition(conn, exam_id, "locked")
    if row is None:
        raise not_found("exam")
    return row


async def publish(conn: Conn, exam_id: uuid.UUID) -> dict:
    exam = await get_exam(conn, exam_id)
    if exam["state"] == "review":
        await transition(conn, exam_id, "finalised")
    elif exam["state"] == "locked" and exam["kind"] == "external":
        await transition(conn, exam_id, "review")
        await transition(conn, exam_id, "finalised")
    return await transition(conn, exam_id, "published")


async def booklet_blob(conn: Conn, exam_id: uuid.UUID) -> uuid.UUID | None:
    return await fetch_val(conn, """select id from platform.blob where kind = 'booklet_pdf' and object_key like %s
                                     and deleted_at is null order by created_at desc limit 1""",
                           (f"%/booklet_pdf/{exam_id}-%",))
