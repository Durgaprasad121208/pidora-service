"""ISA tag, equipment and line-size parsing."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pidora.extraction.vector_parser import Word

# Known instrument / valve function codes. Codes not listed here are still captured
# as kind="unknown" so the assistant can ask the engineer what they are.
INSTRUMENT_FUNCTIONS = {
    "XV": "on/off valve", "CV": "control valve", "MV": "manual valve", "PCV": "pressure control valve",
    "SRV": "safety relief valve", "PSV": "safety valve", "IV": "isolation valve", "IBV": "isolation ball valve",
    "NRV": "non-return valve", "SOV": "solenoid valve", "STR": "strainer", "FA": "flame arrestor",
    "TT": "temperature transmitter", "TE": "temperature sensor", "TI": "temperature indicator",
    "RTD": "RTD temperature sensor",
    "PT": "pressure transmitter", "APT": "absolute pressure transmitter",
    "GPT": "gauge pressure transmitter", "DPT": "differential pressure transmitter",
    "PG": "pressure gauge", "PS": "pressure switch",
    "LS": "level switch", "LT": "level transmitter", "RLT": "radar level transmitter", "LG": "level gauge",
    "FT": "flow transmitter", "MFT": "mass flow meter", "VFT": "vortex flow meter", "RM": "rotameter",
    "RD": "rupture disc", "PRS": "proximity sensor", "PC": "pneumatic cylinder", "PH": "pH sensor",
    "O2": "oxygen sensor", "LEL": "LEL gas detector", "H2": "hydrogen sensor", "H2S": "H2S sensor",
}
VALVES = {"XV", "CV", "MV", "PCV", "SRV", "PSV", "IV", "IBV", "NRV", "SOV"}
EQUIPMENT_TYPES = {"PP": "PUMP", "HE": "HEAT_EXCHANGER", "REC": "RECEIVER", "RFD": "REFLUX_DRUM",
                   "DC": "DISTILLATION_COLUMN", "CL": "DISTILLATION_COLUMN", "SSR": "REACTOR",
                   "KETTLE": "KETTLE", "K": "KETTLE", "DEC": "DECANTER", "RR": "REFLUX_DRUM",
                   "ANFD": "FILTER_DRYER", "TK": "TANK", "V": "VESSEL",
                   "PO": "PUMP", "PU": "PUMP", "PMP": "PUMP", "PUMP": "PUMP", "AG": "AGITATOR",
                   "ST": "TANK", "RDR": "REFLUX_DRUM"}
# pumps are often tagged without a hyphen: PO01, PP02
PUMP_RE = re.compile(r"^(?P<fn>PO|PP|PU|PMP)(?P<num>\d{2,3})$")
NOT_TAGS = {"PR", "WCB", "SA", "DA", "SS", "NB", "REV", "NXP", "UNIT", "SHEET", "CAP", "MOC", "KL", "DN", "PN", "SCH", "NOS"}

# [path/]FUNCTION[-]NUMBER   e.g. TT01, XV-03, PG-1, PCV-1A, H/ANFD-001/XV03, H/ANFD-001/APT
TAG_RE = re.compile(r"^(?:(?P<pre>[A-Z0-9]+(?:[/-][A-Z0-9]+)*)/)?(?P<fn>[A-Z]{1,4})-?(?P<num>\d{1,4}[A-Z]?)?$")
EQUIP_RE = re.compile(r"^(?:(?P<pre>[A-Z]{1,4})[/-])?(?P<fn>[A-Za-z]{1,8})-(?P<num>\d{2,4})(?:/\d{1,3})?$")
LINE_SIZE_RE = re.compile(r"^\d{2,3}\s?NB\b")


@dataclass
class TagHit:
    tag: str; function: str; number: str; kind: str; x: float; y: float; prefix: str | None = None
    size: float = 0


def parse_tag(text: str) -> TagHit | None:
    t = text.strip().upper().replace(" ", "").rstrip(",.")
    m = EQUIP_RE.match(t)
    if m and (m.group("pre") or m.group("fn") in EQUIPMENT_TYPES) and m.group("fn") not in INSTRUMENT_FUNCTIONS \
            and m.group("fn") not in NOT_TAGS and (m.group("pre") or "") not in NOT_TAGS:
        fn = m.group("fn")
        return TagHit(text.strip().rstrip(",."), EQUIPMENT_TYPES.get(fn, fn), m.group("num"), "equipment", 0, 0, m.group("pre"))
    m = PUMP_RE.match(t)
    if m:
        return TagHit(text.strip().rstrip(",."), "PUMP", m.group("num"), "equipment", 0, 0, None)
    m = TAG_RE.match(t)
    if not m:
        return None
    pre, fn, num = m.group("pre"), m.group("fn"), m.group("num")
    if fn in NOT_TAGS or (pre and pre.split("/")[0] in NOT_TAGS):
        return None
    if fn in INSTRUMENT_FUNCTIONS:
        if not num and not pre:          # bare 'TT' (legend symbol, empty bubble)
            return None
        kind = "valve" if fn in VALVES else "instrument"
    elif num and "-" in t and len(fn) >= 2:   # unknown code written like 'STV-1' -> ask the engineer
        kind = "unknown"
    else:
        return None
    tag = t if pre else f"{fn}-{num}" if "-" in t else f"{fn}{num or ''}"
    return TagHit(tag, fn, num or "", kind, 0, 0, pre)


def classify(words: list[Word]) -> list[TagHit]:
    hits: list[TagHit] = []
    for w in words:
        h = parse_tag(w.text)
        if h:
            h.x, h.y, h.size = w.cx, w.cy, w.size
            hits.append(h)
    return hits
