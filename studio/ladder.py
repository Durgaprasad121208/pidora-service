"""Ladder logic (LAD) for Siemens TIA Portal V19 / V20 / V21, generated from the logic read from the uploaded
control philosophy (permissives, interlocks, sequences, device outputs).

Program (variant "LAD"):
  DB_Logic        global DB: modes, set points, step bits, timers, device requests / interlocks   (SCL source)
  FC_Analog       scaling of the 4-20 mA inputs, alarm bits, valve / drive faults, time set points (SCL source)
  LAD_Permissives \
  LAD_Interlocks   |  LAD blocks as SimaticML XML (import with TIA Portal Openness: Import_to_TIA.ps1)
  LAD_Sequences    |
  LAD_Outputs     /
  Main (OB1)      calls the blocks in order                                                        (SCL source)

The same networks are returned as JSON for the ladder view in the app.
Control loops (PID) are in the SCL program; the LAD program covers the discrete logic.
"""
from __future__ import annotations

import re
from xml.sax.saxutils import escape

from studio.engineering import alarms, io_list, plant
from studio.plc import _ident, logic_doc

DB = "DB_Logic"
IFACE_NS = "http://www.siemens.com/automation/Openness/SW/Interface/v5"
FLG_NS = "http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v4"
ENGINEERING = "V19"            # SimaticML of TIA Portal V19 (Version Control Interface / Openness import)


class K:
    """A typed constant (Int / Real / Time) in a network."""
    def __init__(self, value, type_: str):
        self.value, self.type = value, type_

    def __str__(self):
        return str(self.value)

# ---------------------------------------------------------------- expressions
# ("c", sym, negated) contact · ("cmp", op, sym, sym|float) comparator · ("and", [..]) · ("or", [..]) · ("true",)
# outputs: ("coil"|"s"|"r", sym) · ("ton", timer_sym, pt_sym|seconds)
# sym: tuple of components - ("DB_Logic", "XV01_Req") or a global tag ("XV01_ZSO",)


def M(name: str) -> tuple:
    return (DB, name)


def G(name: str) -> tuple:
    return (name,)


def c(sym, neg=False):
    return ("c", sym, neg)


def AND(*xs):
    xs = [x for x in xs if x is not None and x != ("true",)]
    return xs[0] if len(xs) == 1 else ("and", list(xs)) if xs else ("true",)


def OR(*xs):
    xs = [x for x in xs if x is not None]
    return xs[0] if len(xs) == 1 else ("or", list(xs)) if xs else c(M("Always_FALSE"))


def text(e) -> str:
    """Readable form of an expression (comments, ladder view tooltips)."""
    if e[0] == "c":
        return ("NOT " if e[2] else "") + ".".join(e[1])
    if e[0] == "cmp":
        b = e[3] if isinstance(e[3], (int, float, K)) else ".".join(e[3])
        return f"{'.'.join(e[2])} {e[1]} {b}"
    if e[0] == "and":
        return " AND ".join(f"({text(x)})" if x[0] == "or" else text(x) for x in e[1])
    if e[0] == "or":
        return " OR ".join(text(x) for x in e[1])
    return "TRUE"


CMP = {">=": "Ge", "<=": "Le", ">": "Gt", "<": "Lt", "=": "Eq"}


