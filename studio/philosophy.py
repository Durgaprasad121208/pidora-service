"""Control philosophy of one drawing, in the company format (Nexsys / Enggis control philosophy):

  CONFIGURATION FIELDS · PERMISSIVES / PRE-REQUISITES · PRE-START CONDITIONS · SEQUENCE LOGIC (operation wise:
  set points, START/STOP, steps with pop-up messages and cases, STOP + manual reset, ALARMS, Checking
  Interlocks, Hardware Instruments) · EMERGENCY SHUTDOWN · UTILITY CONTROL OPERATION · annex instrument list.

A deterministic draft is always built from the engineering data (approved sequences and interlocks). "generate"
lets the AI rewrite it in the company style (the company's own document is its style reference) and it is
stored. The Word file uses the company document as its template (header with logo, sign-off footer, page
border, watermark, Times New Roman, numbering); only the body is replaced.
"""
from __future__ import annotations

import datetime as dt
import html
import io
import json
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from studio import db, llm
from studio.engineering import alarms, plant
from studio.plc import logic_doc

TEMPLATES = Path(__file__).parent / "templates"
TEMPLATE_DOCX = TEMPLATES / "control_philosophy_template.docx"
EXAMPLE_TXT = TEMPLATES / "control_philosophy_example.txt"

KIND_TXT = {"onoff_valve": "on/off valve", "control_valve": "control valve", "manual_valve": "hand valve",
            "motor": "drive", "transmitter": "transmitter", "switch": "switch"}


def dash(tag: str) -> str:
    """XV13 -> XV-13, APT01 -> APT-01, SSR_001_AGT -> SSR-001-AGT (the way tags are written in the document)."""
    t = tag.replace("_", "-")
    return re.sub(r"^([A-Za-z]+)(\d)", r"\1-\2", t)


def _name(d: dict) -> str:
    return f"{(d.get('service') or KIND_TXT[d['kind']]).strip()} [{dash(d['tag'])}]"


# ---------------------------------------------------------------- deterministic draft

