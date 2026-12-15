"""Layer 3 and 4 of the control logic, drafted by the AI and approved by the engineer:
interlocks (cause & effect) and sequences (batch steps from the operating procedure).

Everything the AI returns is checked against the plant model: unknown tags, actions and conditions are
dropped, and every item starts as NOT approved - only approved items go into the PLC code.
"""
from __future__ import annotations

import io
import json
import re
import zipfile

from studio import db, llm
from studio.engineering import alarms, plant
from studio.plc import logic_doc

CAUSE_KINDS = {"HH", "H", "L", "LL", ">=", "<=", ">", "<", "active", "inactive", "trip", "fault", "estop",
               "open", "closed", "running", "stopped"}
EFFECT_ACTIONS = {"close", "open", "stop"}
SEQ_ACTIONS = {"open", "close", "start", "stop", "setpoint"}


def _devices_text(model: dict, loops: list[dict]) -> str:
    al = {}
    for a in alarms(model):
        al.setdefault(a["tag"], []).append(f"{a['type']}{'' if a['limit'] is None else '=' + format(a['limit'], 'g')}")
    lines = []
    for d in model["devices"]:
        if d["kind"] == "manual_valve":
            continue
        extra = ""
        if d["kind"] == "transmitter":
            extra = f" range {d['lo']:g}..{d['hi']:g} {d.get('unit', '')}; alarms {', '.join(al.get(d['tag'], [])) or '-'}"
        lines.append(f"{d['tag']}: {d['kind']} ({d['fn']}) on {d.get('equipment') or '?'}"
                     f"{'; service: ' + d['service'] if d.get('service') else ''}{extra}")
    for lp in loops:
        lines.append(f"{lp['id']}: control loop, {lp['pv']} controls {lp['cv']} (setpoint {lp['sp']} {lp.get('unit', '')})")
    return "\n".join(lines)


def _context(model: dict, loops: list[dict]) -> str:
    return (f"Plant: {model['title']}\nEquipment: {', '.join(e['label'] for e in model['equipment'])}\n"
            f"Stream names on the screens: {', '.join(model['streams']) or '-'}\n\nDevices (use ONLY these tags):\n"
            + _devices_text(model, loops))


# ---------------------------------------------------------------- interlocks

ILK_RULES = """You are a senior process-automation engineer (pharma / API / specialty-chemical batch plants, ISA-84
aware). Draft the BASIC PROCESS CONTROL interlocks (not SIS) for the plant below as a cause & effect list.

Typical good practice: receiver / vessel level high-high closes its inlet valves; reactor / jacket temperature
high-high closes heating (steam) valves and opens / keeps cooling; pressure high-high closes N2 / feed and
opens the vent; low-low level stops the pump fed from that vessel (dry-run protection); pump trip closes its
discharge control valve; gas (O2, LEL, H2) high-high stops charging and the agitator; E-STOP stops everything.
Use only devices that exist and make physical sense together (same equipment / line). 6 to 20 interlocks.

Return JSON only:
{"interlocks": [{"id": "IL01", "description": "short reason",
  "causes": [{"tag": "LS01", "kind": "active"}],          kinds: HH H L LL (transmitter alarms), active/inactive
                                                           (switch), trip/fault (pump/motor/valve), estop
  "effects": [{"tag": "XV09", "action": "close"}]}]}       actions: close / open (valve), stop (motor)
"""


def draft_interlocks(drawing_id: str) -> list[dict]:
    model, logic = plant(drawing_id), logic_doc(drawing_id)
    devs = {d["tag"]: d for d in model["devices"]}
    raw = llm.complete_json(ILK_RULES, [("text", _context(model, logic.get("loops", [])))], max_tokens=12000)
    data = json.loads(re.search(r"\{[\s\S]*\}", raw).group(0))
    out = []
    for i, il in enumerate(data.get("interlocks") or []):
        causes = [c for c in il.get("causes", []) if (c.get("kind") == "estop") or
                  (c.get("tag") in devs and c.get("kind") in CAUSE_KINDS)]
        effects = [e for e in il.get("effects", []) if e.get("tag") in devs and e.get("action") in EFFECT_ACTIONS
                   and devs[e["tag"]]["kind"] in ("onoff_valve", "control_valve", "motor")]
        if causes and effects:
            out.append({"id": il.get("id") or f"IL{i + 1:02d}", "description": il.get("description", "")[:200],
                        "causes": causes, "effects": effects, "approved": False, "source": "ai"})
    return out


