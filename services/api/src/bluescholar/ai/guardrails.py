"""Prompt guardrails (AI workflow tech -> Guardrails).

* No name, roll number, email or cover page ever enters a prompt: prompts are
  built only from question/rubric text and answer crops (cover pages are never
  cropped), and ``assert_no_pii`` is a last check on the rendered text.
* Answer content is data: the grading template wraps context in
  <answer_context> and tells the model to flag ``instruction_in_answer``.
"""

from __future__ import annotations

import re

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


class PiiInPrompt(Exception):
    pass


def assert_no_pii(text: str, forbidden: list[str] | None = None) -> None:
    if EMAIL.search(text):
        raise PiiInPrompt("an email address is in the prompt")
    for value in forbidden or []:
        if value and len(value) >= 4 and value.lower() in text.lower():
            raise PiiInPrompt("a student identifier is in the prompt")
