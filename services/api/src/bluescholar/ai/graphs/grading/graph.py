"""Steps 07-11: build_context -> [grading_pass_1 || grading_pass_2] -> combine.

* build_context (07): rubric, question, anchors and crop refs; no student data.
* grading_pass_n (08-10): gateway call with the criteria shuffled on pass 2,
  then output validation; one retry on invalid output, then `ungraded`.
* combine (11): confidence tier from both passes.
Returns the passes and the verdict; the grade_answer job persists them.
"""

from __future__ import annotations

import operator
import random
from decimal import Decimal
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from bluescholar.ai.gateway import Purpose, call
from bluescholar.ai.graphs.common.nodes import deps
from bluescholar.ai.guardrails import assert_no_pii
from bluescholar.ai.prompts.registry import render
from bluescholar.ai.schemas import GradeSuggestion, Rubric
from bluescholar.domain.review.tiering import InvalidOutput, combine as combine_passes, validate_pass


class GradingState(TypedDict, total=False):
    answer_id: str
    question: dict            # label, body, max_marks
    graded_label: str | None  # set when several questions share the pages
    rubric_id: str
    rubric: dict
    anchors: list[dict]
    crop_blob_ids: list[str]
    dual_pass: bool
    forbidden_terms: list[str]
    blank: bool
    passes: Annotated[list[dict], operator.add]
    verdict: dict


def build_context(state: GradingState) -> dict:
    Rubric.model_validate(state["rubric"])   # approved rubrics are already valid; fail fast if not
    return {"blank": not state.get("crop_blob_ids")}


def route_after_context(state: GradingState) -> list[str]:
    if state["blank"]:
        return ["blank_answer"]
    return ["grading_pass_1", "grading_pass_2"] if state.get("dual_pass", True) else ["grading_pass_1"]


def blank_answer(state: GradingState) -> dict:
    rubric = Rubric.model_validate(state["rubric"])
    crits = [{"id": c.id, "awarded": "0", "max": str(c.marks), "evidence": ""} for c in rubric.criteria]
    return {"passes": [{"pass_no": 1, "status": "ok", "total": "0", "criteria": crits, "flags": ["blank"],
                        "self_confidence": "1", "transcript": "", "reasoning": "No pages were found for this answer.",
                        "model": "none", "prompt_version": "none", "usage_id": None}]}


async def _grade(state: GradingState, config: RunnableConfig, pass_no: int) -> dict:
    d = deps(config)
    rubric = Rubric.model_validate(state["rubric"])
    criteria = list(rubric.criteria)
    if pass_no == 2:
        random.Random(f"{state['answer_id']}:2").shuffle(criteria)
    prompt = render("grading_pass", question=state["question"], graded_label=state.get("graded_label"),
                    criteria=criteria, deductions=rubric.deductions, model_answer=rubric.model_answer,
                    anchors=state.get("anchors", []), step=rubric.step, n_images=len(state["crop_blob_ids"]))
    assert_no_pii(prompt.user, state.get("forbidden_terms"))
    max_marks = Decimal(str(state["question"]["max_marks"]))

    error = None
    result = None
    for _ in range(2):  # one retry on invalid output (step 10)
        result = await call(d.db, d.institution_id, Purpose.GRADING_PASS, prompt,
                            [__import__("uuid").UUID(b) for b in state["crop_blob_ids"]], GradeSuggestion,
                            d.job_id, d.exam_id, d.question_id, credential_id=d.credential_id, model=d.model)
        if not result.ok:
            error = result.error
            continue
        try:
            v = validate_pass(result.output, rubric, max_marks)
        except InvalidOutput as exc:
            error = str(exc)
            continue
        return {"passes": [{"pass_no": pass_no, "status": "ok", "total": str(v.total), "criteria": v.criteria,
                            "flags": v.flags, "self_confidence": str(v.self_confidence), "transcript": v.transcript,
                            "reasoning": v.reasoning, "model": result.model, "prompt_version": result.prompt_version,
                            "usage_id": str(result.usage_ids[-1]) if result.usage_ids else None}]}
    return {"passes": [{"pass_no": pass_no, "status": "invalid", "error": error,
                        "model": result.model if result else None,
                        "prompt_version": result.prompt_version if result else None}]}


async def grading_pass_1(state: GradingState, config: RunnableConfig) -> dict:
    return await _grade(state, config, 1)


async def grading_pass_2(state: GradingState, config: RunnableConfig) -> dict:
    return await _grade(state, config, 2)


def combine(state: GradingState) -> dict:
    from bluescholar.domain.review.tiering import ValidatedPass

    rubric = Rubric.model_validate(state["rubric"])
    passes: list[Any] = []
    for p in sorted(state["passes"], key=lambda p: p["pass_no"]):
        if p["status"] != "ok":
            passes.append(None)
            continue
        passes.append(ValidatedPass(Decimal(p["total"]), p["criteria"], p["flags"], Decimal(p["self_confidence"]),
                                    p.get("transcript", ""), p.get("reasoning", "")))
    v = combine_passes(passes, Decimal(str(state["question"]["max_marks"])), Decimal(str(rubric.step)))
    if state.get("blank"):
        v.tier = "medium"   # a blank page is never bulk-accepted; faculty confirm the zero
    return {"verdict": {"suggested_total": None if v.suggested_total is None else str(v.suggested_total),
                        "suggested_criteria": v.suggested_criteria, "tier": v.tier,
                        "pass_gap": None if v.pass_gap is None else str(v.pass_gap), "flags": v.flags}}


def build() -> Any:
    g = StateGraph(GradingState)
    g.add_node("build_context", build_context)
    g.add_node("blank_answer", blank_answer)
    g.add_node("grading_pass_1", grading_pass_1)
    g.add_node("grading_pass_2", grading_pass_2)
    g.add_node("combine", combine)
    g.add_edge(START, "build_context")
    g.add_conditional_edges("build_context", route_after_context, ["blank_answer", "grading_pass_1", "grading_pass_2"])
    g.add_edge("blank_answer", "combine")
    g.add_edge("grading_pass_1", "combine")
    g.add_edge("grading_pass_2", "combine")
    g.add_edge("combine", END)
    return g.compile(name="grading")


graph = build()
