"""Stages 3-4: calibration gate (12), review queue (13), final mark writer (14).

Every mark write goes to grading.final_mark, where database triggers enforce
the range, the post-publish reason rule and write the hash-chained audit row
in the same transaction. Optimistic locking uses final_mark.row_version (If-Match).
"""

from __future__ import annotations

import math
import uuid
from decimal import Decimal

from bluescholar.core.db import Conn, RequestContext, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.errors import ApiError, conflict, not_found, unprocessable
from bluescholar.core.pagination import decode_cursor, page
from bluescholar.core.storage import signed_url

GATE_PCT = Decimal(90)
CONFIRM_SAMPLE = 5


# ------------------------------------------------------------------ review queue
async def review_queue(conn: Conn, exam_id: uuid.UUID, question_id: uuid.UUID | None, tier: str | None,
                       flag: str | None, status: str | None, cursor: str | None, limit: int,
                       with_urls: bool = True) -> dict:
    after = decode_cursor(cursor)
    rows = await fetch_all(conn, f"""
        select a.id as answer_id, a.state, a.question_id, q.label as question_label, q.max_marks,
               s.id as script_id, st.roll_no::text as roll_no, st.full_name as student_name,
               a.crop_blob_ids, v.id as ai_verdict_id, v.suggested_total, v.suggested_criteria, v.tier, v.pass_gap, v.flags,
               f.marks as final_marks, f.source as final_source, f.row_version as final_version
          from intake.answer a
          join intake.script s on s.id = a.script_id
          join assessment.question q on q.id = a.question_id
          left join academic.student st on st.id = s.student_id
          left join grading.ai_verdict v on v.answer_id = a.id and v.is_current
          left join grading.final_mark f on f.answer_id = a.id
         where s.exam_id = %(exam)s and a.attempted
           and (%(q)s::uuid is null or a.question_id = %(q)s)
           and (%(tier)s::text is null or v.tier::text = %(tier)s)
           and (%(flag)s::text is null or %(flag)s = any(v.flags))
           and (%(status)s::text is null
                or (%(status)s = 'pending' and f.id is null) or (%(status)s = 'finalised' and f.id is not null))
           and (%(after_label)s::text is null or (q.sort_order, q.label, a.id) > (%(after_order)s::int, %(after_label)s, %(after_id)s::uuid))
         order by q.sort_order, q.label, a.id
         limit %(limit)s""",
        {"exam": exam_id, "q": question_id, "tier": tier, "flag": flag, "status": status, "limit": limit + 1,
         "after_order": after[0] if after else None, "after_label": after[1] if after else None,
         "after_id": after[2] if after else None})
    orders = {r["id"]: r["sort_order"] for r in await fetch_all(
        conn, "select id, sort_order from assessment.question where exam_id = %s", (exam_id,))}
    result = page(rows, limit, lambda r: [orders[r["question_id"]], r["question_label"], r["answer_id"]])
    if with_urls:
        for r in result["items"]:
            r["image_urls"] = [await signed_url(conn, b) for b in dict.fromkeys(r.pop("crop_blob_ids") or [])]
    return result


async def suggestions(conn: Conn, answer_id: uuid.UUID) -> dict:
    passes = await fetch_all(conn, """select id, grading_run_id, pass_no, total, criteria, transcript, reasoning, flags,
                                             self_confidence, model, prompt_version, created_at
                                        from grading.grade_suggestion where answer_id = %s order by created_at, pass_no""",
                             (answer_id,))
    verdicts = await fetch_all(conn, "select * from grading.ai_verdict where answer_id = %s order by created_at desc",
                               (answer_id,))
    final = await fetch_one(conn, "select * from grading.final_mark where answer_id = %s", (answer_id,))
    return {"answer_id": answer_id, "passes": passes, "verdicts": verdicts, "final_mark": final}


