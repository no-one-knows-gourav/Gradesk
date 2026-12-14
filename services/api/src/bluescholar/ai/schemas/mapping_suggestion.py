from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class SheetMapping(BaseModel):
    sheet: str
    role: Literal["outcomes", "courses", "cos", "matrix", "roster", "ignore"]
    header_row: int = 1
    columns: dict[str, str] = {}   # field -> header text as it appears


class MappingSuggestion(BaseModel):
    """Suggested from header cells only; no cell data is ever sent (module 1)."""

    sheets: list[SheetMapping]
