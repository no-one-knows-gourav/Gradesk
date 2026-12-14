from __future__ import annotations

from pydantic import BaseModel, Field


class QuestionNode(BaseModel):
    label: str = Field(description="As printed: Q1, 2a, 2a(i)")
    body: str = ""
    max_marks: float | None = Field(None, description="Leaves only")
    bloom_level: int | None = Field(None, ge=1, le=6)
    children: list[QuestionNode] = []


class ChoiceGroupNode(BaseModel):
    label: str
    pick_n: int = Field(ge=1)
    members: list[str] = Field(description="Labels of member questions")


class QuestionTree(BaseModel):
    questions: list[QuestionNode]
    choice_groups: list[ChoiceGroupNode] = []
    max_marks: float | None = None
