"""Simple tabular PDF reports with PyMuPDF (institution header, academic year,
faculty and signature lines). Avoids WeasyPrint's system libraries on the
512 MB free-tier container."""

from __future__ import annotations

import fitz

W, H = 842.0, 595.0  # A4 landscape
MARGIN = 36


def table_pdf(title: str, header_lines: list[str], columns: list[str], rows: list[list[str]],
              footer_lines: list[str] | None = None) -> bytes:
    doc = fitz.open()
    col_w = (W - 2 * MARGIN) / max(1, len(columns))

    def new_page() -> tuple[fitz.Page, float]:
        page = doc.new_page(width=W, height=H)
        page.insert_text((MARGIN, MARGIN + 6), title, fontsize=14)
        y = MARGIN + 26
        for line in header_lines:
            page.insert_text((MARGIN, y), line, fontsize=9)
            y += 13
        y += 6
        for i, c in enumerate(columns):
            page.insert_textbox(fitz.Rect(MARGIN + i * col_w, y, MARGIN + (i + 1) * col_w - 4, y + 28), c,
                                fontsize=8, fontname="hebo")
        y += 30
        page.draw_line((MARGIN, y - 3), (W - MARGIN, y - 3), width=0.6)
        return page, y

    page, y = new_page()
    for r in rows:
        if y > H - MARGIN - 60:
            page, y = new_page()
        for i, cell in enumerate(r):
            page.insert_textbox(fitz.Rect(MARGIN + i * col_w, y, MARGIN + (i + 1) * col_w - 4, y + 26), str(cell),
                                fontsize=8)
        y += 16
    y += 20
    for line in footer_lines or []:
        page.insert_text((MARGIN, y), line, fontsize=9)
        y += 14
    page.insert_text((MARGIN, H - MARGIN), "Course faculty: ____________________", fontsize=9)
    page.insert_text((W / 2, H - MARGIN), "HoD / IQAC: ____________________", fontsize=9)
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out
