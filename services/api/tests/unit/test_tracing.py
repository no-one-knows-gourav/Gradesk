"""LangSmith tracing: graphs and provider calls produce nested runs, and PII never leaves."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal

import pytest

from bluescholar.ai import tracing
from bluescholar.ai.gateway.adapters.base import ImageInput, ProviderRequest
from bluescholar.ai.gateway.adapters.fake import FakeAdapter
from bluescholar.ai.gateway.gateway import GatewayResult
from bluescholar.ai.graphs.common.nodes import GraphDeps, run_config
from bluescholar.config import reset_settings


@pytest.fixture
def captured(monkeypatch):
    """A real langsmith Client whose HTTP layer records every run payload instead of sending it."""
    from langsmith import Client

    tracing.reset()
    runs: dict[str, dict] = {}

    c = Client(api_key="test-key", api_url="http://127.0.0.1:9", auto_batch_tracing=False,
               hide_inputs=tracing.scrub_inputs, hide_outputs=tracing.scrub_outputs)

    def record(self, run, *args, **kwargs):  # noqa: ANN001, ANN202
        run = json.loads(json.dumps(run, default=str))
        runs.setdefault(str(run["id"]), {}).update({k: v for k, v in run.items() if v is not None})

    monkeypatch.setattr(Client, "_create_run", record)   # after the client's hide_inputs/hide_outputs
    monkeypatch.setattr(Client, "_update_run", record)
    monkeypatch.setattr(tracing, "client", lambda: c)
    for k, v in {"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "test-key", "LLM_FAKE": "true"}.items():
        monkeypatch.setenv(k, v)
    reset_settings()
    yield runs
    reset_settings()
    tracing.reset()


async def _fake_call(db, inst, purpose, prompt, images, schema, *args, **kwargs):  # noqa: ANN001, ANN202
    req = ProviderRequest("fake-model", prompt.system, prompt.user, schema,
                          [ImageInput(b"\x89PNG-fake", "image/png")] if images else [])
    resp = await tracing.traced_llm_call(FakeAdapter(), req, provider="fake", purpose=str(purpose),
                                         prompt_version=prompt.version_id, metadata={"institution_id": inst})
    return GatewayResult("ok", schema.model_validate(resp.output), "fake-model", prompt.version_id, [], Decimal(0))


def _wait(c=None):  # noqa: ANN001, ANN202
    from langchain_core.tracers.langchain import wait_for_all_tracers

    wait_for_all_tracers()


async def test_rubric_graph_traces_nodes_and_llm(captured, monkeypatch):
    from bluescholar.ai.graphs.rubric_draft import graph as mod

    monkeypatch.setattr(mod, "call", _fake_call)
    inst = uuid.uuid4()
    out = await mod.graph.ainvoke({"question": {"label": "Q1", "body": "Define a stack.", "max_marks": 5, "bloom_level": None},
                                   "cos": [], "model_answer": "", "step": 0.5, "attempts": 0},
                                  run_config(GraphDeps(None, inst, exam_id=uuid.uuid4())))
    _wait()
    assert out["status"] == "ok"
    by_name = {r.get("name"): r for r in captured.values()}
    root = by_name["rubric_draft"]
    assert root["extra"]["metadata"]["institution_id"] == str(inst)
    assert {"draft", "check_sum"} <= set(by_name)
    llm = by_name["fake:rubric_draft"]
    assert llm["run_type"] == "llm"
    assert llm["parent_run_id"] == by_name["draft"]["id"]          # nested under the node that called it
    assert llm["trace_id"] == root["trace_id"]
    assert llm["outputs"]["usage_metadata"]["total_tokens"] > 0


async def test_pii_and_images_never_sent(captured, monkeypatch):
    from bluescholar.ai.graphs.grading import graph as mod

    monkeypatch.setattr(mod, "call", _fake_call)
    rubric = {"criteria": [{"id": "c1", "description": "definition", "marks": 2},
                           {"id": "c2", "description": "example", "marks": 3}], "step": 0.5}
    state = {"answer_id": str(uuid.uuid4()), "question": {"label": "Q1", "body": "Define a stack.", "max_marks": 5, "bloom_level": None},
             "rubric": rubric, "crop_blob_ids": [str(uuid.uuid4())], "dual_pass": True,
             "forbidden_terms": ["24CSE001", "Student One"]}
    await mod.graph.ainvoke(state, run_config(GraphDeps(None, uuid.uuid4())))
    _wait()
    blob = json.dumps(list(captured.values()), default=str)
    assert "Student One" not in blob and "24CSE001" not in blob
    assert "PNG-fake" not in blob and "<image image/png" in blob
    assert sum(1 for r in captured.values() if r.get("run_type") == "llm") == 2   # both passes traced


async def test_hide_content_sends_only_metadata(captured, monkeypatch):
    monkeypatch.setenv("LANGSMITH_HIDE_CONTENT", "true")
    reset_settings()
    from bluescholar.ai.graphs.rubric_draft import graph as mod

    monkeypatch.setattr(mod, "call", _fake_call)
    await mod.graph.ainvoke({"question": {"label": "Q1", "body": "SECRET-QUESTION-TEXT", "max_marks": 5, "bloom_level": None},
                             "cos": [], "model_answer": "", "step": 0.5, "attempts": 0},
                            run_config(GraphDeps(None, uuid.uuid4())))
    _wait()
    blob = json.dumps(list(captured.values()), default=str)
    assert "SECRET-QUESTION-TEXT" not in blob
    llm = next(r for r in captured.values() if r.get("run_type") == "llm")
    assert llm["outputs"]["usage_metadata"]["total_tokens"] > 0


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    reset_settings()
    tracing.reset()
    assert tracing.callbacks() == []
    assert run_config(GraphDeps(None, uuid.uuid4()))["callbacks"] == []
