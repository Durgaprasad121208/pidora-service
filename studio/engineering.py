"""Engineering data of a drawing: every device (valves, pumps, agitators, transmitters, switches) with its
HMI tags, PLC I/O, ranges and alarms - built from the generated screens, the P&ID and the MIL.

The same model feeds the tag / I/O / alarm lists, the PLC code generator, the AI interlock / sequence
drafts and the live simulation, so names always match between HMI and PLC.
"""
from __future__ import annotations

import io
import math
import re

from studio import db

# ---------------------------------------------------------------- classification

ONOFF = {"XV", "SOV", "BV", "HV_AUTO"}
CONTROL = {"CV", "PCV", "TCV", "FCV", "LCV"}
MANUAL = {"MV", "HV", "PSV", "NRV", "BDV"}
SWITCH_PREFIX = ("LS", "PS", "TS", "FS", "ZS")
TRANSMITTER_DEFAULTS = {          # fn: (lo, hi, unit, alarms)   alarms: which of HH H L LL apply
    "TT": (0, 200, "°C", "HH H L"), "TI": (0, 200, "°C", "HH H"), "TE": (0, 200, "°C", ""),
    "PT": (-1, 5, "bar", "HH H L"), "APT": (-1, 5, "bar", "HH H L"), "GPT": (-1, 5, "kg/cm²", "HH H"),
    "PI": (-1, 5, "bar", "H"), "DPT": (0, 500, "mmWC", "HH H"),
    "LT": (0, 100, "%", "HH H L LL"), "RLT": (0, 100, "%", "HH H L LL"), "LI": (0, 100, "%", "H L"),
    "FT": (0, 1000, "kg/h", "H L"), "MFT": (0, 1000, "kg/h", "H L"), "RM": (0, 500, "LPH", "L"),
    "FI": (0, 1000, "kg/h", "L"), "WT": (0, 5000, "kg", "HH H"),
    "O2": (0, 25, "%", "HH H"), "LEL": (0, 100, "%LEL", "HH H"), "H2": (0, 100, "%LEL", "HH H"),
    "AT": (0, 100, "%", "HH H"), "PH": (0, 14, "pH", "H L"),
}
ALARM_PCT = {"HH": 0.95, "H": 0.85, "L": 0.15, "LL": 0.05}
ALARM_CLASS = {"HH": "Alarm", "LL": "Alarm", "H": "Warning", "L": "Warning"}


def short(label: str | None) -> str:
    t = (label or "").strip().split("/")[-1]
    t = re.split(r"\s{2,}", t)[0]
    return re.sub(r"[^A-Za-z0-9_]", "_", t).strip("_") or "TAG"


def _fn(o: dict) -> str:
    return (o.get("symbol_id") or "").upper()


def _range(text: str | None) -> tuple[float, float] | None:
    if not text:
        return None
    nums = re.findall(r"[-+]?\d+(?:\.\d+)?", str(text).replace(",", "."))
    if len(nums) >= 2:
        lo, hi = float(nums[0]), float(nums[1])
        if re.search(r"(?<!\d)-\s*\d", str(text)) and lo > 0 and str(text).strip().startswith("-"):
            lo = -lo
        if hi > lo:
            return lo, hi
    return None


# ---------------------------------------------------------------- the plant model

