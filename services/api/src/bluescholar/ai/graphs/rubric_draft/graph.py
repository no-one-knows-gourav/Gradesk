"""Step 02 rubric drafting: draft -> check_sum ↺ (one retry with feedback) -> END.

The validator enforces the HLD rule: criteria marks sum to the question max,
in multiples of the step. A draft that still fails ends with status `failed`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from bluescholar.ai.gateway import Purpose, call
from bluescholar.ai.graphs.common.nodes import deps
from bluescholar.ai.prompts.registry import render
from bluescholar.ai.schemas import Rubric

MAX_ATTEMPTS = 2


class RubricState(TypedDict, total=False):
    question: dict         # label, body, max_marks, bloom_level
    cos: list[dict]        # code, statement
    model_answer: str
    step: float
    attempts: int
    feedback: str | None
    rubric: dict | None
    usage_id: str | None
    prompt_version: str | None
    status: str            # ok | retry | failed


async def draft(state: RubricState, config: RunnableConfig) -> dict:
    d = deps(config)
    prompt = render("rubric_draft", question=state["question"], cos=state.get("cos", []),
                    model_answer=state.get("model_answer", ""), step=state.get("step", 0.5),
                    feedback=state.get("feedback"))
    res = await call(d.db, d.institution_id, Purpose.RUBRIC_DRAFT, prompt, [], Rubric, d.job_id, d.exam_id,
                     d.question_id, credential_id=d.credential_id, model=d.model)
    return {"attempts": state.get("attempts", 0) + 1,
            "rubric": res.output.model_dump() if res.ok else None,
            "feedback": None if res.ok else res.error,
            "usage_id": str(res.usage_ids[-1]) if res.usage_ids else None,
            "prompt_version": res.prompt_version}


def check_sum(state: RubricState) -> dict:
    if state.get("rubric") is None:
        return {"status": "retry" if state["attempts"] < MAX_ATTEMPTS else "failed"}
    r = Rubric.model_validate(state["rubric"])
    step = Decimal(str(state.get("step", 0.5)))
    r.step = float(step)
    mx = Decimal(str(state["question"]["max_marks"]))
    total = sum((Decimal(str(c.marks)) for c in r.criteria), Decimal(0))
    problems = []
    if total != mx:
        problems.append(f"criteria marks sum to {total}, not {mx}")
    if any(Decimal(str(c.marks)) % step for c in r.criteria):
        problems.append(f"every criterion must be a multiple of {step}")
    if len({c.id for c in r.criteria}) != len(r.criteria):
        problems.append("criterion ids must be unique")
    if not problems:
        return {"status": "ok", "rubric": r.model_dump()}
    return {"status": "retry" if state["attempts"] < MAX_ATTEMPTS else "failed", "feedback": "; ".join(problems)}


def route(state: RubricState) -> str:
    return "draft" if state["status"] == "retry" else END


def build() -> Any:
    g = StateGraph(RubricState)
    g.add_node("draft", draft)
    g.add_node("check_sum", check_sum)
    g.add_edge(START, "draft")
    g.add_edge("draft", "check_sum")
    g.add_conditional_edges("check_sum", route, ["draft", END])
    return g.compile(name="rubric_draft")


graph = build()
