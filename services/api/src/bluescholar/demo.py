"""Offline end-to-end demo used by `bluescholar demo`.

Runs on the seed data (college A, offering CS301) through the real API, the
real job handlers and the real vision pipeline; only the LLM is the
deterministic FakeAdapter. Scans are synthesised from the generated booklet:
bubbles are shaded and a typed "answer" is written in each answer area.
"""

from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Any

import fitz
import typer

from bluescholar.intake import layout

ANSWERS = {
    "Q1": ["A stack is a LIFO structure: push adds on top, pop removes the top element.",
           "Stack: last in first out. Push and pop.",
           ""],  # third student leaves Q1 blank
    "Q2": ["Binary search halves the sorted range each step, so it runs in O(log n) time.",
           "Binary search checks the middle element and recurses on one half; O(log n).",
           "Search the middle of a sorted array, then half of it."],
}


def _step(msg: str) -> None:
    typer.secho(f"\n▶ {msg}", fg=typer.colors.CYAN, bold=True)


def _check(r: Any, ok: tuple[int, ...] = (200, 201, 202)) -> Any:
    if r.status_code not in ok:
        typer.secho(f"  HTTP {r.status_code} {r.request.method} {r.request.url.path}\n  {r.text[:1500]}", fg="red")
        raise typer.Exit(1)
    return r.json() if r.headers.get("content-type", "").startswith(("application/json", "application/problem")) else r


def synth_scans(booklet_pdf: bytes, labels: list[str], pages_per_student: int, n_students: int) -> bytes:
    """Shade the bubble for Q1 on inner page 1 and Q2 on inner page 2, write the answer text, and
    leave the remaining pages blank. Returns one PDF with all students' pages (as a scanner would)."""
    src = fitz.open(stream=booklet_pdf, filetype="pdf")
    out = fitz.open()
    per = 1 + pages_per_student
    bubbles = {b.label: b for b in layout.bubbles(labels)}
    for s in range(n_students):
        out.insert_pdf(src, from_page=s * per, to_page=s * per + per - 1)
        base = out.page_count - per
        for i, label in enumerate(labels[:pages_per_student]):
            page = out[base + 1 + i]
            text = ANSWERS.get(label, [""] * 3)[s % 3]
            b = bubbles[label]
            page.draw_circle((b.x, b.y), b.r - 1.5, color=(0, 0, 0), fill=(0, 0, 0))
            if text:
                page.insert_textbox(fitz.Rect(40, layout.answer_top(len(labels)) + 20, 555, 500), text, fontsize=14)
    # rasterise + re-wrap so the pipeline sees an image-only scan, like a real scanner's output
    scan = fitz.open()
    for p in out:
        pix = p.get_pixmap(dpi=150, colorspace=fitz.csGRAY)
        page = scan.new_page(width=p.rect.width, height=p.rect.height)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
    return scan.tobytes(deflate=True)


