"""Drawing information: legend quantities and title block (from vector text and/or OCR words)."""
from __future__ import annotations

import re
from collections import Counter

from pidora.extraction.vector_parser import Word

# ---------------------------------------------------------------- legend
LEGEND_KEYS = [  # (keywords that must all appear in the row, function)  - first match wins
    (("ON/OFF", "VALVE"), "XV"), (("ON-OFF", "VALVE"), "XV"), (("CONTROL", "VALVE"), "CV"),
    (("MANUAL", "VALVE"), "MV"), (("ROTAMETER",), "RM"), (("MASS", "FLOW"), "MFT"),
    (("VORTEX", "FLOW"), "VFT"), (("FLOW", "TRANSMITTER"), "FT"),
    (("TEMPERATURE", "TRANSMITTER"), "TT"), (("TEMPERATURE", "SENSOR"), "TE"), (("RTD",), "RTD"),
    (("ABSOLUTE", "PRESSURE"), "APT"), (("ABS", "PRESSURE"), "APT"), (("GAUGE", "PRESSURE"), "GPT"), (("PRESSURE", "GAUGE"), "PG"),
    (("PRESSURE", "SWITCH"), "PS"), (("PRESSURE", "TRANSMITTER"), "PT"),
    (("LEVEL", "SWITCH"), "LS"), (("RADAR", "LEVEL"), "RLT"), (("LEVEL", "TRANSMITTER"), "LT"),
    (("PROXIMITY",), "PRS"), (("PNEUMATIC", "CYLINDER"), "PC"), (("PUMP",), "PUMP"),
    (("RUPTURE", "DISC"), "RD"), (("SAFETY", "VALVE"), "PSV"), (("H2S",), "H2S"), (("H2", "SENSOR"), "H2"),
    (("O2", "SENSOR"), "O2"), (("LEL",), "LEL"), (("ABSOLUTE",), "APT"),
    (("HOOTER",), "HOOTER"), (("I/P", "CONVERTER"), "IP"), (("IP", "CONVERTER"), "IP"),
    (("SOV",), "SOV"), (("VACUUM", "FILTER"), "VF"), (("PH",), "PH"),
]


def _match_legend(text: str) -> str | None:
    t = " " + re.sub(r"[^A-Z0-9/\- ]", " ", text.upper()) + " "
    for keys, fn in LEGEND_KEYS:
        if all(re.search(rf"[ ]{re.escape(k)}", t) for k in keys):
            return fn
    return None


def parse_legend(words: list[Word]) -> dict[str, int]:
    """Quantity-driven: find the QTY column under 'LEGEND(S) OF DRAWING', then read the
    description in each quantity's row band (handles descriptions spread over 2-3 lines)."""
    heads = [w for w in words if w.text.upper().startswith("LEGEND")]
    if not heads:
        return {}
    found: dict[str, int] = {}
    for head in heads:
        s = max(head.size, 3)
        span = max(head.u1 - head.u, 10 * s)
        region = [w for w in words if w.angle == head.angle and w.v < head.v + s
                  and head.u - 2.5 * span < w.u < head.u + 3.5 * span and head.v - w.v < 40 * span / 6]
        qty = [w for w in region if re.fullmatch(r"\d{1,2}", w.text) and w.u > head.u - 0.2 * span]
        if not qty:
            continue
        col = Counter(round(w.u / (3 * s)) for w in qty).most_common(1)[0][0]
        qty = sorted([w for w in qty if abs(round(w.u / (3 * s)) - col) <= 1], key=lambda w: -w.v)
        dedup: list[Word] = []
        for w in qty:                       # same number from vector text and OCR
            if not dedup or abs(dedup[-1].v - w.v) > 0.6 * s:
                dedup.append(w)
        qty = dedup
        qu = min(w.u for w in qty)
        for k, q in enumerate(qty):
            top = (qty[k - 1].v + q.v) / 2 if k else q.v + 2.5 * s
            bot = (qty[k + 1].v + q.v) / 2 if k + 1 < len(qty) else q.v - 2.5 * s
            desc = sorted([w for w in region if bot < w.v <= top and w.u < qu - 0.5 * s
                           and not re.fullmatch(r"\d{1,2}", w.text)], key=lambda w: (-round(w.v / s), w.u))
            fn = _match_legend(" ".join(w.text for w in desc))
            if fn and fn not in found:
                found[fn] = int(q.text)
    return found

