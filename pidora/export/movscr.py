"""Native Movicon 11 screen (.movscr) writer.

Uses the symbols of the user's own Movicon project (movicon_templates.xml, taken from a real
.movscr: 3-D valves with actuator, control valves, hand valves, pump, tanks, column, heat
exchanger, flow meters) and the same conventions as their screens:
  pipes          2 px black lines
  XV             Valve_63, colour by ACMD_<tag>      (0 red / 1 green / 2 red / 3 yellow)
  CV             Valve_57, colour by SCVOUT_<tag>
  pumps          Pump_6,   colour by <tag>_ACMD
  instruments    rounded tag box + I/O field PV_<tag> (format x.x) + unit text
"""
from __future__ import annotations

import copy
import html
import re
from functools import lru_cache
from pathlib import Path

from lxml import etree

from pidora.core.models.screen import Screen, ScreenObject
from pidora.export import svgicon

TEMPLATES = Path(__file__).with_name("movicon_templates.xml")

HEADER = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<MovResource xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
<General ID="0" SizeX="{w}" SizeY="{h}" MaxClientDocSizeX="0" MaxClientDocSizeY="0" MaxClientPacketSizeX="0" MaxClientPacketSizeY="0" WebClientQuality="100" XBackImage="0" YBackImage="0" CXBackImage="-1" CYBackImage="-1"/>
<BackGround GradientFill="0" GradientColor="0" BackImageFile="" BkColor="{bk}" TileBackground="0"/>
<Style NonDestroyable="0" GlobalContainerName="0" FitInWindow="1" ShowSynopticBorder="1" StatObjBack="0" KeepAspectRatio="0" EnableScrollBars="1" ShowOnMDITabs="0" SynapsisVisibled="1" UseAntialiasing="1" NumColors="0"/>
<Execution LayerVariable="" ExecuteSynapse="0" CyclicSynapseExecution="0" SynopticPublicSource="" SynopticStyleSource="" StyleSourceBackColor="0" SynMaxInst="1" EnableMultiTouch="0" EnableZoom="1" FastTimerFreq="50" SlowTimerFreq="500" MaxCounterFast="50" MaxCounterSlow="10" SeparateThread="0" VisibleObjectsManager="0" WaitExpressionsTime="0" ExclusiveWriteAccess="0" TimeDeferClosingWnd="5000"/>
<ListSynopticDraw>
"""
FOOTER = "</ListSynopticDraw>\n<VariableList/>\n</MovResource>\n"

TAIL = "<Shadow>0</Shadow>\n<Rotation>0</Rotation>\n</child>\n"
SYS = 'fill="syscolor(WINDOW SysColor)" stroke="syscolor(WINDOWTEXT SysColor)"'

# PIDORA type -> template key (horizontal / vertical where the library has both)
VALVE_KEYS = {"XV": "XV", "SOV": "XV", "BV": "XV", "KV": "XV", "UV": "XV", "HV": "MV", "MV": "MV",
              "CV": "CV", "PCV": "CV", "TCV": "CV", "LCV": "CV", "FCV": "CV", "MOV": "CV"}
EQUIP_KEYS = {"PUMP": "PUMP", "RECEIVER": "RECEIVER", "TANK": "RECEIVER", "REFLUX_DRUM": "VESSEL",
              "VESSEL": "VESSEL", "REACTOR": "VESSEL", "KETTLE": "VESSEL", "FILTER_DRYER": "VESSEL",
              "DISTILLATION_COLUMN": "COLUMN", "HEAT_EXCHANGER": "HEAT_EXCHANGER", "CONDENSER": "HEAT_EXCHANGER"}
INSTR_SYMBOL = {"RM": "RM", "MFT": "MFT", "FT": "MFT"}


USER_TEMPLATES: Path | None = None      # set by the app: symbols imported from the user's .movscr files


@lru_cache(maxsize=4)
def _load(path: str, stamp: float) -> dict[str, etree._Element]:
    root = etree.parse(path).getroot()
    return {t.get("key"): t[0] for t in root.findall("template")}


def load_templates(path: str = str(TEMPLATES)) -> dict[str, etree._Element]:
    """Built-in symbols plus the ones imported from the user's own Movicon screens."""
    out = dict(_load(path, 0))
    if USER_TEMPLATES is not None and USER_TEMPLATES.exists():
        out.update(_load(str(USER_TEMPLATES), USER_TEMPLATES.stat().st_mtime))
    return out


