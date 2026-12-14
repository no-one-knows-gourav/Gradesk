"""BlueScholar AI workflow, ingestion to attainment outputs, as one LangGraph graph.

One node per card of the FigJam board "BlueScholar AI workflow: ingestion to attainment
outputs" (N01-N20). Each node drives the real system through the in-process API and runs
the background jobs it queued, exactly as `bluescholar demo` does, so every AI step runs
its own agent graph (mapping_suggest, paper_extract, rubric_draft, grading) on the
college's key and is traced in LangSmith.

    1 Ingestion and setup     n01_outcome_map_import || n04_roster_import
                              n02_paper_structuring_and_rubric_drafts -> n03_rubric_approval_and_lock
                              -> n05_booklets -> n06_script_intake
    2 AI grading suggestions  n07_n11_ai_grading  (context, gateway, 2 vision passes, validation, tiering)
    3 Professor approval      n12_calibration_gate -> n13_review_queue
    4 Final grading           n14_final_marks || n15_external_marks_import -> n16_publish_and_lock
    5 Attainment              n17_attainment_engine -> n18_gap_review || n19_student_skill_record
    6 Outputs                 n20_reports_and_exports

Human gates (N03, N12, N13, N16, N18) run automatically with `gates: "auto"`: rubrics are
approved, every AI suggestion is accepted, the AI mark stands in for the faculty blind
grade. With `gates: "pause"` the run stops at each gate (LangGraph interrupt) and resumes
with the decisions you send.

This writes to the database it is pointed at (like the demo): use the dev database with the
seed data. It needs DEV_AUTH=true (set by `bluescholar studio`). Output holds ids, counts and
attainment numbers only, never student names or roll numbers.
"""

from __future__ import annotations

import asyncio
import csv
import io
import operator
import time
from contextlib import AsyncExitStack
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

SEED_USERS = {"admin": "00000000-0000-7000-8000-00000000a001", "hod": "00000000-0000-7000-8000-00000000a002",
              "faculty": "00000000-0000-7000-8000-00000000a003", "examcell": "00000000-0000-7000-8000-00000000a004"}
SEED_OFFERING = "00000000-0000-7000-8000-0000000000ab"

DEFAULT_PAPER = [
    {"label": "Q1", "body": "Explain a stack and its two main operations.", "max_marks": 5, "cos": ["CO1"]},
    {"label": "Q2", "body": "Explain binary search and its time complexity.", "max_marks": 5, "cos": ["CO2"]},
]


def _merge(a: dict | None, b: dict | None) -> dict:
    return {**(a or {}), **(b or {})}


class WorkflowState(TypedDict, total=False):
    # ---- inputs (all optional) ----
    offering_id: str                 # default: seed offering CS301
    paper_text: str | None           # Input: question paper; extracted by AI (N02). Default: DEFAULT_PAPER typed in
    model_answers: dict[str, str]    # Input: model answer per question label
    students: int                    # synthetic scripts to write, 1-3 (Input: scanned answer scripts)
    external_marks: bool             # run N15 with a synthetic external exam (default true)
    indirect: dict[str, float]       # Input: indirect attainment per CO code (0-3), e.g. {"CO1": 2.4}
    gates: str                       # "auto" (default) or "pause" at every human gate
    # ---- produced ----
    steps: Annotated[list[str], operator.add]
    ids: Annotated[dict, _merge]
    results: Annotated[dict, _merge]


# ============================================================================ runtime: in-process API
_stack: AsyncExitStack | None = None
_client: Any = None
_app: Any = None
_lock = asyncio.Lock()


async def _api() -> Any:
    global _stack, _client, _app
    async with _lock:
        if _client is None:
            import httpx

            from bluescholar.config import get_settings
            from bluescholar.main import create_app

            if not get_settings().dev_auth:
                raise RuntimeError("the bluescholar workflow needs DEV_AUTH=true (run it with `bluescholar studio`)")
            _app = create_app(run_jobs=False)
            _stack = AsyncExitStack()
            await _stack.enter_async_context(_app.router.lifespan_context(_app))
            _client = await _stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=_app), base_url="http://bluescholar.local", timeout=600))
    return _client


async def _drain() -> int:
    import bluescholar.jobs.handlers  # noqa: F401
    from bluescholar.jobs.runner import JobRunner

    await _api()
    return await JobRunner(_app.state.db, concurrency=4).drain()