def plant(drawing_id: str) -> dict:
    """All devices of a drawing (deduplicated over its screens)."""
    d = db.col("drawings").find_one({"_id": drawing_id}) or {}
    mil = ((d.get("mil_check") or {}).get("by_key")) or {}
    devices: dict[str, dict] = {}
    equipment: dict[str, dict] = {}
    streams: set[str] = set()
    for sd in db.col("screens").find({"drawing_id": drawing_id}).sort("index", 1):
        data = sd["data"]
        objs = data.get("objects", [])
        eqs = [o for o in objs if o.get("kind") == "equipment" and o.get("label")]
        for t in data.get("texts", []):
            if t.get("kind") == "stream":
                streams.add(t["text"])

        def near_eq(o):
            cx, cy = o["x"] + o["width"] / 2, o["y"] + o["height"] / 2
            best = min(eqs, key=lambda e: math.dist((cx, cy), (min(max(cx, e["x"]), e["x"] + e["width"]),
                                                                   min(max(cy, e["y"]), e["y"] + e["height"]))),
                       default=None)
            return best["label"] if best else ""

        for e in eqs:
            tag = short(e["label"])
            equipment.setdefault(tag, {"tag": tag, "label": e["label"], "type": _fn(e), "screen": sd["name"]})
            if _fn(e) in ("REACTOR", "KETTLE", "FILTER_DRYER", "ANFD") and \
                    not (e.get("shape") or "").startswith("horizontal"):           # agitated: motor (not lying kettles)
                at = f"{tag}_AGT"
                devices.setdefault(at, {"tag": at, "kind": "motor", "fn": "AGITATOR", "label": f"{e['label']} agitator",
                                        "service": f"Agitator of {e['label']}", "equipment": e["label"],
                                        "screen": sd["name"], "hmi": f"{tag}_ACMD"})
            if _fn(e) in ("PUMP", "CENTRIFUGAL_PUMP"):
                devices.setdefault(tag, {"tag": tag, "kind": "motor", "fn": "PUMP", "label": e["label"],
                                         "service": "Pump", "equipment": e["label"], "screen": sd["name"],
                                         "hmi": f"{tag}_ACMD"})
        for o in objs:
            if not o.get("label") or o.get("kind") not in ("valve", "display"):
                continue
            tag = short(o["label"])
            if tag in devices:
                continue
            fn = _fn(o)
            m = mil.get(re.sub(r"[^A-Z0-9]", "", tag.upper())) or mil.get(tag.upper()) or {}
            dev = {"tag": tag, "label": o["label"], "fn": fn, "service": m.get("location") or o.get("description") or "",
                   "equipment": near_eq(o), "screen": sd["name"], "screen_id": sd["_id"],
                   "pos": [round(o["x"] + o["width"] / 2), round(o["y"] + o["height"] / 2)]}
            if o["kind"] == "valve":
                dev["kind"] = "control_valve" if fn in CONTROL else "manual_valve" if fn in MANUAL else "onoff_valve"
                dev["hmi"] = f"SCVOUT_{tag}" if fn in CONTROL else f"ACMD_{tag}"
            elif fn.startswith(SWITCH_PREFIX):
                dev["kind"] = "switch"
                dev["hmi"] = f"PV_{tag}"
            else:
                lo, hi, unit, alarms = TRANSMITTER_DEFAULTS.get(fn, TRANSMITTER_DEFAULTS.get(fn[-2:], (0, 100, "", "H L")))
                rng = _range(m.get("range"))
                dev.update({"kind": "transmitter", "hmi": f"PV_{tag}", "unit": m.get("units") or unit or o.get("unit") or "",
                            "lo": rng[0] if rng else lo, "hi": rng[1] if rng else hi, "range_from": "MIL" if rng else "default",
                            "alarms": alarms.split()})
            devices[tag] = dev
    over = (db.col("engineering").find_one({"_id": drawing_id}) or {}).get("overrides", {})
    for tag, ch in over.items():
        if tag in devices:
            devices[tag].update(ch)
    order = {"onoff_valve": 0, "control_valve": 1, "motor": 2, "transmitter": 3, "switch": 4, "manual_valve": 5}
    devs = sorted(devices.values(), key=lambda v: (order.get(v["kind"], 9), _natural(v["tag"])))
    return {"drawing_id": drawing_id, "title": d.get("title") or d.get("filename", ""), "devices": devs,
            "equipment": sorted(equipment.values(), key=lambda e: _natural(e["tag"])), "streams": sorted(streams)}


def _natural(s: str):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s)]


# ---------------------------------------------------------------- I/O, tags, alarms