def _override(o: ScreenObject) -> str | None:
    """Movicon template chosen by the user / AI ('movicon:RECEIVER'), if it exists."""
    ic = (getattr(o, "icon", None) or "").strip()
    if not ic or ic.startswith("lib:"):
        return None
    key = ic[8:] if ic.startswith("movicon:") else ic
    tpl = load_templates()
    if key in tpl:
        return key
    up = key.upper()
    if up in tpl:
        return up
    if f"{up}_H" in tpl:          # bare valve family "MV" -> the H/V choice is made by the caller
        return f"{up}_H"
    return None


def short_tag(label: str | None) -> str:
    t = (label or "").strip().split("/")[-1]
    return re.sub(r"[^A-Za-z0-9_]", "_", t) or "TAG"


def var_name(o: ScreenObject) -> str:
    s = short_tag(o.label)
    if o.kind == "display":
        return f"PV_{s}"
    if o.kind == "valve":
        return f"SCVOUT_{s}" if VALVE_KEYS.get(o.symbol_id) == "CV" else f"ACMD_{s}"
    if o.symbol_id in ("PUMP", "AGITATOR"):
        return f"{s}_ACMD"
    return ""


def _n(v: float) -> str:
    return str(int(round(v)))


def _e(s: str) -> str:
    return html.escape(s or "", quote=True).encode("latin-1", "xmlcharrefreplace").decode("latin-1")