class Plan:
    """The logic of one drawing as LAD networks, per block."""

    def __init__(self, drawing_id: str):
        self.model = plant(drawing_id)
        self.logic = logic_doc(drawing_id)
        self.devs = {d["tag"]: d for d in self.model["devices"]}
        self.valves = [d for d in self.model["devices"] if d["kind"] == "onoff_valve"]
        self.motors = [d for d in self.model["devices"] if d["kind"] == "motor"]
        self.tx = [d for d in self.model["devices"] if d["kind"] == "transmitter"]
        self.ilks = [i for i in self.logic.get("interlocks", []) if i.get("approved")]
        self.seqs = [s for s in self.logic.get("sequences", []) if s.get("approved")]
        self.sps = {s["name"]: s for s in self.logic.get("setpoints", [])}
        self.blocks: dict[str, list[dict]] = {"LAD_Analog": [], "LAD_Permissives": [], "LAD_Interlocks": [],
                                              "LAD_Sequences": [], "LAD_Outputs": []}
        self.notes: list[str] = []
        self._build()

    # -------------------------------------------------------------- conditions
    def cond(self, k: dict):
        """A cause / transition / permissive condition as an expression."""
        kind, tag = k.get("kind") or "", k.get("tag") or ""
        t = _ident(tag)
        d = self.devs.get(tag, {})
        sp = k.get("sp")
        if kind == "estop":
            return c(M("EStop"))
        if kind == "all_valves_healthy":
            return AND(*[c(M(f"{_ident(v['tag'])}_Fault"), True) for v in self.valves])
        if kind == "all_drives_stopped":
            return AND(*[c(G(f"{m['tag']}_FB"), True) for m in self.motors])
        if kind == "all_instruments_healthy":
            return AND(*[c(M(f"{_ident(x['tag'])}_Bad"), True) for x in self.tx])
        if kind == "estop_released":
            return c(M("EStop"), True)
        if d.get("kind") == "transmitter":
            if kind in ("HH", "H", "L", "LL"):
                return c(M(f"{t}_{kind}"))
            if kind in CMP:
                b = M(_ident(sp)) if sp else float(k.get("value") or 0)
                return ("cmp", kind, M(f"{t}_PV"), b)
            if kind in ("fault", "bad"):
                return c(M(f"{t}_Bad"))
        if d.get("kind") == "switch":
            return c(G(f"{tag}_DI"), kind in ("inactive", "off"))
        if d.get("kind") == "onoff_valve":
            if kind == "open":
                return c(G(f"{tag}_ZSO"))
            if kind == "closed":
                return c(G(f"{tag}_ZSC"))
            if kind in ("fault", "trip"):
                return c(M(f"{t}_Fault"))
        if d.get("kind") == "motor":
            if kind == "running":
                return c(G(f"{tag}_FB"))
            if kind == "stopped":
                return c(G(f"{tag}_FB"), True)
            if kind in ("fault", "trip"):
                return c(G(f"{tag}_TRIP"))
        self.notes.append(f"condition not understood: {tag} {kind}")
        return c(M("Always_FALSE"))

    # -------------------------------------------------------------- networks
    def net(self, block: str, title: str, expr, outs: list[tuple]):
        self.blocks[block].append({"title": title[:120], "expr": expr, "outs": outs})

    def _analog(self):
        """Scaling of the 4-20 mA inputs (NORM_X / SCALE_X), signal faults, alarm bits, valve / drive faults."""
        lim: dict = {}
        for a in alarms(self.model):
            lim.setdefault(a["tag"], {})[a["type"]] = a["limit"]
        A = "LAD_Analog"
        self.net(A, "Spare bit Always_FALSE", ("true",), [("r", M("Always_FALSE"))])
        for d in self.tx:
            t, raw = _ident(d["tag"]), G(f"{d['tag']}_AI")
            lo, hi = float(d.get("lo", 0)), float(d.get("hi", 100))
            self.net(A, f"{d['tag']} {d.get('service') or ''}: scale 0..27648 -> {lo:g}..{hi:g} {d.get('unit', '')}", ("true",),
                     [("chain", [("box", "NORM_X", {"value_type": "Int", "dest_type": "Real"},
                                  {"MIN": K(0, "Int"), "VALUE": raw, "MAX": K(27648, "Int")}, {"OUT": M(f"{t}_Norm")}),
                                 ("box", "SCALE_X", {"value_type": "Real", "dest_type": "Real"},
                                  {"MIN": K(lo, "Real"), "VALUE": M(f"{t}_Norm"), "MAX": K(hi, "Real")}, {"OUT": M(f"{t}_PV")})])])
            self.net(A, f"{d['tag']}: signal fault (wire break / overrange)",
                     OR(("cmp", "<", raw, K(-864, "Int"), "Int"), ("cmp", ">", raw, K(32511, "Int"), "Int")),
                     [("coil", M(f"{t}_Bad"))])
            for a, op in (("HH", ">="), ("H", ">="), ("L", "<="), ("LL", "<=")):
                v = lim.get(d["tag"], {}).get(a)
                if v is None:
                    self.net(A, f"{d['tag']} alarm {a}: not used", ("true",), [("r", M(f"{t}_{a}"))])
                else:
                    self.net(A, f"{d['tag']} alarm {a} ({op} {v:g} {d.get('unit', '')})",
                             ("cmp", op, M(f"{t}_PV"), K(float(v), "Real")), [("coil", M(f"{t}_{a}"))])
        for d in self.valves:
            self.net(A, f"{d['tag']}: fault (both limit switches)", AND(c(G(f"{d['tag']}_ZSO")), c(G(f"{d['tag']}_ZSC"))),
                     [("coil", M(f"{_ident(d['tag'])}_Fault"))])
        for d in self.motors:
            self.net(A, f"{d['label']}: fault (overload trip)", c(G(f"{d['tag']}_TRIP")),
                     [("coil", M(f"{_ident(d['tag'])}_Fault"))])

    def _build(self):
        self._analog()
        L = self.logic
        # ---- permissives
        perms = L.get("permissives") or []
        pe = [AND(*[self.cond(k) for k in p.get("conditions", [])]) for p in perms if p.get("conditions")]
        self.net("LAD_Permissives", "Permissives / pre-requisites: " + "; ".join(p.get("description", "") for p in perms)[:100]
                 if perms else "Permissives (none in the control philosophy)", AND(c(M("EStop"), True), *pe),
                 [("coil", M("Perm_OK"))])

        # ---- interlocks: latched trip bits, reset by RESET once the cause is gone
        trips: dict[str, list] = {}
        aborts: dict[str, list] = {}
        for il in self.ilks:
            n = f"IL_{_ident(il['id'])}"
            cause = OR(*[self.cond(k) for k in il.get("causes", [])])
            # RESET first, then the cause: a trip whose cause is still present stays set
            self.net("LAD_Interlocks", f"{il['id']}: reset", c(M("Reset")), [("r", M(n))])
            self.net("LAD_Interlocks", f"{il['id']}: {il.get('description', '')}", cause, [("s", M(n))])
            for e in il.get("effects", []):
                if e.get("action") == "abort":
                    aborts.setdefault(_ident(e.get("sequence") or e.get("tag") or ""), []).append(c(M(n)))
                elif e.get("tag") in self.devs:
                    key = f"{_ident(e['tag'])}_Force" if e.get("action") == "open" else f"{_ident(e['tag'])}_Ilk"
                    trips.setdefault(key, []).append(c(M(n)))
        for d in self.valves + self.motors:
            t = _ident(d["tag"])
            self.net("LAD_Interlocks", f"{d['tag']}: interlocked (E-STOP or trip)",
                     OR(c(M("EStop")), *trips.get(f"{t}_Ilk", [])), [("coil", M(f"{t}_Ilk"))])
            if d["kind"] == "onoff_valve" and trips.get(f"{t}_Force"):
                self.net("LAD_Interlocks", f"{d['tag']}: forced open", OR(*trips[f"{t}_Force"]), [("coil", M(f"{t}_Force"))])
        for s in self.seqs:
            n = _ident(s["name"])
            self.net("LAD_Interlocks", f"{s['name']}: abort", OR(c(M("EStop")), *aborts.get(n, [])),
                     [("coil", M(f"{n}_Abort"))])

        # ---- sequences: one bit per step
        req: dict[str, list] = {}
        for s in self.seqs:
            n = _ident(s["name"])
            steps = s.get("steps", [])
            S = [M(f"{n}_S{i + 1}") for i in range(len(steps))]
            idle = AND(*[c(x, True) for x in S])
            self.net("LAD_Sequences", f"{s['name']}: start (AUTO, permissives OK, not running)",
                     AND(c(M(f"{n}_Start")), c(M("ModeAuto")), c(M("Perm_OK")), c(M(f"{n}_Abort"), True), idle),
                     [("s", S[0])] if S else [])
            self.net("LAD_Sequences", f"{s['name']}: stop / abort / manual - all steps off",
                     OR(c(M(f"{n}_Stop")), c(M(f"{n}_Abort")), c(M("ModeAuto"), True)), [("r", x) for x in S])
            state: dict[str, bool] = {}
            for i, st in enumerate(steps):
                for a in st.get("actions", []):
                    if a.get("tag") in self.devs and self.devs[a["tag"]]["kind"] in ("onoff_valve", "motor"):
                        state[a["tag"]] = a.get("action") in ("open", "start")
                for tag, on in state.items():
                    if on:
                        req.setdefault(tag, []).append(c(S[i]))
                tr = st.get("transition") or {}
                if tr.get("type") == "timer":
                    pt = M(_ident(tr["sp"])) if tr.get("sp") else float(tr.get("seconds") or 10)
                    self.net("LAD_Sequences", f"{s['name']} step {(i + 1) * 10} timer", c(S[i]),
                             [("ton", M(f"{n}_T{i + 1}"), pt)])
                    tcond = c(M(f"{n}_T{i + 1}") + ("Q",))
                elif tr.get("type") == "condition":
                    tcond = self.cond(tr)
                else:
                    tcond = c(M(f"{n}_Next"))
                outs = [("r", S[i])] + ([("s", S[i + 1])] if i + 1 < len(steps) else [("s", M(f"{n}_Done"))])
                self.net("LAD_Sequences", f"{s['name']} step {(i + 1) * 10} {st.get('name', '')} -> "
                         + ("next step" if i + 1 < len(steps) else "done"), AND(c(S[i]), tcond), outs)
            self.net("LAD_Sequences", f"{s['name']}: running", OR(*[c(x) for x in S]) if S else c(M("Always_FALSE")),
                     [("coil", M(f"{n}_Busy"))])

        # ---- outputs: AUTO request or MANUAL command, never against an interlock
        for d in self.valves:
            t = _ident(d["tag"])
            cmd = OR(AND(c(M("ModeAuto")), OR(*req[d["tag"]]) if req.get(d["tag"]) else c(M(f"{t}_Req"))),
                     AND(c(M("ModeAuto"), True), c(M(f"{t}_Man"))))
            self.net("LAD_Outputs", f"{d['tag']} {d.get('service') or 'on/off valve'}: open command",
                     OR(AND(cmd, c(M(f"{t}_Ilk"), True)), c(M(f"{t}_Force"))), [("coil", G(f"{d['tag']}_CMD"))])
        for d in self.motors:
            t = _ident(d["tag"])
            cmd = OR(AND(c(M("ModeAuto")), OR(*req[d["tag"]]) if req.get(d["tag"]) else c(M(f"{t}_Req"))),
                     AND(c(M("ModeAuto"), True), c(M(f"{t}_Man"))))
            self.net("LAD_Outputs", f"{d['label']}: run command", AND(cmd, c(M(f"{t}_Ilk"), True)),
                     [("coil", G(f"{d['tag']}_RUN"))])

    # -------------------------------------------------------------- members of DB_Logic
    def members(self) -> list[tuple[str, str, str]]:
        m = [("ModeAuto", "Bool", "HMI: TRUE = AUTO"), ("Reset", "Bool", "HMI: reset interlocks / faults"),
             ("EStop", "Bool", "E-STOP active"), ("Perm_OK", "Bool", "permissives satisfied"),
             ("Always_FALSE", "Bool", "spare (FALSE)")]
        for sp in self.logic.get("setpoints", []):
            n = _ident(sp["name"])
            m.append((n, "Time" if sp.get("kind") == "time" else "Real",
                      f"HMI set point: {sp.get('text', '')} [{'TIME' if sp.get('kind') == 'time' else sp.get('unit', '')}]"))
        for d in self.tx:
            t = _ident(d["tag"])
            m += [(f"{t}_PV", "Real", f"{d['tag']} {d.get('unit', '')}"), (f"{t}_Norm", "Real", f"{d['tag']} 0..1"),
                  (f"{t}_Bad", "Bool", f"{d['tag']} signal fault")]
            m += [(f"{t}_{a}", "Bool", f"{d['tag']} alarm {a}") for a in ("HH", "H", "L", "LL")]
        for d in self.valves + self.motors:
            t = _ident(d["tag"])
            m += [(f"{t}_Req", "Bool", "auto request"), (f"{t}_Man", "Bool", "HMI manual command"),
                  (f"{t}_Ilk", "Bool", "interlocked"), (f"{t}_Fault", "Bool", "fault")]
            if d["kind"] == "onoff_valve":
                m.append((f"{t}_Force", "Bool", "forced open by interlock"))
        for il in self.ilks:
            m.append((f"IL_{_ident(il['id'])}", "Bool", il.get("description", "")[:80]))
        for s in self.seqs:
            n = _ident(s["name"])
            m += [(f"{n}_{x}", "Bool", f"{s['name']} {x}") for x in ("Start", "Stop", "Next", "Abort", "Busy", "Done")]
            for i, st in enumerate(s.get("steps", [])):
                m.append((f"{n}_S{i + 1}", "Bool", f"step {(i + 1) * 10}: {st.get('name', '')}"[:80]))
                if (st.get("transition") or {}).get("type") == "timer":
                    m.append((f"{n}_T{i + 1}", "TON_TIME", f"step {(i + 1) * 10} timer"))
        return m