def io_points(dev: dict) -> list[dict]:
    """The PLC signals of one device."""
    t, k = dev["tag"], dev["kind"]
    if k == "onoff_valve":
        return [{"signal": f"{t}_CMD", "io": "DO", "desc": f"{t} open command"},
                {"signal": f"{t}_ZSO", "io": "DI", "desc": f"{t} open limit switch"},
                {"signal": f"{t}_ZSC", "io": "DI", "desc": f"{t} closed limit switch"}]
    if k == "control_valve":
        return [{"signal": f"{t}_AO", "io": "AO", "desc": f"{t} position demand 4-20 mA", "range": "0-100 %"},
                {"signal": f"{t}_ZT", "io": "AI", "desc": f"{t} position feedback 4-20 mA", "range": "0-100 %"}]
    if k == "motor":
        return [{"signal": f"{t}_RUN", "io": "DO", "desc": f"{dev['label']} run command"},
                {"signal": f"{t}_FB", "io": "DI", "desc": f"{dev['label']} running feedback"},
                {"signal": f"{t}_TRIP", "io": "DI", "desc": f"{dev['label']} overload trip"}]
    if k == "transmitter":
        return [{"signal": f"{t}_AI", "io": "AI", "desc": f"{t} {dev.get('service') or dev['fn']} 4-20 mA",
                 "range": f"{dev['lo']:g}-{dev['hi']:g} {dev.get('unit', '')}".strip()}]
    if k == "switch":
        return [{"signal": f"{t}_DI", "io": "DI", "desc": f"{t} {dev.get('service') or 'switch'}"}]
    return []


CARD = {"DI": 16, "DO": 16, "AI": 8, "AO": 4}
START = {"DI": (0, "%I"), "DO": (0, "%Q"), "AI": (64, "%IW"), "AO": (64, "%QW")}


def io_list(model: dict) -> list[dict]:
    """Every PLC signal with an S7 address, card and channel (cards grouped by signal type)."""
    rows = [dict(p, tag=d["tag"], device=d["kind"]) for d in model["devices"] for p in io_points(d)]
    counters = {k: 0 for k in CARD}
    slot = {"DI": 2, "DO": None, "AI": None, "AO": None}
    n_cards = {k: math.ceil(sum(r["io"] == k for r in rows) / CARD[k]) or 0 for k in CARD}
    nxt = 2
    for k in ("DI", "DO", "AI", "AO"):
        slot[k] = nxt
        nxt += n_cards[k]
    for r in rows:
        k = r["io"]
        i = counters[k]
        counters[k] += 1
        r["card"] = f"{k} card {i // CARD[k] + 1} (slot {slot[k] + i // CARD[k]})"
        r["channel"] = i % CARD[k]
        base, prefix = START[k]
        if k in ("DI", "DO"):
            r["address"] = f"{prefix}{base + i // 8}.{i % 8}"
            r["datatype"] = "Bool"
        else:
            r["address"] = f"{prefix}{base + i * 2}"
            r["datatype"] = "Int"
    return rows


def alarms(model: dict) -> list[dict]:
    out = []
    for d in model["devices"]:
        t = d["tag"]
        if d["kind"] == "transmitter":
            span = d["hi"] - d["lo"]
            for a in d.get("alarms", []):
                lim = d.get(f"lim_{a}", round(d["lo"] + span * ALARM_PCT[a], 2))
                out.append({"tag": t, "alarm": f"{t}_{a}", "type": a, "class": ALARM_CLASS[a],
                            "limit": lim, "unit": d.get("unit", ""),
                            "text": f"{t} {d.get('service') or d['fn']} {'very ' if a in ('HH', 'LL') else ''}"
                                    f"{'high' if a.startswith('H') else 'low'} ({'>' if a.startswith('H') else '<'} {lim:g} {d.get('unit', '')})".strip()})
        elif d["kind"] == "onoff_valve":
            out.append({"tag": t, "alarm": f"{t}_FAULT", "type": "Discrepancy", "class": "Fault", "limit": None, "unit": "",
                        "text": f"{t} did not reach its position in time"})
        elif d["kind"] == "motor":
            out.append({"tag": t, "alarm": f"{t}_TRIP", "type": "Trip", "class": "Fault", "limit": None, "unit": "",
                        "text": f"{d['label']} tripped"})
            out.append({"tag": t, "alarm": f"{t}_FAULT", "type": "Feedback", "class": "Fault", "limit": None, "unit": "",
                        "text": f"{d['label']} no running feedback"})
        elif d["kind"] == "switch":
            out.append({"tag": t, "alarm": f"{t}_ACT", "type": "Switch", "class": "Alarm", "limit": None, "unit": "",
                        "text": f"{t} {d.get('service') or 'switch'} activated"})
    return out