def _draft(model: dict, logic: dict, meta: dict) -> dict:
    devs = {v["tag"]: v for v in model["devices"]}
    tx = [v for v in model["devices"] if v["kind"] == "transmitter"]
    main = next((e for e in model["equipment"] if e["type"] in ("REACTOR", "KETTLE")),
                model["equipment"][0] if model["equipment"] else None)
    ops = []
    ils = [i for i in logic["interlocks"] if i.get("approved")]
    for s in (q for q in logic["sequences"] if q.get("approved")):
        sps, steps, used, watched = [], [], set(), set()
        for st in s["steps"]:
            for a in st["actions"]:
                used.add(a["tag"])
                if a["action"] == "setpoint":
                    lp = next((x for x in logic["loops"] if x["id"] == a["tag"]), None)
                    if lp:
                        used.add(lp["pv"])
                        sps.append({"text": f"{_name(devs[lp['pv']]) if lp['pv'] in devs else lp['id']} SP",
                                    "unit": lp.get("unit", "")})
            tr = st["transition"]
            if tr["type"] == "timer":
                sps.append({"text": f"{st['name']} time SP", "unit": "Sec"})
            elif tr["type"] == "condition" and tr.get("tag") in devs:
                watched.add(tr["tag"])
                if tr.get("kind") in (">=", "<=", ">", "<"):
                    d = devs[tr["tag"]]
                    sps.append({"text": f"{_name(d)} SP", "unit": d.get("unit", "")})
        for k, st in enumerate(s["steps"]):
            acts = []
            for a in st["actions"]:
                d = devs.get(a["tag"])
                if a["action"] == "setpoint":
                    acts.append(f"control loop {a['tag']} shall control to its set point")
                elif d:
                    acts.append(f"{a['action']} the {_name(d)}")
            what = ", ".join(acts) or "hold the present state"
            tr = st["transition"]
            if tr["type"] == "timer":
                nxt = "after the given time SP, the sequence shall move to the next step"
            elif tr["type"] == "condition":
                d = devs.get(tr.get("tag") or "")
                who = _name(d) if d else str(tr.get("tag"))
                nxt = (f"once {who} reaches the SP, the sequence shall move to the next step"
                       if tr.get("kind") in (">=", ">", "<=", "<") else
                       f"once {who} is {tr.get('kind')}, the sequence shall move to the next step")
            else:
                nxt = None
            text = (f"Upon **START**, {what}" if k == 0 else f"Now, {what}") + (f"; {nxt}." if nxt else ".")
            step = {"text": text}
            if tr["type"] == "operator":
                step["popup"] = st["name"]
                step["answer"] = "OK, then sequence to the next step"
            steps.append(step)
        rel = [i for i in ils if any(e["tag"] in used for e in i["effects"])]
        title = s["name"].replace("_", " ")
        ops.append({
            "title": title,
            "setpoints": sps,
            "steps": steps,
            "stop": f"If **STOP** button is pressed between the operation, then the operation of \"{title}\" will be "
                    f"stopped and all its valves will be closed.",
            "alarms": ["If any valve fail feedback occurs.", "If any instruments failure occurs."] +
                      [f"If {_name(devs[t])} reaches the HSP." for t in sorted(watched) if devs[t]["kind"] == "transmitter"],
            "interlocks_intro": "Operation shall be aborted, and the valves shall be closed under the following conditions:" if rel else "",
            "interlocks": [i["description"] or " / ".join(f"{c.get('tag', 'E-STOP')} {c['kind']}" for c in i["causes"]) for i in rel],
            "hardware": [f"If {_name(devs[t])} failed." for t in sorted(used | watched)
                         if t in devs and devs[t]["kind"] == "transmitter"],
        })
    return {
        "system_title": (meta.get("system") or ((main["label"] if main else model["title"]) + " SYSTEM")).upper(),
        "configuration_fields": ["Enter the LRV & URV ranges of all instruments as per the instruments scaling.",
                                 "Enter the LSP & HSP values for all instruments for alarm configuration as per process requirement."],
        "permissives": ["All valves to be in healthy condition. (Status from valve feedback signals)",
                        "All drives / agitators to be in STOP condition. (NO RUN feedback)",
                        "All instruments to be in healthy condition. (No fault status)",
                        "Utility header temperatures should be maintained. (within limits)",
                        "Utility header pressures should be maintained. (within limits)"],
        "prestart": ["Enter all required process set parameters.",
                     "System shall validate utility limits (minimum/maximum) and confirm all instruments are healthy.",
                     "If any pre-start condition is not satisfactory, the message below will pop up on the relevant screen with alarms/messages as follows:"],
        "prestart_messages": [{"condition": "If any Valve in Fault Condition", "message": "Check < Inst-ID > valve status"},
                              {"condition": "If any of the instruments are in fault condition", "message": "< Inst-ID > failed – check instrument"},
                              {"condition": "If any other pre-requisites are not met", "message": "Pre-requisites are unhealthy"}],
        "scope_note": "Below control logic has been prepared by considering the P&ID"
                      + (f" of the {main['label']}" if main else "") + f" ({model['title']}).",
        "operations": ops,
        "esd": {"intro": "Upon occurrence of any of the following conditions, the Emergency Shutdown (ESD) shall be activated and the "
                         "operation shall be immediately aborted. All critical process valves, including feed, shall be closed and "
                         "the system shall be brought to a safe shutdown state.",
                "items": ["Emergency push button shutdown."] +
                         [f"If {_name(devs[c['tag']])} reaches High-high set point." for i in ils for c in i["causes"]
                          if c.get("kind") == "HH" and c.get("tag") in devs][:6]},
        "utility": None,
        "open_points": [f"Confirm LRV / URV of {dash(v['tag'])} ({v['lo']:g}–{v['hi']:g} {v.get('unit', '')})" for v in tx
                        if v.get("range_from") != "MIL"][:12],
    }


# ---------------------------------------------------------------- AI rewrite in the company style