# ---------------------------------------------------------------- SimaticML (LAD) writer

class _Net:
    def __init__(self):
        self.uid = 20
        self.access: list[str] = []
        self.parts: list[str] = []
        self.wires: dict = {}          # source -> [targets]
        self.idents: list[tuple[int, int, str]] = []
        self.outs: list[tuple[int, str, int]] = []      # part pin -> operand

    def _u(self):
        self.uid += 1
        return self.uid

    def sym(self, s) -> int:
        u = self._u()
        if isinstance(s, K):
            v = int(s.value) if s.type == "Int" else f"{float(s.value):.3f}" if s.type == "Real" else s.value
            self.access.append(f'<Access Scope="LiteralConstant" UId="{u}"><Constant><ConstantType>{s.type}</ConstantType>'
                               f'<ConstantValue>{v}</ConstantValue></Constant></Access>')
        elif isinstance(s, (int, float)):
            self.access.append(f'<Access Scope="LiteralConstant" UId="{u}"><Constant><ConstantType>Real</ConstantType>'
                               f'<ConstantValue>{float(s):.3f}</ConstantValue></Constant></Access>')
        else:
            comps = "".join(f'<Component Name="{escape(x)}" />' for x in s)
            self.access.append(f'<Access Scope="GlobalVariable" UId="{u}"><Symbol>{comps}</Symbol></Access>')
        return u

    def time(self, sec: float) -> int:
        u = self._u()
        v = f"T#{int(sec)}S" if sec >= 1 else f"T#{int(sec * 1000)}MS"
        self.access.append(f'<Access Scope="TypedConstant" UId="{u}"><Constant><ConstantValue>{v}</ConstantValue>'
                           f'</Constant></Access>')
        return u

    def wire(self, src, uid: int, pin: str):
        self.wires.setdefault(src, []).append((uid, pin))

    def emit(self, e, src):
        if e[0] == "true":
            return src
        if e[0] == "c":
            a = self.sym(e[1])
            u = self._u()
            self.parts.append(f'<Part Name="Contact" UId="{u}">' + ('<Negated Name="operand" />' if e[2] else "") + "</Part>"
                              if e[2] else f'<Part Name="Contact" UId="{u}" />')
            self.wire(src, u, "in")
            self.idents.append((a, u, "operand"))
            return (u, "out")
        if e[0] == "cmp":
            a = self.sym(e[2])
            b = self.sym(e[3])
            u = self._u()
            ty = e[4] if len(e) > 4 else "Real"
            self.parts.append(f'<Part Name="{CMP[e[1]]}" UId="{u}"><TemplateValue Name="SrcType" Type="Type">{ty}'
                              f'</TemplateValue></Part>')
            self.wire(src, u, "pre")
            self.idents += [(a, u, "in1"), (b, u, "in2")]
            return (u, "out")
        if e[0] == "and":
            for x in e[1]:
                src = self.emit(x, src)
            return src
        if e[0] == "or":
            outs = [self.emit(x, src) for x in e[1]]
            u = self._u()
            self.parts.append(f'<Part Name="O" UId="{u}"><TemplateValue Name="Card" Type="Cardinality">{len(outs)}'
                              f'</TemplateValue></Part>')
            for i, o in enumerate(outs, 1):
                self.wire(o, u, f"in{i}")
            return (u, "out")
        raise ValueError(e)

    def box(self, b, src):
        """A box instruction (NORM_X, SCALE_X ...) powered through EN; returns its ENO."""
        _, name, templates, ins, outs = b
        u = self._u()
        tv = "".join(f'<TemplateValue Name="{k}" Type="Type">{v}</TemplateValue>' for k, v in templates.items())
        self.parts.append(f'<Part Name="{name}" Version="1.0" UId="{u}">{tv}</Part>')
        self.wire(src, u, "en")
        for pin, s_ in ins.items():
            self.idents.append((self.sym(s_), u, pin))
        for pin, s_ in outs.items():
            self.outs.append((u, pin, self.sym(s_)))
        return (u, "eno")

    def output(self, o, src):
        if o[0] == "chain":
            for b in o[1]:
                src = self.box(b, src)
            return
        if o[0] == "box":
            self.box(o, src)
            return
        if o[0] == "call":
            u = self._u()
            self.parts.append(f'<Call UId="{u}"><CallInfo Name="{escape(o[1])}" BlockType="FC" /></Call>')
            self.wire(src, u, "en")
            return
        if o[0] == "ton":
            u = self._u()
            inst = "".join(f'<Component Name="{escape(x)}" />' for x in o[1])
            iu = self._u()
            self.parts.append(f'<Part Name="TON" Version="1.0" UId="{u}"><Instance Scope="GlobalVariable" UId="{iu}">'
                              f'{inst}</Instance><TemplateValue Name="time_type" Type="Type">Time</TemplateValue></Part>')
            self.wire(src, u, "IN")
            pt = self.time(o[2]) if isinstance(o[2], (int, float)) else self.sym(o[2])
            self.idents.append((pt, u, "PT"))
            return
        a = self.sym(o[1])
        u = self._u()
        self.parts.append(f'<Part Name="{ {"coil": "Coil", "s": "SCoil", "r": "RCoil"}[o[0]] }" UId="{u}" />')
        self.wire(src, u, "in")
        self.idents.append((a, u, "operand"))

    def xml(self) -> str:
        ws = []
        for src, tg in self.wires.items():
            u = self._u()
            s = "<Powerrail />" if src == "rail" else f'<NameCon UId="{src[0]}" Name="{src[1]}" />'
            ws.append(f'<Wire UId="{u}">{s}' + "".join(f'<NameCon UId="{t}" Name="{p}" />' for t, p in tg) + "</Wire>")
        for a, t, p in self.idents:
            u = self._u()
            ws.append(f'<Wire UId="{u}"><IdentCon UId="{a}" /><NameCon UId="{t}" Name="{p}" /></Wire>')
        for t, p, a in self.outs:
            u = self._u()
            ws.append(f'<Wire UId="{u}"><NameCon UId="{t}" Name="{p}" /><IdentCon UId="{a}" /></Wire>')
        return (f'<FlgNet xmlns="{FLG_NS}"><Parts>{"".join(self.access)}{"".join(self.parts)}</Parts>'
                f'<Wires>{"".join(ws)}</Wires></FlgNet>')


