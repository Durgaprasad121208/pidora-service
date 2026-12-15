"""SVG icons on Movicon screens: the user's library icons and icons the AI draws from a prompt.

A .movscr has no "SVG image" object, so an icon is broken down into Movicon drawing objects
(polygons, polylines, lines) - the same objects the hand-made symbols are built from. Paths
(including curves and arcs) are flattened into points; gradients use their middle colour.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable

from lxml import etree

SVG_NS = "http://www.w3.org/2000/svg"

# set by the app: 'lib:<id>' / 'gen:<id>' -> SVG text
ICON_SOURCE: Callable[[str], str | None] | None = None


def resolve(icon: str | None) -> str | None:
    if not icon or not icon.startswith(("lib:", "gen:")) or ICON_SOURCE is None:
        return None
    try:
        return ICON_SOURCE(icon)
    except Exception:
        return None


# ---------------------------------------------------------------- sanitising (AI output)

ALLOWED = {"svg", "g", "rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "defs",
           "linearGradient", "radialGradient", "stop", "title"}
ATTRS = {"viewBox", "width", "height", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "d",
         "points", "fill", "stroke", "stroke-width", "opacity", "fill-opacity", "transform", "id", "offset",
         "stop-color", "stop-opacity", "style", "stroke-linecap", "stroke-linejoin", "gradientUnits",
         "fx", "fy", "fill-rule"}


def sanitize(svg: str) -> str:
    """Keep only plain drawing elements: no scripts, images, links, foreign objects or text."""
    m = re.search(r"<svg[\s\S]*</svg>", svg)
    if not m:
        raise ValueError("no <svg> element")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True, recover=True)
    root = etree.fromstring(m.group(0).encode("utf-8"), parser)
    if root is None:
        raise ValueError("unreadable SVG")
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        tag = etree.QName(el).localname
        if tag not in ALLOWED:
            el.getparent().remove(el) if el.getparent() is not None else None
            continue
        for a in list(el.attrib):
            local = etree.QName(a).localname if a.startswith("{") else a
            v = el.attrib[a]
            if local not in ATTRS or "javascript" in v.lower() or ("url(" in v and not re.match(r"^url\(#[\w-]+\)$", v.strip())):
                del el.attrib[a]
    if not root.get("viewBox"):
        w, h = _f(root.get("width"), 100), _f(root.get("height"), 100)
        root.set("viewBox", f"0 0 {w:g} {h:g}")
    root.set("xmlns", SVG_NS) if root.nsmap.get(None) != SVG_NS else None
    out = etree.tostring(root, encoding="unicode")
    if 'xmlns="http://www.w3.org/2000/svg"' not in out:
        out = out.replace("<svg", f'<svg xmlns="{SVG_NS}"', 1)
    if len(_shapes_from_root(etree.fromstring(out.encode()))) == 0:
        raise ValueError("the SVG has no drawable shapes")
    return out


# ---------------------------------------------------------------- geometry

Mat = tuple[float, float, float, float, float, float]   # a b c d e f
ID: Mat = (1, 0, 0, 1, 0, 0)


def _mul(m: Mat, n: Mat) -> Mat:
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + c * B, b * A + d * B, a * C + c * D, b * C + d * D, a * E + c * F + e, b * E + d * F + f)


def _ap(m: Mat, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _transform(t: str | None) -> Mat:
    m = ID
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", t or ""):
        v = [float(x) for x in re.findall(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", args)]
        if name == "translate":
            n = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
        elif name == "scale":
            n = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate":
            r = math.radians(v[0])
            n = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
            if len(v) == 3:
                n = _mul(_mul((1, 0, 0, 1, v[1], v[2]), n), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "matrix" and len(v) == 6:
            n = tuple(v)  # type: ignore[assignment]
        else:
            continue
        m = _mul(m, n)
    return m


def _f(v, d=0.0) -> float:
    try:
        return float(re.match(r"[-+]?[\d.eE+-]+", str(v)).group(0))  # type: ignore[union-attr]
    except Exception:
        return d


def _path_points(d: str) -> list[tuple[list[tuple[float, float]], bool]]:
    """Flatten an SVG path into polylines: [(points, closed)]."""
    toks = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", d or "")
    out: list[tuple[list[tuple[float, float]], bool]] = []
    pts: list[tuple[float, float]] = []
    i, cmd = 0, "M"
    x = y = sx = sy = 0.0
    lc = None   # last control point (for S / T)

    def num():
        nonlocal i
        v = float(toks[i]); i += 1
        return v

    def flush(closed=False):
        nonlocal pts
        if len(pts) > 1:
            out.append((pts, closed))
        pts = []

    while i < len(toks):
        if re.match(r"[A-Za-z]", toks[i]):
            cmd = toks[i]; i += 1
            if cmd in "Zz":
                if pts:
                    pts.append((sx, sy))
                flush(True)
                x, y = sx, sy
                continue
        rel = cmd.islower()
        C = cmd.upper()
        try:
            if C == "M":
                nx, ny = num(), num()
                if rel: nx, ny = x + nx, y + ny
                flush()
                x, y, sx, sy = nx, ny, nx, ny
                pts = [(x, y)]
                cmd = "l" if rel else "L"
                lc = None
            elif C == "L":
                nx, ny = num(), num()
                if rel: nx, ny = x + nx, y + ny
                x, y = nx, ny; pts.append((x, y)); lc = None
            elif C == "H":
                nx = num(); x = x + nx if rel else nx; pts.append((x, y)); lc = None
            elif C == "V":
                ny = num(); y = y + ny if rel else ny; pts.append((x, y)); lc = None
            elif C in "CS":
                if C == "C":
                    x1, y1 = num(), num()
                    if rel: x1, y1 = x + x1, y + y1
                else:
                    x1, y1 = (2 * x - lc[0], 2 * y - lc[1]) if lc else (x, y)
                x2, y2, nx, ny = num(), num(), num(), num()
                if rel: x2, y2, nx, ny = x + x2, y + y2, x + nx, y + ny
                for k in range(1, 13):
                    t = k / 12; u = 1 - t
                    pts.append((u**3 * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * nx,
                                u**3 * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * ny))
                lc = (x2, y2); x, y = nx, ny
            elif C in "QT":
                if C == "Q":
                    x1, y1 = num(), num()
                    if rel: x1, y1 = x + x1, y + y1
                else:
                    x1, y1 = (2 * x - lc[0], 2 * y - lc[1]) if lc else (x, y)
                nx, ny = num(), num()
                if rel: nx, ny = x + nx, y + ny
                for k in range(1, 11):
                    t = k / 10; u = 1 - t
                    pts.append((u * u * x + 2 * u * t * x1 + t * t * nx, u * u * y + 2 * u * t * y1 + t * t * ny))
                lc = (x1, y1); x, y = nx, ny
            elif C == "A":
                rx, ry, rot, large, sweep, nx, ny = num(), num(), num(), num(), num(), num(), num()
                if rel: nx, ny = x + nx, y + ny
                pts += _arc(x, y, rx, ry, rot, int(large), int(sweep), nx, ny)
                x, y = nx, ny; lc = None
            else:
                i += 1
        except (IndexError, ValueError):
            break
    flush()
    return out


def _arc(x1, y1, rx, ry, phi, fa, fs, x2, y2) -> list[tuple[float, float]]:
    """Endpoint arc -> points (SVG spec F.6)."""
    if rx == 0 or ry == 0:
        return [(x2, y2)]
    rx, ry = abs(rx), abs(ry)
    p = math.radians(phi)
    cp, sp = math.cos(p), math.sin(p)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = x1p**2 / rx**2 + y1p**2 / ry**2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx**2 * ry**2 - rx**2 * y1p**2 - ry**2 * x1p**2
    den = rx**2 * y1p**2 + ry**2 * x1p**2
    co = math.sqrt(max(0, num / den)) if den else 0
    if fa == fs:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dt > 0:
        dt -= 2 * math.pi
    elif fs and dt < 0:
        dt += 2 * math.pi
    n = max(4, int(abs(dt) / (math.pi / 16)))
    out = []
    for k in range(1, n + 1):
        t = t1 + dt * k / n
        out.append((cx + rx * math.cos(t) * cp - ry * math.sin(t) * sp, cy + rx * math.cos(t) * sp + ry * math.sin(t) * cp))
    return out


# ---------------------------------------------------------------- colours

NAMED = {"black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
         "grey": "#808080", "gray": "#808080", "yellow": "#ffff00", "orange": "#ffa500", "silver": "#c0c0c0",
         "lightgrey": "#d3d3d3", "lightgray": "#d3d3d3", "darkgrey": "#a9a9a9", "darkgray": "#a9a9a9",
         "dimgray": "#696969", "dimgrey": "#696969", "lime": "#00ff00", "navy": "#000080", "teal": "#008080",
         "maroon": "#800000", "purple": "#800080", "brown": "#a52a2a", "cyan": "#00ffff", "magenta": "#ff00ff",
         "pink": "#ffc0cb", "gold": "#ffd700", "steelblue": "#4682b4", "lightblue": "#add8e6",
         "darkgreen": "#006400", "darkred": "#8b0000", "whitesmoke": "#f5f5f5", "gainsboro": "#dcdcdc"}


def _rgb(v: str | None, grads: dict[str, str]) -> tuple[int, int, int] | None:
    if v is None:
        return None
    v = v.strip().lower()
    if v in ("none", "transparent", ""):
        return None
    m = re.match(r"url\(#([\w-]+)\)", v)
    if m:
        v = grads.get(m.group(1), "#9ca3af")
    v = NAMED.get(v, v)
    if v == "currentcolor":
        v = "#555555"
    m = re.match(r"#([0-9a-f]{3})$", v)
    if m:
        return tuple(int(c * 2, 16) for c in m.group(1))  # type: ignore[return-value]
    m = re.match(r"#([0-9a-f]{6})", v)
    if m:
        h = m.group(1)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    m = re.match(r"rgba?\(([^)]*)\)", v)
    if m:
        p = [x.strip() for x in m.group(1).split(",")]
        try:
            return tuple(int(float(x.rstrip("%")) * (2.55 if x.endswith("%") else 1)) for x in p[:3])  # type: ignore[return-value]
        except ValueError:
            return None
    return (128, 128, 128)


def _style(el, inherited: dict) -> dict:
    st = dict(inherited)
    for k in ("fill", "stroke", "stroke-width", "opacity", "fill-opacity"):
        if el.get(k) is not None:
            st[k] = el.get(k)
    for part in (el.get("style") or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            k = k.strip()
            if k in ("fill", "stroke", "stroke-width", "opacity", "fill-opacity"):
                st[k] = v.strip()
    return st


# ---------------------------------------------------------------- shapes

Shape = dict   # {"pts": [(x,y)], "closed": bool, "fill": rgb|None, "stroke": rgb|None, "sw": float}


def _shapes_from_root(root) -> list[Shape]:
    grads: dict[str, str] = {}
    for g in root.iter():
        if isinstance(g.tag, str) and etree.QName(g).localname in ("linearGradient", "radialGradient"):
            stops = [s for s in g if isinstance(s.tag, str) and etree.QName(s).localname == "stop"]
            if stops:
                s = stops[len(stops) // 2]
                col = s.get("stop-color") or re.search(r"stop-color:\s*([^;]+)", s.get("style") or "stop-color:#999")
                grads[g.get("id", "")] = col if isinstance(col, str) else col.group(1)
    out: list[Shape] = []

    def walk(el, m: Mat, st: dict):
        if not isinstance(el.tag, str):
            return
        tag = etree.QName(el).localname
        if tag in ("defs", "linearGradient", "radialGradient", "title", "stop"):
            return
        m = _mul(m, _transform(el.get("transform")))
        st = _style(el, st)
        polys: list[tuple[list[tuple[float, float]], bool]] = []
        if tag == "rect":
            x, y, w, h = (_f(el.get(k)) for k in ("x", "y", "width", "height"))
            rx = _f(el.get("rx"), _f(el.get("ry"), 0))
            if rx > 0:
                rx = min(rx, w / 2, h / 2)
                p = []
                for cx, cy, a0 in ((x + w - rx, y + rx, -90), (x + w - rx, y + h - rx, 0), (x + rx, y + h - rx, 90), (x + rx, y + rx, 180)):
                    for k in range(0, 7):
                        a = math.radians(a0 + k * 15)
                        p.append((cx + rx * math.cos(a), cy + rx * math.sin(a)))
                polys.append((p + [p[0]], True))
            else:
                polys.append(([(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)], True))
        elif tag in ("circle", "ellipse"):
            cx, cy = _f(el.get("cx")), _f(el.get("cy"))
            rx = _f(el.get("r")) if tag == "circle" else _f(el.get("rx"))
            ry = _f(el.get("r")) if tag == "circle" else _f(el.get("ry"))
            p = [(cx + rx * math.cos(2 * math.pi * k / 36), cy + ry * math.sin(2 * math.pi * k / 36)) for k in range(37)]
            polys.append((p, True))
        elif tag == "line":
            polys.append(([(_f(el.get("x1")), _f(el.get("y1"))), (_f(el.get("x2")), _f(el.get("y2")))], False))
        elif tag in ("polyline", "polygon"):
            v = [float(n) for n in re.findall(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", el.get("points", ""))]
            p = list(zip(v[0::2], v[1::2]))
            if tag == "polygon" and p:
                p.append(p[0])
            if len(p) > 1:
                polys.append((p, tag == "polygon"))
        elif tag == "path":
            polys += _path_points(el.get("d", ""))
        if polys and float(st.get("opacity", 1) or 1) > 0.05:
            fill = _rgb(st.get("fill", "#000000"), grads)
            stroke = _rgb(st.get("stroke"), grads)
            sw = _f(st.get("stroke-width"), 1) * math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) if stroke else 0
            for p, closed in polys:
                q = [_ap(m, x, y) for x, y in p]
                filled = fill is not None and tag not in ("line", "polyline") and (closed or tag == "path")
                if not filled and stroke is None:
                    stroke, sw = (60, 60, 60), 1
                out.append({"pts": q, "closed": closed or filled, "fill": fill if filled else None,
                            "stroke": stroke, "sw": sw})
        for ch in el:
            walk(ch, m, st)

    vb = [float(v) for v in re.split(r"[ ,]+", (root.get("viewBox") or "0 0 100 100").strip())[:4]]
    walk(root, (1, 0, 0, 1, -vb[0], -vb[1]), {"fill": "#000000"})
    for s in out:
        s["vb"] = (vb[2] or 100, vb[3] or 100)
    return out


def shapes(svg: str) -> list[Shape]:
    root = etree.fromstring(svg.encode("utf-8"), etree.XMLParser(resolve_entities=False, no_network=True, recover=True))
    return _shapes_from_root(root) if root is not None else []


def fit(shapes_: list[Shape], x: float, y: float, w: float, h: float, stretch: bool = False):
    """Map icon coordinates into the box (aspect kept unless stretch). Returns a point mapper."""
    if not shapes_:
        return lambda px, py: (x, y), 1.0
    vw, vh = shapes_[0]["vb"]
    if stretch:
        kx, ky = w / vw, h / vh
        ox, oy = x, y
    else:
        k = min(w / vw, h / vh)
        kx = ky = k
        ox, oy = x + (w - vw * k) / 2, y + (h - vh * k) / 2
    return (lambda px, py: (ox + px * kx, oy + py * ky)), min(kx, ky)


def tint(rgb: tuple[int, int, int], color: str | None, top: int) -> tuple[int, int, int]:
    """Recolour keeping the shading (same rule as the Movicon symbols)."""
    if not color:
        return rgb
    c = color.lstrip("#")
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    k = 0.35 + 0.65 * (max(rgb) / (top or 255))
    return int(r * k), int(g * k), int(b * k)


# ---------------------------------------------------------------- built-in equipment drawings
# For equipment whose Movicon template does not look like the hand-made plant screens.

from pathlib import Path as _Path

_BUILTIN_DIR = _Path(__file__).with_name("builtin")
BUILTIN = {"COLUMN": "COLUMN", "DISTILLATION_COLUMN": "COLUMN", "PACKED_COLUMN": "COLUMN", "SCRUBBER": "COLUMN",
           "HEAT_EXCHANGER": "HEAT_EXCHANGER", "CONDENSER": "HEAT_EXCHANGER", "COOLER": "HEAT_EXCHANGER",
           "PUMP": "PUMP", "CENTRIFUGAL_PUMP": "PUMP"}
# vessels drawn lying down on the P&ID (shape read from the drawing, not from the tag)
HORIZONTAL = {"horizontal_coil": "HKETTLE", "horizontal": "HVESSEL"}


def builtin_key(symbol_id: str | None, shape: str | None = None) -> str | None:
    if shape in HORIZONTAL:
        return HORIZONTAL[shape]
    return BUILTIN.get((symbol_id or "").upper())


def builtin_svg(symbol_id: str | None, shape: str | None = None) -> str | None:
    key = builtin_key(symbol_id, shape)
    if not key:
        return None
    p = _BUILTIN_DIR / f"{key}.svg"
    return p.read_text(encoding="utf-8") if p.is_file() else None


def builtin_box(symbol_id: str, x: float, y: float, w: float, h: float,
                shape: str | None = None) -> tuple[float, float, float, float]:
    """The box the built-in drawing needs around the same centre: a column is never thinner than about
    1:4.5, an exchanger never flatter than about 4:1 (P&ID outlines are often just the shell lines)."""
    key = builtin_key(symbol_id, shape)
    cx, cy = x + w / 2, y + h / 2
    if key in ("HKETTLE", "HVESSEL"):              # 260 x 120 drawing: drum + saddles
        if h > w:
            w, h = h, w
        h = w * 120 / 260
    elif key == "COLUMN":
        w = max(w, h * 80 / 360)
    elif key == "PUMP":                             # pump + motor set: about 140 x 64, at least 90 px wide
        w = max(w, h * 140 / 64, 90.0)
        h = w * 64 / 140
    elif key == "HEAT_EXCHANGER":
        if h > w:                                   # drawn vertical on the P&ID
            w, h = h, w
        h = max(h, w * 64 / 240)
    return cx - w / 2, cy - h / 2, w, h
