from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Flag = Literal["illegible", "blank", "wrong_question", "diagram_heavy", "instruction_in_answer"]
BLOCKING_FLAGS = {"illegible", "blank", "wrong_question", "instruction_in_answer"}


class CriterionAward(BaseModel):
    id: str
    awarded: float = Field(ge=0)
    evidence: str = ""


class Deduction(BaseModel):
    description: str
    marks: float = Field(le=0)


class GradeSuggestion(BaseModel):
    """One grading pass, as returned by the model (module 5 'Grading call')."""

    transcript: str = ""
    criteria: list[CriterionAward]
    deductions: list[Deduction] = []
    total: float = Field(ge=0)
    reasoning: str = Field("", max_length=600)
    flags: list[Flag] = []
    self_confidence: float = Field(ge=0, le=1)