RULES = """You are a senior process-automation engineer at an Indian pharma / API automation company. Write the
CONTROL PHILOSOPHY of the plant section below EXACTLY in the company's style - the style reference is one of
the company's own control philosophies (another plant). Copy its structure, wording habits and tone:
- operation wise ("SEQUENCE LOGIC (LOOP WISE)"), each operation: set points with blank fields (e.g.
  "Reactor pressure [APT-01] SP" + unit), numbered steps ("Upon **START**, open ... on/off valve [XV-13] ..."),
  pop-up messages (popup + answer, e.g. "Start reactor Agitator" / "OK, then sequence to the next step"),
  cases ("Case 1: If (PV ≤ ... LSP)") where the procedure has decisions, the STOP behaviour, ALARMS, Checking
  Interlocks ("Operation shall be aborted, and the ... valve [XV-..] shall be closed under the following
  conditions:"), Hardware Instruments. The START/STOP click step and the manual-reset note are added
  automatically - do not repeat them.
- tags always in square brackets with a dash: [XV-13], [CV-04], [APT-01], [TT-01]. Use ONLY the tags listed
  below - never tags from the style reference. Mark START / STOP in **double asterisks** (bold).
- Base the operations on the approved sequences, interlocks and the procedure. If no sequences are given,
  write the operations typical for this equipment (pressure test, inertization, charging, heating/cooling,
  transfer, venting ...) using the devices that exist.
- Include the UTILITY CONTROL OPERATION (heating / cooling / chilling changeover of the jacket) only if the
  plant has jacket utility valves (steam / CT water / chilled brine); otherwise "utility": null.
- Do not invent limits or numbers: set point values stay blank (the unit only).

Return JSON only:
{"system_title": "e.g. HYDROGENATION SYSTEM",
 "configuration_fields": ["..."], "permissives": ["..."], "prestart": ["..."],
 "prestart_messages": [{"condition": "If any Valve in Fault Condition", "message": "Check < Inst-ID > valve status"}],
 "scope_note": "Below control logic has been prepared by considering the P&ID of ...",
 "operations": [{"title": "PRESSURE LEAK TEST",
   "setpoints": [{"text": "Reactor pressure [APT-01] SP", "unit": "Kg/cm2", "note": "optional"}],
   "steps": [{"text": "Upon **START**, open reactor N2 inlet valve [XV-13] ...",
              "popup": "Start reactor Agitator", "answer": "OK, then sequence to the next step"},
             {"text": "During Holding timer:", "cases": [{"title": "Case 1: If (PV ≤ Reactor Pressure N2 LSP)",
                "items": ["..."], "popup": "Leak detected - check reactor leakage", "answer": "OK, ..."}]}],
   "stop": "If **STOP** button is pressed between the operation, ...",
   "alarms": ["If ..."], "interlocks_intro": "Operation shall be aborted, and ... shall be closed under the following conditions:",
   "interlocks": ["If ..."], "hardware": ["If ... [APT-01] failed."]}],
 "esd": {"intro": "...", "items": ["..."]},
 "utility": null or {"heating": ["CHBr", "CT WATER"], "cooling": ["STEAM", "CT WATER"],
   "setpoints": ["Reactor Mass Temp [TT-01] SP ____ ℃", "..."], "intro": ["Click on the \\"Temperature Control\\" button.", "..."],
   "sections": [{"title": "Heating Operation", "subtitle": "Liquid to steam change over", "steps": ["..."],
                 "alarms": ["..."], "interlocks_intro": "...", "interlocks": ["..."]}]},
 "open_points": ["items the client must confirm"]}
"""


def _plant_text(model: dict, logic: dict, meta: dict) -> str:
    L = [f"Drawing: {model['title']}", f"System: {meta.get('system') or '-'}", "Equipment:"]
    L += [f"- [{dash(e['tag'])}] {e['label']} ({e['type']})" for e in model["equipment"]]
    L.append("Devices (use only these tags, written as shown):")
    for d in model["devices"]:
        if d["kind"] == "manual_valve":
            continue
        rng = f", range {d['lo']:g}..{d['hi']:g} {d.get('unit', '')}" if d["kind"] == "transmitter" else ""
        L.append(f"- [{dash(d['tag'])}] {KIND_TXT[d['kind']]}: {d.get('service') or d['fn']}, on {d.get('equipment') or '?'}{rng}")
    L.append("Control loops:")
    L += [f"- {lp['id']}: [{dash(lp['cv'])}] controlled by [{dash(lp['pv'])}]" for lp in logic["loops"]]
    L.append("Approved interlocks:")
    for i in logic["interlocks"]:
        if i.get("approved"):
            L.append(f"- {i['description']}: if " + " or ".join(
                "E-STOP" if c["kind"] == "estop" else f"[{dash(c['tag'])}] {c['kind']}" for c in i["causes"])
                + " then " + ", ".join(f"{e['action']} [{dash(e['tag'])}]" for e in i["effects"]))
    L.append("Approved sequences:")
    for s in logic["sequences"]:
        if s.get("approved"):
            L.append(f"- {s['name']} ({s['description']}):")
            for k, st in enumerate(s["steps"]):
                L.append(f"    step {(k + 1) * 10} {st['name']}: " + ", ".join(
                    f"{a['action']} [{dash(a['tag'])}]" + (f"={a.get('value')}" if a["action"] == "setpoint" else "")
                    for a in st["actions"]) + f"; next: {json.dumps(st['transition'])}")
    if logic.get("procedure"):
        L.append("\nOperating procedure from the client:\n" + logic["procedure"][:20000])
    return "\n".join(L)


def generate(drawing_id: str, meta: dict | None = None) -> dict:
    model, logic = plant(drawing_id), logic_doc(drawing_id)
    meta = {**(logic.get("philosophy_meta") or {}), **{k: v for k, v in (meta or {}).items() if v is not None}}
    example = EXAMPLE_TXT.read_text(encoding="utf-8") if EXAMPLE_TXT.exists() else ""
    parts = [("text", "STYLE REFERENCE (the company's control philosophy for another plant - copy the style, not the tags):\n"
              + example), ("text", "THE PLANT TO DESCRIBE:\n" + _plant_text(model, logic, meta))]
    raw = llm.complete_json(RULES, parts, max_tokens=24000)
    text = json.loads(re.search(r"\{[\s\S]*\}", raw).group(0))
    text["generated_at"] = dt.datetime.now().isoformat(timespec="minutes")
    db.col("engineering").update_one({"_id": drawing_id}, {"$set": {"philosophy": text, "philosophy_meta": meta}},
                                     upsert=True)
    return text


