"""Structured booklet geometry, shared by the generator (reports/booklet.py) and
the reader (intake/vision.py). Units are PDF points on A4 (595 x 842).

Cover page: a large signed QR (exam, student, HMAC) and the printed roll number.
Inner page: a corner QR (exam, page number) and a row of question bubbles the
student shades for the question(s) on that page. The answer area starts below
the header band; only that area is ever cropped and sent to an LLM.
"""

from __future__ import annotations

from dataclasses import dataclass

PAGE_W, PAGE_H = 595.0, 842.0
COVER_QR = (197.5, 120.0, 200.0)          # x, y, size
PAGE_QR = (24.0, 20.0, 70.0)
BUBBLE_X0, BUBBLE_Y0 = 130.0, 52.0
BUBBLE_DX, BUBBLE_DY = 38.0, 34.0
BUBBLE_R = 8.0
BUBBLES_PER_ROW = 11
ANSWER_TOP = 110.0
RENDER_DPI = 200


@dataclass(frozen=True)
class Bubble:
    label: str
    x: float
    y: float
    r: float = BUBBLE_R


def bubbles(labels: list[str]) -> list[Bubble]:
    out = []
    for i, label in enumerate(labels):
        row, col = divmod(i, BUBBLES_PER_ROW)
        out.append(Bubble(label, BUBBLE_X0 + col * BUBBLE_DX, BUBBLE_Y0 + row * BUBBLE_DY))
    return out


def answer_top(n_labels: int) -> float:
    rows = max(1, -(-n_labels // BUBBLES_PER_ROW))
    return max(ANSWER_TOP, BUBBLE_Y0 + (rows - 1) * BUBBLE_DY + 40)


def px(points: float, dpi: int = RENDER_DPI) -> int:
    return int(round(points * dpi / 72.0))
