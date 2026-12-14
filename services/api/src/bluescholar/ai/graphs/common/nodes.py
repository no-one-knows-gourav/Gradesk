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
    """Dependencies for a node. Jobs pass them in ``run_config``; when a graph is run
    from LangSmith Studio (``langgraph dev``) there is no job, so they are built from
    the run's configurable fields instead: ``institution_id`` (default
    STUDIO_INSTITUTION_ID), ``exam_id``, ``question_id``, ``credential_id``, ``model``."""
    conf = config.get("configurable") or {}
    if "deps" in conf:
        return conf["deps"]
    from bluescholar.config import get_settings

    def uid(key: str) -> uuid.UUID | None:
        return uuid.UUID(str(conf[key])) if conf.get(key) else None

    return GraphDeps(db=studio_db(), institution_id=uid("institution_id") or uuid.UUID(get_settings().studio_institution_id),
                     exam_id=uid("exam_id"), question_id=uid("question_id"), credential_id=uid("credential_id"),
                     model=conf.get("model"))


_studio_db: Database | None = None


def studio_db() -> Database:
    """One shared Database for graphs run outside the job runner; pools open on first use."""
    global _studio_db
    if _studio_db is None:
        from bluescholar.main import make_db
        from bluescholar.config import get_settings

        _studio_db = make_db(get_settings())
    return _studio_db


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