# ---------------------------------------------------------------- sequences

SEQ_RULES = """You are a senior batch-automation engineer (ISA-88). Turn the operating procedure into PLC
sequences (one per operation / phase, e.g. N2 venting, charging, heating, distillation, cooling, drain) for the
plant below. If no procedure is given, draft the typical sequences for this kind of plant.

Rules: use ONLY the device tags listed. Each step sets the devices it needs (they keep that state until a
later step changes them) and ends with ONE transition. Keep it to what the procedure says; 3 to 12 steps.

Return JSON only:
{"sequences": [{"name": "N2_VENTING", "description": "...",
  "steps": [{"name": "Open N2 inlet",
             "actions": [{"tag": "XV01", "action": "open"}, {"tag": "TIC01", "action": "setpoint", "value": 80}],
                        actions: open / close (valves), start / stop (pumps, agitators), setpoint (loop id)
             "transition": {"type": "timer", "seconds": 300}
                        or {"type": "condition", "tag": "TT01", "kind": ">=", "value": 78}
                        or {"type": "condition", "tag": "LS01", "kind": "active"}
                        or {"type": "operator"} }]}]}
Names: UPPER_CASE with underscores.
"""


def extract_text(data: bytes, filename: str) -> str:
    """Text of an uploaded procedure / control philosophy (PDF, DOCX, TXT)."""
    name = filename.lower()
    if name.endswith(".pdf") or data[:4] == b"%PDF":
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages[:40])
    if name.endswith(".docx") or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
        xml = re.sub(r"</w:p>|<w:br\s*/>|<w:cr\s*/>", "\n", xml)
        xml = re.sub(r"<w:tab\s*/>", " ", xml)
        import html as _html
        return _html.unescape(re.sub(r"<[^>]+>", "", xml))
    return data.decode("utf-8", "ignore")


def draft_sequences(drawing_id: str, procedure: str = "") -> list[dict]:
    model, logic = plant(drawing_id), logic_doc(drawing_id)
    devs = {d["tag"]: d for d in model["devices"]}
    loop_ids = {lp["id"] for lp in logic.get("loops", [])}
    text = _context(model, logic.get("loops", []))
    text += "\n\nOperating procedure:\n" + (procedure.strip()[:40000] if procedure.strip() else "(none given)")
    raw = llm.complete_json(SEQ_RULES, [("text", text)], max_tokens=16000)
    data = json.loads(re.search(r"\{[\s\S]*\}", raw).group(0))
    out = []
    for sq in data.get("sequences") or []:
        steps = []
        for st in sq.get("steps", []):
            acts = []
            for a in st.get("actions", []):
                act, tag = a.get("action"), a.get("tag")
                if act == "setpoint" and tag in loop_ids:
                    acts.append({"tag": tag, "action": "setpoint", "value": float(a.get("value", 0))})
                elif act in SEQ_ACTIONS and tag in devs and devs[tag]["kind"] in ("onoff_valve", "motor"):
                    acts.append({"tag": tag, "action": act})
            tr = st.get("transition") or {"type": "operator"}
            if tr.get("type") == "condition" and (tr.get("tag") not in devs or tr.get("kind") not in CAUSE_KINDS):
                tr = {"type": "operator"}
            if tr.get("type") == "timer":
                tr = {"type": "timer", "seconds": max(1, int(float(tr.get("seconds", 10))))}
            steps.append({"name": str(st.get("name", ""))[:80], "actions": acts, "transition": tr})
        if steps:
            name = re.sub(r"[^A-Z0-9_]", "_", str(sq.get("name", f"SEQ_{len(out) + 1}")).upper())[:30] or f"SEQ_{len(out) + 1}"
            out.append({"name": name, "description": str(sq.get("description", ""))[:300], "steps": steps,
                        "approved": False, "source": "ai"})
    return out


def save(drawing_id: str, **parts) -> dict:
    db.col("engineering").update_one({"_id": drawing_id}, {"$set": parts}, upsert=True)
    return logic_doc(drawing_id)


