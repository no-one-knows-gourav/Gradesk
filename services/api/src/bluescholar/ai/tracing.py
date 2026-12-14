"""LangSmith tracing for every AI workflow.

* Every LangGraph graph run gets a ``LangChainTracer`` through ``run_config`` (see
  graphs/common/nodes.py), so each graph shows up as one trace with a span per node.
* Every provider call made by the gateway is an ``llm`` span (model, prompt, parsed
  output, token usage) nested under the node that made it, or a root trace when
  called outside a graph (e.g. the key test).

Privacy (HLD "no names, roll numbers or cover pages reach an LLM" applies to
LangSmith too, which is another third party):

* ``forbidden_terms`` (the student's name and roll number used by the PII guard),
  API keys, ciphertexts and raw bytes are always removed before anything is sent.
* Answer images are never uploaded; spans show only their count and size.
* ``LANGSMITH_HIDE_CONTENT=true`` sends no prompts, transcripts or outputs at all,
  only names, timings, token counts, tags and metadata. Recommended for real
  college data.

Enable with ``LANGSMITH_TRACING=true`` and ``LANGSMITH_API_KEY``. Off by default.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from bluescholar.config import get_settings

log = logging.getLogger(__name__)

REDACTED_KEYS = {"forbidden_terms", "api_key", "key_ciphertext", "wrapped_dek", "full_name", "roll_no",
                 "student_name", "email"}
CONTENT_KEYS = {"system", "user", "messages", "prompt", "transcript", "reasoning", "evidence", "text",
                "answer_text", "model_answer", "body", "output", "rubric", "tree", "question", "sheets"}


def enabled() -> bool:
    s = get_settings()
    return bool(s.langsmith_tracing and s.langsmith_api_key)


def _scrub(value: Any, hide_content: bool, depth: int = 0) -> Any:
    if depth > 12:
        return "<truncated>"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(value)} bytes>"
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            if k in REDACTED_KEYS:
                out[k] = "<redacted>"
            elif hide_content and k in CONTENT_KEYS:
                out[k] = "<hidden>"
            else:
                out[k] = _scrub(v, hide_content, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(v, hide_content, depth + 1) for v in value]
    if hasattr(value, "model_dump"):
        return _scrub(value.model_dump(), hide_content, depth + 1)
    if hasattr(value, "data") and hasattr(value, "mime"):        # ImageInput
        return f"<image {value.mime} {len(value.data)} bytes>"
    return value


def scrub_inputs(inputs: dict) -> dict:
    return _scrub(inputs, get_settings().langsmith_hide_content)


def scrub_outputs(outputs: dict) -> dict:
    hide = get_settings().langsmith_hide_content
    scrubbed = _scrub(outputs, hide)
    if hide and isinstance(outputs, Mapping) and "usage_metadata" in outputs:
        scrubbed["usage_metadata"] = outputs["usage_metadata"]   # token counts are always useful
    return scrubbed


@lru_cache(maxsize=1)
def client():  # noqa: ANN201
    """The one LangSmith client; every run it sends passes through the scrubbers."""
    from langsmith import Client

    s = get_settings()
    return Client(api_key=s.langsmith_api_key, api_url=s.langsmith_endpoint,
                  hide_inputs=scrub_inputs, hide_outputs=scrub_outputs)


def reset() -> None:
    getattr(client, "cache_clear", lambda: None)()


def callbacks() -> list:
    """LangChain callbacks for a graph run (empty when tracing is off)."""
    if not enabled():
        return []
    from langchain_core.tracers.langchain import LangChainTracer

    return [LangChainTracer(client=client(), project_name=get_settings().langsmith_project)]


@contextmanager
def context(tags: list[str] | None = None, metadata: dict | None = None):
    """Turn tracing on/off for code that is not a LangChain runnable (the gateway's provider call)."""
    from langsmith import tracing_context

    if not enabled():
        with tracing_context(enabled=False):
            yield
        return
    with tracing_context(enabled=True, client=client(), project_name=get_settings().langsmith_project,
                         tags=tags, metadata=metadata):
        yield


async def traced_llm_call(adapter, req, *, provider: str, purpose: str, prompt_version: str,  # noqa: ANN001, ANN201
                          metadata: dict | None = None):
    """Run ``adapter.complete(req)`` as a LangSmith ``llm`` span."""
    if not enabled():
        return await adapter.complete(req)
    from langsmith import traceable

    meta = {"ls_provider": provider, "ls_model_name": req.model, "ls_temperature": req.temperature,
            "ls_max_tokens": req.max_tokens, "purpose": purpose, "prompt_version": prompt_version,
            **{k: str(v) for k, v in (metadata or {}).items() if v is not None}}

    def inputs(_: dict) -> dict:
        return {"messages": [{"role": "system", "content": req.system},
                             {"role": "user", "content": req.user}],
                "images": [f"<image {i.mime} {len(i.data)} bytes>" for i in req.images],
                "response_schema": req.schema.__name__}

    def outputs(resp: Any) -> dict:
        return {"output": resp.output,
                "usage_metadata": {"input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens,
                                   "total_tokens": resp.input_tokens + resp.output_tokens}}

    @traceable(run_type="llm", name=f"{provider}:{purpose}", metadata=meta, tags=[purpose, prompt_version],
               process_inputs=inputs, process_outputs=outputs)
    async def _call(r):  # noqa: ANN001, ANN202
        return await adapter.complete(r)

    with context():
        return await _call(req)