class Writer:
    def __init__(self):
        self.parts: list[str] = []
        self.k = 0

    def name(self, base: str) -> str:
        self.k += 1
        return f"{base}{self.k}"

    def line(self, x1, y1, x2, y2, width=2, color: str | None = None):
        stroke = f'fill="syscolor(WINDOW SysColor)" stroke="{_rgb_css(color)}"' if color and color.lower() not in ("#000", "#000000") else SYS
        self.parts.append(
            f'<child>\n<object>base</object>\n<type x="{_n(x1)}" y="{_n(y1)}" width="{_n(x2 - x1)}" height="{_n(y2 - y1)}" '
            f'{stroke} stroke-width="{width}" stroke-linecap="butt" stroke-linejoin="round">line</type>\n'
            f'<ExtFill Style="3" fill="syscolor(WINDOW SysColor)">0</ExtFill>\n'
            f'<Name AntialiasingFont="1" acr="4294901760">{self.name("Line")}</Name>\n' + TAIL)

    def label(self, x, y, w, h, text, size=12, bold=True):
        self.parts.append(
            f'<child>\n<object>base</object>\n<type x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" fill="none" '
            f'stroke="syscolor(WINDOWTEXT SysColor)" stroke-width="0" stroke-linecap="butt" stroke-linejoin="round">rect</type>\n'
            f'<ExtFill Style="3" fill="syscolor(WINDOW SysColor)">0</ExtFill>\n'
            f'<Name AntialiasingFont="1" acr="4294901760">{self.name("Rectangle")}</Name>\n'
            f'<text font-family="Tahoma" font-size="{size}" text-anchor="middle" font-weight="{700 if bold else 400}" '
            f'op="3" cp="2" qu="1" pf="34" f3D="0" XOffset="0" YOffset="0">{_e(text)}</text>\n' + TAIL)

    def rrect(self, x, y, w, h, color: str | None = None):
        sys_ = SYS if not color else SYS.replace('fill="syscolor(WINDOW SysColor)"', f'fill="{_rgb_css(color)}"')
        ext = "syscolor(WINDOW SysColor)" if not color else _rgb_css(color)
        self.parts.append(
            f'<child>\n<object>base</object>\n<type x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" rx="10" ry="1" '
            f'{sys_} stroke-width="2" stroke-linecap="butt" stroke-linejoin="round">rrect</type>\n'
            f'<ExtFill Style="3" fill="{ext}">0</ExtFill>\n'
            f'<Name AntialiasingFont="1" acr="4294901760">{self.name("Rounded Rectangle")}</Name>\n' + TAIL)

    def rect(self, x, y, w, h, fill: str, stroke: str | None = None, sw: int = 1):
        st = _rgb_css(stroke) if stroke else _rgb_css(fill)
        self.parts.append(
            f'<child>\n<object>base</object>\n<type x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" '
            f'fill="{_rgb_css(fill)}" stroke="{st}" stroke-width="{sw}" stroke-linecap="butt" stroke-linejoin="round">rect</type>\n'
            f'<ExtFill Style="3" fill="{_rgb_css(fill)}">0</ExtFill>\n'
            f'<Name AntialiasingFont="1" acr="4294901760">{self.name("Rectangle")}</Name>\n' + TAIL)

    def svg_icon(self, svg: str, x, y, w, h, color: str | None = None, stretch: bool = False) -> bool:
        """An SVG icon (built-in, library or AI-drawn) as ONE Movicon group of polygons, polylines and
        lines - Movicon only shows polygons inside a group (as in the hand-made screens)."""
        from pidora.export import svgicon
        try:
            sh = svgicon.shapes(svg)
        except Exception:
            return False
        if not sh or w <= 0 or h <= 0:
            return False
        tr, k = svgicon.fit(sh, x, y, w, h, stretch)
        top = max((max(s["fill"]) for s in sh if s["fill"]), default=255)
        loc = lambda px, py: (px - x, py - y)  # noqa: E731   group-local coordinates
        kids = []
        for s in sh:
            pts = [loc(*tr(px, py)) for px, py in s["pts"]]
            if len(pts) < 2:
                continue
            sw = max(1, int(round(s["sw"] * k))) if s["stroke"] else 0
            st = "rgb(%d,%d,%d)" % svgicon.tint(s["stroke"], color, top) if s["stroke"] else None
            if s["fill"]:
                fc = "rgb(%d,%d,%d)" % svgicon.tint(s["fill"], color, top)
                pp = " ".join(f"{_n(px)},{_n(py)}" for px, py in pts)
                stroke = f'stroke="{st}" stroke-width="{sw}" stroke-linecap="round" stroke-linejoin="round"' if st else 'stroke="none"'
                kids.append(
                    f'<child>\n<type>poly</type>\n<type fill="{fc}" {stroke}>polygon</type>\n'
                    f'<ExtFill gcolor="rgb(0,0,0)" Style="3" fill="syscolor(WINDOW SysColor)" points="{pp}">0</ExtFill>\n'
                    f'<Name acr="4294901760"/>\n<Shadow>0</Shadow>\n<Rotation>0</Rotation>\n</child>\n')
            elif len(pts) == 2:
                (x1, y1), (x2, y2) = pts
                kids.append(
                    f'<child>\n<type>base</type>\n<type x="{_n(x1)}" y="{_n(y1)}" width="{_n(x2 - x1)}" height="{_n(y2 - y1)}" '
                    f'fill="syscolor(WINDOW SysColor)" stroke="{st}" stroke-width="{sw}" stroke-linecap="round" '
                    f'stroke-linejoin="round">line</type>\n<ExtFill Style="3" fill="syscolor(WINDOW SysColor)">0</ExtFill>\n'
                    f'<Name acr="4294901760"/>\n<Shadow>0</Shadow>\n<Rotation>0</Rotation>\n</child>\n')
            else:
                pp = " ".join(f"{_n(px)},{_n(py)}" for px, py in pts)
                kids.append(
                    f'<child>\n<type>poly</type>\n<type fill="none" stroke="{st}" stroke-width="{sw}" '
                    f'stroke-linecap="round" stroke-linejoin="round">polyline</type>\n'
                    f'<ExtFill gcolor="rgb(0,0,0)" Style="3" fill="syscolor(WINDOW SysColor)" points="{pp}">0</ExtFill>\n'
                    f'<Name acr="4294901760"/>\n<Shadow>0</Shadow>\n<Rotation>0</Rotation>\n</child>\n')
        if not kids:
            return False
        self.parts.append(
            f'<child>\n<object>group</object>\n<g x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" '
            f'ox="{_n(x)}" oy="{_n(y)}" owidth="{_n(w)}" oheight="{_n(h)}"/>\n'
            f'<ExtFill Style="3" fill="syscolor(WINDOW SysColor)">0</ExtFill>\n<childs>\n' + "".join(kids) +
            f'</childs>\n<Name AntialiasingFont="1" acr="4294901760">{self.name("Group")}</Name>\n'
            f'<Shadow>0</Shadow>\n<Rotation>0</Rotation>\n</child>\n')
        return True

    def edit(self, x, y, w, h, var):
        self.parts.append(
            f'<child>\n<object>Edit</object>\n<editbox x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" '
            f'{SYS} stroke-width="1" stroke-linecap="butt" stroke-linejoin="round"/>\n'
            f'<style spin="0" edit="0" fmtscale="x.x"/>\n<border>4</border>\n<execution var="{_e(var)}"/>\n'
            f'<ExtFill Style="3" fill="syscolor(WINDOW SysColor)">0</ExtFill>\n'
            f'<Name AntialiasingFont="1" acr="4294901760">{self.name("EditBox-Display")}</Name>\n'
            f'<text font-family="Tahoma" font-size="10" text-anchor="middle" font-weight="700" pf="34" f3D="0" '
            f'XOffset="0" YOffset="0"/>\n' + TAIL)

    def symbol(self, key, x, y, w, h, var="", color: str | None = None):
        tpl = load_templates().get(key)
        if tpl is None:
            return False
        c = copy.deepcopy(tpl)
        if color:
            _recolor(c, color)
        g = c.find("g")
        g.set("x", _n(x)); g.set("y", _n(y)); g.set("width", _n(w)); g.set("height", _n(h))
        bg = c.find("BG")
        if bg is not None:
            if var:
                bg.set("Var", var)
            else:
                bg.set("Var", "")
                bg.text = "0"
        s = etree.tostring(c, encoding="unicode")
        s = s.replace(' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema"', "")
        self.parts.append(s.encode("latin-1", "xmlcharrefreplace").decode("latin-1") + "\n")
        return True