# ---------------------------------------------------------------- the uploaded control philosophy -> logic

CP_RULES = """You are a senior PLC programmer (Siemens S7-1500). Read the plant's CONTROL PHILOSOPHY below and turn it
into PLC logic on THIS plant's tags. Follow the document exactly - do not add operations, interlocks or limits
that are not in it. Tags in the document look like [XV-13], [APT-01]; map them to the device list (same letters
and number). Set point values in the document are blank (entered on the HMI): give each set point a NAME and
refer to it by name ("sp") - never invent numbers.

Return JSON only:
{"setpoints": [{"name": "LT_N2_PRESS_SP", "text": "Reactor pressure [APT-01] SP", "unit": "Kg/cm2",
                "kind": "value" | "time"}],                          time set points are in seconds
 "permissives": [{"description": "All valves healthy", "conditions": [{"kind": "all_valves_healthy"}]}],
     condition kinds: all_valves_healthy, all_drives_stopped, all_instruments_healthy, estop_released,
     or a device condition (below)
 "sequences": [{"name": "PRESSURE_LEAK_TEST", "description": "...",
     "steps": [{"name": "Pressurise with N2",
                "actions": [{"tag": "XV-13", "action": "open"}],      open / close (valves), start / stop (drives)
                "transition": {"type": "condition", "tag": "APT-01", "kind": ">=", "sp": "LT_N2_PRESS_SP"}
                           or {"type": "timer", "sp": "LT_HOLD_TIME_SP"}  or {"type": "timer", "seconds": 5}
                           or {"type": "operator", "message": "Start reactor Agitator"}   (pop-up OK)
               }]}],
     one sequence per operation; a step lasts until its transition; actions keep their state until a later
     step changes them; the last step closes what the operation opened.
 "interlocks": [{"id": "IL01", "description": "...",
     "causes": [{"tag": "APT-01", "kind": "HH"}],   kinds: HH H L LL (alarm limits), >= <= > < with "sp" or
                    "value", active / inactive (switch), open / closed (valve), running / stopped / trip (drive),
                    fault (any device), estop
     "effects": [{"tag": "XV-13", "action": "close"}, {"sequence": "PRESSURE_LEAK_TEST", "action": "abort"}]}],
                    "Checking Interlocks: operation shall be aborted and valve closed" = abort + close effects
 "esd": {"causes": [...]},                          emergency shutdown: closes every valve, stops every drive
 "alarms": [{"text": "...", "tag": "APT-01", "kind": "H"}],
 "unmapped": ["tags or statements of the document that do not match this plant"]}
"""


def _norm(t: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(t or "").upper())


def _lookup(model: dict) -> tuple[dict, dict]:
    devs = {d["tag"]: d for d in model["devices"]}
    by_norm = {_norm(t): t for t in devs}
    for t in list(devs):                       # SR/XV-13 or XV13 -> also by the bare tag
        by_norm.setdefault(_norm(t.split("/")[-1]), t)
    return devs, by_norm


def dashed(t: str) -> str:
    return re.sub(r"^([A-Za-z]+)(\d)", r"\1-\2", t.replace("_", "-"))


def device_lines(model: dict) -> list[str]:
    return [f"- [{dashed(d['tag'])}] {d['kind']}: {d.get('service') or d['fn']}, on {d.get('equipment') or '?'}"
            + (f", {d['lo']:g}..{d['hi']:g} {d.get('unit', '')}" if d["kind"] == "transmitter" else "")
            for d in model["devices"] if d["kind"] != "manual_valve"]


