"""PLC code from the plant model.

Layer 1 - device logic: every on/off valve, control valve, motor, transmitter and switch gets a standard block.
Layer 2 - control loops: each control valve is paired with the transmitter it controls (proposed from the
          P&ID, editable) and gets a PID loop.
Layer 3/4 - approved interlocks and sequences (see logic_ai.py) are compiled into the same program.

Two dialects from the same plan:
  * Siemens SCL source for TIA Portal (S7-1500): FB library + FB_Plant + OB1/OB30 + PLC tag table (.xlsx)
  * IEC 61131-3 Structured Text in PLCopen XML (TC6 2.01) for CODESYS, Schneider, B&R, Beckhoff ...

Generated logic is a DRAFT for an engineer to review, simulate and test. Never for safety instrumented
functions (SIS) without proper safety engineering.
"""
from __future__ import annotations

import io
import math
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

from studio import db
from studio.engineering import io_list, plant

HEADER = "PIDORA Studio - generated PLC code (DRAFT). Review, simulate and test before use. Not for SIS."

# ---------------------------------------------------------------- loops (layer 2)

KEYS = [  # (words in the valve's service / equipment, measured types preferred)
    (r"steam|jacket|heat|cool|brine|chill|water|thermic|hot", ("TT", "TI")),
    (r"vac|vent|pressure|n2|nitrogen|ejector", ("PT", "APT", "GPT", "PI")),
    (r"level|drain|outlet|transfer", ("LT", "RLT")),
    (r"flow|feed|reflux|distillate|recirc|dosing", ("FT", "MFT", "RM", "FI")),
]
LETTER = {"TT": "T", "TI": "T", "PT": "P", "APT": "P", "GPT": "P", "PI": "P", "LT": "L", "RLT": "L",
          "FT": "F", "MFT": "F", "RM": "F", "FI": "F", "DPT": "P"}


def propose_loops(model: dict) -> list[dict]:
    tx = [d for d in model["devices"] if d["kind"] == "transmitter" and d["fn"] in LETTER]
    loops = []
    for cv in (d for d in model["devices"] if d["kind"] == "control_valve"):
        text = f"{cv.get('service', '')} {cv.get('equipment', '')}".lower()
        prefer: tuple = ()
        for rx, fns in KEYS:
            if re.search(rx, text):
                prefer = fns
                break
        eq = (cv.get("equipment") or "").upper()
        if not prefer:
            prefer = ("TT", "TI") if re.search(r"SSR|REACT|KETTLE|DC|COL", eq) else ("FT", "MFT", "RM", "PT", "TT")

        def score(t):
            s = 0.0
            if t["fn"] in prefer:
                s -= 1000 - prefer.index(t["fn"]) * 50
            if t.get("equipment") and t.get("equipment") == cv.get("equipment"):
                s -= 400
            if t.get("screen") != cv.get("screen"):
                s += 2000
            if t.get("pos") and cv.get("pos"):
                s += math.dist(t["pos"], cv["pos"]) * 0.5
            return s

        best = min(tx, key=score, default=None)
        if best is None:
            continue
        num = re.sub(r"\D", "", cv["tag"]) or str(len(loops) + 1)
        letter = LETTER.get(best["fn"], "X")
        span = best["hi"] - best["lo"]
        loops.append({"id": f"{letter}IC{num.zfill(2)}", "cv": cv["tag"], "pv": best["tag"], "type": letter,
                      "sp": round(best["lo"] + span * 0.5, 1), "unit": best.get("unit", ""), "kp": 1.0, "ti": 30.0,
                      "direct": letter == "T" and re.search(r"cool|brine|chill", text) is not None,
                      "approved": False, "why": f"{cv['tag']} on {cv.get('equipment') or 'the line'} → "
                                                f"{best['tag']} ({best['fn']}) {('of ' + best['equipment']) if best.get('equipment') else ''}"})
    return loops


def logic_doc(drawing_id: str) -> dict:
    """Loops / interlocks / sequences of the drawing (proposed loops are created on first use)."""
    col = db.col("engineering")
    e = col.find_one({"_id": drawing_id})
    if not e or "loops" not in e:
        loops = propose_loops(plant(drawing_id))
        col.update_one({"_id": drawing_id}, {"$set": {"loops": loops}}, upsert=True)
        e = col.find_one({"_id": drawing_id})
    e.setdefault("interlocks", [])
    e.setdefault("sequences", [])
    return e


# ---------------------------------------------------------------- code plan (dialect-neutral)

