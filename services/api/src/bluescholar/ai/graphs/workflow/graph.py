"""The whole BlueScholar AI workflow as one graph, for LangSmith Studio and evals.

    extract_paper -> plan_rubrics -> draft_rubric (one per leaf question, parallel)
      -> faculty_review (optional human-in-the-loop pause)
      -> classify_page (one per unlabelled page, parallel)
      -> grade_answer (one per answer, parallel) -> summarize

Each step calls the real per-step graph (paper_extract, rubric_draft, page_classify,
grading), so Studio shows the same nodes and LangSmith nests their traces here.
The production app does not run this graph: there the steps are separate jobs,
with faculty approval and the lock between them. Nothing is written to the DB.

Input (all optional except the paper):
  paper_text | paper_page_ids   the question paper
  model_answers                 {label: model answer text}
  cos                           [{code, statement}]
  step                          marking step, default 0.5
  pages                         [{page_blob_id}] script pages to classify
  answers                       [{answer_id, question_label, crop_blob_ids}]
  review                        true -> pause after rubric drafting for edits
"""

from __future__ import annotations

import operator
import uuid
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from bluescholar.ai.graphs.grading.graph import graph as grading_graph
from bluescholar.ai.graphs.page_classify.graph import graph as page_classify_graph
from bluescholar.ai.graphs.paper_extract.graph import graph as paper_extract_graph
from bluescholar.ai.graphs.rubric_draft.graph import graph as rubric_draft_graph