async def run(app_ctx, drain, users: dict[str, str], offering: str, n_students: int, out: Path) -> None:  # noqa: ANN001, PLR0915
    out.mkdir(parents=True, exist_ok=True)
    n_students = max(1, min(3, n_students))
    t0 = time.monotonic()
    async with app_ctx() as (client, a):
        H = {k: {"X-Dev-User": v} for k, v in users.items()}  # noqa: N806

        async def jobs(label: str) -> None:
            n = await drain(a)
            typer.echo(f"  ran {n} background job(s) ({label})")

        _step("Faculty creates an exam and enters the paper (CO-tagged)")
        exam = _check(await client.post(f"/v1/offerings/{offering}/exams", headers=H["faculty"],
                                        json={"name": f"CIA-1 demo {int(time.time())}", "max_marks": 10}))
        eid = exam["id"]
        paper = _check(await client.put(f"/v1/exams/{eid}/paper", headers=H["faculty"], json={
            "questions": [
                {"label": "Q1", "body": "Explain a stack and its two main operations.", "max_marks": 5, "cos": ["CO1"]},
                {"label": "Q2", "body": "Explain binary search and its time complexity.", "max_marks": 5, "cos": ["CO2"]},
            ], "max_marks": 10}))
        qids = {q["label"]: q["id"] for q in paper["questions"]}
        typer.echo(f"  exam {eid}: questions {list(qids)}")

        _step("AI drafts a rubric per question (fake LLM), faculty approves")
        for label, qid in qids.items():
            _check(await client.post(f"/v1/questions/{qid}/rubrics:draft", headers=H["faculty"], json={}))
        await jobs("draft_rubric")
        for label, qid in qids.items():
            rubrics = _check(await client.get(f"/v1/questions/{qid}/rubrics", headers=H["faculty"]))
            if not rubrics:
                typer.secho(f"  no rubric drafted for {label}", fg="red")
                raise typer.Exit(1)
            _check(await client.post(f"/v1/rubrics/{rubrics[0]['id']}:approve", headers=H["faculty"]))
            typer.echo(f"  {label}: {len(rubrics[0]['body']['criteria'])} criteria, total {rubrics[0]['total_marks']}")

        _step("Coordinator locks the paper; booklets are generated")
        _check(await client.post(f"/v1/exams/{eid}:lock", headers=H["hod"]))
        await jobs("generate_booklets")
        r = await client.get(f"/v1/exams/{eid}/booklets.pdf", headers=H["examcell"], follow_redirects=True)
        _check(r)
        (out / "booklets.pdf").write_bytes(r.content)
        typer.echo(f"  booklets.pdf: {len(r.content) // 1024} KB -> {out / 'booklets.pdf'}")

        _step(f"Exam cell uploads synthetic scans for {n_students} student(s)")
        from bluescholar.config import get_settings
        scans = synth_scans(r.content, list(qids), get_settings().booklet_pages, n_students)
        (out / "scans.pdf").write_bytes(scans)
        _check(await client.post(f"/v1/exams/{eid}/uploads:direct", headers=H["examcell"],
                                 files={"file": ("scans.pdf", io.BytesIO(scans), "application/pdf")}))
        await jobs("rasterize -> identify -> segment")
        summary = _check(await client.get(f"/v1/exams/{eid}/intake", headers=H["examcell"]))
        typer.echo("  intake: " + str(summary))
        exc = _check(await client.get(f"/v1/exams/{eid}/exceptions", headers=H["examcell"]))
        if exc:
            typer.echo(f"  {len(exc)} open exception(s): " + ", ".join(e["reason"] for e in exc))

        _step("Faculty estimates cost and starts AI grading (two passes per answer)")
        est = _check(await client.post(f"/v1/exams/{eid}/grading:estimate", headers=H["faculty"], json={}))
        typer.echo(f"  estimate: {est}")
        _check(await client.post(f"/v1/exams/{eid}/grading:start", headers=H["faculty"], json={}))
        await jobs("grade_answer")
        prog = _check(await client.get(f"/v1/exams/{eid}/grading", headers=H["faculty"]))
        typer.echo(f"  answers {prog['answers']}  tiers {prog['tiers']}  run {prog['run']['status'] if prog['run'] else None}")

        _step("Faculty reviews: accepts or overrides every AI suggestion")
        cursor, n_final = None, 0
        while True:
            q = _check(await client.get(f"/v1/exams/{eid}/review", headers=H["faculty"],
                                        params={"status": "pending", **({"cursor": cursor} if cursor else {})}))
            for item in q["items"]:
                marks = item["suggested_total"] if item["suggested_total"] is not None else 0
                body = {"marks": float(marks)}
                if item["suggested_total"] is None:
                    body["reason"] = "no AI suggestion (blocking flag); graded manually"
                _check(await client.put(f"/v1/answers/{item['answer_id']}/final-mark", headers=H["faculty"], json=body))
                n_final += 1
                typer.echo(f"  {item['roll_no']} {item['question_label']}: tier={item['tier']} "
                           f"AI={item['suggested_total']} -> final {marks}")
            cursor = q.get("next_cursor")
            if not cursor:
                break
        typer.echo(f"  {n_final} final mark(s) written")

        _step("Coordinator publishes; attainment is computed from final marks")
        _check(await client.post(f"/v1/exams/{eid}:publish", headers=H["hod"]))
        await jobs("compute_attainment")
        att = _check(await client.get(f"/v1/offerings/{offering}/attainment", headers=H["faculty"]))
        if not att["cos"]:
            typer.secho("  no attainment snapshot was produced (see `bluescholar jobs list --status failed`)", fg="red")
            raise typer.Exit(1)
        for c in att["cos"]:
            typer.echo(f"  {c['code']}: direct {c['direct']}  final {c['final']}{'  (below target)' if c['below_target'] else ''}")
        for p in att["pos"]:
            typer.echo(f"  {p['code']}: {p['value']}")

        _step("Exports")
        for kind, fmt, scope in (("marks_sheet", "xlsx", {"offering_id": offering, "exam_id": eid}),
                                 ("co_attainment", "pdf", {"offering_id": offering}),
                                 ("po_attainment", "xlsx", {"offering_id": offering})):
            ex = _check(await client.post("/v1/exports", headers=H["faculty"],
                                          json={"kind": kind, "format": fmt, "scope": scope}))
            await jobs("build_export")
            ex = _check(await client.get(f"/v1/exports/{ex['id']}", headers=H["faculty"]))
            if ex["status"] != "ready":
                typer.secho(f"  {kind}: {ex['status']}", fg="red")
                continue
            f = await client.get(ex["url"].split("bluescholar.local")[-1].replace(get_settings().public_base_url, ""))
            path = out / f"{kind}.{fmt}"
            path.write_bytes(f.content)
            typer.echo(f"  {kind}.{fmt}: {len(f.content)} bytes -> {path}")

        usage = _check(await client.get("/v1/usage", headers=H["admin"]))
        calls = sum(r["calls"] for r in usage["by_purpose"])
        typer.secho(f"\n✔ demo finished in {time.monotonic() - t0:.1f}s; {calls} LLM call(s) metered this month",
                    fg="green", bold=True)