# ------------------------------------------------------------------ final mark writer
async def set_final_mark(conn: Conn, ctx: RequestContext, answer_id: uuid.UUID, body: dict,
                         if_match: int | None) -> dict:
    v = await fetch_one(conn, "select id, suggested_total, suggested_criteria from grading.ai_verdict "
                              "where answer_id = %s and is_current", (answer_id,))
    marks = Decimal(str(body["marks"]))
    source = body.get("source")
    if source is None:
        if v and v["suggested_total"] is not None and Decimal(v["suggested_total"]) == marks and not body.get("criteria"):
            source = "accepted_ai"
        else:
            source = "overridden" if v else "manual"
    criteria = body.get("criteria") or (v["suggested_criteria"] if source == "accepted_ai" and v else None)
    existing = await fetch_one(conn, "select id, row_version from grading.final_mark where answer_id = %s for update",
                               (answer_id,))
    if existing is None:
        if if_match is not None:
            raise ApiError(412, "Precondition failed", "no final mark exists yet; omit If-Match")
        row = await fetch_one(
            conn, """insert into grading.final_mark (institution_id, answer_id, marks, criteria, source, ai_verdict_id,
                                                     reason, finalised_by)
                     values (%s, %s, %s, %s, %s, %s, %s, %s) returning *""",
            (ctx.institution_id, answer_id, marks, jsonb(criteria), source, v["id"] if v else None,
             body.get("reason"), ctx.user_id))
    else:
        if if_match is None:
            raise ApiError(428, "Precondition required", "send If-Match with the current row_version",
                           current_version=existing["row_version"])
        row = await fetch_one(
            conn, """update grading.final_mark set marks = %s, criteria = %s, source = %s, ai_verdict_id = %s, reason = %s
                      where answer_id = %s and row_version = %s returning *""",
            (marks, jsonb(criteria), source, v["id"] if v else None, body.get("reason"), answer_id, if_match))
        if row is None:
            raise conflict("someone else changed this mark; reload it", current_version=existing["row_version"])
    if body.get("make_anchor_candidate") or (v and v["suggested_total"] is not None
                                             and abs(Decimal(v["suggested_total"]) - marks) >= Decimal(2)):
        row["anchor_candidate"] = True   # large overrides become anchor candidates
    return row


async def bulk_accept(conn: Conn, ctx: RequestContext, question_id: uuid.UUID, confirmed: list[uuid.UUID]) -> dict:
    gate = await calibration_status(conn, question_id)
    if not gate["bulk_accept_unlocked"]:
        raise conflict("bulk accept is locked until High-tier agreement on the calibration set reaches 90%", gate=gate)
    candidates = [r["answer_id"] for r in await fetch_all(
        conn, """select v.answer_id from grading.ai_verdict v join intake.answer a on a.id = v.answer_id
                  where a.question_id = %s and v.is_current and v.tier = 'high' and v.suggested_total is not null
                    and not exists (select 1 from grading.final_mark f where f.answer_id = v.answer_id)""", (question_id,))]
    need = min(CONFIRM_SAMPLE, len(candidates))
    if len(set(confirmed) & set(candidates)) < need:
        raise unprocessable(f"confirm a sample of {need} High-tier answers first", sample=_sample(candidates, need))
    cur = await conn.execute(
        """insert into grading.final_mark (institution_id, answer_id, marks, criteria, source, ai_verdict_id, finalised_by)
           select v.institution_id, v.answer_id, v.suggested_total, v.suggested_criteria, 'accepted_ai', v.id, %s
             from grading.ai_verdict v
            where v.answer_id = any(%s) and v.is_current
              and not exists (select 1 from grading.final_mark f where f.answer_id = v.answer_id)""",
        (ctx.user_id, candidates))
    return {"question_id": question_id, "accepted": cur.rowcount}


def _sample(ids: list[uuid.UUID], n: int) -> list[uuid.UUID]:
    return sorted(ids, key=lambda i: str(i)[::-1])[:n]


async def accept_sample(conn: Conn, question_id: uuid.UUID) -> list[uuid.UUID]:
    ids = [r["answer_id"] for r in await fetch_all(
        conn, """select v.answer_id from grading.ai_verdict v join intake.answer a on a.id = v.answer_id
                  where a.question_id = %s and v.is_current and v.tier = 'high'
                    and not exists (select 1 from grading.final_mark f where f.answer_id = v.answer_id)""", (question_id,))]
    return _sample(ids, min(CONFIRM_SAMPLE, len(ids)))