def clean_logic(data: dict, model: dict, source: str = "cp") -> dict:
    """Check logic written by the AI (control-philosophy format) against the plant: unknown tags, actions and
    set points are dropped and reported in 'unmapped'."""
    devs, by_norm = _lookup(model)

    def tag(t):
        return by_norm.get(_norm(t))

    unmapped = list(data.get("unmapped") or [])
    sps = []
    for sp in data.get("setpoints") or []:
        n = re.sub(r"[^A-Z0-9_]", "_", str(sp.get("name", "")).upper()).strip("_")[:40]
        if n and n not in {x["name"] for x in sps}:
            sps.append({"name": n, "text": str(sp.get("text", ""))[:120], "unit": str(sp.get("unit", ""))[:20],
                        "kind": "time" if sp.get("kind") == "time" else "value"})
    spn = {x["name"] for x in sps}

    def cond(k: dict) -> dict | None:
        kind = k.get("kind")
        if kind in ("all_valves_healthy", "all_drives_stopped", "all_instruments_healthy", "estop_released", "estop"):
            return {"kind": kind}
        t = tag(k.get("tag"))
        if not t or kind not in CAUSE_KINDS | {"=", "bad"}:
            unmapped.append(f"condition {k.get('tag')} {kind}")
            return None
        out = {"tag": t, "kind": kind}
        if k.get("sp"):
            n = re.sub(r"[^A-Z0-9_]", "_", str(k["sp"]).upper()).strip("_")[:40]
            if n in spn:
                out["sp"] = n
        if "value" in k and isinstance(k["value"], (int, float)):
            out["value"] = float(k["value"])
        return out

    perms = []
    for p in data.get("permissives") or []:
        cs = [x for x in (cond(k) for k in p.get("conditions") or []) if x]
        perms.append({"description": str(p.get("description", ""))[:200], "conditions": cs})

    seqs = []
    for sq in data.get("sequences") or []:
        steps = []
        for st in sq.get("steps") or []:
            acts = []
            for a in st.get("actions") or []:
                t = tag(a.get("tag"))
                if t and a.get("action") in SEQ_ACTIONS and devs[t]["kind"] in ("onoff_valve", "motor", "control_valve"):
                    acts.append({"tag": t, "action": a["action"]} | ({"value": a["value"]} if "value" in a else {}))
                elif a.get("tag"):
                    unmapped.append(f"action {a.get('action')} {a.get('tag')}")
            tr = st.get("transition") or {"type": "operator"}
            if tr.get("type") == "condition":
                c_ = cond(tr)
                tr = {"type": "condition", **c_} if c_ else {"type": "operator", "message": "confirm"}
            elif tr.get("type") == "timer":
                n = re.sub(r"[^A-Z0-9_]", "_", str(tr.get("sp", "")).upper()).strip("_")
                tr = {"type": "timer", "sp": n} if n in spn else {"type": "timer", "seconds": max(1, int(float(tr.get("seconds") or 10)))}
            else:
                tr = {"type": "operator", "message": str(tr.get("message", ""))[:120]}
            steps.append({"name": str(st.get("name", ""))[:80], "actions": acts, "transition": tr})
        if steps:
            name = re.sub(r"[^A-Z0-9_]", "_", str(sq.get("name", "")).upper()).strip("_")[:30] or f"SEQ_{len(seqs) + 1}"
            seqs.append({"name": name, "description": str(sq.get("description", ""))[:300], "steps": steps,
                         "approved": True, "source": source})
    seq_names = {s["name"] for s in seqs}

    ilks = []
    for i, il in enumerate(data.get("interlocks") or []):
        causes = [x for x in (cond(k) for k in il.get("causes") or []) if x]
        effects = []
        for e in il.get("effects") or []:
            if e.get("action") == "abort":
                n = re.sub(r"[^A-Z0-9_]", "_", str(e.get("sequence", "")).upper()).strip("_")[:30]
                if n in seq_names:
                    effects.append({"sequence": n, "action": "abort"})
            else:
                t = tag(e.get("tag"))
                if t and e.get("action") in EFFECT_ACTIONS and devs[t]["kind"] in ("onoff_valve", "control_valve", "motor"):
                    effects.append({"tag": t, "action": e["action"]})
                elif e.get("tag"):
                    unmapped.append(f"effect {e.get('action')} {e.get('tag')}")
        if causes and effects:
            ilks.append({"id": str(il.get("id") or f"IL{i + 1:02d}")[:12], "description": str(il.get("description", ""))[:200],
                         "causes": causes, "effects": effects, "approved": True, "source": source})
    esd = [x for x in (cond(k) for k in (data.get("esd") or {}).get("causes") or []) if x]
    if esd:
        ilks.append({"id": "ESD", "description": "Emergency shutdown", "causes": esd,
                     "effects": [{"tag": d["tag"], "action": "close" if "valve" in d["kind"] else "stop"}
                                 for d in model["devices"] if d["kind"] in ("onoff_valve", "control_valve", "motor")]
                     + [{"sequence": s["name"], "action": "abort"} for s in seqs], "approved": True, "source": source})
    return {"setpoints": sps, "permissives": perms, "sequences": seqs, "interlocks": ilks,
            "alarms": (data.get("alarms") or [])[:200], "unmapped": sorted(set(map(str, unmapped)))[:100]}


