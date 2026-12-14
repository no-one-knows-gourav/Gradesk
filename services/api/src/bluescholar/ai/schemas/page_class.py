from __future__ import annotations

from pydantic import BaseModel, Field


class PageClass(BaseModel):
    question_label: str | None = Field(None, description="Question number written at the top, or null")
    is_continuation: bool = False
    confidence: float = Field(ge=0, le=1)