@lru_cache(maxsize=32)
def valve_body_center(key: str) -> tuple[float, float]:
    """Where the bowtie sits inside a valve symbol, as a share of its box (the actuator takes
    one side): the centre of its two largest triangles. (0.5, 0.5) when it cannot be told."""
    t = load_templates().get(key)
    if t is None:
        return 0.5, 0.5
    g = t.find("g")
    ow, oh = float(g.get("owidth") or g.get("width")), float(g.get("oheight") or g.get("height"))
    tris = []
    for ch in t.iter("child"):
        types = ch.findall("type")
        ef = ch.find("ExtFill")
        if len(types) < 2 or types[0].text != "poly" or types[1].text != "polygon" or ef is None:
            continue
        pts = [tuple(map(float, p_.split(","))) for p_ in (ef.get("points") or "").split() if "," in p_]
        if 3 <= len(pts) <= 5:
            xs, ys = [p_[0] for p_ in pts], [p_[1] for p_ in pts]
            area = (max(xs) - min(xs)) * (max(ys) - min(ys))
            tris.append((area, min(xs), min(ys), max(xs), max(ys)))
    if len(tris) < 2 or not ow or not oh:
        return 0.5, 0.5
    tris.sort(reverse=True)
    a, b = tris[0], tris[1]
    cx = (min(a[1], b[1]) + max(a[3], b[3])) / 2
    cy = (min(a[2], b[2]) + max(a[4], b[4])) / 2
    return min(max(cx / ow, 0), 1), min(max(cy / oh, 0), 1)


def _hex_rgb(h: str) -> tuple[int, int, int]:
    h = (h or "#000000").lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return 0, 0, 0


def _rgb_css(h: str) -> str:
    r, g, b = _hex_rgb(h)
    return f"rgb({r},{g},{b})"


def _recolor(c, color: str) -> None:
    """Colour a symbol: shaded fills keep their 3-D light/dark, in the new colour; the
    runtime state colour for value 0 (closed / stopped) becomes the new colour too."""
    r, g, b = _hex_rgb(color)
    fills = []
    for el in c.iter():
        f = el.get("fill")
        if f and f.startswith("rgb("):
            try:
                fills.append((el, [int(x) for x in f[4:-1].split(",")]))
            except ValueError:
                continue
    top = max((max(v) for _, v in fills), default=255) or 255
    for el, v in fills:
        if True:
            # brightest part of the symbol = exactly the chosen colour, darker parts keep their shading
            lum = max(v) / top
            k = 0.35 + 0.65 * lum
            el.set("fill", f"rgb({int(r * k)},{int(g * k)},{int(b * k)})")
    dc = c.find("BGList/dci/DynColor")
    if dc is not None:
        dc.set("Color", str(r + (g << 8) + (b << 16)))


def _template_size(key: str) -> tuple[float, float]:
    t = load_templates().get(key)
    g = t.find("g") if t is not None else None
    return (abs(float(g.get("width"))), abs(float(g.get("height")))) if g is not None else (50, 40)


AGITATED = {"REACTOR", "KETTLE"}