def _mltext(id_: int, comp: str, txt: str) -> str:
    return (f'<MultilingualText ID="{id_:X}" CompositionName="{comp}"><ObjectList>'
            f'<MultilingualTextItem ID="{id_ + 1:X}" CompositionName="Items"><AttributeList><Culture>en-US</Culture>'
            f'<Text>{escape(txt)}</Text></AttributeList></MultilingualTextItem></ObjectList></MultilingualText>')


def _units(nets: list[dict]) -> str:
    ids = iter(range(3, 100000, 2))
    units = []
    for n in nets:
        g = _Net()
        src = g.emit(n["expr"], "rail")
        for o in n["outs"]:
            g.output(o, src)
        i = next(ids)
        units.append(f'<SW.Blocks.CompileUnit ID="{i * 5:X}" CompositionName="CompileUnits"><AttributeList><NetworkSource>'
                     f'{g.xml()}</NetworkSource><ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList><ObjectList>'
                     f'{_mltext(i * 5 + 1, "Comment", "")}{_mltext(i * 5 + 3, "Title", n["title"])}</ObjectList>'
                     f'</SW.Blocks.CompileUnit>')
    return "".join(units)


def _doc(body: str) -> str:
    return f'<?xml version="1.0" encoding="utf-8"?>\n<Document><Engineering version="{ENGINEERING}" />{body}</Document>\n'