def save_meta(drawing_id: str, meta: dict) -> None:
    db.col("engineering").update_one({"_id": drawing_id}, {"$set": {"philosophy_meta": meta}}, upsert=True)


def _doc(drawing_id: str) -> tuple[dict, dict, dict]:
    d = db.col("drawings").find_one({"_id": drawing_id}) or {}
    proj = db.col("projects").find_one({"_id": d.get("project_id")}) or {}
    model, logic = plant(drawing_id), logic_doc(drawing_id)
    meta = {"project": proj.get("name", ""), "client": proj.get("client", ""), "project_no": "", "system": ""}
    meta.update({k: v for k, v in (logic.get("philosophy_meta") or {}).items() if v})
    t = _draft(model, logic, meta)
    ai = logic.get("philosophy") or {}
    if ai.get("operations") is not None:              # company-format AI text (older text formats are ignored)
        t.update({k: v for k, v in ai.items() if v not in (None, "", [])})
        if ai.get("utility") is None:
            t["utility"] = None
    if meta.get("system"):
        t["system_title"] = meta["system"].upper()
    return t, meta, {"model": model, "logic": logic}


# ---------------------------------------------------------------- Word (company template)

FONT = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
BLUE = '<w:color w:val="0F4761"/>'


def _runs(text: str, bold=False, italic=False, underline=False, color: str = "") -> str:
    """Text with **bold** parts -> runs."""
    out = []
    for k, part in enumerate(re.split(r"\*\*(.+?)\*\*", str(text))):
        if not part:
            continue
        b = bold or k % 2 == 1
        rpr = FONT + ("<w:b/><w:bCs/>" if b else "") + ("<w:i/><w:iCs/>" if italic else "") + color + \
            '<w:sz w:val="24"/><w:szCs w:val="24"/>' + ('<w:u w:val="single"/>' if underline else "")
        out.append(f'<w:r><w:rPr>{rpr}</w:rPr><w:t xml:space="preserve">{escape(part)}</w:t></w:r>')
    return "".join(out)


class _Body:
    def __init__(self, first_num: int):
        self.xml: list[str] = []
        self.nums: list[tuple[int, int]] = []         # (numId, abstractNumId)
        self.next = first_num

    def num(self, abstract: int) -> int:
        n = self.next
        self.next += 1
        self.nums.append((n, abstract))
        return n

    def p(self, text="", *, num: int | None = None, ind: int | None = None, hanging: int | None = None, keep=False,
          **run) -> None:
        ppr = ('<w:pStyle w:val="ListParagraph"/>' if num or ind is not None else "") + \
              (f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num}"/></w:numPr>' if num else "") + \
              ("<w:keepNext/>" if keep else "") + \
              '<w:spacing w:after="0" w:line="360" w:lineRule="auto"/>' + \
              ((f'<w:ind w:left="{ind}"' + (f' w:hanging="{hanging}"' if hanging else "") + "/>") if ind is not None else "")
        self.xml.append(f"<w:p><w:pPr>{ppr}</w:pPr>{_runs(text, **run) if text else ''}</w:p>")

    def heading(self, text):                           # CONFIGURATION FIELDS: etc.
        self.p(text, bold=True, underline=True, color=BLUE, keep=True)

    def sub(self, text, ind=0):                        # ALARMS: / Checking Interlocks: ...
        self.p(text, bold=True, underline=True, ind=ind, keep=True)

    def ol(self, items, abstract=9001):
        if not items:
            return
        n = self.num(abstract)
        for it in items:
            self.p(it, num=n)

    def popup(self, msg, answer="OK, then sequence to the next step", ind=360):
        self.p(f"(Display pop-up Message “{msg}” ___{answer})", bold=True, italic=True, ind=ind)

    def table(self, head1: list[str] | None, head2: list[str] | None, rows: list[list[str]], widths: list[int]):
        def cell(t, w, b=False, span=1, fill=""):
            sp = f'<w:gridSpan w:val="{span}"/>' if span > 1 else ""
            sh = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
            return (f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>{sp}{sh}</w:tcPr><w:p><w:pPr><w:spacing w:after="0"/>'
                    f'<w:jc w:val="center"/></w:pPr>{_runs(t, bold=b)}</w:p></w:tc>')
        trs = []
        if head1:
            span = len(widths) // len(head1)
            trs.append("<w:tr>" + "".join(cell(h, sum(widths[:span]), True, span, "DBE5F1") for h in head1) + "</w:tr>")
        if head2:
            trs.append("<w:tr>" + "".join(cell(h, w, True, fill="EEF3F8") for h, w in zip(head2, widths)) + "</w:tr>")
        trs += ["<w:tr>" + "".join(cell(c, w) for c, w in zip(r, widths)) + "</w:tr>" for r in rows]
        bd = "".join(f'<w:{x} w:val="single" w:sz="4" w:color="000000"/>' for x in ("top", "left", "bottom", "right", "insideH", "insideV"))
        grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
        self.xml.append(f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:jc w:val="center"/><w:tblBorders>{bd}'
                        f'</w:tblBorders><w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{"".join(trs)}</w:tbl>')
        self.p()


