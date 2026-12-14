"""Step 06 fallback for colleges without the structured booklet: read the
question number on a page; below 0.9 confidence the page goes to exceptions."""

from __future__ import annotations

import uuid
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from bluescholar.ai.gateway import Purpose, call
from bluescholar.ai.graphs.common.nodes import deps
from bluescholar.ai.prompts.registry import render
from bluescholar.ai.schemas import PageClass

THRESHOLD = 0.9


class PageState(TypedDict, total=False):
    page_blob_id: str
    labels: list[str]
    result: dict | None
    decision: str           # assign | continuation | exception
    label: str | None


async def classify(state: PageState, config: RunnableConfig) -> dict:
    d = deps(config)
    prompt = render("page_classify", labels=state["labels"])
    res = await call(d.db, d.institution_id, Purpose.PAGE_CLASSIFY, prompt, [uuid.UUID(state["page_blob_id"])],
                     PageClass, d.job_id, d.exam_id)
    return {"result": res.output.model_dump() if res.ok else None}


def route(state: PageState) -> dict:
    r = state.get("result")
    if not r or r["confidence"] < THRESHOLD:
        return {"decision": "exception", "label": None}
    if r["is_continuation"] or not r["question_label"]:
        return {"decision": "continuation", "label": None}
    if r["question_label"] not in state["labels"]:
        return {"decision": "exception", "label": None}
    return {"decision": "assign", "label": r["question_label"]}


def build() -> Any:
    g = StateGraph(PageState)
    g.add_node("classify", classify)
    g.add_node("route", route)
    g.add_edge(START, "classify")
    g.add_edge("classify", "route")
    g.add_edge("route", END)
    return g.compile(name="page_classify")


graph = build()
