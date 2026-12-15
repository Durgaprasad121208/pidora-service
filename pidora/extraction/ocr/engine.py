"""OCR for page regions whose text is drawn as strokes (AutoCAD SHX fonts), e.g. legend and title block.

Returns OCR words as vector_parser.Word objects in page coordinates, so the same legend and
title-block parsers work on both real text and OCR text.
"""
from __future__ import annotations

import re
from pathlib import Path

from pidora.extraction.vector_parser import Word

DPI = 300


def _configure() -> None:
    import pytesseract
    try:
        from pidora.config import get_settings
        cmd = get_settings().tesseract_cmd
        if cmd and Path(cmd).exists():
            pytesseract.pytesseract.tesseract_cmd = cmd
    except Exception:  # settings optional (tests, CLI without .env)
        pass


def ocr_region(pdf_path: str | Path, page_index: int, page_w: float, page_h: float,
               box: tuple[float, float, float, float]) -> list[Word]:
    """OCR box=(x0, y0, x1, y1) in page points (top-left origin). Returns words in page points."""
    import pypdfium2 as pdfium
    import pytesseract
    _configure()
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        img = pdf[page_index].render(scale=DPI / 72).to_pil().convert("L")
    finally:
        pdf.close()
    sx, sy = img.width / page_w, img.height / page_h
    x0, y0, x1, y1 = (max(0, box[0]), max(0, box[1]), min(page_w, box[2]), min(page_h, box[3]))
    crop = img.crop((int(x0 * sx), int(y0 * sy), int(x1 * sx), int(y1 * sy)))
    d = pytesseract.image_to_data(crop, config="--psm 11", output_type=pytesseract.Output.DICT)
    out: list[Word] = []
    for i, txt in enumerate(d["text"]):
        txt = (txt or "").strip()
        if not txt or float(d["conf"][i]) < 30:
            continue
        wx0 = x0 + d["left"][i] / sx; wy0 = y0 + d["top"][i] / sy
        wx1 = wx0 + d["width"][i] / sx; wy1 = wy0 + d["height"][i] / sy
        out.append(Word(txt, 0, wx0, page_h - (wy0 + wy1) / 2, wy1 - wy0, wx0, wy0, wx1, wy1, wx1))
    return out


def ocr_title_text(pdf_path: str | Path, page_index: int, text_angle: int = 0, frac: float = 0.32) -> str:
    """OCR the title block: turn the page so the drawing's text is upright, then read the
    bottom-right corner. Returns plain text lines for regex parsing."""
    import pypdfium2 as pdfium
    import pytesseract
    _configure()
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        img = pdf[page_index].render(scale=DPI / 72).to_pil().convert("L")
    finally:
        pdf.close()
    if text_angle:
        img = img.rotate(-text_angle, expand=True)
    w, h = img.size
    crop = img.crop((int(w * (1 - frac)), int(h * (1 - frac)), w, h))
    # two passes: sparse words rebuilt into rows (good for tables) + block text
    d = pytesseract.image_to_data(crop, config="--psm 11", output_type=pytesseract.Output.DICT)
    items = sorted((d["top"][i] + d["height"][i] / 2, d["left"][i], d["height"][i], t.strip())
                   for i, t in enumerate(d["text"]) if t and t.strip() and float(d["conf"][i]) >= 30)
    rows: list[list] = []
    for it in items:
        if rows and abs(rows[-1][0][0] - it[0]) < 0.6 * max(it[2], 8):
            rows[-1].append(it)
        else:
            rows.append([it])
    sparse = "\n".join(" ".join(x[3] for x in sorted(r, key=lambda x: x[1])) for r in rows)
    return sparse + "\n" + pytesseract.image_to_string(crop, config="--psm 6")


# --------------------------------------------------------------------------------------------
# Drawings whose tags are drawn as strokes (SHX fonts): read the instrument bubbles one by one
# and the rest of the page in one pass, upright.
# --------------------------------------------------------------------------------------------

def _known_functions() -> set[str]:
    from pidora.extraction.ocr.tag_parser import INSTRUMENT_FUNCTIONS, VALVES
    return set(INSTRUMENT_FUNCTIONS) | set(VALVES) | {"SIS", "TIC", "FIC", "PIC", "LIC", "M", "RD", "DP", "PG"}


def _edit1(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if abs(len(a) - len(b)) == 1:
        s, l_ = (a, b) if len(a) < len(b) else (b, a)
        return any(l_[:i] + l_[i + 1:] == s for i in range(len(l_)))
    return False


_CONFUSED = [set(p) for p in ("CE", "CG", "OD", "OQ", "IL", "HN", "VY", "UV", "BR", "PR", "CO")]
DIGITISH = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "S": "5", "Z": "2", "B": "8"})


def clean_bubble_text(raw: str) -> str:
    """'XV I0' -> XV10, 'TT O1' -> TT01, 'OPT 02' -> GPT02 (one-letter slip on a known code),
    'MFT N 01' -> MFT01 (stray stroke). Returns '' when nothing usable."""
    toks = [t for t in raw.upper().split() if t]
    if not toks:
        return ""
    known = _known_functions()
    letters, number = "", ""
    for t in toks:
        if not letters and t.isalpha() and len(t) >= 2:
            letters = t
        elif letters and not number:
            d = t.translate(DIGITISH)
            if d.isdigit() and 1 <= len(d) <= 4 and any(ch.isdigit() for ch in t):
                number = d[:3]
                if len(number) == 3 and number[0] == "0":     # 'O01' -> 01
                    number = number[1:]
    if not letters:      # 'X 14' / 'V 02': one letter of XV lost
        m = re.match(r"^([A-Z]{1,4})\s+([0-9OIL]{1,3})$", " ".join(toks[:2]))
        if not m:
            return ""
        if not any(ch.isdigit() for ch in m.group(2)):
            return ""
        letters, number = m.group(1), m.group(2).translate(DIGITISH)
    if letters not in known:
        cand = [k for k in known if len(k) >= 2 and _edit1(letters, k)]
        if len(cand) == 1:
            letters = cand[0]
        elif letters in ("X", "V"):
            letters = "XV"
        else:
            return ""
    return letters + (number.zfill(2) if number else "")