# list formats added to the template's numbering
ABSTRACTS = {
    9001: ("decimal", "%1.", 360, 360, ""),                                      # numbered items
    9002: ("decimal", "%1.", 360, 360, '<w:b/><w:color w:val="0F4761"/>'),       # operations
    9003: ("bullet", "", 868, 360, ""),                                    # ❖ set points (Wingdings)
    9004: ("lowerRoman", "%1.", 1080, 360, ""),                                  # case items i. ii.
}


def _numbering_xml(base: str, nums: list[tuple[int, int]]) -> str:
    abs_xml = ""
    for aid, (fmt, txt, left, hang, rpr) in ABSTRACTS.items():
        font = ('<w:rFonts w:ascii="Wingdings" w:hAnsi="Wingdings" w:hint="default"/>' if fmt == "bullet" else
                '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>')
        abs_xml += (f'<w:abstractNum w:abstractNumId="{aid}"><w:multiLevelType w:val="hybridMultilevel"/>'
                    f'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{txt}"/>'
                    f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{left}" w:hanging="{hang}"/></w:pPr>'
                    f'<w:rPr>{font}{rpr}</w:rPr></w:lvl></w:abstractNum>')
    num_xml = "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="{a}"/><w:lvlOverride w:ilvl="0">'
                      f'<w:startOverride w:val="1"/></w:lvlOverride></w:num>' for n, a in nums)
    i = base.find("<w:num ")                         # abstractNums must come before every <w:num>
    base = base[:i] + abs_xml + base[i:] if i > 0 else base.replace("</w:numbering>", abs_xml + "</w:numbering>")
    i = base.find("<w:numIdMacAtCleanup")
    return base[:i] + num_xml + base[i:] if i > 0 else base.replace("</w:numbering>", num_xml + "</w:numbering>")


def _instrument_rows(model: dict) -> list[list[str]]:
    al: dict = {}
    for a in alarms(model):
        al.setdefault(a["tag"], {})[a["type"]] = a["limit"]
    rows = []
    for v in model["devices"]:
        if v["kind"] != "transmitter":
            continue
        lim = al.get(v["tag"], {})
        rows.append([dash(v["tag"]), v.get("service") or "", v.get("unit", ""), f"{v['lo']:g}", f"{v['hi']:g}",
                     "" if lim.get("L") is None else f"{lim['L']:g}", "" if lim.get("H") is None else f"{lim['H']:g}"])
    return rows