def block_xml(name: str, number: int, nets: list[dict], comment: str) -> str:
    """A LAD function (FC) without parameters."""
    iface = (f'<Interface><Sections xmlns="{IFACE_NS}"><Section Name="Input" /><Section Name="Output" />'
             f'<Section Name="InOut" /><Section Name="Temp" /><Section Name="Constant" /><Section Name="Return">'
             f'<Member Name="Ret_Val" Datatype="Void" /></Section></Sections></Interface>')
    return _doc(f'<SW.Blocks.FC ID="0"><AttributeList>{iface}<MemoryLayout>Optimized</MemoryLayout><Name>{name}</Name>'
                f'<Number>{number}</Number><ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList><ObjectList>'
                f'{_mltext(1, "Comment", comment)}{_units(nets)}{_mltext(99990, "Title", name)}</ObjectList></SW.Blocks.FC>')


def ob_xml(calls: list[str]) -> str:
    """OB1 "Main" (program cycle) in LAD: one network per block call."""
    nets = [{"title": f"Call {c_}", "expr": ("true",), "outs": [("call", c_)]} for c_ in calls]
    iface = (f'<Interface><Sections xmlns="{IFACE_NS}"><Section Name="Input">'
             f'<Member Name="Initial_Call" Datatype="Bool" Accessibility="Public" Informative="true" />'
             f'<Member Name="Remanence" Datatype="Bool" Accessibility="Public" Informative="true" /></Section>'
             f'<Section Name="Temp" /><Section Name="Constant" /></Sections></Interface>')
    return _doc(f'<SW.Blocks.OB ID="0"><AttributeList>{iface}<MemoryLayout>Optimized</MemoryLayout><Name>Main</Name>'
                f'<Number>1</Number><ProgrammingLanguage>LAD</ProgrammingLanguage><SecondaryType>ProgramCycle</SecondaryType>'
                f'</AttributeList><ObjectList>{_mltext(1, "Comment", "PIDORA - program cycle")}{_units(nets)}'
                f'{_mltext(99990, "Title", "Main Program Sweep (Cycle)")}</ObjectList></SW.Blocks.OB>')


