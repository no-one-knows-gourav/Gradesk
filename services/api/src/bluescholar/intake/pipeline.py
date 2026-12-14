"""Intake jobs (HLD module 4): rasterize_batch -> identify_pages -> segment_script.

1. Upload     — the exam cell PUTs a PDF (or browser-rasterised page images) to a signed URL.
2. Rasterise  — 200 dpi grayscale, deskew, blur/contrast check; pages stored as WebP.
3. Identify   — QR on covers (signed exam+student) and inner pages (exam+page no); bubbles.
4. Assemble   — pages between two covers form one script; duplicates, gaps, unknown
                students and wrong-exam pages go to the exceptions queue.
5. Segment    — bubbles assign pages to questions (no bubble = continues the previous
                question); answer-area crops are cut per answer.
Anything the machine cannot resolve is parked with the exam cell, never guessed.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict

from bluescholar.core.db import Conn, Database, RequestContext, enqueue_job, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.storage import read_blob, store_blob
from bluescholar.core.vault import parse_cover, parse_page
from bluescholar.intake import layout, vision

log = logging.getLogger(__name__)


async def question_layout(conn: Conn, exam_id: uuid.UUID) -> tuple[list[str], dict[str, list[dict]]]:
    """Top-level labels (bubble order) and the leaves under each top-level question."""
    rows = await fetch_all(conn, """
        with recursive t as (
          select id, id as top_id, label, is_leaf, choice_group_id, max_marks, sort_order, parent_id
            from assessment.question where exam_id = %s and parent_id is null
          union all
          select q.id, t.top_id, q.label, q.is_leaf, coalesce(q.choice_group_id, t.choice_group_id), q.max_marks,
                 q.sort_order, q.parent_id
            from assessment.question q join t on q.parent_id = t.id)
        select t.*, top.label as top_label, top.sort_order as top_order from t
          join assessment.question top on top.id = t.top_id
         order by top.sort_order, top.label, t.sort_order, t.label""", (exam_id,))
    labels: list[str] = []
    leaves: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["top_label"] not in labels:
            labels.append(r["top_label"])
        if r["is_leaf"]:
            leaves[r["top_label"]].append(r)
    return labels, leaves


async def _open_exception(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, reason: str, detail: dict,
                          script_id: uuid.UUID | None = None, page_id: uuid.UUID | None = None) -> None:
    exists = await fetch_val(conn, """select 1 from intake.intake_exception where exam_id = %s and reason = %s
                                       and status in ('open','dismissed') and script_id is not distinct from %s
                                       and page_id is not distinct from %s""", (exam_id, reason, script_id, page_id))
    if not exists:
        await conn.execute("""insert into intake.intake_exception (institution_id, exam_id, script_id, page_id, reason, detail)
                              values (%s, %s, %s, %s, %s, %s)""",
                           (ctx.institution_id, exam_id, script_id, page_id, reason, jsonb(detail)))


# ---------------------------------------------------------------------- step 2
async def rasterize_batch(db: Database, job: dict) -> None:
    ctx = RequestContext.system(job["institution_id"])
    batch_id = uuid.UUID(job["payload"]["upload_batch_id"])
    async with db.tx(ctx, pool="worker") as conn:
        batch = await fetch_one(conn, """select b.*, bl.content_type from intake.upload_batch b
                                          join platform.blob bl on bl.id = b.blob_id where b.id = %s""", (batch_id,))
        if batch is None or batch["status"] in ("done",):
            return
        await conn.execute("update intake.upload_batch set status = 'rasterising' where id = %s", (batch_id,))
        await conn.execute("update assessment.exam set state = 'intake' where id = %s and state = 'locked'",
                           (batch["exam_id"],))
        data = await read_blob(conn, batch["blob_id"])

    if batch["content_type"] == "application/pdf":
        pages = vision.rasterize_pdf(data)
    else:
        pages = iter([vision.normalise_size(vision.decode_image(data))])

    n = 0
    for n, img in enumerate(pages, start=1):
        img = vision.deskew(img)
        q = vision.quality(img)
        async with db.tx(ctx, pool="worker") as conn:
            if await fetch_val(conn, "select 1 from intake.page where upload_batch_id = %s and batch_page_no = %s",
                               (batch_id, n)):
                continue  # retried job: page already stored
            blob = await store_blob(conn, ctx.institution_id, "page_image", vision.encode_webp(img, 80, 1700),
                                    "image/webp", ".webp")
            await conn.execute("""insert into intake.page (institution_id, upload_batch_id, batch_page_no, image_blob_id, quality)
                                  values (%s, %s, %s, %s, %s)""",
                               (ctx.institution_id, batch_id, n, blob, jsonb(q.as_dict())))
        del img
    async with db.tx(ctx, pool="worker") as conn:
        await conn.execute("update intake.upload_batch set page_count = %s where id = %s", (n, batch_id))
        await enqueue_job(conn, "identify_pages", {"upload_batch_id": batch_id}, f"identify_pages:{batch_id}")


# ---------------------------------------------------------------------- steps 3 + 4
async def identify_pages(db: Database, job: dict) -> None:
    ctx = RequestContext.system(job["institution_id"])
    batch_id = uuid.UUID(job["payload"]["upload_batch_id"])
    async with db.tx(ctx, pool="worker") as conn:
        batch = await fetch_one(conn, "select * from intake.upload_batch where id = %s", (batch_id,))
        exam_id = batch["exam_id"]
        labels, _ = await question_layout(conn, exam_id)
        pages = await fetch_all(conn, """select id, batch_page_no, image_blob_id, quality, state from intake.page
                                          where upload_batch_id = %s order by batch_page_no""", (batch_id,))
    bubbles = layout.bubbles(labels)

    for p in pages:
        if p["state"] != "rasterised":
            continue
        async with db.tx(ctx, pool="worker") as conn:
            img = vision.decode_image(await read_blob(conn, p["image_blob_id"]))
            codes = vision.read_qr_codes(img)
            kind, page_no, payload, marks, ambiguous = "unknown", None, None, [], []
            for code in codes:
                if code.startswith("BS1|"):
                    kind, payload = "cover", code
                    break
                if code.startswith("BSP|"):
                    kind, payload = "answer", code
                    parsed = parse_page(code)
                    page_no = parsed[1] if parsed else None
            if kind == "answer":
                marks, ambiguous = vision.shaded(vision.bubble_fill(img, bubbles))
            await conn.execute("""update intake.page set kind = %s, qr_payload = %s, script_page_no = %s, bubbles = %s,
                                  state = 'identified', quality = quality || %s where id = %s""",
                               (kind, payload, page_no, marks, jsonb({"ambiguous": ambiguous}), p["id"]))
        del img

    async with db.tx(ctx, pool="worker") as conn:
        scripts = await assemble(conn, ctx, batch_id, exam_id)
        await conn.execute("update intake.upload_batch set status = 'done' where id = %s", (batch_id,))
        for sid, state in scripts.items():
            if state == "ready":
                await enqueue_job(conn, "segment_script", {"script_id": sid}, f"segment_script:{sid}:{uuid.uuid4()}")


async def assemble(conn: Conn, ctx: RequestContext, batch_id: uuid.UUID, exam_id: uuid.UUID) -> dict[uuid.UUID, str]:
    pages = await fetch_all(conn, """select * from intake.page where upload_batch_id = %s and script_id is null
                                      order by batch_page_no""", (batch_id,))
    enrolled = {r["student_id"] for r in await fetch_all(
        conn, """select e.student_id from academic.enrolment e join assessment.exam x on x.offering_id = e.offering_id
                  where x.id = %s and e.status = 'enrolled'""", (exam_id,))}
    structured = bool(await fetch_val(conn, "select count(*) from assessment.cover_sheet where exam_id = %s", (exam_id,)))
    scripts: dict[uuid.UUID, str] = {}
    current: uuid.UUID | None = None
    for p in pages:
        if p["kind"] == "cover":
            parsed = parse_cover(p["qr_payload"] or "")
            if parsed is None or parsed[0] != exam_id:
                reason = "wrong_exam" if parsed else "unreadable_qr"
                await _open_exception(conn, ctx, exam_id, reason, {"batch_page_no": p["batch_page_no"],
                                                                   "detail": "cover signature invalid or another exam"},
                                      page_id=p["id"])
                await conn.execute("update intake.page set state = 'needs_attention' where id = %s", (p["id"],))
                current = None
                continue
            student = parsed[1]
            dup = await fetch_val(conn, "select id from intake.script where exam_id = %s and student_id = %s",
                                  (exam_id, student))
            current = await fetch_val(
                conn, """insert into intake.script (institution_id, exam_id, student_id, upload_batch_id, state)
                         values (%s, %s, %s, %s, 'assembling') returning id""",
                (ctx.institution_id, exam_id, None if (dup or student not in enrolled) else student, batch_id))
            scripts[current] = "assembling"
            if dup:
                await _open_exception(conn, ctx, exam_id, "duplicate_student",
                                      {"student_id": str(student), "existing_script_id": str(dup)}, script_id=current)
            elif student not in enrolled:
                await _open_exception(conn, ctx, exam_id, "unknown_student", {"student_id": str(student)},
                                      script_id=current)
            await conn.execute("update intake.page set script_id = %s, script_page_no = null where id = %s",
                               (current, p["id"]))
            continue

        if current is None:
            await _open_exception(conn, ctx, exam_id, "unknown_student",
                                  {"batch_page_no": p["batch_page_no"], "detail": "page before any cover sheet"},
                                  page_id=p["id"])
            await conn.execute("update intake.page set state = 'needs_attention' where id = %s", (p["id"],))
            continue
        await conn.execute("update intake.page set script_id = %s where id = %s", (current, p["id"]))
        if p["kind"] == "answer":
            parsed = parse_page(p["qr_payload"] or "")
            if parsed and parsed[0] != exam_id:
                await _open_exception(conn, ctx, exam_id, "wrong_exam", {"batch_page_no": p["batch_page_no"]},
                                      script_id=current, page_id=p["id"])
        elif structured:
            await _open_exception(conn, ctx, exam_id, "unreadable_qr", {"batch_page_no": p["batch_page_no"]},
                                  script_id=current, page_id=p["id"])
        if (p["quality"] or {}).get("ambiguous"):
            await _open_exception(conn, ctx, exam_id, "ambiguous_bubbles",
                                  {"labels": p["quality"]["ambiguous"], "batch_page_no": p["batch_page_no"]},
                                  script_id=current, page_id=p["id"])
        if (p["quality"] or {}).get("ok") is False:
            await _open_exception(conn, ctx, exam_id, "low_quality", {"quality": p["quality"]},
                                  script_id=current, page_id=p["id"])

    for sid in scripts:
        scripts[sid] = await refresh_script_state(conn, ctx, sid)
    return scripts


async def refresh_script_state(conn: Conn, ctx: RequestContext, script_id: uuid.UUID) -> str:
    """Page-gap check, then ready (no open exceptions) or needs_attention."""
    s = await fetch_one(conn, "select * from intake.script where id = %s", (script_id,))
    nos = [r["script_page_no"] for r in await fetch_all(
        conn, "select script_page_no from intake.page where script_id = %s and kind = 'answer' and script_page_no is not null",
        (script_id,))]
    if nos:
        missing = sorted(set(range(1, max(nos) + 1)) - set(nos))
        if missing:
            await _open_exception(conn, ctx, s["exam_id"], "page_gap", {"missing_pages": missing}, script_id=script_id)
    count = await fetch_val(conn, "select count(*) from intake.page where script_id = %s", (script_id,))
    open_ex = await fetch_val(conn, "select count(*) from intake.intake_exception where script_id = %s and status = 'open'",
                              (script_id,))
    state = "needs_attention" if open_ex or s["student_id"] is None else "ready"
    if s["state"] in ("grading", "finalised", "absent"):
        state = s["state"]
    await conn.execute("update intake.script set state = %s, page_count = %s where id = %s",
                       (state, count, script_id))
    return state


# ---------------------------------------------------------------------- step 5
async def segment_script(db: Database, job: dict) -> None:
    ctx = RequestContext.system(job["institution_id"])
    script_id = uuid.UUID(job["payload"]["script_id"])
    async with db.tx(ctx, pool="worker") as conn:
        s = await fetch_one(conn, "select * from intake.script where id = %s", (script_id,))
        if s is None or s["state"] != "ready":
            return
        exam_id = s["exam_id"]
        labels, leaves = await question_layout(conn, exam_id)
        pages = await fetch_all(conn, """select * from intake.page where script_id = %s and kind <> 'cover'
                                          order by coalesce(script_page_no, 32767), batch_page_no""", (script_id,))
        top = layout.answer_top(len(labels))

        pages_for: dict[str, list[uuid.UUID]] = defaultdict(list)
        crops_for: dict[str, list[uuid.UUID]] = defaultdict(list)
        previous: list[str] = []
        for p in pages:
            marked = [b for b in (p["bubbles"] or []) if b in labels] or previous
            if not marked:
                continue                     # leading page with nothing shaded: rough work
            img = vision.decode_image(await read_blob(conn, p["image_blob_id"]))
            crop = await store_blob(conn, ctx.institution_id, "answer_crop",
                                    vision.encode_webp(vision.crop_answer_area(img, top)), "image/webp", ".webp")
            for label in marked:
                pages_for[label].append(p["id"])
                crops_for[label].append(crop)
            previous = marked
            await conn.execute("update intake.page set state = 'segmented' where id = %s", (p["id"],))

        for label in labels:
            for leaf in leaves[label]:
                has_pages = bool(pages_for.get(label))
                attempted = has_pages or leaf["choice_group_id"] is None
                await conn.execute(
                    """insert into intake.answer (institution_id, script_id, question_id, page_ids, crop_blob_ids, state, attempted)
                       values (%s, %s, %s, %s, %s, %s, %s)
                       on conflict (script_id, question_id) do update
                         set page_ids = excluded.page_ids, crop_blob_ids = excluded.crop_blob_ids,
                             state = case when intake.answer.state in ('finalised','suggested','grading')
                                          then intake.answer.state else excluded.state end,
                             attempted = excluded.attempted""",
                    (ctx.institution_id, script_id, leaf["id"], pages_for.get(label, []), crops_for.get(label, []),
                     "ready" if attempted else "not_attempted", attempted))
        await conn.execute("update intake.script set state = 'ready' where id = %s", (script_id,))

        run = await fetch_one(conn, """select id from grading.grading_run where exam_id = %s and status = 'running'
                                        order by created_at desc limit 1""", (exam_id,))
        if run:  # grading already running: grade this late script too
            for a in await fetch_all(conn, "select id from intake.answer where script_id = %s and state = 'ready'",
                                     (script_id,)):
                await enqueue_job(conn, "grade_answer", {"answer_id": a["id"], "grading_run_id": run["id"]},
                                  f"grade_answer:{a['id']}:{run['id']}", max_attempts=5)
