"""Step 05: print-ready structured booklets (one cover + N inner pages per
enrolled student), drawn with PyMuPDF and QR codes from segno.

Geometry comes from intake/layout.py so the reader finds exactly what was printed.
"""

from __future__ import annotations

import io

import fitz
import segno

from bluescholar.intake import layout


def _qr_png(payload: str, scale: int = 8) -> bytes:
    buf = io.BytesIO()
    segno.make(payload, error="m", micro=False).save(buf, kind="png", scale=scale, border=2)
    return buf.getvalue()


def _cover(doc: fitz.Document, exam: dict, student: dict, token: str) -> None:
    page = doc.new_page(width=layout.PAGE_W, height=layout.PAGE_H)
    page.insert_text((60, 70), exam["institution_name"], fontsize=16, fontname="helv")
    page.insert_text((60, 95), f"{exam['course_code']} {exam['course_name']} — {exam['name']}", fontsize=12)
    x, y, s = layout.COVER_QR
    page.insert_image(fitz.Rect(x, y, x + s, y + s), stream=_qr_png(token))
    page.insert_text((60, y + s + 50), f"Roll number: {student['roll_no']}", fontsize=18)
    page.insert_text((60, y + s + 80), f"Name: {student['full_name']}", fontsize=14)
    page.insert_text((60, y + s + 130), "Write only inside the answer area of each page.", fontsize=11)
    page.insert_text((60, y + s + 150), "On every page, shade the bubble of the question you answer there.", fontsize=11)
    page.insert_text((60, y + s + 170), "Leave a page unshaded to continue the previous answer.", fontsize=11)
    page.insert_text((60, layout.PAGE_H - 60), "Do not write on or fold the QR codes.", fontsize=9)


def _inner(doc: fitz.Document, exam_id: str, page_no: int, labels: list[str], page_token: str) -> None:
    page = doc.new_page(width=layout.PAGE_W, height=layout.PAGE_H)
    x, y, s = layout.PAGE_QR
    page.insert_image(fitz.Rect(x, y, x + s, y + s), stream=_qr_png(page_token, scale=6))
    for b in layout.bubbles(labels):
        page.draw_circle((b.x, b.y), b.r, color=(0, 0, 0), width=0.8)
        page.insert_text((b.x - b.r, b.y - b.r - 3), b.label, fontsize=7)
    page.insert_text((layout.PAGE_W - 70, 30), f"Page {page_no}", fontsize=9)
    top = layout.answer_top(len(labels))
    page.draw_line((24, top - 6), (layout.PAGE_W - 24, top - 6), color=(0.6, 0.6, 0.6), width=0.5)


def render(exam: dict, students: list[dict], labels: list[str], pages: int, tokens: dict[str, str],
           page_token) -> bytes:  # noqa: ANN001
    doc = fitz.open()
    for st in students:
        _cover(doc, exam, st, tokens[str(st["id"])])
        for n in range(1, pages + 1):
            _inner(doc, str(exam["id"]), n, labels, page_token(n))
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out