def _merge(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


class WorkflowState(TypedDict, total=False):
    # input
    paper_text: str | None
    paper_page_ids: list[str]
    model_answers: dict[str, str]
    cos: list[dict]
    step: float
    pages: list[dict]
    answers: list[dict]
    review: bool
    forbidden_terms: list[str]
    # produced
    tree: dict | None
    paper_problems: list[str]
    questions: list[dict]
    rubrics: Annotated[dict[str, dict], _merge]
    rubric_failures: Annotated[dict[str, str], _merge]
    page_results: Annotated[list[dict], operator.add]
    grades: Annotated[list[dict], operator.add]
    summary: dict


def _sub_config(config: RunnableConfig) -> RunnableConfig:
    # Same deps/configurable; a fresh thread so subgraphs never share a checkpoint.
    conf = dict(config.get("configurable") or {})
    conf.pop("checkpoint_ns", None)
    conf.pop("checkpoint_id", None)
    return {**config, "configurable": conf}


# ---- 1. paper -> question tree ---------------------------------------------

async def extract_paper(state: WorkflowState, config: RunnableConfig) -> dict:
    if not state.get("paper_text") and not state.get("paper_page_ids"):
        raise ValueError("give paper_text or paper_page_ids")
    out = await paper_extract_graph.ainvoke({"text": state.get("paper_text"),
                                             "page_blob_ids": state.get("paper_page_ids", [])}, _sub_config(config))
    return {"tree": out.get("tree"), "paper_problems": out.get("problems", [])}


def plan_rubrics(state: WorkflowState) -> dict:
    leaves: list[dict] = []

    def walk(n: dict) -> None:
        if n.get("children"):
            for c in n["children"]:
                walk(c)
        elif n.get("max_marks"):
            leaves.append({"label": n["label"], "body": n.get("body", ""), "max_marks": n["max_marks"],
                           "bloom_level": n.get("bloom_level") or 2})

    for q in (state.get("tree") or {}).get("questions", []):
        walk(q)
    return {"questions": leaves}


def fan_out_rubrics(state: WorkflowState) -> list[Send] | str:
    if not state.get("questions"):
        return "summarize"
    answers = state.get("model_answers") or {}
    return [Send("draft_rubric", {"question": q, "cos": state.get("cos", []), "step": state.get("step", 0.5),
                                  "model_answer": answers.get(q["label"], "")}) for q in state["questions"]]


# ---- 2. one rubric per leaf question ------------------------------------------

async def draft_rubric(task: dict, config: RunnableConfig) -> dict:
    label = task["question"]["label"]
    out = await rubric_draft_graph.ainvoke(task, _sub_config(config))
    if out.get("status") == "ok":
        return {"rubrics": {label: out["rubric"]}}
    return {"rubric_failures": {label: out.get("feedback") or "draft failed"}}


def faculty_review(state: WorkflowState) -> dict:
    """In the app, faculty edit and approve every rubric before grading. With
    review=true Studio pauses here; resume with {"rubrics": {label: rubric}} to
    replace any drafts, or with anything else to approve them as they are."""
    if not state.get("review"):
        return {}
    edits = interrupt({"rubrics": state.get("rubrics", {}), "failures": state.get("rubric_failures", {})})
    if isinstance(edits, dict) and isinstance(edits.get("rubrics"), dict):
        return {"rubrics": edits["rubrics"]}
    return {}


def fan_out_pages(state: WorkflowState) -> list[Send] | str:
    pages = state.get("pages") or []
    if not pages:
        return "route_answers"
    labels = [q["label"] for q in state.get("questions", [])]
    return [Send("classify_page", {"page_blob_id": p["page_blob_id"], "labels": labels}) for p in pages]


# ---- 3. unlabelled script pages -> question ------------------------------------

async def classify_page(task: dict, config: RunnableConfig) -> dict:
    out = await page_classify_graph.ainvoke(task, _sub_config(config))
    return {"page_results": [{"page_blob_id": task["page_blob_id"], "decision": out.get("decision"),
                              "label": out.get("label")}]}


def route_answers(state: WorkflowState) -> dict:
    return {}


def fan_out_answers(state: WorkflowState) -> list[Send] | str:
    by_label = {q["label"]: q for q in state.get("questions", [])}
    rubrics = state.get("rubrics", {})
    sends = []
    for a in state.get("answers") or []:
        label = a["question_label"]
        if label not in rubrics or label not in by_label:
            continue   # no approved rubric -> faculty grade it by hand
        sends.append(Send("grade_answer", {"answer_id": a.get("answer_id") or str(uuid.uuid4()),
                                           "question": by_label[label], "rubric": rubrics[label],
                                           "crop_blob_ids": a.get("crop_blob_ids", []), "anchors": [],
                                           "dual_pass": True,
                                           "forbidden_terms": state.get("forbidden_terms", [])}))
    return sends or "summarize"


# ---- 4. grade each answer ------------------------------------------------------

async def grade_answer(task: dict, config: RunnableConfig) -> dict:
    out = await grading_graph.ainvoke(task, _sub_config(config))
    v = out.get("verdict") or {}
    return {"grades": [{"answer_id": task["answer_id"], "question_label": task["question"]["label"],
                        "suggested_total": v.get("suggested_total"), "max_marks": task["question"]["max_marks"],
                        "tier": v.get("tier"), "pass_gap": v.get("pass_gap"), "flags": v.get("flags", [])}]}


def summarize(state: WorkflowState) -> dict:
    grades = state.get("grades", [])
    tiers: dict[str, int] = {}
    for g in grades:
        tiers[g["tier"] or "none"] = tiers.get(g["tier"] or "none", 0) + 1
    pages = state.get("page_results", [])
    answered = {a["question_label"] for a in state.get("answers") or []}
    return {"summary": {
        "questions": len(state.get("questions", [])),
        "paper_problems": state.get("paper_problems", []),
        "rubrics_ok": sorted(state.get("rubrics", {})),
        "rubrics_failed": state.get("rubric_failures", {}),
        "pages_classified": len(pages),
        "pages_to_exceptions": sum(1 for p in pages if p["decision"] == "exception"),
        "answers_graded": len(grades),
        "answers_skipped_no_rubric": sorted(answered - set(state.get("rubrics", {}))),
        "tiers": tiers,
    }}


def build() -> Any:
    g = StateGraph(WorkflowState)
    g.add_node("extract_paper", extract_paper)
    g.add_node("plan_rubrics", plan_rubrics)
    g.add_node("draft_rubric", draft_rubric)
    g.add_node("faculty_review", faculty_review)
    g.add_node("classify_page", classify_page)
    g.add_node("route_answers", route_answers)
    g.add_node("grade_answer", grade_answer)
    g.add_node("summarize", summarize)

    g.add_edge(START, "extract_paper")
    g.add_edge("extract_paper", "plan_rubrics")
    g.add_conditional_edges("plan_rubrics", fan_out_rubrics, ["draft_rubric", "summarize"])
    g.add_edge("draft_rubric", "faculty_review")
    g.add_conditional_edges("faculty_review", fan_out_pages, ["classify_page", "route_answers"])
    g.add_edge("classify_page", "route_answers")
    g.add_conditional_edges("route_answers", fan_out_answers, ["grade_answer", "summarize"])
    g.add_edge("grade_answer", "summarize")
    g.add_edge("summarize", END)
    return g.compile(name="bluescholar")


graph = build()