def _rotate_back(px: float, py: float, angle: int, w: int, h: int) -> tuple[float, float]:
    """Point in the image rotated upright (PIL rotate(-angle, expand)) -> original image."""
    a = angle % 360
    if a == 0:
        return px, py
    if a == 270:          # angle -90: image was rotated +90 (counter-clockwise)
        return w - py, px
    if a == 90:           # rotated -90 (clockwise)
        return py, h - px
    return w - px, h - py


def _word_at(text: str, angle: int, x0: float, y0: float, x1: float, y1: float, page_h: float, size: float) -> Word:
    import math
    from pidora.extraction.vector_parser import _uv
    t = math.radians(angle)
    cs = [_uv(x, page_h - y, t) for x in (x0, x1) for y in (y0, y1)]
    us = [c[0] for c in cs]; vs = [c[1] for c in cs]
    return Word(text, angle, min(us), (min(vs) + max(vs)) / 2, size, x0, y0, x1, y1, max(us))


def ocr_bubbles(pdf_path: str | Path, page_index: int, page_w: float, page_h: float, bubbles, angle: int) -> list[Word]:
    """OCR each empty instrument bubble at high resolution. Returns one Word per bubble read."""
    import pypdfium2 as pdfium
    import pytesseract
    from PIL import ImageOps
    _configure()
    pdf = pdfium.PdfDocument(str(pdf_path))
    out: list[Word] = []
    try:
        page = pdf[page_index]
        for b in bubbles:
            d = b.x1 - b.x0
            m = 0.12 * d
            x0, y0, x1, y1 = b.x0 + m, b.y0 + m, b.x1 - m, b.y1 - m
            img = page.render(scale=140 / d, crop=(x0, page_h - y1, page_w - x1, y0)).to_pil().convert("L")
            if angle:
                img = img.rotate(-angle, expand=True)
            img = ImageOps.expand(img.point(lambda v: 0 if v < 200 else 255), 20, 255)
            raw = pytesseract.image_to_string(
                img, config="--psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
            txt = clean_bubble_text(raw)
            if txt and re.search(r"\d", txt):
                b.text = txt
                w = _word_at(txt, angle, b.x0, b.y0, b.x1, b.y1, page_h, 0.3 * d)
                w.u = w.u1 = 0          # marks a bubble tag (same as join_bubble_text)
                out.append(w)
    finally:
        pdf.close()
    return out


_EQ_FIX = re.compile(r"^([A-Z]{1,5}(?:/[A-Z]{1,5})?-)([0-9OIL]{1,4})((?:/[0-9OIL]{1,3})?)$")


from pidora.extraction.ocr.tag_parser import EQUIPMENT_TYPES  # noqa: E402


def ocr_page_words(pdf_path: str | Path, page_index: int, page_w: float, page_h: float, angle: int,
                   scale: float = 4.0) -> list[Word]:
    """OCR the whole page upright (sparse text). Words come back in page coordinates with the
    drawing's text angle, so tag / stream parsing treats them like real text."""
    import pypdfium2 as pdfium
    import pytesseract
    _configure()
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        img = pdf[page_index].render(scale=scale).to_pil().convert("L")
    finally:
        pdf.close()
    w, h = img.size
    up = img.rotate(-angle, expand=True) if angle else img
    d = pytesseract.image_to_data(up, config="--psm 11", output_type=pytesseract.Output.DICT)
    out: list[Word] = []
    for i, txt in enumerate(d["text"]):
        txt = (txt or "").strip().strip("|()[]{}<>'\"‘’").replace("—", "-").replace("–", "-").replace("_", " ")
        if len(txt) < 2 or float(d["conf"][i]) < 40:
            continue
        m = _EQ_FIX.match(txt.upper())
        if m:                                   # HE-O1 -> HE-01, SRS/ST-0O7 -> SRS/ST-007
            head = m.group(1)
            code = head.rstrip("-").split("/")[-1]
            if code not in EQUIPMENT_TYPES:      # De-001/01 -> DC-001/01 (one letter misread)
                cand = [k for k in EQUIPMENT_TYPES if len(k) == len(code) and len(k) >= 2 and _edit1(code, k)]
                if len(cand) > 1:          # keep the one that differs by a typical OCR confusion
                    cand = [k for k in cand if all(a == b or {a, b} in _CONFUSED for a, b in zip(code, k))]
                if len(cand) == 1:
                    head = head[: len(head) - len(code) - 1] + cand[0] + "-"
            txt = head + m.group(2).translate(DIGITISH) + m.group(3).translate(DIGITISH)
        L, T, Wd, Ht = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        pts = [_rotate_back(px, py, angle, w, h) for px, py in ((L, T), (L + Wd, T + Ht))]
        xs = [p[0] / scale for p in pts]; ys = [p[1] / scale for p in pts]
        out.append(_word_at(txt, angle, min(xs), min(ys), max(xs), max(ys), page_h, Ht / scale))
    return out