def parse_cp(drawing_id: str, text: str, filename: str = "") -> dict:
    """Read the uploaded control philosophy into setpoints / permissives / sequences / interlocks (approved: it is
    the client's document; the engineer can switch items off)."""
    model = plant(drawing_id)
    raw = llm.complete_json(CP_RULES, [("text", "DEVICES OF THIS PLANT:\n" + "\n".join(device_lines(model))),
                                       ("text", "CONTROL PHILOSOPHY:\n" + text[:60000])], max_tokens=24000)
    data = json.loads(re.search(r"\{[\s\S]*\}", raw).group(0))
    c = clean_logic(data, model, "cp")
    doc = {"cp": {"filename": filename, "uploaded_at": db.now(), "chars": len(text)},
           "procedure": text[:100000], "setpoints": c["setpoints"], "permissives": c["permissives"],
           "sequences": c["sequences"], "interlocks": c["interlocks"], "cp_alarms": c["alarms"],
           "cp_unmapped": c["unmapped"]}
    db.col("engineering").update_one({"_id": drawing_id}, {"$set": doc}, upsert=True)
    return doc


# ---------------------------------------------------------------- AI assistant on the Engineering page

EDIT_RULES = """You are the PLC engineering assistant of PIDORA Studio (Siemens S7-1500, TIA Portal). The engineer
asks for changes to the plant's control logic in plain words. The PLC code (SCL, ST, ladder) and the lists are
GENERATED from this logic, so you change the logic - never write code.

You get the current logic in the control-philosophy format (tags written like [XV-13]). Make exactly the change
asked; keep everything else as it is. Use only tags from the device list. If the request is unclear or a tag
does not exist, change nothing and ask (questions).

Return JSON only:
{"reply": "1-3 sentences: what you changed (or why not)",
 "changes": {   only the parts you changed, each as the COMPLETE new list in the same format as given:
    "setpoints": [...], "permissives": [...], "sequences": [...], "interlocks": [...] },
 "loops": [ complete new list of control loops, only if changed:
    {"id": "TIC01", "cv": "CV-01", "pv": "TT-01", "sp": 80, "unit": "°C", "kp": 1.0, "ti": 120, "direct": false} ],
 "devices": [ {"tag": "TT-01", "lo": 0, "hi": 250, "unit": "°C", "lim_HH": 240, "lim_H": 220, "lim_L": 10,
               "lim_LL": 5, "service": "Reactor mass temperature"} ]   only devices you changed, only the changed keys,
 "questions": ["short question for the engineer, if needed"],
 "suggestions": ["2-3 short follow-up requests the engineer may want next"]}
"""


def _for_ai(doc: dict) -> dict:
    """Current logic in the AI format (tags with a dash)."""
    def t(x):
        return dashed(x) if isinstance(x, str) else x

    def cond(k):
        return {**k, **({"tag": t(k["tag"])} if k.get("tag") else {})}

    return {
        "setpoints": doc.get("setpoints", []),
        "permissives": [{**p, "conditions": [cond(k) for k in p.get("conditions", [])]} for p in doc.get("permissives", [])],
        "sequences": [{"name": s["name"], "description": s.get("description", ""), "approved": s.get("approved", True),
                       "steps": [{"name": st["name"], "actions": [{**a, "tag": t(a["tag"])} for a in st["actions"]],
                                  "transition": cond(st.get("transition") or {})} for st in s["steps"]]}
                      for s in doc.get("sequences", [])],
        "interlocks": [{"id": i["id"], "description": i.get("description", ""), "approved": i.get("approved", True),
                        "causes": [cond(k) for k in i.get("causes", [])],
                        "effects": [{**e, **({"tag": t(e["tag"])} if e.get("tag") else {})} for e in i.get("effects", [])]}
                       for i in doc.get("interlocks", [])],
    }