def db_xml(p: "Plan") -> str:
    """Global DB "DB_Logic" (optimized) with all members of the LAD program."""
    mem = []
    for n, ty, cm in p.members():
        ver = ' Version="1.0"' if ty == "TON_TIME" else ""
        start = "<StartValue>true</StartValue>" if n == "ModeAuto" else ""
        mem.append(f'<Member Name="{escape(n)}" Datatype="{ty}"{ver}><Comment><MultiLanguageText Lang="en-US">'
                   f'{escape(cm[:200])}</MultiLanguageText></Comment>{start}</Member>')
    iface = f'<Interface><Sections xmlns="{IFACE_NS}"><Section Name="Static">{"".join(mem)}</Section></Sections></Interface>'
    return _doc(f'<SW.Blocks.GlobalDB ID="0"><AttributeList>{iface}<MemoryLayout>Optimized</MemoryLayout>'
                f'<MemoryReserve>100</MemoryReserve><Name>{DB}</Name><Number>100</Number><ProgrammingLanguage>DB'
                f'</ProgrammingLanguage></AttributeList><ObjectList>{_mltext(1, "Comment", "PIDORA - logic data")}'
                f'{_mltext(3, "Title", DB)}</ObjectList></SW.Blocks.GlobalDB>')


# ---------------------------------------------------------------- SCL parts of the LAD program

