"""Page-level image work for script intake (step 06), page by page to stay
inside 512 MB: rasterise PDFs, quality check, QR decode, bubble detection,
answer-area crops. Pure functions over numpy arrays."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import cv2
import fitz  # PyMuPDF
import numpy as np
import zxingcpp

from bluescholar.intake.layout import RENDER_DPI, Bubble, PAGE_H, PAGE_W, px

BLUR_MIN = 15.0          # variance of Laplacian below this -> rescan
FILLED = 0.45            # share of dark pixels inside a bubble that counts as shaded
AMBIGUOUS = 0.22         # between AMBIGUOUS and FILLED -> exception


@dataclass
class Quality:
    dpi: int
    blur: float
    contrast: float
    ok: bool

    def as_dict(self) -> dict:
        return {"dpi": self.dpi, "blur": round(self.blur, 1), "contrast": round(self.contrast, 1), "ok": self.ok}


def rasterize_pdf(data: bytes, dpi: int = RENDER_DPI) -> Iterator[np.ndarray]:
    """Yield grayscale pages one at a time."""
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
            yield np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()


def pdf_page_count(data: bytes) -> int:
    with fitz.open(stream=data, filetype="pdf") as doc:
        return doc.page_count


def decode_image(data: bytes) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("unreadable image")
    return img


def normalise_size(img: np.ndarray, dpi: int = RENDER_DPI) -> np.ndarray:
    """Scale a page image (e.g. browser-rasterised) to A4 at the working DPI."""
    w, h = px(PAGE_W, dpi), px(PAGE_H, dpi)
    if img.shape[1] == w and abs(img.shape[0] - h) <= 2:
        return img
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)


def quality(img: np.ndarray, dpi: int = RENDER_DPI) -> Quality:
    blur = float(cv2.Laplacian(img, cv2.CV_64F).var())
    contrast = float(img.std())
    return Quality(dpi, blur, contrast, blur >= BLUR_MIN and contrast >= 8 and dpi >= 200)


def deskew(img: np.ndarray) -> np.ndarray:
    """Small-angle deskew from the dominant text/line orientation (±5°)."""
    inv = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    coords = cv2.findNonZero(inv)
    if coords is None or len(coords) < 500:
        return img
    angle = cv2.minAreaRect(coords)[-1]
    angle = angle - 90 if angle > 45 else angle
    if abs(angle) < 0.3 or abs(angle) > 5:
        return img
    h, w = img.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)


def read_qr_codes(img: np.ndarray) -> list[str]:
    return [r.text for r in zxingcpp.read_barcodes(img) if r.valid and r.format == zxingcpp.BarcodeFormat.QRCode]


def bubble_fill(img: np.ndarray, bubbles: list[Bubble], dpi: int = RENDER_DPI) -> dict[str, float]:
    """Share of dark pixels inside each bubble (inner 70% of the radius, so the printed ring is ignored)."""
    out = {}
    binary = img < 128
    for b in bubbles:
        cx, cy, r = px(b.x, dpi), px(b.y, dpi), max(2, int(px(b.r, dpi) * 0.7))
        y0, y1, x0, x1 = max(0, cy - r), min(img.shape[0], cy + r), max(0, cx - r), min(img.shape[1], cx + r)
        patch = binary[y0:y1, x0:x1]
        yy, xx = np.ogrid[y0 - cy:y1 - cy, x0 - cx:x1 - cx]
        mask = xx * xx + yy * yy <= r * r
        out[b.label] = float(patch[mask].mean()) if mask.any() else 0.0
    return out


def shaded(fill: dict[str, float]) -> tuple[list[str], list[str]]:
    """(shaded labels, ambiguous labels)."""
    return ([k for k, v in fill.items() if v >= FILLED],
            [k for k, v in fill.items() if AMBIGUOUS <= v < FILLED])


def crop_answer_area(img: np.ndarray, top_points: float, dpi: int = RENDER_DPI) -> np.ndarray:
    return img[px(top_points, dpi):, :]


def encode_webp(img: np.ndarray, quality_: int = 75, max_width: int = 1400) -> bytes:
    if img.shape[1] > max_width:
        scale = max_width / img.shape[1]
        img = cv2.resize(img, (max_width, int(img.shape[0] * scale)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, quality_])
    if not ok:
        raise ValueError("webp encode failed")
    return buf.tobytes()
