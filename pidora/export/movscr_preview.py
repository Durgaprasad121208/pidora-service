"""Render a Movicon 11 .movscr screen (XML) as SVG: preview of the native export in the browser."""
import html
import re
import subprocess
import sys
from lxml import etree

def color(v, default="none"):
    if not v: return default
    if v.startswith("syscolor"):
        return {"WINDOW": "#ffffff", "WINDOWTEXT": "#000000", "BTNFACE": "#e0e0e0"}.get(v.split("(")[1].split()[0], "#808080")
    return v

def _tint_all(els: list[str], rgb) -> list[str]:
    """Shade a symbol with its runtime colour (Movicon back-colour dynamics): the brightest part
    gets exactly that colour, darker parts keep their 3-D shading."""
    vals = [tuple(int(v) for v in m.split(",")) for e in els for m in re.findall(r'fill="rgb\(([\d,]+)\)"', e)]
    top = max((max(v) for v in vals), default=255) or 255
    def rep(m):
        k = 0.35 + 0.65 * max(int(v) for v in m.group(2).split(",")) / top
        return f'{m.group(1)}="rgb({int(rgb[0] * k)},{int(rgb[1] * k)},{int(rgb[2] * k)})"'
    return [re.sub(r'(fill)="rgb\(([\d,]+)\)"', rep, e) for e in els]


def num(e, k, d=0.0):
    try: return float(e.get(k, d))
    except: return d

def render_child(c, out, T):
    """Append SVG for one Movicon object; T maps object coordinates to the page."""
    obj = c.findtext("object")
    if obj is None:
        # poly child (group member): <type>poly</type><type ...>polygon</type><ExtFill points=...>
        types = c.findall("type")
        if len(types) >= 2 and types[0].text == "poly":
            t = types[1]; ef = c.find("ExtFill")
            pts = ef.get("points", "") if ef is not None else ""
            P = [tuple(map(float, p.split(","))) for p in pts.split() if "," in p]
            P = [T(x, y) for x, y in P]
            pp = " ".join(f"{x:.1f},{y:.1f}" for x, y in P)
            tag = "polygon" if t.text == "polygon" else "polyline"
            fill = color(t.get("fill")) if tag == "polygon" else "none"
            out.append(f'<{tag} points="{pp}" fill="{fill}" stroke="{color(t.get("stroke"))}" stroke-width="{t.get("stroke-width","1")}"/>')
            return
        obj = "base" if len(types) >= 2 and types[0].text == "base" else None
    if obj == "group":
        g = c.find("g")
        bg = c.find("BG")
        tint = None
        if bg is not None and bg.get("Var"):           # runtime colour for value 0 (first entry)
            dc = c.find("BGList/dci/DynColor")
            if dc is not None:
                v = int(dc.get("Color", "255"))
                tint = (v & 255, (v >> 8) & 255, (v >> 16) & 255)
        x, y, w, h = num(g, "x"), num(g, "y"), num(g, "width"), num(g, "height")
        ow, oh = num(g, "owidth", w) or 1, num(g, "oheight", h) or 1
        sx, sy = w / ow, h / oh
        def T2(px, py, T=T): return T(x + px * sx, y + py * sy)
        start = len(out)
        for ch in c.find("childs"):
            render_child(ch, out, T2)
        if tint:
            out[start:] = _tint_all(out[start:], tint)
        return
    if obj == "Edit":
        e = c.find("editbox"); x, y, w, h = (num(e, k) for k in ("x", "y", "width", "height"))
        (ax, ay), (bx, by) = T(x, y), T(x + w, y + h)
        out.append(f'<rect x="{min(ax,bx):.1f}" y="{min(ay,by):.1f}" width="{abs(bx-ax):.1f}" height="{abs(by-ay):.1f}" fill="#fff" stroke="#000"/>')
        out.append(f'<text x="{(ax+bx)/2:.1f}" y="{(ay+by)/2+4:.1f}" font-size="11" font-weight="bold" text-anchor="middle">0.0</text>')
        return
    if obj == "Button":
        pass
    types = c.findall("type")
    if not types: return
    t = types[-1]; kind = t.text
    x, y, w, h = (num(t, k) for k in ("x", "y", "width", "height"))
    (ax, ay), (bx, by) = T(x, y), T(x + w, y + h)
    st = color(t.get("stroke"), "#000"); sw = t.get("stroke-width", "1"); fill = color(t.get("fill"))
    ef = c.find("ExtFill")
    if ef is not None and ef.get("Style") == "3" and ef.get("points") is None and kind in ("rect", "rrect", "ellipse"):
        pass
    if kind == "line":
        out.append(f'<line x1="{ax:.1f}" y1="{ay:.1f}" x2="{bx:.1f}" y2="{by:.1f}" stroke="{st}" stroke-width="{sw}"/>')
    elif kind in ("rect", "rrect", "normal"):
        X, Y, W, H = min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)
        rx = 6 if kind == "rrect" else 0
        txt = c.findtext("text") or ""
        if float(sw or 0) == 0:
            st = "none"
        out.append(f'<rect x="{X:.1f}" y="{Y:.1f}" width="{W:.1f}" height="{H:.1f}" rx="{rx}" fill="{fill}" stroke="{st}" stroke-width="{sw}"/>')
        if txt.strip():
            te = c.find("text"); fs = te.get("font-size", "10"); fw = te.get("font-weight", "400")
            out.append(f'<text x="{X+W/2:.1f}" y="{Y+H/2+float(fs)/2.8:.1f}" font-size="{fs}" font-weight="{fw}" font-family="Tahoma" text-anchor="middle">{html.escape(txt.strip())}</text>')
    elif kind == "ellipse":
        out.append(f'<ellipse cx="{(ax+bx)/2:.1f}" cy="{(ay+by)/2:.1f}" rx="{abs(bx-ax)/2:.1f}" ry="{abs(by-ay)/2:.1f}" fill="{fill}" stroke="{st}" stroke-width="{sw}"/>')
    elif kind in ("polygon", "polyline"):
        pts = (ef.get("points") if ef is not None else None) or t.get("points", "")
        P = [tuple(map(float, p.split(","))) for p in pts.split() if "," in p]
        # base polygons: points relative to the type box (x,y)
        pp = " ".join(f"{T(x+px, y+py)[0]:.1f},{T(x+px, y+py)[1]:.1f}" for px, py in P)
        out.append(f'<{kind} points="{pp}" fill="{fill if kind=="polygon" else "none"}" stroke="{st}" stroke-width="{sw}"/>')

def render_svg(xml: bytes | str) -> str:
    root = etree.fromstring(xml.encode("latin-1") if isinstance(xml, str) else xml)
    return _render_root(root)


def render(path, out_svg):
    open(out_svg, "w").write(_render_root(etree.parse(path).getroot()))


def _render_root(root) -> str:
    gen = root.find("General"); W, H = int(gen.get("SizeX")), int(gen.get("SizeY"))
    bk = int(root.find("BackGround").get("BkColor", "14737632")); r, g, b = bk & 255, (bk >> 8) & 255, (bk >> 16) & 255
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}"><rect width="100%" height="100%" fill="rgb({r},{g},{b})"/>']
    for c in root.find("ListSynopticDraw"):
        render_child(c, out, lambda x, y: (x, y))
    out.append("</svg>")
    return "".join(out)

if __name__ == "__main__":
    render(sys.argv[1], "/tmp/r.svg")
    subprocess.run(["rsvg-convert", "-w", sys.argv[3] if len(sys.argv) > 3 else "1600", "/tmp/r.svg", "-o", sys.argv[2]], check=True)
