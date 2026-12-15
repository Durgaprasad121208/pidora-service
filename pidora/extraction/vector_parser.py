"""Vector PDF text extraction: rotation-aware words, instrument bubbles, split-tag repair.

Works on PDFs whose text is real text (CAD exports, "Print to PDF"), including drawings
rotated on the page. Scanned drawings go through OCR instead.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from pidora.extraction.ocr.tag_parser import INSTRUMENT_FUNCTIONS

# ---------------------------------------------------------------- words
@dataclass
class Word:
    text: str; angle: int; u: float; v: float; size: float
    x0: float = 0; y0: float = 0; x1: float = 0; y1: float = 0; u1: float = 0
    @property
    def cx(self): return (self.x0 + self.x1) / 2
    @property
    def cy(self): return (self.y0 + self.y1) / 2

def _snap(a):
    s = ((round(a / 90) * 90 + 180) % 360) - 180
    return s if abs(((a - s + 180) % 360) - 180) <= 40 else None

def _uv(x, y_pdf, t):
    return x * math.cos(t) + y_pdf * math.sin(t), -x * math.sin(t) + y_pdf * math.cos(t)

def words_from_page(pg, gap_k=0.3, line_k=0.55) -> list[Word]:
    """Group characters into words per text direction (0/90/180/-90)."""
    H = pg.height
    groups: dict[int, list] = {}
    for ch in pg.chars:
        a, b, *_ = ch["matrix"]
        ang = _snap(math.degrees(math.atan2(b, a)))
        if ang is None:
            continue
        t = math.radians(ang)
        cs = [_uv(x, H - y, t) for x in (ch["x0"], ch["x1"]) for y in (ch["top"], ch["bottom"])]
        us = [c[0] for c in cs]; vs = [c[1] for c in cs]
        groups.setdefault(ang, []).append(dict(u0=min(us), u1=max(us), v=(min(vs) + max(vs)) / 2,
                                               sz=max(vs) - min(vs), ch=ch))
    out: list[Word] = []
    for ang, items in groups.items():
        items.sort(key=lambda i: (-i["v"], i["u0"]))
        lines: list[dict] = []
        for it in items:
            for ln in lines:
                if abs(ln["v"] - it["v"]) < line_k * (it["sz"] or 6):
                    ln["items"].append(it); break
            else:
                lines.append(dict(v=it["v"], items=[it]))
        for ln in lines:
            cur: list[dict] = []
            def flush():
                txt = "".join(i["ch"]["text"] for i in cur).strip()
                if txt:
                    xs = [i["ch"][k] for i in cur for k in ("x0", "x1")]
                    ys = [i["ch"][k] for i in cur for k in ("top", "bottom")]
                    out.append(Word(txt, ang, cur[0]["u0"], sum(i["v"] for i in cur) / len(cur),
                                    max(i["sz"] for i in cur), min(xs), min(ys), max(xs), max(ys), cur[-1]["u1"]))
                cur.clear()
            for it in sorted(ln["items"], key=lambda i: i["u0"]):
                if not it["ch"]["text"].strip():
                    flush(); continue
                if cur and it["u0"] - cur[-1]["u1"] > gap_k * (it["sz"] or 6):
                    flush()
                cur.append(it)
            flush()
    return out

# ---------------------------------------------------------------- bubbles
@dataclass
class Bubble:
    x0: float; y0: float; x1: float; y1: float
    text: str = ""
    @property
    def cx(self): return (self.x0 + self.x1) / 2
    @property
    def cy(self): return (self.y0 + self.y1) / 2

def _bezier_circle(c, pts) -> bool:
    """A circle drawn as 4 Bezier arcs: 5 points, each on the middle of a side of its box
    (a square drawn as a curve has its points on the corners instead)."""
    if len(pts) != 5 or math.dist(pts[0], pts[-1]) > 0.5:
        return False
    cx, cy = (c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2
    tol = 0.2 * c["width"]
    mids = [(cx, c["top"]), (c["x1"], cy), (cx, c["bottom"]), (c["x0"], cy)]
    return all(any(math.dist(p, m) <= tol for m in mids) for p in pts[:4])


def find_bubbles(pg, min_d=5, max_d=30) -> list[Bubble]:
    """Instrument bubbles = small near-square closed curves (circles)."""
    out = []
    for c in pg.curves:
        w, h = c["width"], c["height"]
        pts = c.get("pts", []) or []
        if min_d < w < max_d and abs(w - h) < 0.15 * w and (len(pts) >= 8 or _bezier_circle(c, pts)):
            b = Bubble(c["x0"], c["top"], c["x1"], c["bottom"])
            if not any(abs(b.cx - o.cx) < 1 and abs(b.cy - o.cy) < 1 for o in out):
                out.append(b)
    return out

def join_bubble_text(pg, bubbles: list[Bubble], words: list[Word]) -> list[Word]:
    """Rebuild each bubble's tag from its characters: letters (in reading order) + digits.
    Handles 'TT' over '01' and rotated bubbles where word grouping mixes the two lines."""
    H = pg.height
    used: set[int] = set()
    merged: list[Word] = []
    for b in bubbles:
        chars = [c for c in pg.chars if c["text"].strip()
                 and b.x0 <= (c["x0"] + c["x1"]) / 2 <= b.x1 and b.y0 <= (c["top"] + c["bottom"]) / 2 <= b.y1]
        if not chars:
            continue
        angs = [_snap(math.degrees(math.atan2(c["matrix"][1], c["matrix"][0]))) for c in chars]
        ang = max(set(a for a in angs if a is not None) or {0}, key=angs.count)
        t = math.radians(ang)
        def u(c):
            return _uv((c["x0"] + c["x1"]) / 2, H - (c["top"] + c["bottom"]) / 2, t)[0]
        letters = "".join(c["text"] for c in sorted((c for c in chars if c["text"].isalpha()), key=u))
        digits = "".join(c["text"] for c in sorted((c for c in chars if c["text"].isdigit()), key=u))
        inside = [i for i, w in enumerate(words) if b.x0 <= w.cx <= b.x1 and b.y0 <= w.cy <= b.y1]
        if letters and not digits:  # number printed just outside the bubble (e.g. 'MFT' + '01' below)
            d = b.x1 - b.x0
            near = [(i, w) for i, w in enumerate(words) if i not in used and i not in inside
                    and re.fullmatch(r"\d{1,3}", w.text)
                    and b.x0 - 0.3 * d <= w.cx <= b.x1 + 0.3 * d and b.y0 - 0.9 * d <= w.cy <= b.y1 + 0.9 * d]
            if near:
                i, w = min(near, key=lambda iw: abs(iw[1].cx - b.cx) + abs(iw[1].cy - b.cy))
                digits = w.text
                inside.append(i)
        b.text = (letters + digits).upper()
        used.update(inside)
        size = max((words[i].size for i in inside), default=4)
        merged.append(Word(b.text, ang, 0, 0, size, b.x0, b.y0, b.x1, b.y1, 0))
    return [w for i, w in enumerate(words) if i not in used] + merged

def merge_split_tags(words: list[Word]) -> list[Word]:
    """Join tags the drawing splits into two words:
    'XV0' + '4' -> 'XV04' (same line), and 'XV' over '13' -> 'XV13' (number below the code)."""
    out = list(words); drop: set[int] = set()
    for i, w in enumerate(out):
        if i in drop or not re.fullmatch(r"[A-Z]{2,4}\d?", w.text) or w.text.rstrip("0123456789") not in INSTRUMENT_FUNCTIONS:
            continue
        if w.u == 0 and w.u1 == 0:        # already a complete bubble tag
            continue
        wc = (w.u + w.u1) / 2
        best = None
        for j, d in enumerate(out):
            if j == i or j in drop or d.angle != w.angle or not re.fullmatch(r"\d{1,3}[A-Z]?", d.text):
                continue
            du, dv = d.u - w.u1, w.v - d.v
            same_line = -0.5 * w.size <= du <= 1.0 * w.size and abs(dv) < 0.8 * w.size
            below = 0.4 * w.size < dv < 2.2 * w.size and abs((d.u + d.u1) / 2 - wc) < 1.2 * w.size
            if same_line or below:
                score = abs(du) + abs(dv) if same_line else abs((d.u + d.u1) / 2 - wc) + dv
                if best is None or score < best[0]:
                    best = (score, j)
        if best and len(re.sub(r"\D", "", w.text + out[best[1]].text)) >= 2:
            d = out[best[1]]
            out[i] = Word(w.text + d.text, w.angle, w.u, w.v, w.size, min(w.x0, d.x0), min(w.y0, d.y0),
                          max(w.x1, d.x1), max(w.y1, d.y1), max(w.u1, d.u1))
            drop.add(best[1])
    return [w for k, w in enumerate(out) if k not in drop]