def hmi_tags(model: dict) -> list[dict]:
    """Tags the HMI screens use (names as on the generated Movicon / WinCC screens) + status tags."""
    out = []
    for d in model["devices"]:
        t = d["tag"]
        if d["kind"] == "onoff_valve":
            out += [{"name": f"ACMD_{t}", "type": "Bool", "plc": f'"IDB_Plant".{t}.Out', "desc": f"{t} command / state"},
                    {"name": f"{t}_AUTO", "type": "Bool", "plc": f'"IDB_Plant".{t}.Auto', "desc": f"{t} auto mode"},
                    {"name": f"{t}_FAULT", "type": "Bool", "plc": f'"IDB_Plant".{t}.Fault', "desc": f"{t} fault"}]
        elif d["kind"] == "control_valve":
            out += [{"name": f"SCVOUT_{t}", "type": "Real", "plc": f'"IDB_Plant".{t}_OUT', "desc": f"{t} output %"}]
        elif d["kind"] == "motor":
            out += [{"name": f"{t}_ACMD", "type": "Bool", "plc": f'"IDB_Plant".{t}.Out', "desc": f"{d['label']} run"},
                    {"name": f"{t}_FAULT", "type": "Bool", "plc": f'"IDB_Plant".{t}.Fault', "desc": f"{d['label']} fault"}]
        elif d["kind"] == "transmitter":
            out += [{"name": f"PV_{t}", "type": "Real", "plc": f'"IDB_Plant".{t}.PV', "desc": f"{t} value",
                     "unit": d.get("unit", ""), "min": d["lo"], "max": d["hi"]}]
        elif d["kind"] == "switch":
            out += [{"name": f"PV_{t}", "type": "Bool", "plc": f'"{t}_DI"', "desc": f"{t} state"}]
    out += [{"name": n, "type": ty, "plc": f'"IDB_Plant".{p}', "desc": ds} for n, ty, p, ds in (
        ("MODE_AUTO", "Bool", "ModeAuto", "Plant in AUTO"), ("CMD_RESET", "Bool", "Reset", "Reset faults / interlocks"),
        ("CMD_ESTOP", "Bool", "EStop", "Emergency stop"))]
    return out


# ---------------------------------------------------------------- the workbook

def workbook(drawing_id: str) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    m = plant(drawing_id)
    wb = openpyxl.Workbook()
    head = PatternFill("solid", fgColor="1F3A5F")

    def sheet(title, cols, rows):
        ws = wb.create_sheet(title)
        ws.append([c[0] for c in cols])
        for c in ws[1]:
            c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), head, Alignment(vertical="center")
        for r in rows:
            ws.append([r.get(c[1], "") if not callable(c[1]) else c[1](r) for c in cols])
        for i, c in enumerate(cols, 1):
            ws.column_dimensions[get_column_letter(i)].width = c[2]
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

    wb.remove(wb.active)
    sheet("Devices", [("Tag", "tag", 14), ("Kind", "kind", 15), ("Type", "fn", 10), ("Service", "service", 34),
                      ("Equipment", "equipment", 16), ("Range", lambda r: f"{r['lo']:g} - {r['hi']:g}" if "lo" in r else "", 14),
                      ("Unit", "unit", 10), ("Range from", "range_from", 11), ("Screen", "screen", 16)], m["devices"])
    sheet("PLC IO list", [("Signal", "signal", 18), ("Device", "tag", 12), ("IO", "io", 6), ("Address", "address", 10),
                          ("Data type", "datatype", 10), ("Card", "card", 24), ("Channel", "channel", 9),
                          ("Description", "desc", 40), ("Range", "range", 16)], io_list(m))
    sheet("Alarms", [("Alarm", "alarm", 16), ("Tag", "tag", 12), ("Type", "type", 12), ("Class", "class", 10),
                     ("Limit", "limit", 10), ("Unit", "unit", 10), ("Alarm text", "text", 50)], alarms(m))
    sheet("HMI tags", [("Name", "name", 20), ("Data type", "type", 10), ("PLC tag", "plc", 30), ("Description", "desc", 34),
                       ("Unit", "unit", 10), ("Min", "min", 8), ("Max", "max", 8)], hmi_tags(m))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