def _body(t: dict, data: dict) -> _Body:
    B = _Body(9100)
    B.heading("CONFIGURATION FIELDS:")
    B.ol(t.get("configuration_fields"))
    B.heading("PERMISSIVES/ PRE-REQUISITES:")
    B.ol(t.get("permissives"))
    B.heading("PRE-START CONDITIONS:")
    pre = t.get("prestart") or []
    for k, x in enumerate(pre, 1):
        B.p(f"{k}. {x}")
    for j, m in enumerate(t.get("prestart_messages") or [], 1):
        B.p(f"{len(pre)}.{j} {m.get('condition', '')}:", bold=True)
        B.p(f"**Message:** \"{m.get('message', '')}\"", ind=360)
    B.p()
    B.p(f"**SEQUENCE LOGIC (LOOP WISE):** {t.get('scope_note', '')}")
    opn = B.num(9002)
    for op in t.get("operations") or []:
        B.p(op.get("title", "").upper().rstrip(":") + ":", num=opn, bold=True, underline=True, color=BLUE, keep=True)
        if op.get("setpoints"):
            B.p("Enter all the required set points (SP).", ind=426)
            n = B.num(9003)
            for sp in op["setpoints"]:
                note = f" ({sp['note']})" if sp.get("note") else ""
                B.p(f"{sp.get('text', '')}__________ {sp.get('unit', '')}{note}", num=n, ind=868, hanging=360)
        steps = B.num(9001)
        B.p(f"Click on the **START/STOP** button to start/stop the operation of **\"{op.get('title', '').upper()}\"**.", num=steps)
        for st in op.get("steps") or []:
            if isinstance(st, str):
                st = {"text": st}
            B.p(st.get("text", ""), num=steps)
            if st.get("popup"):
                B.popup(st["popup"], st.get("answer") or "OK, then sequence to the next step")
            for c in st.get("cases") or []:
                B.p(c.get("title", ""), ind=360, bold=True)
                rn = B.num(9004)
                for it in c.get("items") or []:
                    B.p(it, num=rn, ind=1080, hanging=360)
                if c.get("popup"):
                    B.popup(c["popup"], c.get("answer") or "OK", ind=720)
        if op.get("stop"):
            B.p(op["stop"], num=steps)
        B.p("(Manual reset shall be required to restart the operation)", bold=True, italic=True, ind=360)
        if op.get("alarms"):
            B.sub("ALARMS:")
            B.p("Alarm to be generated during the below condition:", ind=0, bold=True)
            B.ol(op["alarms"])
        if op.get("interlocks"):
            B.sub("Checking Interlocks:")
            if op.get("interlocks_intro"):
                B.p(op["interlocks_intro"], ind=0, bold=True)
            B.ol(op["interlocks"])
        if op.get("hardware"):
            B.sub("Hardware Instruments:", ind=360)
            B.ol(op["hardware"])
        B.p()
    esd = t.get("esd") or {}
    if esd.get("items"):
        B.heading("EMERGENCY SHUTDOWN (ESD):")
        B.p(esd.get("intro", ""))
        B.p("(Manual reset shall be required to restart the operation)", bold=True, italic=True)
        B.ol(esd["items"])
    u = t.get("utility")
    if u:
        B.heading("UTILITY CONTROL OPERATION:")
        for k, x in enumerate(u.get("intro") or [], 1):
            B.p(f"{k}. {x}")
        heat, cool = u.get("heating") or [], u.get("cooling") or []
        if heat or cool:
            rows = [[heat[i] if i < len(heat) else "", "", "", cool[i] if i < len(cool) else "", "", ""]
                    for i in range(max(len(heat), len(cool)))]
            B.table(["HEATING", "COOLING"], ["Utility", "Min", "Max", "Utility", "Min", "Max"], rows,
                    [1800, 1100, 1100, 1800, 1100, 1100])
        if u.get("setpoints"):
            B.p("Enter all the required temperature control set points.", ind=426)
            n = B.num(9003)
            for sp in u["setpoints"]:
                B.p(sp, num=n, ind=868, hanging=360)
        for sec in u.get("sections") or []:
            B.p(sec.get("title", "") + ":", bold=True, underline=True, keep=True)
            if sec.get("subtitle"):
                B.p(f"({sec['subtitle']}):", bold=True)
            B.ol(sec.get("steps"))
            if sec.get("alarms"):
                B.sub("ALARMS: Alarm shall be generated under the following conditions:")
                B.ol(sec["alarms"])
            if sec.get("interlocks"):
                B.sub("Checking Interlocks:")
                if sec.get("interlocks_intro"):
                    B.p(sec["interlocks_intro"], bold=True)
                B.ol(sec["interlocks"])
    rows = _instrument_rows(data["model"])
    if rows:
        B.p()
        B.heading("ANNEXURE – INSTRUMENT CONFIGURATION (LRV / URV, LSP / HSP):")
        B.table(None, ["Tag", "Service", "Unit", "LRV", "URV", "LSP", "HSP"], rows, [1300, 3200, 900, 900, 900, 900, 900])
    if t.get("open_points"):
        B.heading("OPEN POINTS (TO BE CONFIRMED BY THE CLIENT):")
        B.ol(t["open_points"])
    return B


