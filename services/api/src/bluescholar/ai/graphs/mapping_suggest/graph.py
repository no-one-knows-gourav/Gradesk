"""Step 01: suggest a column mapping from sheet names and header cells only."""

from __future__ import annotations

from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from bluescholar.ai.gateway import Purpose, call
from bluescholar.ai.graphs.common.nodes import deps
from bluescholar.ai.prompts.registry import render
from bluescholar.ai.schemas import MappingSuggestion


class MappingState(TypedDict, total=False):
    sheets: list[dict]        # name, header_row, headers[]
    suggestion: dict | None
    status: str


async def suggest(state: MappingState, config: RunnableConfig) -> dict:
    d = deps(config)
    prompt = render("mapping_suggest", sheets=state["sheets"])
    res = await call(d.db, d.institution_id, Purpose.MAPPING_SUGGEST, prompt, [], MappingSuggestion, d.job_id)
    return {"suggestion": res.output.model_dump() if res.ok else None}


def validate(state: MappingState) -> dict:
    if not state.get("suggestion"):
        return {"status": "failed"}
    known = {s["name"]: set(s["headers"]) for s in state["sheets"]}
    clean = []
    for m in state["suggestion"]["sheets"]:
        if m["sheet"] not in known:
            continue
        m["columns"] = {f: h for f, h in m["columns"].items() if h in known[m["sheet"]]}
        clean.append(m)
    return {"status": "ok", "suggestion": {"sheets": clean}}


def build() -> Any:
    g = StateGraph(MappingState)
    g.add_node("suggest", suggest)
    g.add_node("validate", validate)
    g.add_edge(START, "suggest")
    g.add_edge("suggest", "validate")
    g.add_edge("validate", END)
    return g.compile(name="mapping_suggest")


graph = build()