async def _call(method: str, path: str, as_: str, ok: tuple[int, ...] = (200, 201, 202), **kw: Any) -> Any:
    c = await _api()
    r = await c.request(method, path, headers={"X-Dev-User": SEED_USERS[as_]}, **kw)
    if r.status_code not in ok:
        raise RuntimeError(f"{method} {path} -> HTTP {r.status_code}: {r.text[:800]}")
    ct = r.headers.get("content-type", "")
    return r.json() if ct.startswith(("application/json", "application/problem")) else r


def _gate(state: WorkflowState, gate: str, info: dict) -> Any:
    """Human gate: None in auto mode, else whatever the user resumes with."""
    if state.get("gates", "auto") != "pause":
        return None
    return interrupt({"gate": gate, **info})


def _off(state: WorkflowState) -> str:
    return state.get("offering_id") or SEED_OFFERING


async def _import(kind: str, filename: str, data: bytes, params: dict, as_: str) -> dict:
    import json

    imp = await _call("POST", "/v1/imports", as_, data={"kind": kind, "params": json.dumps(params)},
                      files={"file": (filename, data)})
    await _drain()
    got = await _call("GET", f"/v1/imports/{imp['id']}", as_)
    if got["status"] != "validated":
        raise RuntimeError(f"{kind} import {got['status']}: {got.get('errors')}")
    return await _call("POST", f"/v1/imports/{imp['id']}:commit", as_, json={})


# ============================================================================ 1 · Ingestion and setup
async def n01_outcome_map_import(state: WorkflowState) -> dict:
    """N01 · Outcome map import (Input: NBA outcome workbook from IQAC/HoD).
    Sheets scored on header patterns; mapping_suggest (AI, headers only) fills gaps;
    validate, preview, commit in one transaction (upsert on program and code)."""
    from openpyxl import Workbook

    offs = await _call("GET", "/v1/offerings", "hod")
    off = next(o for o in offs if o["id"] == _off(state))
    pid = off["program_id"]
    outcomes = await _call("GET", f"/v1/programs/{pid}/outcomes", "hod")
    courses = await _call("GET", f"/v1/programs/{pid}/courses", "hod")
    matrix = await _call("GET", f"/v1/programs/{pid}/matrix", "hod")
    # The college workbook: here rebuilt from the program's current outcome map, so the import is a no-op upsert.
    wb = Workbook()
    ws = wb.active
    ws.title = "Programme Outcomes"
    ws.append(["Code", "Kind", "Statement"])
    for o in outcomes:
        ws.append([o["code"], o["kind"].upper(), o["statement"]])
    ws = wb.create_sheet("Courses")
    ws.append(["Course Code", "Course Name", "Semester", "Credits"])
    for c in courses:
        ws.append([c["code"], c["name"], c["semester"], 4])
    ws = wb.create_sheet("Course Outcomes")
    ws.append(["Course Code", "CO", "Statement"])
    for c in courses:
        for co in c["cos"]:
            ws.append([c["code"], co["code"], co["statement"]])
    po_codes = [o["code"] for o in outcomes]
    ws = wb.create_sheet("CO-PO Matrix")
    ws.append(["Course Code", "CO", *po_codes])
    cells = {(m["course_code"], m["co_code"], m["outcome_code"]): m["strength"] for m in matrix["cells"]}
    for c in courses:
        for co in c["cos"]:
            ws.append([c["code"], co["code"], *[cells.get((c["code"], co["code"], p), "-") for p in po_codes]])
    buf = io.BytesIO()
    wb.save(buf)
    res = await _import("accreditation", "nba_outcomes.xlsx", buf.getvalue(), {"program_id": pid}, "hod")
    return {"steps": ["N01 outcome map import"], "ids": {"program_id": pid, "term_id": off["term_id"],
                                                         "course_code": off["course_code"]},
            "results": {"n01_outcome_map": {k: v for k, v in res.items() if k != "id"}}}


