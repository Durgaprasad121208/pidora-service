"""Shared export pieces: icons from the user's library, the tag list, the screen as SVG."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from pidora.core.models.screen import Screen, ScreenObject
from pidora.library.catalog import default_paths
from pidora.library.hmi_svg import preview_svg
from pidora.library.symbol_map import SymbolMap

# HMI tag suffixes per object type (internal tags; connect them to the PLC later)
ON_OFF = {"XV", "SOV", "BV", "KV", "UV", "HV"}
CONTROL = {"CV", "PCV", "TCV", "LCV", "FCV", "MOV"}
MOTORS = {"PUMP", "AGITATOR", "BLOWER", "FAN", "COMPRESSOR"}

PIPE_EDGE, PIPE_BODY, PIPE_SHINE = (91, 100, 112), (185, 192, 201), (238, 241, 244)


@dataclass
class HmiTag:
    name: str
    data_type: str          # Bool | Real
    comment: str
    unit: str = ""
    group: str = "PIDORA"


@dataclass
class IconFile:
    name: str               # file name, e.g. pidora_wincc_xv.svg
    svg: str
    width: float
    height: float


@dataclass
class IconSet:
    """Library icons used by the screens, one file per type (and per rotation)."""
    smap: SymbolMap
    platform: str
    files: dict[str, IconFile] = field(default_factory=dict)

    def get(self, ptype: str, rotation: float = 0) -> IconFile | None:
        rot = int(round(rotation)) % 360
        key = f"{ptype}@{rot}"
        if key in self.files:
            return self.files[key]
        e = self.smap.icon(ptype, self.platform)
        if e is None:
            return None
        root = default_paths()[0]
        path = root / e.path
        if not path.exists():
            return None
        svg = preview_svg(str(path))
        w, h = _svg_size(svg, e.width, e.height)
        if rot:
            svg, w, h = _rotated(svg, w, h, rot)
        svg = _prefix_ids(svg, f"i{len(self.files)}_")
        name = f"pidora_{self.platform}_{re.sub(r'[^a-z0-9]+', '_', ptype.lower())}{'_r' + str(rot) if rot else ''}.svg"
        self.files[key] = IconFile(name, svg, w, h)
        return self.files[key]


def _prefix_ids(svg: str, pre: str) -> str:
    """Make ids unique per icon so several icons can live in one screen SVG."""
    ids = set(re.findall(r'\bid="([^"]+)"', svg))
    if not ids:
        return svg
    pat = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True))
    svg = re.sub(rf'\bid="({pat})"', lambda m: f'id="{pre}{m.group(1)}"', svg)
    svg = re.sub(rf'url\(\s*#({pat})\s*\)', lambda m: f"url(#{pre}{m.group(1)})", svg)
    return re.sub(rf'href="#({pat})"', lambda m: f'href="#{pre}{m.group(1)}"', svg)


def _builtin_icon(icons: "IconSet", ob) -> "IconFile | None":
    """PIDORA's own drawing for a column / exchanger (when no icon was picked)."""
    if getattr(ob, "kind", "") != "equipment" or getattr(ob, "icon", None):
        return None
    from pidora.export import svgicon
    svg = svgicon.builtin_svg(ob.symbol_id, ob.shape)
    if not svg:
        return None
    bk = svgicon.builtin_key(ob.symbol_id, ob.shape)
    key = "builtin@" + bk
    if key not in icons.files:
        w, h = _svg_size(svg, None, None)
        icons.files[key] = IconFile(f"pidora_{bk.lower()}.svg", svg, w, h)
    return icons.files[key]


def _lib_icon(icons: "IconSet", ob) -> "IconFile | None":
    """Icon picked by the user / AI from the SVG library ('lib:<id>')."""
    ic = getattr(ob, "icon", None) or ""
    if ic.startswith("gen:"):              # drawn by the AI from a prompt
        key = "gen@" + ic[4:]
        if key not in icons.files:
            from pidora.export import svgicon
            svg = svgicon.resolve(ic)
            if not svg:
                return None
            svg = _prefix_ids(svg, f"i{len(icons.files)}_")
            w, h = _svg_size(svg, None, None)
            icons.files[key] = IconFile(f"pidora_gen_{ic[4:]}.svg", svg, w, h)
        return icons.files[key]
    if not ic.startswith("lib:"):
        return None
    key = "lib@" + ic[4:]
    if key in icons.files:
        return icons.files[key]
    from pidora.library.catalog import default_paths
    e = icons.smap.catalog.get(ic[4:]) if hasattr(icons.smap, "catalog") else None
    if e is None:
        return None
    path = default_paths()[0] / e.path
    if not path.exists():
        return None
    svg = _prefix_ids(preview_svg(str(path)), f"i{len(icons.files)}_")
    w, h = _svg_size(svg, e.width, e.height)
    icons.files[key] = IconFile(f"pidora_lib_{re.sub(r'[^a-z0-9]+', '_', e.id.lower())[:60]}.svg", svg, w, h)
    return icons.files[key]