# ---------------------------------------------------------------- title block
_SEP = r"\s*[:\-—–=~]*\s*"
_TB = {
    "document_no": r"DOCUMENT\s*(?:NO\.?)?" + _SEP + r"([A-Z0-9][A-Z0-9/\-_.]*[A-Z0-9])",
    "sheet": r"SHEET(?:\s*NO\.?)?" + _SEP + r"([0-9O]+\s*OF\s*[0-9O]+)",
    "revision": r"REVISION(?:\s*NO\.?)?" + _SEP + r"(R(?:EV)?[\s\-]?\d+)",
    "client": r"(?:CLIENT\s*NAME|CLIENT|^\s*NAME)\s*[:\-—–=]+\s*([^\n|]+)",
    "project_no": r"(NXP\s?\d{4,6})",
    "date": r"DATE\s*[:\-—–=]*\s*(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4})",
}


def parse_title_text(text: str) -> dict[str, str]:
    """Regex title-block parser for line text (vector rows or OCR output)."""
    out: dict[str, str] = {}
    T = text.upper()
    for key, pat in _TB.items():
        m = re.search(pat, T, re.M)
        if m:
            v = re.sub(r"\s+", " ", m.group(1)).strip(" .,:;|-—")
            if key == "sheet":
                v = v.replace("O", "0").replace("0F", "OF")
            if key == "project_no":
                v = v.replace(" ", "")
            out[key] = v
    return out


def words_to_lines(words: list[Word]) -> str:
    """Rebuild text lines from words (same direction, same row), for regex parsing."""
    lines: list[str] = []
    for ang in {w.angle for w in words}:
        ws = sorted([w for w in words if w.angle == ang], key=lambda w: (-w.v, w.u))
        row: list[Word] = []
        for w in ws:
            if row and abs(row[0].v - w.v) > 0.6 * max(row[0].size, 3):
                lines.append(" ".join(x.text for x in sorted(row, key=lambda x: x.u))); row = []
            row.append(w)
        if row:
            lines.append(" ".join(x.text for x in sorted(row, key=lambda x: x.u)))
    return "\n".join(lines)


TITLE_LABELS = {"PROJECT NO:": "project_no", "REVISION:": "revision", "DOCUMENT NO:": "document_no",
                "CLIENT:": "client", "TITLE:": "title", "DATE:": "date", "SHEET:": "sheet"}


def parse_title_block(words: list[Word]) -> dict[str, str]:
    """Label/value pairs from vector words; falls back to regex on rebuilt lines."""
    out: dict[str, str] = {}
    for label, key in TITLE_LABELS.items():
        parts = label.split()
        for w in words:
            if w.text.upper() != parts[-1]:
                continue
            row = sorted([x for x in words if x.angle == w.angle and abs(x.v - w.v) < 0.8 * max(w.size, 4)],
                         key=lambda x: x.u)
            if len(parts) == 2:
                prev = [x for x in row if x.u < w.u]
                if not prev or prev[-1].text.upper() != parts[0]:
                    continue
            vals = []
            for x in row:
                if x.u <= w.u:
                    continue
                if x.text.upper().endswith(":") or (vals and x.u - vals[-1].u > 25 * max(w.size, 4)):
                    break
                vals.append(x)
            if not vals and key in ("client", "title"):  # value may sit on the line below
                below = [x for x in words if x.angle == w.angle and 0 < w.v - x.v < 3 * max(w.size, 4)
                         and abs(x.u - w.u) < 60 * max(w.size, 4) and not x.text.endswith(":")]
                if below:
                    v0 = max(x.v for x in below)
                    vals = sorted([x for x in below if abs(x.v - v0) < 0.8 * max(w.size, 4)], key=lambda x: x.u)
            if vals:
                out[key] = " ".join(x.text for x in vals)
                break
    for k, v in parse_title_text(words_to_lines(words)).items():
        out.setdefault(k, v)
    return out