async def n04_roster_import(state: WorkflowState) -> dict:
    """N04 · Roster import (Input: student roster from the exam cell). Map columns, check roll
    numbers, diff (added, removed, moved), commit."""
    offs = await _call("GET", "/v1/offerings", "hod")
    off = next(o for o in offs if o["id"] == _off(state))
    students = await _call("GET", f"/v1/offerings/{off['id']}/students", "faculty")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Roll No", "Name", "Course Code", "Section"])
    for s in students:
        if s["status"] == "enrolled":
            w.writerow([s["roll_no"], s["full_name"], off["course_code"], off["section"]])
    res = await _import("roster", "roster.csv", buf.getvalue().encode(),
                        {"program_id": off["program_id"], "term_id": off["term_id"]}, "admin")
    return {"steps": ["N04 roster import"],
            "results": {"n04_roster": {"enrolled": sum(1 for s in students if s["status"] == "enrolled"),
                                       **{k: v for k, v in res.items() if k not in ("id", "students")}}}}


async def n02_paper_structuring_and_rubric_drafts(state: WorkflowState) -> dict:
    """N02 · Paper structuring (AI: paper_extract), CO tagging (faculty), rubric drafting
    (AI: rubric_draft, validator: criteria sum to the question max)."""
    off = _off(state)
    exam = await _call("POST", f"/v1/offerings/{off}/exams", "faculty",
                       json={"name": f"CIA workflow {int(time.time())}", "max_marks": 10})
    eid = exam["id"]
    extracted = None
    if state.get("paper_text"):
        await _call("POST", f"/v1/exams/{eid}/paper:extract", "faculty", json={"text": state["paper_text"]})
        await _drain()
        extracted = await _call("GET", f"/v1/exams/{eid}/paper", "faculty")
    # Faculty correct the AI draft and tag every leaf to a CO.
    questions = []
    cos = ["CO1", "CO2"]
    for i, q in enumerate((extracted or {}).get("questions") or DEFAULT_PAPER):
        questions.append({"label": q["label"], "body": q.get("body") or "", "max_marks": float(q["max_marks"] or 5),
                          "cos": q.get("cos") or [cos[i % len(cos)]]})
    total = sum(q["max_marks"] for q in questions)
    paper = await _call("PUT", f"/v1/exams/{eid}/paper", "faculty", json={"questions": questions, "max_marks": total})
    qids = {q["label"]: q["id"] for q in paper["questions"]}
    answers = state.get("model_answers") or {}
    for label, qid in qids.items():
        await _call("POST", f"/v1/questions/{qid}/rubrics:draft", "faculty",
                    json={"model_answer": answers[label]} if label in answers else {})
    await _drain()
    drafts = {}
    for label, qid in qids.items():
        rs = await _call("GET", f"/v1/questions/{qid}/rubrics", "faculty")
        drafts[label] = {"rubric_id": rs[0]["id"], "criteria": len(rs[0]["body"]["criteria"]),
                         "total": rs[0]["total_marks"], "status": rs[0]["status"]} if rs else None
    return {"steps": ["N02 paper structuring, CO tagging, rubric drafts"],
            "ids": {"exam_id": eid, "question_ids": qids},
            "results": {"n02_paper": {"extracted_by_ai": extracted is not None, "questions": questions,
                                      "rubric_drafts": drafts}}}


async def n03_rubric_approval_and_lock(state: WorkflowState) -> dict:
    """N03 · Rubric approval and exam lock (FACULTY GATE). Approved rubrics are immutable;
    the lock pins the CO-PO matrix version and queues booklet generation."""
    drafts = state["results"]["n02_paper"]["rubric_drafts"]
    decision = _gate(state, "N03 rubric approval", {"rubric_drafts": drafts,
                                                    "resume_with": "approve, or {'reject': ['Q2']}"})
    reject = set((decision or {}).get("reject", [])) if isinstance(decision, dict) else set()
    missing = [label for label, d in drafts.items() if d is None or label in reject]
    if missing:
        raise RuntimeError(f"exam cannot lock: no approved rubric for {missing}")
    for d in drafts.values():
        await _call("POST", f"/v1/rubrics/{d['rubric_id']}:approve", "faculty")
    lock = await _call("POST", f"/v1/exams/{state['ids']['exam_id']}:lock", "hod")
    return {"steps": ["N03 rubric approval and exam lock"],
            "results": {"n03_lock": {"state": lock["state"], "matrix_version_id": lock.get("matrix_version_id")}}}


