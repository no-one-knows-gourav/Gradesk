"""API side of intake: signed uploads, completion, dashboard, exceptions, absentees."""

from __future__ import annotations

import hashlib
import uuid

from bluescholar.core.db import Conn, RequestContext, enqueue_job, fetch_all, fetch_one, fetch_val, jsonb
from bluescholar.core.errors import conflict, not_found, unprocessable
from bluescholar.core.storage import LocalStorage, get_storage, object_key, register_blob
from bluescholar.intake.pipeline import refresh_script_state

ACCEPTED = {"application/pdf": ".pdf", "image/webp": ".webp", "image/png": ".png", "image/jpeg": ".jpg"}
INTAKE_STATES = ("locked", "intake", "grading", "review")


async def _exam_for_intake(conn: Conn, exam_id: uuid.UUID) -> dict:
    exam = await fetch_one(conn, "select id, state, offering_id from assessment.exam where id = %s", (exam_id,))
    if exam is None:
        raise not_found("exam")
    if exam["state"] not in INTAKE_STATES:
        raise conflict(f"scripts can be uploaded once the exam is locked (exam is {exam['state']})")
    return exam


async def create_uploads(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, files: list[dict]) -> list[dict]:
    """One upload_batch per file; returns signed PUT URLs (files never pass through the API)."""
    await _exam_for_intake(conn, exam_id)
    out = []
    for f in files:
        ct = f.get("content_type", "application/pdf")
        if ct not in ACCEPTED:
            raise unprocessable(f"unsupported file type {ct}")
        key = object_key(ctx.institution_id, "scan_pdf" if ct == "application/pdf" else "page_image", ACCEPTED[ct])
        blob = await register_blob(conn, ctx.institution_id, "scan_pdf" if ct == "application/pdf" else "page_image",
                                   key, ct, f.get("size"))
        batch = await fetch_val(conn, """insert into intake.upload_batch (institution_id, exam_id, blob_id, original_filename, uploaded_by)
                                         values (%s, %s, %s, %s, %s) returning id""",
                                (ctx.institution_id, exam_id, blob, f.get("filename"), ctx.user_id))
        out.append({"upload_id": batch, "blob_id": blob, "put_url": await get_storage().signed_put(key),
                    "content_type": ct})
    return out


async def upload_direct(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, filename: str, content_type: str,
                        data: bytes) -> dict:
    """CLI/server-side path: store the bytes now and complete in one call."""
    [u] = await create_uploads(conn, ctx, exam_id, [{"filename": filename, "content_type": content_type,
                                                     "size": len(data)}])
    key = await fetch_val(conn, "select object_key from platform.blob where id = %s", (u["blob_id"],))
    await get_storage().put(key, data, content_type)
    await conn.execute("update platform.blob set sha256 = %s, byte_size = %s where id = %s",
                       (hashlib.sha256(data).digest(), len(data), u["blob_id"]))
    return await complete(conn, ctx, u["upload_id"])


async def complete(conn: Conn, ctx: RequestContext, upload_id: uuid.UUID) -> dict:
    b = await fetch_one(conn, "select * from intake.upload_batch where id = %s for update", (upload_id,))
    if b is None:
        raise not_found("upload")
    if b["status"] != "uploading":
        return {"upload_id": upload_id, "status": b["status"]}
    await _exam_for_intake(conn, b["exam_id"])
    key = await fetch_val(conn, "select object_key from platform.blob where id = %s", (b["blob_id"],))
    storage = get_storage()
    if isinstance(storage, LocalStorage) and not storage._path(key).exists():  # noqa: SLF001
        raise conflict("the file has not been uploaded to the signed URL yet")
    await conn.execute("update intake.upload_batch set status = 'received' where id = %s", (upload_id,))
    # the worker moves the exam from locked to intake when it starts (exam cell cannot edit exams)
    await enqueue_job(conn, "rasterize_batch", {"upload_batch_id": upload_id}, f"rasterize_batch:{upload_id}")
    return {"upload_id": upload_id, "status": "received"}