def _set_header(xml: str, title: str, project: str, project_no: str, client: str) -> str:
    """Fill the template's first-page header (title / project / project no) - its text is split over runs:
    the first run of each phrase gets the new text, the other runs of the phrase are emptied."""
    def runs():
        return list(re.finditer(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", xml))

    def replace(start_txt: str, end_txt: str, new: str):
        nonlocal xml
        rs = runs()
        texts = [m.group(1) for m in rs]
        joined = "".join(texts)
        s = joined.find(start_txt)
        if s < 0:
            return
        e = joined.find(end_txt, s)
        e = (e + len(end_txt)) if e >= 0 else s + len(start_txt)
        pos, first, edits = 0, True, []
        for m, tx in zip(rs, texts):
            a, b = pos, pos + len(tx)
            pos = b
            if b <= s or a >= e or not tx:
                continue
            edits.append((m.start(1), m.end(1), escape(new) if first else ""))
            first = False
        for a, b, rep in reversed(edits):
            xml = xml[:a] + rep + xml[b:]

    replace("CONTROL PHILOSOPHY FOR ", "SYSTEM", f"CONTROL PHILOSOPHY FOR {title}")
    replace("HDL-04", "PROJECT", " – ".join(x for x in (client, project) if x))
    replace("NXP260", "75", project_no)
    return xml


def to_docx(drawing_id: str) -> bytes:
    t, meta, data = _doc(drawing_id)
    B = _body(t, data)
    zin = zipfile.ZipFile(TEMPLATE_DOCX)
    doc = zin.read("word/document.xml").decode("utf-8")
    head, rest = doc.split("<w:body>", 1)
    sect = re.search(r"<w:sectPr[\s\S]*</w:sectPr>", rest).group(0)
    doc = head + "<w:body>" + "".join(B.xml) + sect + "</w:body></w:document>"
    title = (t.get("system_title") or "PROCESS SYSTEM").upper()
    project = meta.get("project") or data["model"]["title"]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for item in zin.infolist():
            b = zin.read(item.filename)
            if item.filename == "word/document.xml":
                b = doc.encode("utf-8")
            elif item.filename == "word/numbering.xml":
                b = _numbering_xml(b.decode("utf-8"), B.nums).encode("utf-8")
            elif re.match(r"word/header\d+\.xml$", item.filename):
                b = _set_header(b.decode("utf-8"), title, project, meta.get("project_no", ""), meta.get("client", "")).encode("utf-8")
            elif re.match(r"word/footer\d+\.xml$", item.filename):
                b = re.sub(rb"(<w:t[^>]*>)s(</w:t>)", rb"\1\2", b)       # stray 's' after the page count
            z.writestr(item, b)
    return out.getvalue()


# ---------------------------------------------------------------- HTML (same content, for the browser / print)

def _h(text) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(str(text)))


def to_html(drawing_id: str) -> str:
    t, meta, data = _doc(drawing_id)
    o: list[str] = []

    def ol(items, typ="1"):
        if items:
            o.append(f"<ol type='{typ}'>" + "".join(f"<li>{_h(x)}</li>" for x in items) + "</ol>")

    def popup(msg, ans):
        return f"<div class='pop'>(Display pop-up Message “{_h(msg)}” ___{_h(ans)})</div>"

    o.append("<h3>CONFIGURATION FIELDS:</h3>")
    ol(t.get("configuration_fields"))
    o.append("<h3>PERMISSIVES/ PRE-REQUISITES:</h3>")
    ol(t.get("permissives"))
    o.append("<h3>PRE-START CONDITIONS:</h3>")
    pre = t.get("prestart") or []
    o += [f"<p class='tight'>{k}. {_h(x)}</p>" for k, x in enumerate(pre, 1)]
    for j, m in enumerate(t.get("prestart_messages") or [], 1):
        o.append(f"<p class='tight'><b>{len(pre)}.{j} {_h(m.get('condition', ''))}:</b><br>"
                 f"<span class='in'><b>Message:</b> \"{_h(m.get('message', ''))}\"</span></p>")
    o.append(f"<p><b class='u'>SEQUENCE LOGIC (LOOP WISE):</b> {_h(t.get('scope_note', ''))}</p>")
    for n, op in enumerate(t.get("operations") or [], 1):
        o.append(f"<h4>{n}. {_h(op.get('title', '').upper())}:</h4><div class='op'>")
        if op.get("setpoints"):
            o.append("<p class='tight'>Enter all the required set points (SP).</p><ul class='sp'>" + "".join(
                f"<li>{_h(sp.get('text', ''))}__________ {_h(sp.get('unit', ''))}"
                + (f" ({_h(sp['note'])})" if sp.get("note") else "") + "</li>" for sp in op["setpoints"]) + "</ul>")
        li = [f"Click on the <b>START/STOP</b> button to start/stop the operation of <b>\"{_h(op.get('title', '').upper())}\"</b>."]
        for st in op.get("steps") or []:
            st = {"text": st} if isinstance(st, str) else st
            x = _h(st.get("text", ""))
            if st.get("popup"):
                x += popup(st["popup"], st.get("answer") or "OK, then sequence to the next step")
            for c in st.get("cases") or []:
                x += f"<div><b>{_h(c.get('title', ''))}</b><ol type='i'>" + "".join(f"<li>{_h(i)}</li>" for i in c.get("items") or []) + "</ol>"
                if c.get("popup"):
                    x += popup(c["popup"], c.get("answer") or "OK")
                x += "</div>"
            li.append(x)
        if op.get("stop"):
            li.append(_h(op["stop"]))
        o.append("<ol>" + "".join(f"<li>{x}</li>" for x in li) + "</ol>")
        o.append("<p class='pop'>(Manual reset shall be required to restart the operation)</p>")
        if op.get("alarms"):
            o.append("<p class='tight'><b class='u'>ALARMS:</b><br><b>Alarm to be generated during the below condition:</b></p>")
            ol(op["alarms"])
        if op.get("interlocks"):
            o.append(f"<p class='tight'><b class='u'>Checking Interlocks:</b><br><b>{_h(op.get('interlocks_intro', ''))}</b></p>")
            ol(op["interlocks"])
        if op.get("hardware"):
            o.append("<p class='tight'><b class='u'>Hardware Instruments:</b></p>")
            ol(op["hardware"])
        o.append("</div>")
    esd = t.get("esd") or {}
    if esd.get("items"):
        o.append(f"<h3>EMERGENCY SHUTDOWN (ESD):</h3><p>{_h(esd.get('intro', ''))}</p>"
                 "<p class='pop'>(Manual reset shall be required to restart the operation)</p>")
        ol(esd["items"])
    u = t.get("utility")
    if u:
        o.append("<h3>UTILITY CONTROL OPERATION:</h3>")
        o += [f"<p class='tight'>{k}. {_h(x)}</p>" for k, x in enumerate(u.get("intro") or [], 1)]
        heat, cool = u.get("heating") or [], u.get("cooling") or []
        o.append("<table><tr><th colspan=3>HEATING</th><th colspan=3>COOLING</th></tr><tr>"
                 + "<th>Utility</th><th>Min</th><th>Max</th>" * 2 + "</tr>"
                 + "".join(f"<tr><td>{_h(heat[i] if i < len(heat) else '')}</td><td></td><td></td>"
                           f"<td>{_h(cool[i] if i < len(cool) else '')}</td><td></td><td></td></tr>"
                           for i in range(max(len(heat), len(cool)))) + "</table>")
        if u.get("setpoints"):
            o.append("<ul class='sp'>" + "".join(f"<li>{_h(x)}</li>" for x in u["setpoints"]) + "</ul>")
        for sec in u.get("sections") or []:
            o.append(f"<h4>{_h(sec.get('title', ''))}:</h4>" + (f"<p class='tight'><b>({_h(sec['subtitle'])}):</b></p>" if sec.get("subtitle") else ""))
            ol(sec.get("steps"))
            if sec.get("alarms"):
                o.append("<p class='tight'><b class='u'>ALARMS:</b></p>")
                ol(sec["alarms"])
            if sec.get("interlocks"):
                o.append(f"<p class='tight'><b class='u'>Checking Interlocks:</b><br><b>{_h(sec.get('interlocks_intro', ''))}</b></p>")
                ol(sec["interlocks"])
    rows = _instrument_rows(data["model"])
    if rows:
        o.append("<h3>ANNEXURE – INSTRUMENT CONFIGURATION (LRV / URV, LSP / HSP):</h3><table><tr>"
                 + "".join(f"<th>{h}</th>" for h in ("Tag", "Service", "Unit", "LRV", "URV", "LSP", "HSP")) + "</tr>"
                 + "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>")
    if t.get("open_points"):
        o.append("<h3>OPEN POINTS (TO BE CONFIRMED BY THE CLIENT):</h3>")
        ol(t["open_points"])
    title = (t.get("system_title") or "").upper()
    e = html.escape
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Control philosophy – {e(title)}</title><style>
body{{font:16px/1.75 "Times New Roman",serif;color:#111;max-width:860px;margin:24px auto;padding:30px 44px;border:1px solid #000}}
.hd{{display:grid;grid-template-columns:120px 1fr 120px;border:1px solid #000;margin-bottom:20px}} .hd>div{{border:1px solid #000;padding:6px 8px;font-size:13px}}
.hd .t{{text-align:center;color:#1f4e79;font-weight:700;font-size:21px}}
h3,h4{{color:#0F4761;text-decoration:underline;font-size:16px;margin:16px 0 2px}}
.u{{text-decoration:underline}} .pop{{font-weight:700;font-style:italic;margin:0}} .op{{margin-left:22px}} .in{{margin-left:22px}}
p{{margin:4px 0}} .tight{{margin:0}} ol{{margin:2px 0 6px}} ul.sp{{list-style:"❖  ";margin:2px 0}}
table{{border-collapse:collapse;margin:8px 0}} th,td{{border:1px solid #000;padding:2px 10px;text-align:center;font-size:14px}}
@media print{{.noprint{{display:none}} body{{border:none;margin:0}}}}
</style></head><body><button class="noprint" onclick="print()" style="float:right">Print / save as PDF</button>
<div class="hd"><div></div><div class="t">CONTROL PHILOSOPHY FOR<br>{e(title)}</div><div>PROJECT NO:<br>{e(meta.get('project_no') or '')}</div>
<div>CLIENT NAME:<br>{e(meta.get('client') or '')}</div><div style="grid-column:span 2">{e(meta.get('project') or data['model']['title'])}</div></div>
{''.join(o)}</body></html>"""