# ------------------------------------------------------------------ calibration gate
async def calibration_start(conn: Conn, question_id: uuid.UUID) -> dict:
    """Blind set: 5 scripts or 5% per question, whichever is larger. AI marks are not returned."""
    rows = await fetch_all(conn, """select a.id, a.crop_blob_ids from intake.answer a
                                     join grading.ai_verdict v on v.answer_id = a.id and v.is_current
                                    where a.question_id = %s and a.attempted
                                    order by md5(a.id::text)""", (question_id,))
    if not rows:
        raise conflict("no graded answers for this question yet")
    n = min(len(rows), max(5, math.ceil(len(rows) * 0.05)))
    done = {r["answer_id"] for r in await fetch_all(
        conn, "select answer_id from grading.calibration_grade where question_id = %s", (question_id,))}
    items = []
    for r in rows[:n]:
        items.append({"answer_id": r["id"], "graded": r["id"] in done,
                      "image_urls": [await signed_url(conn, b) for b in dict.fromkeys(r["crop_blob_ids"] or [])]})
    return {"question_id": question_id, "sample_size": n, "items": items}


async def calibration_grade(conn: Conn, ctx: RequestContext, question_id: uuid.UUID, answer_id: uuid.UUID,
                            marks: Decimal) -> dict:
    v = await fetch_val(conn, "select id from grading.ai_verdict where answer_id = %s and is_current", (answer_id,))
    row = await fetch_one(
        conn, """insert into grading.calibration_grade (institution_id, question_id, answer_id, faculty_marks, ai_verdict_id, graded_by)
                 values (%s, %s, %s, %s, %s, %s)
                 on conflict (question_id, answer_id) do update set faculty_marks = excluded.faculty_marks,
                   ai_verdict_id = excluded.ai_verdict_id
                 returning id, answer_id, faculty_marks, within_tolerance""",
        (ctx.institution_id, question_id, answer_id, marks, v, ctx.user_id))
    return row


async def calibration_status(conn: Conn, question_id: uuid.UUID) -> dict:
    agg = await fetch_one(conn, "select * from grading.calibration_agreement where question_id = %s", (question_id,))
    graded = await fetch_val(conn, "select count(*) from grading.calibration_grade where question_id = %s", (question_id,))
    disagreements = await fetch_all(
        conn, """select c.answer_id, c.faculty_marks, v.suggested_total, v.tier from grading.calibration_grade c
                  join grading.ai_verdict v on v.id = c.ai_verdict_id
                 where c.question_id = %s and c.within_tolerance = false order by abs(c.faculty_marks - v.suggested_total) desc
                 limit 5""", (question_id,))
    pct = agg["high_agreement_pct"] if agg else None
    return {"question_id": question_id, "graded": graded, "high_n": agg["high_n"] if agg else 0,
            "high_agreement_pct": pct, "required_pct": GATE_PCT,
            "bulk_accept_unlocked": bool(agg and agg["bulk_accept_unlocked"] and agg["high_n"] > 0),
            "anchor_suggestions": disagreements}


async def add_anchor(conn: Conn, ctx: RequestContext, question_id: uuid.UUID, answer_id: uuid.UUID,
                     marks: Decimal, note: str | None) -> dict:
    rubric = await fetch_val(conn, "select id from assessment.rubric where question_id = %s and status = 'approved'",
                             (question_id,))
    if rubric is None:
        raise not_found("approved rubric")
    return await fetch_one(conn, """insert into assessment.rubric_anchor (institution_id, rubric_id, answer_id, marks, note)
                                    values (%s, %s, %s, %s, %s)
                                    on conflict (rubric_id, answer_id) do update set marks = excluded.marks, note = excluded.note
                                    returning *""", (ctx.institution_id, rubric, answer_id, marks, note))