def support_scl(p: Plan) -> tuple[str, str]:
    """(DB_Logic + FC_Analog source, OB1 source)."""
    mem = "\n".join(f"      {n} : {ty};   // " + c_.replace("\n", " ") for n, ty, c_ in p.members())
    db = (f'DATA_BLOCK "{DB}"\n{{ S7_Optimized_Access := \'TRUE\' }}\nVERSION : 0.1\nNON_RETAIN\n   STRUCT\n{mem}\n'
          f'   END_STRUCT;\nBEGIN\n   ModeAuto := TRUE;\nEND_DATA_BLOCK\n\n')
    lim = {}
    for a in alarms(p.model):
        lim.setdefault(a["tag"], {})[a["type"]] = a["limit"]
    code = []
    for d in p.tx:
        t, lo, hi = _ident(d["tag"]), float(d.get("lo", 0)), float(d.get("hi", 100))
        code.append(f'   // {d["tag"]} {d.get("service") or ""}')
        code.append(f'   "{DB}".{t}_PV := {lo:.3f} + INT_TO_REAL("{d["tag"]}_AI") / 27648.0 * ({hi - lo:.3f});')
        code.append(f'   "{DB}".{t}_Bad := "{d["tag"]}_AI" < -864 OR "{d["tag"]}_AI" > 32511;')
        for a, op in (("HH", ">="), ("H", ">="), ("L", "<="), ("LL", "<=")):
            v = lim.get(d["tag"], {}).get(a)
            code.append(f'   "{DB}".{t}_{a} := ' + (f'"{DB}".{t}_PV {op} {v:.3f};' if v is not None else "FALSE;"))
    for d in p.valves:
        t = _ident(d["tag"])
        code.append(f'   "{DB}".{t}_Fault := "{d["tag"]}_ZSO" AND "{d["tag"]}_ZSC";   // both limit switches')
    for d in p.motors:
        t = _ident(d["tag"])
        code.append(f'   "{DB}".{t}_Fault := "{d["tag"]}_TRIP";')
    for sp in p.logic.get("setpoints", []):
        if sp.get("kind") == "time":
            n = _ident(sp["name"])
            code.append(f'   "{DB}".{n}_T := DINT_TO_TIME(REAL_TO_DINT("{DB}".{n} * 1000.0));   // seconds -> TIME')
    code.append(f'   "{DB}".Always_FALSE := FALSE;')
    fc = ('FUNCTION "FC_Analog" : Void\n{ S7_Optimized_Access := \'TRUE\' }\nVERSION : 0.1\nBEGIN\n'
          + "\n".join(code) + "\nEND_FUNCTION\n")
    ob = ('ORGANIZATION_BLOCK "Main"\nTITLE = "Main Program Sweep (Cycle)"\n{ S7_Optimized_Access := \'TRUE\' }\n'
          'VERSION : 0.1\nBEGIN\n   "FC_Analog"();\n   "LAD_Permissives"();\n   "LAD_Interlocks"();\n'
          '   "LAD_Sequences"();\n   "LAD_Outputs"();\nEND_ORGANIZATION_BLOCK\n')
    return db + fc, ob


def tag_table_xml(drawing_id: str, model: dict | None = None) -> str:
    """PLC tag table (I/O) as SimaticML, for the Openness import."""
    model = model or plant(drawing_id)
    rows = io_list(model)
    tags = []
    for i, r in enumerate(rows, 1):
        tags.append(f'<SW.Tags.PlcTag ID="{i:X}" CompositionName="Tags"><AttributeList><DataTypeName>{r["datatype"]}'
                    f'</DataTypeName><ExternalAccessible>true</ExternalAccessible><ExternalVisible>true</ExternalVisible>'
                    f'<ExternalWritable>true</ExternalWritable><LogicalAddress>{r["address"]}</LogicalAddress>'
                    f'<Name>{escape(r["signal"])}</Name></AttributeList></SW.Tags.PlcTag>')
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<Document><Engineering version="{ENGINEERING}" />'
            f'<SW.Tags.PlcTagTable ID="0"><AttributeList><Name>PIDORA_IO</Name></AttributeList><ObjectList>'
            f'{"".join(tags)}</ObjectList></SW.Tags.PlcTagTable></Document>\n')


