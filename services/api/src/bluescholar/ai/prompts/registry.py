"""Versioned prompt templates. Template id = purpose, version = file name.

Each template file holds a system part and a user part separated by a line
``===USER===``. The version id ``purpose@vN`` is stored with every LLM usage row
and grade suggestion, so any mark traces back to the exact prompt. A new version
ships only after the eval set passes (evals/run_evals.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

TEMPLATES = Path(__file__).parent / "templates"
CURRENT = {
    "grading_pass": "v1",
    "rubric_draft": "v1",
    "paper_extract": "v1",
    "mapping_suggest": "v1",
    "page_classify": "v1",
}

_env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined, autoescape=False,
                   trim_blocks=True, lstrip_blocks=True)


@dataclass(frozen=True)
class RenderedPrompt:
    purpose: str
    version: str
    system: str
    user: str

    @property
    def version_id(self) -> str:
        return f"{self.purpose}@{self.version}"


def render(purpose: str, version: str | None = None, **inputs: object) -> RenderedPrompt:
    version = version or CURRENT[purpose]
    text = _env.get_template(f"{purpose}/{version}.j2").render(**inputs)
    system, _, user = text.partition("===USER===")
    return RenderedPrompt(purpose, version, system.strip(), user.strip())
