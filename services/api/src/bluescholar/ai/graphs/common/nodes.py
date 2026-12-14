"""Shared pieces for every graph: dependencies passed through the run config."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from langchain_core.runnables import RunnableConfig

from bluescholar.core.db import Database


@dataclass
class GraphDeps:
    db: Database
    institution_id: uuid.UUID
    job_id: uuid.UUID | None = None
    exam_id: uuid.UUID | None = None
    question_id: uuid.UUID | None = None
    credential_id: uuid.UUID | None = None
    model: str | None = None


def deps(config: RunnableConfig) -> GraphDeps:
    return config["configurable"]["deps"]


def run_config(d: GraphDeps, thread: str | None = None, *, tags: list[str] | None = None) -> dict:
    """Config for every graph run: dependencies, plus LangSmith tracing (callbacks, tags,
    metadata) when LANGSMITH_TRACING is on. Ids only in metadata, never names."""
    from bluescholar.ai import tracing

    metadata = {k: str(v) for k, v in {"institution_id": d.institution_id, "job_id": d.job_id, "exam_id": d.exam_id,
                                       "question_id": d.question_id, "model": d.model}.items() if v is not None}
    return {"configurable": {"deps": d, "thread_id": thread or str(uuid.uuid4())},
            "callbacks": tracing.callbacks(),
            "tags": [f"institution:{d.institution_id}", *(tags or [])],
            "metadata": metadata}