async def summary(conn: Conn, exam_id: uuid.UUID) -> dict:
    exam = await fetch_one(conn, "select id, state, offering_id from assessment.exam where id = %s", (exam_id,))
    if exam is None:
        raise not_found("exam")
    batches = await fetch_all(conn, """select id, original_filename, status, page_count, created_at
                                        from intake.upload_batch where exam_id = %s order by created_at""", (exam_id,))
    scripts = await fetch_all(conn, "select state, count(*) as n from intake.script where exam_id = %s group by state",
                              (exam_id,))
    missing = await fetch_all(conn, """
        select s.id as student_id, s.roll_no::text, s.full_name from academic.enrolment e
          join academic.student s on s.id = e.student_id
         where e.offering_id = %s and e.status = 'enrolled'
           and not exists (select 1 from intake.script sc where sc.exam_id = %s and sc.student_id = s.id)
         order by s.roll_no""", (exam["offering_id"], exam_id))
    answers = await fetch_all(conn, """select a.state, count(*) as n from intake.answer a
                                        join intake.script s on s.id = a.script_id where s.exam_id = %s group by a.state""",
                              (exam_id,))
    open_ex = await fetch_val(conn, "select count(*) from intake.intake_exception where exam_id = %s and status = 'open'",
                              (exam_id,))
    return {"exam_id": exam_id, "exam_state": exam["state"], "uploads": batches,
            "scripts": {r["state"]: r["n"] for r in scripts}, "answers": {r["state"]: r["n"] for r in answers},
            "open_exceptions": open_ex, "students_without_script": missing}


async def exceptions(conn: Conn, exam_id: uuid.UUID, status: str = "open") -> list[dict]:
    rows = await fetch_all(conn, """select e.*, p.image_blob_id, p.batch_page_no from intake.intake_exception e
                                     left join intake.page p on p.id = e.page_id
                                    where e.exam_id = %s and e.status = %s order by e.created_at""", (exam_id, status))
    from bluescholar.core.storage import signed_url
    for r in rows:
        r["page_url"] = await signed_url(conn, r["image_blob_id"]) if r["image_blob_id"] else None
    return rows


async def resolve(conn: Conn, ctx: RequestContext, exception_id: uuid.UUID, body: dict) -> dict:
    """Actions: dismiss | assign_student {student_id} | assign_page {script_id, script_page_no?, bubbles?}.
    Resolving re-runs only the affected script."""
    ex = await fetch_one(conn, "select * from intake.intake_exception where id = %s for update", (exception_id,))
    if ex is None:
        raise not_found("exception")
    if ex["status"] != "open":
        raise conflict("exception already closed")
    action = body.get("action")
    script_id = ex["script_id"]
    if action == "assign_student":
        if script_id is None:
            raise unprocessable("this exception has no script; use assign_page")
        sid = uuid.UUID(body["student_id"])
        taken = await fetch_val(conn, "select id from intake.script where exam_id = %s and student_id = %s and id <> %s",
                                (ex["exam_id"], sid, script_id))
        if taken:
            raise conflict("that student already has a script for this exam", script_id=str(taken))
        await conn.execute("update intake.script set student_id = %s where id = %s", (sid, script_id))
    elif action == "assign_page":
        if ex["page_id"] is None:
            raise unprocessable("this exception has no page")
        script_id = uuid.UUID(body["script_id"])
        await conn.execute("""update intake.page set script_id = %s, kind = 'answer', state = 'identified',
                                script_page_no = coalesce(%s, script_page_no), bubbles = coalesce(%s, bubbles)
                              where id = %s""",
                           (script_id, body.get("script_page_no"), body.get("bubbles"), ex["page_id"]))
    elif action != "dismiss":
        raise unprocessable("action must be dismiss, assign_student or assign_page")

    await conn.execute("""update intake.intake_exception set status = %s, resolution = %s, resolved_by = %s,
                          resolved_at = now() where id = %s""",
                       ("dismissed" if action == "dismiss" else "resolved", jsonb(body), ctx.user_id, exception_id))
    state = None
    if script_id:
        await conn.execute("update intake.script set state = 'assembling' where id = %s and state = 'needs_attention'",
                           (script_id,))
        state = await refresh_script_state(conn, ctx, script_id)
        if state == "ready":
            await enqueue_job(conn, "segment_script", {"script_id": script_id}, f"segment_script:{script_id}:{uuid.uuid4()}")
    return {"id": exception_id, "status": "resolved", "script_state": state}


async def mark_absent(conn: Conn, ctx: RequestContext, exam_id: uuid.UUID, student_ids: list[uuid.UUID]) -> dict:
    await _exam_for_intake(conn, exam_id)
    n = 0
    for sid in student_ids:
        cur = await conn.execute(
            """insert into intake.script (institution_id, exam_id, student_id, state, is_absent)
               select %s, %s, %s, 'absent', true
                where not exists (select 1 from intake.script where exam_id = %s and student_id = %s)""",
            (ctx.institution_id, exam_id, sid, exam_id, sid))
        n += cur.rowcount
    return {"marked_absent": n}