async def n05_booklets(state: WorkflowState) -> dict:
    """N05 · Booklet and cover sheet generator (on exam lock): signed QR cover per enrolled
    student, corner QR and question bubbles on inner pages."""
    await _drain()
    r = await _call("GET", f"/v1/exams/{state['ids']['exam_id']}/booklets.pdf", "examcell", follow_redirects=True)
    import fitz

    pages = fitz.open(stream=r.content, filetype="pdf").page_count
    _booklets[state["ids"]["exam_id"]] = r.content
    return {"steps": ["N05 booklets"], "results": {"n05_booklets": {"pdf_kb": len(r.content) // 1024, "pages": pages}}}


_booklets: dict[str, bytes] = {}


async def n06_script_intake(state: WorkflowState) -> dict:
    """N06 · Script intake and segmentation (Input: scanned scripts from the exam cell):
    rasterise, QR identify, assemble scripts, bubble detection, one crop set per answer;
    anything unresolved goes to the exceptions queue."""
    from bluescholar.config import get_settings
    from bluescholar.demo import synth_scans

    eid = state["ids"]["exam_id"]
    n = max(1, min(3, state.get("students") or 3))
    booklet = _booklets.pop(eid, None)
    if booklet is None:
        booklet = (await _call("GET", f"/v1/exams/{eid}/booklets.pdf", "examcell", follow_redirects=True)).content
    scans = synth_scans(booklet, list(state["ids"]["question_ids"]), get_settings().booklet_pages, n)
    await _call("POST", f"/v1/exams/{eid}/uploads:direct", "examcell",
                files={"file": ("scans.pdf", io.BytesIO(scans), "application/pdf")})
    await _drain()
    intake = await _call("GET", f"/v1/exams/{eid}/intake", "examcell")
    exc = await _call("GET", f"/v1/exams/{eid}/exceptions", "examcell")
    return {"steps": ["N06 script intake"],
            "results": {"n06_intake": {**intake, "open_exceptions": [e["reason"] for e in exc]}}}


# ============================================================================ 2 · AI grading suggestions
async def n07_n11_ai_grading(state: WorkflowState) -> dict:
    """N07-N11 · grade_answer jobs, one `grading` agent run per answer: context builder (N07,
    no name or roll no), LLM gateway with budget check (N08), two vision passes (N09),
    output validation with one retry (N10), confidence tiering (N11)."""
    eid = state["ids"]["exam_id"]
    est = await _call("POST", f"/v1/exams/{eid}/grading:estimate", "faculty", json={})
    await _call("POST", f"/v1/exams/{eid}/grading:start", "faculty", json={})
    await _drain()
    prog = await _call("GET", f"/v1/exams/{eid}/grading", "faculty")
    return {"steps": ["N07-N11 AI grading"],
            "results": {"n07_n11_grading": {"estimate": est, "answers": prog["answers"], "tiers": prog["tiers"],
                                            "run_status": prog["run"]["status"] if prog["run"] else None}}}


# ============================================================================ 3 · Professor approval
async def n12_calibration_gate(state: WorkflowState) -> dict:
    """N12 · Calibration gate (FACULTY GATE, per question): blind-grade 5 scripts or 5%;
    bulk accept unlocks at >= 90% High-tier agreement; disagreements become anchors."""
    out = {}
    for label, qid in state["ids"]["question_ids"].items():
        sample = await _call("POST", f"/v1/questions/{qid}/calibration:start", "faculty", ok=(200, 201, 409))
        if isinstance(sample, dict) and "items" in sample:
            ids = [i["answer_id"] for i in sample["items"]]
            marks = _gate(state, f"N12 calibration {label}",
                          {"question": label, "answer_ids": ids, "resume_with": "{answer_id: faculty marks}"})
            for aid in ids:
                if isinstance(marks, dict) and aid in marks:
                    m = marks[aid]
                else:   # auto: the AI's suggested mark stands in for the faculty blind grade
                    s = await _call("GET", f"/v1/answers/{aid}/suggestions", "faculty")
                    cur = next((v for v in s["verdicts"] if v.get("is_current")), None)
                    m = float(cur["suggested_total"]) if cur and cur["suggested_total"] is not None else 0
                await _call("POST", f"/v1/questions/{qid}/calibration/grades", "faculty",
                            json={"answer_id": aid, "marks": m})
        st = await _call("GET", f"/v1/questions/{qid}/calibration", "faculty")
        out[label] = {"graded": st["graded"], "high_agreement_pct": st["high_agreement_pct"],
                      "bulk_accept_unlocked": st["bulk_accept_unlocked"],
                      "anchor_suggestions": len(st["anchor_suggestions"])}
    return {"steps": ["N12 calibration gate"], "results": {"n12_calibration": out}}


async def n13_review_queue(state: WorkflowState) -> dict:
    """N13 · Review queue (FACULTY GATE, question-wise): accept, edit or override each
    AI suggestion; bulk accept only where calibration unlocked it."""
    eid = state["ids"]["exam_id"]
    items, cursor = [], None
    while True:
        q = await _call("GET", f"/v1/exams/{eid}/review", "faculty",
                        params={"status": "pending", **({"cursor": cursor} if cursor else {})})
        items += q["items"]
        cursor = q.get("next_cursor")
        if not cursor:
            break
    queue = [{"answer_id": i["answer_id"], "question": i["question_label"], "tier": i["tier"],
              "ai_total": i["suggested_total"]} for i in items]
    decisions = _gate(state, "N13 review queue", {"queue": queue,
                                                  "resume_with": "accept, or {answer_id: marks} overrides"})
    overrides = decisions if isinstance(decisions, dict) else {}
    return {"steps": ["N13 review queue"], "ids": {"review_items": queue, "overrides": overrides},
            "results": {"n13_review": {"pending": len(queue),
                                       "by_tier": {t: sum(1 for i in queue if i["tier"] == t)
                                                   for t in {i["tier"] for i in queue}}}}}


# ============================================================================ 4 · Final grading
async def n14_final_marks(state: WorkflowState) -> dict:
    """N14 · Final mark (faculty decision): only faculty-approved marks become final_mark;
    overrides need a reason and are audited."""
    overrides = state["ids"].get("overrides") or {}
    accepted = overridden = 0
    for i in state["ids"]["review_items"]:
        if i["answer_id"] in overrides:
            body = {"marks": float(overrides[i["answer_id"]]), "reason": "faculty override in Studio"}
            overridden += 1
        else:
            body = {"marks": float(i["ai_total"] or 0)}
            if i["ai_total"] is None:
                body["reason"] = "no AI suggestion (blocking flag); graded manually"
            accepted += 1
        await _call("PUT", f"/v1/answers/{i['answer_id']}/final-mark", "faculty", json=body)
    return {"steps": ["N14 final marks"], "results": {"n14_final_marks": {"accepted": accepted,
                                                                         "overridden": overridden}}}


async def n15_external_marks_import(state: WorkflowState) -> dict:
    """N15 · External marks import (Input: external exam marks CSV from faculty): map to
    students and questions, validate against enrolment and max marks, publish."""
    if state.get("external_marks") is False:
        return {"steps": ["N15 external marks (skipped)"], "results": {"n15_external": "skipped"}}
    off = _off(state)
    ex = await _call("POST", f"/v1/offerings/{off}/exams", "faculty",
                     json={"name": f"SEE external {int(time.time())}", "max_marks": 10, "kind": "external",
                           "grading_mode": "imported"})
    await _call("PUT", f"/v1/exams/{ex['id']}/paper", "faculty", json={
        "questions": [{"label": "Q1", "body": "", "max_marks": 5, "cos": ["CO1"]},
                      {"label": "Q2", "body": "", "max_marks": 5, "cos": ["CO2"]}], "max_marks": 10})
    await _call("POST", f"/v1/exams/{ex['id']}:lock", "hod")
    students = await _call("GET", f"/v1/offerings/{off}/students", "faculty")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Roll No", "Question", "Marks"])
    for n, s in enumerate(x for x in students if x["status"] == "enrolled"):
        w.writerow([s["roll_no"], "Q1", [4, 3, 2][n % 3]])
        w.writerow([s["roll_no"], "Q2", [5, 3, 1][n % 3]])
    res = await _import("external_marks", "external_marks.csv", buf.getvalue().encode(), {"exam_id": ex["id"]},
                        "faculty")
    await _call("POST", f"/v1/exams/{ex['id']}:publish", "hod")
    await _drain()
    return {"steps": ["N15 external marks import"], "ids": {"external_exam_id": ex["id"]},
            "results": {"n15_external": {"exam_id": ex["id"], "marks": res.get("marks")}}}


async def n16_publish_and_lock(state: WorkflowState) -> dict:
    """N16 · Publish and lock (HOD GATE): every answer has a final mark or is absent; marks
    lock; fires compute_attainment for the offering."""
    _gate(state, "N16 publish", {"exam_id": state["ids"]["exam_id"], "resume_with": "publish"})
    pub = await _call("POST", f"/v1/exams/{state['ids']['exam_id']}:publish", "hod")
    return {"steps": ["N16 publish and lock"], "results": {"n16_publish": {"state": pub["state"]}}}


# ============================================================================ 5 · Attainment
async def n17_attainment_engine(state: WorkflowState) -> dict:
    """N17 · Attainment engine (compute_attainment job; Input: attainment config and indirect
    values from IQAC). Reads final_mark only; persists a reproducible snapshot."""
    off = _off(state)
    pid = state["ids"]["program_id"]
    cfg = await _call("GET", f"/v1/programs/{pid}/attainment-config", "hod")
    courses = await _call("GET", f"/v1/programs/{pid}/courses", "hod")
    co_ids = {co["code"]: co["id"] for c in courses if c["code"] == state["ids"]["course_code"] for co in c["cos"]}
    indirect = state.get("indirect") or {"CO1": 2.4, "CO2": 2.0}
    await _call("PUT", f"/v1/offerings/{off}/indirect-attainment", "faculty",
                json={"values": {co_ids[k]: v for k, v in indirect.items() if k in co_ids}, "source": "course exit survey"})
    await _call("POST", f"/v1/offerings/{off}/attainment:recompute", "faculty")
    await _drain()
    att = await _call("GET", f"/v1/offerings/{off}/attainment", "faculty")
    if not att.get("cos"):
        raise RuntimeError("no attainment snapshot was produced; see `bluescholar jobs list --status failed`")
    cur = next((c for c in cfg if c["is_current"]), cfg[0] if cfg else {})
    return {"steps": ["N17 attainment engine"], "ids": {"co_ids": co_ids},
            "results": {"n17_attainment": {
                "snapshot_id": att["snapshot"]["id"], "trigger": att["snapshot"]["trigger"],
                "config": {k: cur.get(k) for k in ("method", "target_pct", "level_cutoffs", "direct_weight")},
                "cos": [{"code": c["code"], "direct": c["direct"], "indirect": c.get("indirect"), "final": c["final"],
                         "below_target": c["below_target"]} for c in att["cos"]],
                "pos": [{"code": p["code"], "value": p["value"]} for p in att["pos"]]}}}


async def n18_gap_review(state: WorkflowState) -> dict:
    """N18 · Gap review (FACULTY): COs below target get the 'action taken' note NBA asks for."""
    cos = state["results"]["n17_attainment"]["cos"]
    below = [c["code"] for c in cos if c["below_target"]]
    notes = _gate(state, "N18 gap review", {"below_target": below, "resume_with": "{CO code: action taken}"})
    if not isinstance(notes, dict):
        notes = {c: f"Remedial tutorial and an extra practice set planned for {c}." for c in below}
    co_ids = state["ids"]["co_ids"]
    if notes:
        await _call("PUT", f"/v1/offerings/{_off(state)}/co-actions", "faculty",
                    json={"actions": {co_ids[k]: v for k, v in notes.items() if k in co_ids}})
    return {"steps": ["N18 gap review"], "results": {"n18_gap_review": {"below_target": below, "actions": notes}}}


async def n19_student_skill_record(state: WorkflowState) -> dict:
    """N19 · Student skill record (PRD P1, after MVP): each student's CO scores rolled into a
    cumulative profile, read in PO terms. Computed here from final marks, read-only; there is
    no stored table or API for it yet."""
    import uuid
    from collections import defaultdict

    from bluescholar.core.db import RequestContext
    from bluescholar.domain.attainment import engine
    from bluescholar.domain.attainment.service import load_inputs

    await _api()
    off = uuid.UUID(_off(state))
    inst = (await _call("GET", "/v1/me", "hod"))["institution"]["id"]
    async with _app.state.db.tx(RequestContext.reporting(uuid.UUID(str(inst))), pool="reporting") as conn:
        inp, _, _ = await load_inputs(conn, off)
    codes = dict(inp.course_outcomes)
    acc: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for ex in inp.exams:
        per = engine.student_co_percentages(ex, [m for m in inp.marks if m.exam_id == ex.id], list(codes))
        for co, by_student in per.items():
            for sid, p in by_student.items():
                acc[sid][codes[co]].append(float(p))
    profile = {sid: {co: round(100 * sum(v) / len(v), 1) for co, v in cos.items()} for sid, cos in acc.items()}
    return {"steps": ["N19 student skill record"],
            "results": {"n19_skill_record": {"status": "preview (PRD P1, after MVP)", "students": len(profile),
                                             "co_pct_by_student_id": profile}}}


# ============================================================================ 6 · Outputs
async def n20_reports_and_exports(state: WorkflowState) -> dict:
    """N20 · Report and export builder (build_export jobs; Input: college report templates):
    question-wise marks sheet, CO attainment table, PO/PSO attainment and program summary;
    plus the dashboard numbers (attainment by course, AI agreement, usage and cost)."""
    off, eid, pid = _off(state), state["ids"]["exam_id"], state["ids"]["program_id"]
    files = {}
    for kind, fmt, scope in (("marks_sheet", "xlsx", {"offering_id": off, "exam_id": eid}),
                             ("co_attainment", "xlsx", {"offering_id": off}),
                             ("co_attainment", "pdf", {"offering_id": off}),
                             ("po_attainment", "xlsx", {"offering_id": off}),
                             ("program_summary", "pdf", {"program_id": pid})):
        ex = await _call("POST", "/v1/exports", "hod", json={"kind": kind, "format": fmt, "scope": scope})
        await _drain()
        ex = await _call("GET", f"/v1/exports/{ex['id']}", "hod")
        files[f"{kind}.{fmt}"] = {"status": ex["status"], "export_id": ex["id"]}  # download: GET /v1/exports/{id}
    usage = await _call("GET", "/v1/usage", "admin")
    program = await _call("GET", f"/v1/programs/{pid}/attainment", "hod")
    calib = state["results"].get("n12_calibration", {})
    return {"steps": ["N20 reports and exports"],
            "results": {"n20_outputs": {
                "files": files,
                "dashboards": {
                    "attainment_by_course": program,
                    "ai_agreement_by_question": {k: v["high_agreement_pct"] for k, v in calib.items()},
                    "usage_and_cost": usage.get("by_purpose")}}}}


def build() -> Any:
    g = StateGraph(WorkflowState)
    nodes = [n01_outcome_map_import, n04_roster_import, n02_paper_structuring_and_rubric_drafts,
             n03_rubric_approval_and_lock, n05_booklets, n06_script_intake, n07_n11_ai_grading,
             n12_calibration_gate, n13_review_queue, n14_final_marks, n15_external_marks_import,
             n16_publish_and_lock, n17_attainment_engine, n18_gap_review, n19_student_skill_record,
             n20_reports_and_exports]
    for n in nodes:
        g.add_node(n.__name__, n)
    # 1 · Ingestion and setup: outcome map and roster in parallel
    g.add_edge(START, "n01_outcome_map_import")
    g.add_edge(START, "n04_roster_import")
    g.add_edge("n01_outcome_map_import", "n02_paper_structuring_and_rubric_drafts")
    g.add_edge("n02_paper_structuring_and_rubric_drafts", "n03_rubric_approval_and_lock")
    g.add_edge(["n03_rubric_approval_and_lock", "n04_roster_import"], "n05_booklets")
    g.add_edge("n05_booklets", "n06_script_intake")
    # 2 · AI grading suggestions
    g.add_edge("n06_script_intake", "n07_n11_ai_grading")
    # 3 · Professor approval
    g.add_edge("n07_n11_ai_grading", "n12_calibration_gate")
    g.add_edge("n12_calibration_gate", "n13_review_queue")
    # 4 · Final grading: AI-assisted marks and external marks both feed publish
    g.add_edge("n13_review_queue", "n14_final_marks")
    g.add_edge("n05_booklets", "n15_external_marks_import")
    g.add_edge(["n14_final_marks", "n15_external_marks_import"], "n16_publish_and_lock")
    # 5 · Attainment
    g.add_edge("n16_publish_and_lock", "n17_attainment_engine")
    g.add_edge("n17_attainment_engine", "n18_gap_review")
    g.add_edge("n17_attainment_engine", "n19_student_skill_record")
    # 6 · Outputs
    g.add_edge("n18_gap_review", "n20_reports_and_exports")
    g.add_edge("n20_reports_and_exports", END)
    g.add_edge("n19_student_skill_record", END)
    return g.compile(name="bluescholar")


graph = build()