NUMBERS = {"LAD_Analog": 100, "LAD_Permissives": 101, "LAD_Interlocks": 102, "LAD_Sequences": 103, "LAD_Outputs": 104}

VCI_README = """PIDORA - ladder (LAD) program for SIMATIC S7-1500, TIA Portal V19
No TIA Portal Openness needed: import with the Version Control Interface (VCI) built into TIA Portal.

  PLC tags/PIDORA_IO.xml          I/O tag table (addresses card by card - adjust to your hardware)
  Program blocks/DB_Logic.xml     global DB: modes, HMI set points, step bits, timers, requests, interlocks
  Program blocks/LAD_Analog.xml   scaling (NORM_X / SCALE_X), signal faults, alarm bits, device faults
  Program blocks/LAD_Permissives.xml, LAD_Interlocks.xml, LAD_Sequences.xml, LAD_Outputs.xml
  Program blocks/Main.xml         OB1 - calls the blocks in this order

Import (TIA Portal V19):
 1. Open the project; add the S7-1500 CPU in Devices & networks if needed.
 2. Project tree > Version control interface > Add new workspace. Open the workspace (double-click) and
    assign THIS folder as its workspace folder.
 3. The workspace shows the XML files. Drag & drop, in this order, onto the PLC in the project tree:
       PLC tags/PIDORA_IO.xml           -> PLC tags
       Program blocks/DB_Logic.xml      -> Program blocks
       Program blocks/LAD_*.xml         -> Program blocks
       Program blocks/Main.xml          -> Program blocks (replaces the empty OB1 "Main")
 4. Compile the PLC: Software (rebuild all).
 5. Test with PLCSIM: DB_Logic.ModeAuto = TRUE, enter the set points, set <operation>_Start;
    <operation>_Next confirms pop-up steps, Reset clears interlocks.
"""


def vci_files(drawing_id: str) -> tuple[dict[str, str], list[str]]:
    """The VCI workspace folder of the ladder program (relative path -> content)."""
    p = Plan(drawing_id)
    files = {"PLC tags/PIDORA_IO.xml": tag_table_xml(drawing_id, p.model),
             f"Program blocks/{DB}.xml": db_xml(p)}
    for name, nets in p.blocks.items():
        files[f"Program blocks/{name}.xml"] = block_xml(name, NUMBERS[name], nets,
                                                         "PIDORA - generated from the control philosophy")
    files["Program blocks/Main.xml"] = ob_xml(list(p.blocks))
    files["README_import_TIA_V19.txt"] = VCI_README.replace("\n", "\r\n")
    return files, p.notes


def lad_files(drawing_id: str) -> tuple[dict[str, str], list[str]]:
    """Kept for the package: the same ladder workspace."""
    return vci_files(drawing_id)


def view(drawing_id: str) -> dict:
    """The networks for the ladder view in the app."""
    p = Plan(drawing_id)

    def tree(e):
        if e[0] == "c":
            return {"t": "c", "op": ".".join(e[1]).replace(f"{DB}.", ""), "neg": e[2]}
        if e[0] == "cmp":
            b = str(e[3]) if isinstance(e[3], (int, float, K)) else ".".join(e[3]).replace(f"{DB}.", "")
            return {"t": "cmp", "op": e[1], "a": ".".join(e[2]).replace(f"{DB}.", ""), "b": b}
        if e[0] in ("and", "or"):
            return {"t": e[0], "xs": [tree(x) for x in e[1]]}
        return {"t": "true"}

    def out(o):
        if o[0] == "chain":
            return {"t": "box", "op": " -> ".join(b[1] for b in o[1]),
                    "pt": ".".join(list(o[1][-1][4].values())[0]).replace(f"{DB}.", "")}
        if o[0] == "call":
            return {"t": "box", "op": "CALL", "pt": o[1]}
        if o[0] == "ton":
            return {"t": "ton", "op": ".".join(o[1]).replace(f"{DB}.", ""),
                    "pt": o[2] if isinstance(o[2], (int, float)) else ".".join(o[2]).replace(f"{DB}.", "")}
        return {"t": o[0], "op": ".".join(o[1]).replace(f"{DB}.", "")}

    return {"blocks": [{"name": b, "networks": [{"title": n["title"], "expr": tree(n["expr"]),
                                                  "outs": [out(o) for o in n["outs"]], "text": text(n["expr"])}
                                                 for n in nets]} for b, nets in p.blocks.items()],
            "notes": p.notes}
