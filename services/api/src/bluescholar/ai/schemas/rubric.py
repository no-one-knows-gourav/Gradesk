from __future__ import annotations

from pydantic import BaseModel, Field


class RubricCriterion(BaseModel):
    id: str
    description: str
    marks: float = Field(gt=0)
    partial: str = ""


class RubricDeduction(BaseModel):
    description: str
    marks: float = Field(lt=0)


class Rubric(BaseModel):
    """Versioned JSON per leaf question (module 3). criteria marks must sum to the question max."""

    model_answer: str = ""
    criteria: list[RubricCriterion] = Field(min_length=1)
    deductions: list[RubricDeduction] = []
    step: float = 0.5
    anchors: list[dict] = []

    @property
    def total(self) -> float:
        return round(sum(c.marks for c in self.criteria), 2)