def _ident(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", s)
    return ("_" + s) if s[:1].isdigit() else s


class Dialect:
    def __init__(self, scl: bool):
        self.scl = scl

    def g(self, name: str) -> str:          # a global PLC tag (I/O)
        return f'"{name}"' if self.scl else name

    def time(self, sec: float) -> str:
        return f"T#{int(sec)}S" if sec >= 1 else f"T#{int(sec * 1000)}MS"


FB_LIB_ST = {
    "FB_OnOffValve": """FUNCTION_BLOCK FB_OnOffValve
VAR_INPUT
    AutoReq    : BOOL;          (* open request from sequences / logic *)
    ManReq     : BOOL;          (* open request from the operator (HMI) *)
    Auto       : BOOL := TRUE;  (* TRUE = auto, FALSE = manual *)
    Interlock  : BOOL;          (* TRUE = forced closed *)
    ForceOpen  : BOOL;          (* TRUE = forced open (e.g. vent on high pressure) *)
    ZSO        : BOOL;          (* open limit switch *)
    ZSC        : BOOL;          (* closed limit switch *)
    UseFeedback: BOOL := TRUE;
    TravelTime : TIME := T#15S;
    Reset      : BOOL;
END_VAR
VAR_OUTPUT
    Out      : BOOL;
    IsOpen   : BOOL;
    IsClosed : BOOL;
    Fault    : BOOL;
END_VAR
VAR
    tTravel : TON;
END_VAR
    IF Reset THEN Fault := FALSE; END_IF;
    IF ForceOpen THEN
        Out := TRUE;
    ELSIF Interlock OR Fault THEN
        Out := FALSE;
    ELSIF Auto THEN
        Out := AutoReq;
    ELSE
        Out := ManReq;
    END_IF;
    IF UseFeedback THEN
        IsOpen := ZSO AND NOT ZSC;
        IsClosed := ZSC AND NOT ZSO;
    ELSE
        IsOpen := Out;
        IsClosed := NOT Out;
    END_IF;
    tTravel(IN := (Out AND NOT IsOpen) OR (NOT Out AND NOT IsClosed), PT := TravelTime);
    IF tTravel.Q THEN Fault := TRUE; END_IF;
END_FUNCTION_BLOCK""",
    "FB_Motor": """FUNCTION_BLOCK FB_Motor
VAR_INPUT
    AutoReq   : BOOL;
    ManReq    : BOOL;
    Auto      : BOOL := TRUE;
    Interlock : BOOL;
    RunFB     : BOOL;          (* running feedback *)
    Trip      : BOOL;          (* overload / VFD fault *)
    StartTime : TIME := T#10S;
    Reset     : BOOL;
END_VAR
VAR_OUTPUT
    Out     : BOOL;
    Running : BOOL;
    Fault   : BOOL;
END_VAR
VAR
    tStart : TON;
END_VAR
    IF Reset AND NOT Trip THEN Fault := FALSE; END_IF;
    IF Trip THEN Fault := TRUE; END_IF;
    IF Interlock OR Fault THEN
        Out := FALSE;
    ELSIF Auto THEN
        Out := AutoReq;
    ELSE
        Out := ManReq;
    END_IF;
    Running := RunFB;
    tStart(IN := Out AND NOT RunFB, PT := StartTime);
    IF tStart.Q THEN Fault := TRUE; END_IF;
END_FUNCTION_BLOCK""",
    "FB_AnalogIn": """FUNCTION_BLOCK FB_AnalogIn
VAR_INPUT
    Raw     : INT;              (* 0..27648 = 4..20 mA *)
    LoRange : REAL := 0.0;
    HiRange : REAL := 100.0;
    LimHH   : REAL := 1.0E30;
    LimH    : REAL := 1.0E30;
    LimL    : REAL := -1.0E30;
    LimLL   : REAL := -1.0E30;
    Hyst    : REAL := 0.5;
    SimOn   : BOOL;             (* simulation: use SimValue instead of the input *)
    SimValue: REAL;
END_VAR
VAR_OUTPUT
    PV      : REAL;
    HH      : BOOL;
    H       : BOOL;
    L       : BOOL;
    LL      : BOOL;
    BadPV   : BOOL;
END_VAR
    IF SimOn THEN
        PV := SimValue;
        BadPV := FALSE;
    ELSE
        PV := LoRange + (INT_TO_REAL(Raw) / 27648.0) * (HiRange - LoRange);
        BadPV := (Raw < -864) OR (Raw > 32511);
    END_IF;
    HH := (PV >= LimHH) OR (HH AND PV > LimHH - Hyst);
    H  := (PV >= LimH)  OR (H  AND PV > LimH  - Hyst);
    L  := (PV <= LimL)  OR (L  AND PV < LimL  + Hyst);
    LL := (PV <= LimLL) OR (LL AND PV < LimLL + Hyst);
END_FUNCTION_BLOCK""",
    "FB_PID": """FUNCTION_BLOCK FB_PID
(* PI controller with anti-windup, output 0..100 %. Call cyclically every Cycle seconds (OB30).
   On S7-1500 it can be replaced by PID_Compact. *)
VAR_INPUT
    PV       : REAL;
    SP       : REAL;
    Kp       : REAL := 1.0;
    Ti       : REAL := 30.0;    (* s *)
    Direct   : BOOL;            (* TRUE: output rises with PV (cooling) *)
    Auto     : BOOL := TRUE;
    ManOut   : REAL;
    Track    : BOOL;            (* TRUE: output forced to TrackValue (interlock / sequence) *)
    TrackValue : REAL;
    Span     : REAL := 100.0;   (* PV span, to normalise the error *)
    Cycle    : REAL := 0.1;
END_VAR
VAR_OUTPUT
    Out      : REAL;
END_VAR
VAR
    I        : REAL;
    E        : REAL;
END_VAR
    IF Span <= 0.0 THEN Span := 100.0; END_IF;
    IF Direct THEN E := (PV - SP) / Span * 100.0; ELSE E := (SP - PV) / Span * 100.0; END_IF;
    IF Track THEN
        Out := TrackValue; I := TrackValue - Kp * E;
    ELSIF NOT Auto THEN
        Out := ManOut; I := ManOut - Kp * E;
    ELSE
        IF Ti > 0.0 THEN I := I + Kp * E * Cycle / Ti; END_IF;
        IF I > 100.0 THEN I := 100.0; ELSIF I < 0.0 THEN I := 0.0; END_IF;
        Out := Kp * E + I;
    END_IF;
    IF Out > 100.0 THEN Out := 100.0; ELSIF Out < 0.0 THEN Out := 0.0; END_IF;
END_FUNCTION_BLOCK""",
}

SEQ_ACTIONS = ("open", "close", "start", "stop", "setpoint", "auto", "manual")


def _cond(c: dict, devs: dict, d: Dialect) -> str:
    """A transition / interlock condition as an expression."""
    tag, kind = c.get("tag", ""), c.get("kind") or c.get("type", "")
    t = _ident(tag)
    dv = devs.get(tag, {})
    of = lambda k: [_ident(x["tag"]) for x in devs.values() if x["kind"] == k]      # noqa: E731
    if kind == "all_valves_healthy":
        return " AND ".join(f"NOT {v}.Fault" for v in of("onoff_valve")) or "TRUE"
    if kind == "all_drives_stopped":
        return " AND ".join(f"NOT {m}.Running" for m in of("motor")) or "TRUE"
    if kind == "all_instruments_healthy":
        return " AND ".join(f"NOT {x}.BadPV" for x in of("transmitter")) or "TRUE"
    if kind == "estop_released":
        return "NOT EStop"
    if kind in ("HH", "H", "L", "LL") and dv.get("kind") == "transmitter":
        return f"{t}.{kind}"
    if kind in (">=", "<=", ">", "<", "=") and dv.get("kind") == "transmitter":
        ref = _ident(c["sp"]) if c.get("sp") else f"{float(c.get('value') or 0):.2f}"
        return f"({t}.PV {kind} {ref})"
    if kind in ("fault", "bad") and dv.get("kind") == "transmitter":
        return f"{t}.BadPV"
    if kind in ("active", "on") and dv.get("kind") == "switch":
        return d.g(f"{tag}_DI")
    if kind in ("inactive", "off") and dv.get("kind") == "switch":
        return f"NOT {d.g(f'{tag}_DI')}"
    if kind in ("open", "running") and dv:
        return f"{t}.IsOpen" if "valve" in dv.get("kind", "") else f"{t}.Running"
    if kind in ("closed", "stopped") and dv:
        return f"{t}.IsClosed" if "valve" in dv.get("kind", "") else f"NOT {t}.Running"
    if kind in ("fault", "trip") and dv:
        return f"{t}.Fault"
    if kind == "estop":
        return "EStop"
    return "FALSE"


def _plant_body(model: dict, logic: dict, d: Dialect) -> tuple[str, str, list[str]]:
    """(VAR section, code, notes) of FB_Plant."""
    devs = {v["tag"]: v for v in model["devices"]}
    loops = [lp for lp in logic.get("loops", []) if lp.get("cv") in devs and lp.get("pv") in devs]
    loop_of = {lp["cv"]: lp for lp in loops}
    ilks = [i for i in logic.get("interlocks", []) if i.get("approved")]
    seqs = [s for s in logic.get("sequences", []) if s.get("approved")]
    notes = []
    var = ["VAR_INPUT", "    ModeAuto : BOOL := TRUE;   (* HMI: AUTO / MANUAL *)",
           "    Reset    : BOOL;           (* HMI: reset faults *)",
           "    EStop    : BOOL;           (* HMI / hard-wired E-STOP status *)"]
    for s in seqs:
        n = _ident(s["name"])
        var += [f"    {n}_Start : BOOL;", f"    {n}_Stop  : BOOL;", f"    {n}_Next  : BOOL;   (* HMI: operator confirm *)"]
    for sp in logic.get("setpoints", []):            # set points entered on the HMI (control philosophy)
        var.append(f"    {_ident(sp['name'])} : REAL;   (* {sp.get('text', '')} [{sp.get('unit', '')}] *)")
    var += ["END_VAR", "VAR", "    Perm_OK : BOOL;"]
    for s in seqs:
        var.append(f"    {_ident(s['name'])}_Abort : BOOL;")
    code: list[str] = []
    for v in model["devices"]:
        t, k = _ident(v["tag"]), v["kind"]
        if k == "onoff_valve":
            var += [f"    {t} : FB_OnOffValve;", f"    {t}_Req : BOOL;", f"    {t}_Ilk : BOOL;", f"    {t}_Force : BOOL;",
                    f"    {t}_Man : BOOL;"]
        elif k == "motor":
            var += [f"    {t} : FB_Motor;", f"    {t}_Req : BOOL;", f"    {t}_Ilk : BOOL;", f"    {t}_Man : BOOL;"]
        elif k == "transmitter":
            var += [f"    {t} : FB_AnalogIn;", f"    {t}_Sim : BOOL;", f"    {t}_SimValue : REAL;"]
        elif k == "control_valve":
            var += [f"    {t}_OUT : REAL;", f"    {t}_Ilk : BOOL;", f"    {t}_Man : REAL;"]
            if v["tag"] in loop_of:
                lp = loop_of[v["tag"]]
                var += [f"    {_ident(lp['id'])} : FB_PID;", f"    {_ident(lp['id'])}_SP : REAL := {float(lp['sp']):.1f};",
                        f"    {_ident(lp['id'])}_Auto : BOOL := TRUE;"]
    for s in seqs:
        n = _ident(s["name"])
        var += [f"    {n}_Step : INT;", f"    {n}_Prev : INT;", f"    {n}_Busy : BOOL;", f"    {n}_T : TON;",
                f"    {n}_TT : TIME;"]
    var += ["    tPid : TON;", "    PidTick : BOOL;", "END_VAR"]

    # ---- inputs: analog scaling and alarms
    code.append("// ---------------- 100 ms tick for the PID loops")
    code.append(f"tPid(IN := NOT tPid.Q, PT := {d.time(0.1)});")
    code.append("PidTick := tPid.Q;")
    code.append("// ---------------- analog inputs: scaling and alarm limits")
    for v in model["devices"]:
        if v["kind"] != "transmitter":
            continue
        t = _ident(v["tag"])
        span = v["hi"] - v["lo"]
        lims = {a: float(v.get(f"lim_{a}", v["lo"] + span * p)) for a, p in (("HH", .95), ("H", .85), ("L", .15), ("LL", .05))}
        use = set(v.get("alarms", []))
        args = [f"Raw := {d.g(v['tag'] + '_AI')}", f"LoRange := {float(v['lo']):.2f}", f"HiRange := {float(v['hi']):.2f}"]
        for a in ("HH", "H", "L", "LL"):
            if a in use:
                args.append(f"Lim{a} := {lims[a]:.2f}")
        args += [f"SimOn := {t}_Sim", f"SimValue := {t}_SimValue"]
        code.append(f"{t}(" + ", ".join(args) + ");")

    # ---- permissives (control philosophy)
    perms = [p_ for p_ in logic.get("permissives", []) if p_.get("conditions")]
    code.append("// ---------------- permissives / pre-requisites")
    code.append("Perm_OK := NOT EStop" + "".join(
        f"\n    AND ({' AND '.join(_cond(k, devs, d) for k in p_['conditions'])})   // {p_.get('description', '')}"
        for p_ in perms) + ";")
    for s in seqs:
        code.append(f"{_ident(s['name'])}_Abort := EStop;")

    # ---- interlocks (layer 3)
    code.append("")
    code.append("// ---------------- interlocks (approved cause & effect)")
    for v in model["devices"]:
        t = _ident(v["tag"])
        if v["kind"] in ("onoff_valve", "motor", "control_valve"):
            code.append(f"{t}_Ilk := EStop;")
        if v["kind"] == "onoff_valve":
            code.append(f"{t}_Force := FALSE;")
    for il in ilks:
        cond = " OR ".join(_cond(c, devs, d) for c in il.get("causes", [])) or "FALSE"
        code.append(f"// {il.get('id', '')}: {il.get('description', '')}")
        for ef in il.get("effects", []):
            et = ef.get("tag", "")
            if ef.get("action") == "abort":
                sn = _ident(ef.get("sequence") or et)
                if any(_ident(x["name"]) == sn for x in seqs):
                    code.append(f"{sn}_Abort := {sn}_Abort OR ({cond});")
                continue
            if et not in devs:
                notes.append(f"interlock {il.get('id')}: unknown device {et}")
                continue
            e = _ident(et)
            act = ef.get("action", "close")
            if act == "open" and devs[et]["kind"] == "onoff_valve":
                code.append(f"{e}_Force := {e}_Force OR ({cond});")
            else:
                code.append(f"{e}_Ilk := {e}_Ilk OR ({cond});")

    # ---- sequences (layer 4); without sequences nothing requests a device in auto
    if not seqs:
        for v in model["devices"]:
            if v["kind"] in ("onoff_valve", "motor"):
                code.append(f"{_ident(v['tag'])}_Req := FALSE;")
    for s in seqs:
        n = _ident(s["name"])
        steps = s.get("steps", [])
        code.append("")
        code.append(f"// ---------------- sequence: {s['name']} - {s.get('description', '')}")
        code.append(f"IF {n}_Stop OR {n}_Abort OR EStop OR NOT ModeAuto THEN {n}_Step := 0; END_IF;")
        code.append(f"IF {n}_Start AND {n}_Step = 0 AND ModeAuto AND Perm_OK AND NOT {n}_Abort THEN {n}_Step := 10; END_IF;")
        code.append(f"{n}_Busy := {n}_Step > 0;")
        code.append(f"{n}_TT := T#0S;")
        code.append(f"CASE {n}_Step OF")
        for i, st in enumerate(steps):
            num = (i + 1) * 10
            nxt = (i + 2) * 10 if i + 1 < len(steps) else 0
            code.append(f"    {num}: // {st.get('name', '')}")
            for a in st.get("actions", []):
                at, act = a.get("tag", ""), a.get("action", "")
                if at not in devs and act != "setpoint":
                    notes.append(f"sequence {s['name']} step {num}: unknown device {at}")
                    continue
                e = _ident(at)
                if act in ("open", "start"):
                    code.append(f"        {e}_Req := TRUE;")
                elif act in ("close", "stop"):
                    code.append(f"        {e}_Req := FALSE;")
                elif act == "setpoint":
                    lp = next((lp for lp in loops if lp["id"] == at or lp["cv"] == at or lp["pv"] == at), None)
                    if lp:
                        code.append(f"        {_ident(lp['id'])}_SP := {float(a.get('value', 0)):.1f};")
            tr = st.get("transition") or {}
            if tr.get("type") == "timer":
                if tr.get("sp"):              # time set point from the HMI, in seconds
                    code.append(f"        {n}_TT := DINT_TO_TIME(REAL_TO_DINT({_ident(tr['sp'])} * 1000.0));")
                else:
                    code.append(f"        {n}_TT := {d.time(float(tr.get('seconds') or 10))};")
                cond = f"{n}_T.Q"
            elif tr.get("type") == "condition":
                cond = _cond(tr, devs, d)
            else:   # operator confirms on the HMI (pop-up OK)
                cond = f"{n}_Next"
            code.append(f"        IF {cond} THEN {n}_Step := {nxt}; END_IF;")
        code.append("END_CASE;")
        code.append(f"{n}_T(IN := {n}_Step > 0 AND {n}_Step = {n}_Prev AND {n}_TT > T#0S, PT := {n}_TT);  (* restarts on every step change *)")
        code.append(f"{n}_Prev := {n}_Step;")
        code.append(f"IF {n}_Step = 0 THEN")
        touched = sorted({a.get("tag") for st in steps for a in st.get("actions", [])
                          if a.get("tag") in devs and devs[a["tag"]]["kind"] in ("onoff_valve", "motor")})
        for at in touched:
            code.append(f"    {_ident(at)}_Req := FALSE;")
        code.append("END_IF;")

    # ---- devices (layer 1)
    code.append("")
    code.append("// ---------------- devices")
    for v in model["devices"]:
        t, k, tag = _ident(v["tag"]), v["kind"], v["tag"]
        if k == "onoff_valve":
            code.append(f"{t}(AutoReq := {t}_Req, ManReq := {t}_Man, Auto := ModeAuto, Interlock := {t}_Ilk, "
                        f"ForceOpen := {t}_Force, ZSO := {d.g(tag + '_ZSO')}, ZSC := {d.g(tag + '_ZSC')}, Reset := Reset);")
            code.append(f"{d.g(tag + '_CMD')} := {t}.Out;")
        elif k == "motor":
            code.append(f"{t}(AutoReq := {t}_Req, ManReq := {t}_Man, Auto := ModeAuto, Interlock := {t}_Ilk, "
                        f"RunFB := {d.g(tag + '_FB')}, Trip := {d.g(tag + '_TRIP')}, Reset := Reset);")
            code.append(f"{d.g(tag + '_RUN')} := {t}.Out;")
        elif k == "control_valve":
            if tag in loop_of:
                lp = loop_of[tag]
                L, pv = _ident(lp["id"]), devs[lp["pv"]]
                code.append(f"// loop {lp['id']}: {lp['pv']} -> {tag}  ({lp.get('why', '')})")
                code.append(f"IF PidTick THEN")
                code.append(f"    {L}(PV := {_ident(lp['pv'])}.PV, SP := {L}_SP, Kp := {float(lp.get('kp', 1)):.2f}, "
                            f"Ti := {float(lp.get('ti', 30)):.1f}, Direct := {'TRUE' if lp.get('direct') else 'FALSE'}, "
                            f"Auto := ModeAuto AND {L}_Auto, ManOut := {t}_Man, Track := {t}_Ilk, TrackValue := 0.0, "
                            f"Span := {float(pv['hi'] - pv['lo']):.2f}, Cycle := 0.1);")
                code.append("END_IF;")
                code.append(f"{t}_OUT := {L}.Out;")
            else:
                code.append(f"IF {t}_Ilk THEN {t}_OUT := 0.0; ELSE {t}_OUT := {t}_Man; END_IF;")
            code.append(f"{d.g(tag + '_AO')} := REAL_TO_INT({t}_OUT * 276.48);")
    return "\n".join(var), "\n".join(code), notes


# ---------------------------------------------------------------- SCL (TIA Portal, S7-1500)

TIMER_ATTR = "{InstructionName := 'TON_TIME'; LibVersion := '1.0'}"


def _scl_decl(sections) -> str:
    out = []
    for sec, vs in sections:
        out.append(sec)
        for n, ty, init in vs:
            if ty.upper() == "TON":
                out.append(f"    {n} {TIMER_ATTR} : TON_TIME;")
            elif ty.startswith("FB_"):
                out.append(f'    {n} : "{ty}";')
            else:
                out.append(f"    {n} : {ty.capitalize() if ty.isupper() else ty}" + (f" := {init};" if init else ";"))
        out.append("END_VAR")
    return "\n".join(out)


def _hash_locals(body: str, names: list[str]) -> str:
    """TIA SCL sources: local variables are written #name - not after '.', not inside quotes, not as the
    parameter name of a call (  Reset := ... inside ( ... ) ), not in comments."""
    names_set = set(names)
    rx = re.compile(r'(?<![\w."#])([A-Za-z_]\w*)\b')
    out = []
    for line in body.splitlines():
        code, sep, comment = line.partition("//")

        def rep(m):
            n = m.group(1)
            if n not in names_set:
                return n
            before = code[:m.start()].rstrip()
            after = code[m.end():].lstrip()
            if after.startswith(":=") and before.endswith(("(", ",")):
                return n                        # formal parameter of a call
            return "#" + n
        out.append(rx.sub(rep, code) + sep + comment)
    return "\n".join(out)


def _scl_block(name: str, sections, body: str, comment: str = "") -> str:
    names = [n for _, vs in sections for n, _, _ in vs]
    body = "\n".join(ln for ln in body.splitlines())
    body = _hash_locals(body, names)
    body = re.sub(r"\(\*(.*?)\*\)", r"//\1", body)
    return (f'FUNCTION_BLOCK "{name}"\n{{ S7_Optimized_Access := \'TRUE\' }}\nVERSION : 0.1\n' +
            (f"// {comment}\n" if comment else "") + _scl_decl(sections) + "\n\nBEGIN\n" + body + "\nEND_FUNCTION_BLOCK\n")


def scl_source(drawing_id: str) -> tuple[str, str, list[str]]:
    """(blocks.scl, ob.scl, notes)"""
    model, logic = plant(drawing_id), logic_doc(drawing_id)
    d = Dialect(scl=True)
    var, code, notes = _plant_body(model, logic, d)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    lib = "\n\n".join(_scl_block(n, *_st_vars(src)) for n, src in FB_LIB_ST.items())
    secs, _ = _st_vars("FUNCTION_BLOCK FB_Plant\n" + var + "\nEND_FUNCTION_BLOCK")
    plant_fb = _scl_block("FB_Plant", secs, "\n".join("    " + ln if ln else "" for ln in code.splitlines()),
                          f"{HEADER} {model['title']} - generated {ts}")
    blocks = f"// {HEADER}\n// {model['title']}\n\n{lib}\n\n{plant_fb}"
    ob = ('DATA_BLOCK "IDB_Plant"\n{ S7_Optimized_Access := \'TRUE\' }\nVERSION : 0.1\nNON_RETAIN\n"FB_Plant"\n\nBEGIN\n'
          'END_DATA_BLOCK\n\n'
          'ORGANIZATION_BLOCK "Main"\nTITLE = "Main Program Sweep (Cycle)"\n'
          '{ S7_Optimized_Access := \'TRUE\' }\nVERSION : 0.1\n\nBEGIN\n    "IDB_Plant"();\nEND_ORGANIZATION_BLOCK\n')
    return blocks, ob, notes


def tia_tag_table(drawing_id: str) -> bytes:
    """PLC tag table in the TIA Portal import format (PLCTags sheet)."""
    import openpyxl
    model = plant(drawing_id)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PLC Tags"
    ws.append(["Name", "Path", "Data Type", "Logical Address", "Comment", "Hmi Visible", "Hmi Accessible",
               "Hmi Writeable", "Typeobject ID", "Version ID"])
    for r in io_list(model):
        ws.append([r["signal"], "PIDORA", r["datatype"], r["address"], r["desc"], "True", "True", "False", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- PLCopen XML (IEC 61131-3 ST)

def _st_vars(block: str) -> tuple[list[tuple[str, list[tuple[str, str, str]]]], str]:
    """Split an ST block into var sections [(kind, [(name, type, init)])] and its body."""
    sections, body = [], ""
    lines = block.splitlines()
    i = 0
    cur = None
    while i < len(lines):
        ln = lines[i].strip()
        if ln in ("VAR_INPUT", "VAR_OUTPUT", "VAR", "VAR_IN_OUT"):
            cur = (ln, [])
            sections.append(cur)
        elif ln == "END_VAR":
            cur = None
        elif cur is not None and ":" in ln:
            decl = re.sub(r"\(\*.*?\*\)|//.*$", "", ln).strip().rstrip(";")
            name, rest = decl.split(":", 1)
            ty, _, init = rest.partition(":=")
            cur[1].append((name.strip(), ty.strip(), init.strip()))
        elif cur is None and sections and not ln.startswith(("FUNCTION_BLOCK", "END_FUNCTION_BLOCK")):
            body += lines[i] + "\n"
        i += 1
    return sections, body.strip("\n")


def _xml_type(ty: str) -> str:
    base = ty.upper()
    if base in ("BOOL", "INT", "REAL", "TIME", "DINT", "WORD"):
        return f"<{base}/>"
    return f'<derived name="{escape(ty)}"/>'


def _pou_xml(name: str, kind: str, sections, body: str) -> str:
    tag = {"VAR_INPUT": "inputVars", "VAR_OUTPUT": "outputVars", "VAR": "localVars", "VAR_IN_OUT": "inOutVars"}
    iface = []
    for sec, vs in sections:
        items = []
        for n, ty, init in vs:
            iv = f'<initialValue><simpleValue value="{escape(init)}"/></initialValue>' if init else ""
            items.append(f'<variable name="{escape(n)}"><type>{_xml_type(ty)}</type>{iv}</variable>')
        iface.append(f"<{tag[sec]}>{''.join(items)}</{tag[sec]}>")
    return (f'<pou name="{escape(name)}" pouType="{kind}"><interface>{"".join(iface)}</interface>'
            f'<body><ST><xhtml xmlns="http://www.w3.org/1999/xhtml">{escape(body)}</xhtml></ST></body></pou>')


def plcopen_xml(drawing_id: str) -> tuple[str, list[str]]:
    model, logic = plant(drawing_id), logic_doc(drawing_id)
    d = Dialect(scl=False)
    var, code, notes = _plant_body(model, logic, d)
    pous = []
    for name, src in FB_LIB_ST.items():
        secs, body = _st_vars(src)
        pous.append(_pou_xml(name, "functionBlock", secs, body))
    secs, _ = _st_vars("FUNCTION_BLOCK FB_Plant\n" + var + "\nEND_FUNCTION_BLOCK")
    pous.append(_pou_xml("FB_Plant", "functionBlock", secs, code))
    pous.append(_pou_xml("PLC_PRG", "program", [("VAR", [("Plant", "FB_Plant", "")])], "Plant();"))
    gvars = "".join(
        f'<variable name="{escape(r["signal"])}" address="{escape(r["address"])}"><type>{_xml_type(r["datatype"])}</type>'
        f'<documentation><xhtml xmlns="http://www.w3.org/1999/xhtml">{escape(r["desc"])}</xhtml></documentation></variable>'
        for r in io_list(model))
    ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<project xmlns="http://www.plcopen.org/xml/tc6_0201">
  <fileHeader companyName="PIDORA Studio" productName="PIDORA Studio" productVersion="2.0" creationDateTime="{ts}" contentDescription="{escape(HEADER)}"/>
  <contentHeader name="{escape(model['title'] or 'PIDORA')}"><coordinateInfo><fbd><scaling x="1" y="1"/></fbd><ld><scaling x="1" y="1"/></ld><sfc><scaling x="1" y="1"/></sfc></coordinateInfo></contentHeader>
  <types><dataTypes/><pous>{"".join(pous)}</pous></types>
  <instances><configurations><configuration name="Config"><resource name="Res">
    <task name="PlantTask" interval="T#100ms" priority="1"><pouInstance name="Main" typeName="PLC_PRG"/></task>
    <globalVars>{gvars}</globalVars>
  </resource></configuration></configurations></instances>
</project>
"""
    return xml, notes


# ---------------------------------------------------------------- the package

def package(drawing_id: str) -> bytes:
    """PLC package for Siemens TIA Portal V19: the LADDER program as a Version Control Interface workspace
    (no Openness needed), plus the same logic in SCL, PLCopen ST and the engineering lists."""
    from studio import ladder
    from studio.engineering import workbook
    lad, n3 = ladder.vci_files(drawing_id)
    blocks, ob, n1 = scl_source(drawing_id)
    xml, n2 = plcopen_xml(drawing_id)
    cp = (logic_doc(drawing_id).get("cp") or {}).get("filename", "")
    readme = f"""{HEADER}
Generated from the control philosophy: {cp}

1. TIA_V19_Ladder   THE PLC PROGRAM IN LADDER (LAD) for S7-1500 / TIA Portal V19.
                    A Version Control Interface workspace: import it from the TIA Portal user interface,
                    no Openness or extra software. Steps: TIA_V19_Ladder/README_import_TIA_V19.txt

2. Extra_SCL        the same logic as SCL source (External source files > Generate blocks from source),
                    including the PID control loops. Use EITHER the ladder OR the SCL program in one PLC.
3. PLCopen          IEC 61131-3 Structured Text for other PLC brands.
4. Engineering_lists.xlsx  devices, I/O list, alarms, HMI tags.

Notes from the generator:
""" + ("\n".join(" - " + n for n in n3 + n1 + n2) or " - none")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, txt in lad.items():
            z.writestr(f"TIA_V19_Ladder/{name}", txt)
        z.writestr("Extra_SCL/01_Blocks.scl", blocks)
        z.writestr("Extra_SCL/02_IDB_and_OB.scl", ob)
        z.writestr("Extra_SCL/PLC_tags.xlsx", tia_tag_table(drawing_id))
        z.writestr("PLCopen/PIDORA_plcopen.xml", xml)
        z.writestr("Engineering_lists.xlsx", workbook(drawing_id))
        z.writestr("README.txt", readme.replace("\n", "\r\n"))
    return buf.getvalue()
