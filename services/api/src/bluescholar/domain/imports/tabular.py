"""Read .xlsx / .csv uploads into sheets of header + rows, and match headers to fields."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from openpyxl import load_workbook


@dataclass
class Sheet:
    name: str
    header_row: int
    headers: list[str]
    rows: list[dict[str, str]] = field(default_factory=list)   # header -> cell text

    def info(self) -> dict:
        """What the LLM may see: names and headers only, never cell data."""
        return {"name": self.name, "header_row": self.header_row, "headers": self.headers}


def _cell(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _from_rows(name: str, rows: list[list[str]]) -> Sheet | None:
    for i, r in enumerate(rows[:10]):
        if sum(1 for c in r if c and not re.fullmatch(r"[\d.]+", c)) >= 2:
            headers = [c or f"col{j + 1}" for j, c in enumerate(r)]
            data = []
            for r2 in rows[i + 1:]:
                if not any(r2):
                    continue
                data.append({h: (r2[j] if j < len(r2) else "") for j, h in enumerate(headers)})
            return Sheet(name, i + 1, headers, data)
    return None


def read(data: bytes, filename: str) -> list[Sheet]:
    if filename.lower().endswith(".csv"):
        text = data.decode("utf-8-sig")
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))]
        s = _from_rows(filename.rsplit("/", 1)[-1].rsplit(".", 1)[0], rows)
        return [s] if s else []
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets = []
    for ws in wb.worksheets:
        rows = [[_cell(v) for v in r] for r in ws.iter_rows(values_only=True)]
        if s := _from_rows(ws.title, rows):
            sheets.append(s)
    return sheets


def norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", h.lower()).strip("_")


ALIASES: dict[str, list[str]] = {
    "code": ["code", "outcome_code", "po_code", "course_code_", "id"],
    "kind": ["kind", "type", "po_pso"],
    "statement": ["statement", "description", "outcome", "co_statement", "po_statement"],
    "name": ["name", "course_name", "title", "student_name", "full_name"],
    "semester": ["semester", "sem"],
    "credits": ["credits", "credit"],
    "course_type": ["course_type", "type"],
    "course_code": ["course_code", "course", "subject_code", "course_id"],
    "co_code": ["co_code", "co", "co_no", "co_number"],
    "bloom_level": ["bloom_level", "bloom", "bl", "blooms_level"],
    "roll_no": ["roll_no", "roll_number", "rollno", "roll", "reg_no", "usn", "registration_number"],
    "section": ["section", "sec", "div"],
    "email": ["email", "email_id", "mail"],
    "question": ["question", "question_label", "q", "qno", "question_no"],
    "marks": ["marks", "mark", "score", "total"],
}


def match_columns(headers: list[str], fields: list[str]) -> dict[str, str]:
    """field -> header, by alias."""
    out: dict[str, str] = {}
    normed = {norm(h): h for h in headers}
    for f in fields:
        for alias in ALIASES.get(f, [f]):
            if alias in normed and normed[alias] not in out.values():
                out[f] = normed[alias]
                break
    return out