def _agitator(w: "Writer", o: ScreenObject) -> None:
    """Motor on top, shaft and paddle impeller inside the reactor (variable <tag>_AGT_ACMD)."""
    cx, top, W, H = o.x + o.width / 2, o.y, o.width, o.height
    mw, mh = max(18, W * 0.10), max(26, H * 0.13)
    sh = max(4, W * 0.025)
    w.rect(cx - sh / 2, top - mh * 0.35, sh, H * 0.62 + mh * 0.35, "#9a9a9a", "#555555")          # shaft
    w.rect(cx - mw / 2, top - mh * 1.55, mw, mh, "#6b6b6b", "#2b2b2b")                            # motor
    w.rect(cx - mw * 0.65, top - mh * 0.6, mw * 1.3, mh * 0.3, "#4a4a4a", "#2b2b2b")              # gearbox
    bw, arm, t = W * 0.46, H * 0.20, max(5, W * 0.03)
    yb = top + H * 0.62
    w.rect(cx - bw / 2, yb, bw, t, "#7a7a7a", "#3a3a3a")                                          # paddle
    w.rect(cx - bw / 2, yb - arm, t, arm + t, "#7a7a7a", "#3a3a3a")
    w.rect(cx + bw / 2 - t, yb - arm, t, arm + t, "#7a7a7a", "#3a3a3a")


