"""Master Instrument List (Excel) -> rows, and the cross-check against the P&ID."""
from __future__ import annotations

import re
from pathlib import Path

COLS = {
    "equipment": ("equipment id", "equipment"),
    "type": ("instrument type",),
    "tag": ("tag id", "tag no"),
    "location": ("location", "service", "description"),
    "range": ("instrument  ranges", "instrument ranges", "range"),
    "units": ("units", "unit"),
}
TYPE_RULES = [
    (r"butterfly|on.?off", "XV"), (r"proportional|control valve", "CV"),
    (r"temp\w* transmitter", "TT"), (r"temp\w* sensor", "TE"), (r"rlt|radar level", "RLT"),
    (r"level switch", "LS"), (r"level transmitter", "LT"), (r"abs\w* pressure", "APT"),
    (r"gau?ge pressure|guage pressure", "GPT"), (r"pressure transmitter", "PT"), (r"mass flow", "MFT"),
    (r"rotameter", "RM"), (r"flow", "FT"), (r"rupture", "RD"), (r"agitator", "AGITATOR"), (r"pump", "PUMP"),
    (r"h2 sensor", "H2"), (r"lel", "LEL"), (r"o2 sensor", "O2"), (r"\bph\b", "PH"), (r"load cell|weigh", "WT"),
]


def _clean(v) -> str:
    if v is None:
        return ""
    s = re.sub(r"\s+", " ", str(v)).strip()
    return "" if s.upper() in ("NA", "N/A", "NONE", "-") else s


def short_tag(tag: str) -> str:
    last = tag.strip().split("/")[-1].upper().replace(" ", "")
    m = re.search(r"([A-Z]{1,5}\d{1,3}[A-Z]?)$", last.replace("-", ""))
    return m.group(1) if m else last


def norm(tag: str) -> str:
    """XV-01 / XV01 / SR/K-001/XV01 -> XV01 (function + number without zeros padding issues)."""
    s = short_tag(tag)
    m = re.match(r"([A-Z]+)0*(\d+)([A-Z]?)$", s)
    return f"{m.group(1)}{int(m.group(2)):02d}{m.group(3)}" if m else s


def parse_mil(path: str | Path) -> dict:
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    hi = next((i for i, r in enumerate(rows) if any(_clean(v).lower() in ("tag id", "tag no") for v in r)), None)
    if hi is None:
        raise ValueError("No 'Tag ID' column found - is this a Master Instrument List?")
    header = [_clean(v).lower() for v in rows[hi]]
    col = {}
    for key, names in COLS.items():
        for i, h in enumerate(header):
            if h and key not in col and any(h == n or h.startswith(n) for n in names):
                col[key] = i
    section, out = "", []
    for r in rows[hi + 1:]:
        vals = [_clean(v) for v in r]
        filled = [v for v in vals if v]
        if not filled:
            continue
        g = lambda k: vals[col[k]] if k in col and col[k] < len(vals) else ""
        tag = g("tag")
        if not tag:
            if len(filled) <= 2 and not filled[0].isdigit():
                section = filled[0]
            continue
        typ = g("type")
        fn = next((code for pat, code in TYPE_RULES if re.search(pat, typ.lower())), "")
        if not fn:
            m = re.match(r"([A-Z]+)", short_tag(tag))
            fn = m.group(1) if m else ""
        eq = g("equipment")
        if not eq:
            m = re.search(r"\(([^)]+)\)", section)
            eq = m.group(1) if m else section
        out.append({"tag": tag, "short": short_tag(tag), "key": norm(tag), "function": fn, "type": typ,
                    "equipment": eq, "location": g("location"), "range": g("range"), "units": g("units")})
    return {"rows": out, "equipments": sorted({r["equipment"] for r in out if r["equipment"]})}


def cross_check(mil: dict, pid_tags: list[str], pid_equipment: list[str]) -> dict:
    """Which MIL instruments are on this P&ID, which are missing, which are only on the P&ID.
    Only the MIL sections of the equipment drawn on this P&ID are compared (if any match)."""
    rows = mil.get("rows", [])
    eq_norm = {re.sub(r"[^A-Z0-9]", "", e.upper()) for e in pid_equipment}
    mine = [r for r in rows if re.sub(r"[^A-Z0-9]", "", r["equipment"].upper()) in eq_norm] or rows
    mil_keys = {}
    for r in mine:
        mil_keys.setdefault(r["key"], r)
    pid_keys = {norm(t) for t in pid_tags}
    return {
        "compared_sections": sorted({r["equipment"] for r in mine}),
        "matched": sorted(k for k in mil_keys if k in pid_keys),
        "mil_only": sorted(k for k in mil_keys if k not in pid_keys),
        "pid_only": sorted(k for k in pid_keys if k not in mil_keys),
        "by_key": {k: {"type": r["type"], "location": r["location"], "units": r["units"], "range": r["range"]}
                   for k, r in mil_keys.items()},
    }