def _svg_size(svg: str, w: float | None, h: float | None) -> tuple[float, float]:
    try:
        root = etree.fromstring(svg.encode("utf-8"))
        vb = (root.get("viewBox") or "").replace(",", " ").split()
        if len(vb) == 4:
            return float(vb[2]), float(vb[3])
        return float(re.sub(r"[^\d.]", "", root.get("width", "") or "0") or (w or 100)), \
            float(re.sub(r"[^\d.]", "", root.get("height", "") or "0") or (h or 100))
    except Exception:
        return w or 100, h or 100


def _inner(svg: str) -> tuple[str, str]:
    """(viewBox, inner markup) of an SVG document."""
    root = etree.fromstring(svg.encode("utf-8"))
    vb = root.get("viewBox")
    if not vb:
        w, h = _svg_size(svg, None, None)
        vb = f"0 0 {w} {h}"
    inner = "".join(etree.tostring(c, encoding="unicode") for c in root)
    return vb, inner


def _rotated(svg: str, w: float, h: float, rot: int) -> tuple[str, float, float]:
    vb, inner = _inner(svg)
    x0, y0, vw, vh = (float(v) for v in vb.replace(",", " ").split())
    nw, nh = (vh, vw) if rot in (90, 270) else (vw, vh)
    out = (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           f'viewBox="0 0 {nw:g} {nh:g}" width="{nw:g}" height="{nh:g}">'
           f'<g transform="translate({nw / 2:g} {nh / 2:g}) rotate({rot}) translate({-vw / 2 - x0:g} {-vh / 2 - y0:g})">'
           f'<svg x="{x0:g}" y="{y0:g}" width="{vw:g}" height="{vh:g}" viewBox="{vb}" overflow="visible">{inner}</svg></g></svg>')
    return out, nw, nh


def object_tag(o: ScreenObject) -> str:
    return o.bindings[0].tag if o.bindings else re.sub(r"[^A-Za-z0-9_]", "_", o.label or o.id)


def tags_for(screens: list[Screen]) -> list[HmiTag]:
    """Internal HMI tags the screens use (value displays, valve and motor commands / feedbacks)."""
    out: dict[str, HmiTag] = {}

    def add(name, dt, comment, unit=""):
        out.setdefault(name, HmiTag(name, dt, comment[:120], unit))

    for s in screens:
        for o in s.objects:
            label = o.label or o.symbol_id
            if o.kind == "display":
                add(object_tag(o), "Real", f"{label} process value", o.unit or "")
            elif o.kind == "valve":
                base = object_tag(o).removesuffix("_PV")
                if o.symbol_id in CONTROL:
                    add(f"{base}_SP", "Real", f"{label} position setpoint", "%")
                    add(f"{base}_POS", "Real", f"{label} position feedback", "%")
                elif o.symbol_id in ON_OFF:
                    add(f"{base}_CMD", "Bool", f"{label} open command")
                    add(f"{base}_ZSO", "Bool", f"{label} open feedback")
                    add(f"{base}_ZSC", "Bool", f"{label} closed feedback")
            elif o.kind == "equipment" and o.symbol_id in MOTORS:
                base = object_tag(o)
                add(f"{base}_CMD", "Bool", f"{label} start command")
                add(f"{base}_RUN", "Bool", f"{label} running feedback")
                add(f"{base}_FLT", "Bool", f"{label} fault")
    return list(out.values())


def _rgb(c) -> str:
    return "#%02x%02x%02x" % c