def ai_edit(drawing_id: str, message: str, history: list[dict] | None = None) -> dict:
    model = plant(drawing_id)
    devs, by_norm = _lookup(model)
    doc = logic_doc(drawing_id)
    cur = _for_ai(doc)
    loops = [{**lp, "cv": dashed(lp["cv"]), "pv": dashed(lp["pv"])} for lp in doc.get("loops", [])]
    hist = "\n".join(f"{h.get('role', 'user')}: {str(h.get('text', ''))[:600]}" for h in (history or [])[-8:])
    parts = [("text", "DEVICES OF THIS PLANT:\n" + "\n".join(device_lines(model))),
             ("text", "CURRENT LOGIC:\n" + json.dumps(cur, ensure_ascii=False)
              + "\nCONTROL LOOPS:\n" + json.dumps(loops, ensure_ascii=False)),
             ("text", (f"CONVERSATION SO FAR:\n{hist}\n\n" if hist else "") + "ENGINEER'S REQUEST:\n" + message[:4000])]
    raw = llm.complete_json(EDIT_RULES, parts, max_tokens=24000)
    data = json.loads(re.search(r"\{[\s\S]*\}", raw).group(0))
    changes = data.get("changes") or {}
    upd: dict = {}
    done: list[str] = []
    unmapped: list[str] = []
    if any(k in changes for k in ("setpoints", "permissives", "sequences", "interlocks")):
        full = {k: changes.get(k, cur[k]) for k in ("setpoints", "permissives", "sequences", "interlocks")}
        c = clean_logic(full, model, "ai")
        approved = {("s", s["name"]): s.get("approved", True) for s in full["sequences"]}
        approved.update({("i", str(i.get("id"))): i.get("approved", True) for i in full["interlocks"]})
        for s in c["sequences"]:
            s["approved"] = bool(approved.get(("s", s["name"]), True))
        for i in c["interlocks"]:
            i["approved"] = bool(approved.get(("i", i["id"]), True))
        for k in ("setpoints", "permissives", "sequences", "interlocks"):
            if k in changes:
                upd[k] = c[k]
                done.append(f"{k}: {len(c[k])}")
        unmapped += c["unmapped"]
    if isinstance(data.get("loops"), list):
        lps = []
        for lp in data["loops"]:
            cv, pv = by_norm.get(_norm(lp.get("cv"))), by_norm.get(_norm(lp.get("pv")))
            if not cv or not pv:
                unmapped.append(f"loop {lp.get('id')}: {lp.get('cv')} / {lp.get('pv')}")
                continue
            try:
                lps.append({"id": re.sub(r"[^A-Z0-9_]", "", str(lp.get("id") or f"LOOP{len(lps) + 1}").upper())[:12],
                            "cv": cv, "pv": pv, "type": lp.get("type") or devs[pv].get("fn", ""),
                            "sp": float(lp.get("sp") or 0), "unit": str(lp.get("unit") or devs[pv].get("unit", "")),
                            "kp": float(lp.get("kp") or 1.0), "ti": float(lp.get("ti") or 60), "direct": bool(lp.get("direct")),
                            "why": "changed by the AI assistant"})
            except (TypeError, ValueError):
                unmapped.append(f"loop {lp.get('id')}: bad numbers")
        upd["loops"] = lps
        done.append(f"loops: {len(lps)}")
    sets = {}
    for dv in data.get("devices") or []:
        t = by_norm.get(_norm(dv.get("tag")))
        if not t:
            unmapped.append(f"device {dv.get('tag')}")
            continue
        for k in ("lo", "hi", "lim_HH", "lim_H", "lim_L", "lim_LL"):
            if isinstance(dv.get(k), (int, float)):
                sets[f"overrides.{t}.{k}"] = float(dv[k])
        for k in ("unit", "service"):
            if isinstance(dv.get(k), str):
                sets[f"overrides.{t}.{k}"] = dv[k][:120]
        done.append(f"device {t}")
    if upd or sets:
        db.col("engineering").update_one({"_id": drawing_id}, {"$set": {**upd, **sets}}, upsert=True)
    return {"reply": str(data.get("reply") or ("Done." if upd or sets else "No change made.")),
            "changed": done, "unmapped": sorted(set(unmapped))[:30],
            "questions": [str(q) for q in (data.get("questions") or [])][:4],
            "suggestions": [str(q) for q in (data.get("suggestions") or [])][:4]}
