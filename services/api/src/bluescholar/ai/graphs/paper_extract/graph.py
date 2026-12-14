"""Step 02 paper structuring: extract (vision or text LLM) -> validate -> END.
The result is a draft question tree that faculty correct before lock."""

from __future__ import annotations

import uuid
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from bluescholar.ai.gateway import Purpose, call
from bluescholar.ai.graphs.common.nodes import deps
from bluescholar.ai.prompts.registry import render
from bluescholar.ai.schemas import QuestionNode, QuestionTree


class PaperState(TypedDict, total=False):
    text: str | None
    page_blob_ids: list[str]
    tree: dict | None
    problems: list[str]
    status: str


async def extract(state: PaperState, config: RunnableConfig) -> dict:
    d = deps(config)
    pages = state.get("page_blob_ids") or []
    prompt = render("paper_extract", text=state.get("text"), n_images=len(pages))
    res = await call(d.db, d.institution_id, Purpose.PAPER_EXTRACT, prompt, [uuid.UUID(p) for p in pages],
                     QuestionTree, d.job_id, d.exam_id, credential_id=d.credential_id, model=d.model)
    return {"tree": res.output.model_dump() if res.ok else None, "problems": [] if res.ok else [res.error or "invalid"]}


def validate(state: PaperState) -> dict:
    if not state.get("tree"):
        return {"status": "failed"}
    tree = QuestionTree.model_validate(state["tree"])
    problems: list[str] = []
    labels: set[str] = set()

    def walk(n: QuestionNode) -> None:
        if n.label in labels:
            problems.append(f"duplicate label {n.label}")
        labels.add(n.label)
        if not n.children and n.max_marks is None:
            problems.append(f"leaf {n.label} has no marks")
        for c in n.children:
            walk(c)

    for q in tree.questions:
        walk(q)
    for g in tree.choice_groups:
        missing = [m for m in g.members if m not in labels]
        if missing:
            problems.append(f"choice group {g.label} lists unknown members {missing}")
    # Problems are kept for faculty to fix; the draft is still saved.
    return {"status": "ok", "problems": problems}


def build() -> Any:
    g = StateGraph(PaperState)
    g.add_node("extract", extract)
    g.add_node("validate", validate)
    g.add_edge(START, "extract")
    g.add_edge("extract", "validate")
    g.add_edge("validate", END)
    return g.compile(name="paper_extract")


graph = build()