def build_movscr(screen: Screen) -> str:
    w = Writer()
    bk = screen.background.lstrip("#")
    r, g_, b = (int(bk[i:i + 2], 16) for i in (0, 2, 4)) if len(bk) == 6 else (224, 224, 224)
    out = HEADER.format(w=screen.width, h=screen.height, bk=r + (g_ << 8) + (b << 16))
    # pipes first (under the symbols)
    from pidora.layout.tidy import finishing, tidy_pipes
    pipes = tidy_pipes(screen, screen.pipes)
    pw = max(3, int(round(getattr(screen, "pipe_width", 4) / 2)))       # hand-made screens: about 3 px
    pc = getattr(screen, "pipe_color", None)
    for p in pipes:
        for (x1, y1), (x2, y2) in zip(p.points, p.points[1:]):
            w.line(x1, y1, x2, y2, pw, pc)
    from pidora.layout.declutter import valve_label_spots
    vlabel = valve_label_spots(screen, pipes)
    for o in screen.objects:
        cx, cy = o.x + o.width / 2, o.y + o.height / 2
        vert = abs(o.rotation or 0) % 180 == 90
        svg = svgicon.resolve(o.icon) if o.kind in ("valve", "equipment") else None
        if not svg and o.kind == "equipment" and not o.icon and svgicon.builtin_svg(o.symbol_id, o.shape):
            bx, by, bw, bh = svgicon.builtin_box(o.symbol_id, o.x, o.y, o.width, o.height, shape=o.shape)
            if w.svg_icon(svgicon.builtin_svg(o.symbol_id, o.shape), bx, by, bw, bh, o.color, True):
                w.label(bx + bw / 2 - 80, by + bh + 2, 160, 22, o.label or "", 14)
                continue
        if svg:                               # library / AI-generated SVG icon
            if o.kind == "valve":
                s_ = max(o.width, o.height) * 1.7
                ok = w.svg_icon(svg, cx - s_ / 2, cy - s_ / 2, s_, s_, o.color)
                if ok:
                    w.label(cx - 38, cy + s_ / 2, 76, 20, short_tag(o.label))
                    continue
            else:
                if w.svg_icon(svg, o.x, o.y, o.width, o.height, o.color, True):    # the icon follows its box
                    w.label(cx - 80, o.y + o.height + 2, 160, 22, o.label or "", 14)
                    continue
        if o.kind == "valve":
            base = VALVE_KEYS.get(o.symbol_id, "MV")
            ov = _override(o)
            if ov and ov.split("_")[0] in ("XV", "CV", "MV"):
                base = ov.split("_")[0]
            key = f"{base}_{'V' if vert else 'H'}"
            if ov and ov.split("_")[0] not in ("XV", "CV", "MV"):
                key = ov                          # a symbol imported from the user's own screens
            tw, th = _template_size(key)
            vw, vh = tw, th                       # the library's own valve size, as on the real screens
            if base == "MV":
                vw, vh = tw * 1.15, th * 1.15
            fx, fy = valve_body_center(key)            # put the bowtie (not the box centre) on the pipe
            w.symbol(key, cx - vw * fx, cy - vh * fy, vw, vh, var_name(o), o.color)
            lb = vlabel.get(o.id)                 # the free side of the valve
            if lb:
                w.label(lb[0], lb[1], lb[2] - lb[0], lb[3] - lb[1], short_tag(o.label))
            elif vert:
                w.label(cx + vw / 2 + 2, cy - 10, 70, 20, short_tag(o.label))
            else:
                w.label(cx - 38, cy + vh / 2, 76, 20, short_tag(o.label))
        elif o.kind == "equipment":
            key = _override(o) or EQUIP_KEYS.get(o.symbol_id, "VESSEL")
            if key == "PUMP":
                tw, th = _template_size(key)
                s = min(o.width / tw, o.height / th)
                pw, ph = tw * s, th * s
                w.symbol(key, cx - pw / 2, cy - ph / 2, pw, ph, var_name(o), o.color)
                w.label(cx - 60, cy + ph / 2 + 2, 120, 20, o.label or "")
            else:
                agit = o.symbol_id in AGITATED and not _override(o) and not (o.shape or "").startswith("horizontal")
                if agit:      # jacket behind the shell, like the hand-made reactor screens
                    w.rect(o.x - o.width * 0.06, o.y + o.height * 0.30, o.width * 1.12, o.height * 0.66, "#3a3a3a")
                w.symbol(key, o.x, o.y, o.width, o.height, "", o.color)
                if agit:
                    _agitator(w, o)
                    w.label(o.x, o.y + o.height * 0.80 - 20, o.width, 40, o.label or "", 14)
                elif key == "COLUMN":
                    w.label(cx - 60, o.y + o.height + 4, 120, 22, o.label or "", 14)
                else:      # name inside the vessel, like the hand-made screens
                    w.label(o.x, cy - 20, o.width, 40, o.label or "", 12 if o.width < 110 else 14)
        elif o.kind == "display":
            # rounded tag box + value field + unit (instrument symbol for flow meters)
            fn = o.symbol_id
            x, y = o.x, o.y
            if fn in INSTR_SYMBOL:
                tw, th = _template_size(INSTR_SYMBOL[fn])
                w.symbol(INSTR_SYMBOL[fn], x - 36, y, 32, 32 * th / tw, "", o.color)
            w.rrect(x, y, 59, 30, o.color)
            w.label(x - 15, y, 89, 31, short_tag(o.label), 10)
            w.edit(x + 66, y, 70, 30, var_name(o))
            if o.unit:
                w.label(x + 138, y + 4, 50, 22, o.unit, 10, False)
    # finishing: flange pairs at nozzles, flow arrows at stream ends (on top of everything)
    arrows, flanges = finishing(screen, pipes)
    for x1, y1, x2, y2 in flanges:
        w.line(x1, y1, x2, y2, 2, pc)
    for tri in arrows:
        xs, ys = [q[0] for q in tri], [q[1] for q in tri]
        bx, by, bw, bh = min(xs), min(ys), max(max(xs) - min(xs), 1), max(max(ys) - min(ys), 1)
        pts_ = " ".join(f"{q[0] - bx:.1f},{q[1] - by:.1f}" for q in tri)
        col = pc if pc and pc.lower() not in ("#000", "#000000") else "#111111"
        w.svg_icon(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {bw:.1f} {bh:.1f}">'
                   f'<polygon points="{pts_}" fill="{col}"/></svg>', bx, by, bw, bh, None, True)
    for t in screen.texts:
        tw = len(t.text) * t.size * 0.7 + 12
        x = t.x - tw / 2 if t.anchor == "middle" else t.x - tw if t.anchor == "end" else t.x
        w.label(x, t.y - t.size - 4, tw, t.size + 10, t.text, 12 if t.kind == "stream" else 14)
    return (out + "".join(w.parts) + FOOTER).replace("\r\n", "\n").replace("\n", "\r\n")


def variables(screens: list[Screen]) -> list[tuple[str, str, str]]:
    """(name, type, description) of the Movicon variables the screens use."""
    seen: dict[str, tuple[str, str, str]] = {}
    for s in screens:
        for o in s.objects:
            v = var_name(o)
            if not v or v in seen:
                continue
            if v.startswith("PV_") or v.startswith("SCVOUT_"):
                seen[v] = (v, "Float", f"{o.label} {'value' if v.startswith('PV_') else 'valve output %'}")
            else:
                seen[v] = (v, "Word", f"{o.label} command / status (0 closed-red, 1 open-green, 2 fault, 3 transit)")
    return list(seen.values())