def screen_svg(screen: Screen, icons: IconSet, valves: str = "hmi") -> str:
    """The whole screen as one SVG with the library icons inlined (same icons as in WinCC/Movicon)."""
    W = max(6.0, screen.pipe_width * 2.2)
    o: list[str] = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                    f'width="{screen.width}" height="{screen.height}" viewBox="0 0 {screen.width} {screen.height}" '
                    f'font-family="Arial">', f'<rect width="100%" height="100%" fill="{screen.background}"/>']
    o.append('<g id="pipes" stroke-linecap="square">')
    from pidora.layout.tidy import finishing, tidy_pipes
    _pipes = tidy_pipes(screen, screen.pipes)
    for p in _pipes:
        pts = " ".join(f"{x:g},{y:g}" for x, y in p.points)
        o.append(f'<polyline points="{pts}" fill="none" stroke="{_rgb(PIPE_EDGE)}" stroke-width="{W + 2:g}"/>'
                 f'<polyline points="{pts}" fill="none" stroke="{_rgb(PIPE_BODY)}" stroke-width="{W:g}"/>')
    o.append("</g><g id=\"objects\">")
    defs: dict[str, str] = {}
    for ob in screen.objects:
        x, y, w, h = ob.x, ob.y, ob.width, ob.height
        if ob.kind == "display":
            o.append(_display_svg(ob))
            continue
        if ob.kind == "valve" and valves == "hmi":
            o.append(_valve_svg(ob))
            o.append(f'<text x="{x + w + 3:g}" y="{y + h + 10:g}" font-size="10">{html.escape(ob.label or "")}</text>')
            continue
        bi = _builtin_icon(icons, ob)
        if bi is not None:
            from pidora.export import svgicon
            x, y, w, h = svgicon.builtin_box(ob.symbol_id, x, y, w, h, shape=ob.shape)
        ic = bi or _lib_icon(icons, ob) or icons.get(ob.symbol_id, ob.rotation if ob.kind == "valve" else 0)
        if ic is None:
            o.append(f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="#fff" stroke="#c00" stroke-dasharray="4"/>')
        else:
            par = "none" if ob.fit == "fill" or bi is not None or (ob.icon or "").startswith(("gen:", "lib:")) else "xMidYMid meet"
            sid = "sym_" + ic.name[:-4] + ("_fill" if ob.fit == "fill" else "")
            if sid not in defs:
                vb, inner = _inner(ic.svg)
                defs[sid] = (f'<symbol id="{sid}" viewBox="{vb}" preserveAspectRatio="{par}" overflow="visible">'
                             f'{inner}</symbol>')
            o.append(f'<use id="{html.escape(object_tag(ob))}" href="#{sid}" xlink:href="#{sid}" x="{x:g}" y="{y:g}" '
                     f'width="{w:g}" height="{h:g}"/>')
        if ob.label:
            if ob.kind == "equipment":
                o.append(f'<text x="{x + w / 2:g}" y="{y + h + 14:g}" font-size="12" font-weight="bold" '
                         f'text-anchor="middle">{html.escape(ob.label)}</text>')
            else:
                o.append(f'<text x="{x + w + 3:g}" y="{y + h + 10:g}" font-size="10">{html.escape(ob.label)}</text>')
    _arrows, _flanges = finishing(screen, _pipes)
    o.append('</g><g id="finishing">')
    for x1, y1, x2, y2 in _flanges:
        o.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#111" stroke-width="2"/>')
    for tri in _arrows:
        o.append('<polygon points="' + " ".join(f"{a:.1f},{b:.1f}" for a, b in tri) + '" fill="#111"/>')
    o.append("</g><g id=\"texts\">")
    for t in screen.texts:
        col = "#1d4ed8" if t.kind == "stream" else "#111111"
        o.append(f'<text x="{t.x:g}" y="{t.y:g}" font-size="{t.size:g}" font-weight="bold" fill="{col}" '
                 f'text-anchor="{t.anchor}">{html.escape(t.text)}</text>')
    o.append("</g></svg>")
    o.insert(1, "<defs>" + "".join(defs.values()) + "</defs>")
    return "".join(o)


def valve_shapes(ob: ScreenObject) -> list[tuple[str, list[tuple[float, float]], str, str]]:
    """HMI valve (as in the screen designer): red bowtie + actuator / handwheel.
    Returns (kind, points, fill, stroke) in screen coordinates, rotation applied."""
    import math
    x, y, w, h = ob.x, ob.y, ob.width, ob.height
    cx, cy0 = x + w / 2, y + h / 2
    cy, bh = y + h * 0.62, h * 0.6
    red, edge, act, stem = (getattr(ob, "color", None) or "#e0262b"), "#7a1416", "#9aa3ad", "#5b6470"
    shapes = [
        ("line", [(cx, cy), (cx, y + h * 0.18)], "none", edge),
        ("poly", [(x, cy - bh / 2), (cx, cy), (x, cy + bh / 2)], red, edge),
        ("poly", [(x + w, cy - bh / 2), (cx, cy), (x + w, cy + bh / 2)], red, edge),
    ]
    if ob.symbol_id in CONTROL:      # diaphragm actuator
        shapes.append(("poly", [(x + w * 0.22, y + h * 0.2), (x + w * 0.3, y), (x + w * 0.7, y),
                                (x + w * 0.78, y + h * 0.2)], act, stem))
    elif ob.symbol_id in ON_OFF:     # on/off actuator box
        shapes.append(("poly", [(x + w * 0.3, y), (x + w * 0.7, y), (x + w * 0.7, y + h * 0.2),
                                (x + w * 0.3, y + h * 0.2)], act, stem))
    else:                            # manual: handwheel bar
        shapes.append(("line", [(x + w * 0.25, y + h * 0.18), (x + w * 0.75, y + h * 0.18)], "none", edge))
    a = math.radians(ob.rotation or 0)
    if a:
        ca, sa = math.cos(a), math.sin(a)
        rot = lambda p: (cx + (p[0] - cx) * ca - (p[1] - cy0) * sa, cy0 + (p[0] - cx) * sa + (p[1] - cy0) * ca)
        shapes = [(k, [rot(p) for p in pts], f, st) for k, pts, f, st in shapes]
    return shapes


def _valve_svg(ob: ScreenObject) -> str:
    out = [f'<g id="{html.escape(object_tag(ob))}">']
    for k, pts, fill, stroke in valve_shapes(ob):
        pp = " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)
        if k == "line":
            out.append(f'<polyline points="{pp}" fill="none" stroke="{stroke}" stroke-width="2"/>')
        else:
            out.append(f'<polygon points="{pp}" fill="{fill}" stroke="{stroke}" stroke-width="1"/>')
    return "".join(out) + "</g>"


def display_geometry(ob: ScreenObject) -> dict:
    """Bubble + value box layout shared by the SVG and the WinCC macro."""
    r = min(ob.height * 0.42, 13)
    bx, by = ob.x + r + 1, ob.y + ob.height / 2
    fx = bx + r + 4
    fw = max(ob.width - (fx - ob.x) - 30, 34)
    fh = min(ob.height * 0.62, 22)
    return {"r": r, "bx": bx, "by": by, "fx": fx, "fy": by - fh / 2, "fw": fw, "fh": fh}


def instrument_code(ob: ScreenObject) -> tuple[str, str]:
    m = re.search(r"(\d+[A-Z]?)$", ob.label or "")
    return ob.symbol_id, (m.group(1) if m else "")


def _display_svg(ob: ScreenObject) -> str:
    g = display_geometry(ob)
    code, num = instrument_code(ob)
    r, bx, by, fx, fw, fh = g["r"], g["bx"], g["by"], g["fx"], g["fw"], g["fh"]
    return (f'<g id="{html.escape(object_tag(ob))}">'
            f'<circle cx="{bx:g}" cy="{by:g}" r="{r:g}" fill="#fff" stroke="#30363d" stroke-width="1.4"/>'
            f'<text x="{bx:g}" y="{by - 1:g}" font-size="{r * 0.62:g}" font-weight="bold" text-anchor="middle">{code}</text>'
            f'<text x="{bx:g}" y="{by + r * 0.62:g}" font-size="{r * 0.55:g}" text-anchor="middle">{num}</text>'
            f'<rect x="{fx:g}" y="{by - fh / 2:g}" width="{fw:g}" height="{fh:g}" fill="#fff" stroke="#30363d" stroke-width="1.4"/>'
            f'<text x="{fx + fw - 4:g}" y="{by + fh * 0.28:g}" font-size="{fh * 0.62:g}" font-weight="bold" '
            f'text-anchor="end" font-family="Consolas, monospace">0.0</text>'
            f'<text x="{fx + fw + 3:g}" y="{by + fh * 0.28:g}" font-size="{fh * 0.5:g}">{html.escape(ob.unit or "")}</text>'
            f'<text x="{ob.x:g}" y="{ob.y - 3:g}" font-size="10">{html.escape(ob.label or "")}</text></g>')


def safe_name(s: str, n: int = 40) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", s).strip("_")[:n] or "Screen"


def svg_to_png(svg: str, width: int) -> bytes | None:
    """PNG copy for older WinCC versions; needs cairosvg + Cairo, skipped when missing."""
    try:
        import cairosvg
        return cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=max(8, int(width)))
    except Exception:
        return None


def write_text(z, name: str, text: str) -> None:
    z.writestr(name, text.encode("utf-8"))


__all__ = ["HmiTag", "IconSet", "IconFile", "tags_for", "screen_svg", "display_geometry", "instrument_code",
           "object_tag", "valve_shapes", "safe_name", "svg_to_png", "write_text", "PIPE_EDGE", "PIPE_BODY", "PIPE_SHINE", "Path"]
