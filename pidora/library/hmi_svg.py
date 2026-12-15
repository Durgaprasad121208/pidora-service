"""Render WinCC Unified dynamic SVGs (hmi-bind) as plain SVG for the browser preview.

The original icon file is never changed. WinCC evaluates expressions like
  hmi-bind:stop-color="{{Converter.RGBA(Converter.Darker(ParamProps.BasicColor, 0.353))}}"
at runtime; here they are evaluated with the icon's default parameters (or overrides,
e.g. a state colour) so the preview looks like WinCC.
"""
from __future__ import annotations

import re

_PARAM = re.compile(r'<hmi:paramDef\s+name="([^"]+)"\s+type="([^"]+)"(?:\s+default="([^"]*)")?')
_LOCAL = re.compile(r'<hmi:localDef\s+name="([^"]+)"[^>]*?(?:hmi-bind:value="\{\{\s*([^}]+?)\s*\}\}"|\svalue="([^"]*)")')


def _to_rgb(v: str | None) -> tuple[int, int, int, float] | None:
    if not v:
        return None
    v = v.strip()
    m = re.fullmatch(r"0x([0-9a-fA-F]{8})", v)
    if m:
        h = m.group(1)
        return int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16), int(h[0:2], 16) / 255
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", v)
    if m:
        h = m.group(1)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0
    return None


def _css(c) -> str:
    r, g, b, a = c
    return f"#{r:02x}{g:02x}{b:02x}" if a >= 0.999 else f"rgba({r},{g},{b},{a:.3f})"


def _darker(c, f: float):
    r, g, b, a = c
    k = max(0.0, 1.0 - f)
    return int(r * k), int(g * k), int(b * k), a


def _lighter(c, f: float):
    r, g, b, a = c
    return int(r + (255 - r) * f), int(g + (255 - g) * f), int(b + (255 - b) * f), a


def _eval(expr: str, env: dict):
    """Evaluate the colour/number subset of WinCC expressions. Returns None if unsupported."""
    e = expr.strip()
    m = re.fullmatch(r"Converter\.RGBA\((.*)\)", e, re.S)
    if m:
        return _eval(m.group(1), env)
    m = re.fullmatch(r"Converter\.(Darker|Lighter)\((.*),\s*([-\d.eE]+)\s*\)", e, re.S)
    if m:
        c = _eval(m.group(2), env)
        if isinstance(c, tuple):
            return (_darker if m.group(1) == "Darker" else _lighter)(c, float(m.group(3)))
        return None
    m = re.fullmatch(r"(ParamProps|LocalProps)\.(\w+)", e)
    if m:
        return env.get(m.group(2))
    if re.fullmatch(r"[-\d.eE]+", e):
        return float(e)
    m = re.fullmatch(r"'([^']*)'", e)
    if m:
        return m.group(1)
    return None


HMI_NS = "http://svg.siemens.com/hmi/"
BIND_NS = "http://svg.siemens.com/hmi/bind/"


def resolve(svg: str, overrides: dict[str, str] | None = None) -> str:
    """Return a plain SVG string with hmi-bind expressions evaluated (XML-safe, via lxml)."""
    from lxml import etree

    parser = etree.XMLParser(recover=True, remove_comments=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", svg, flags=re.S).encode("utf-8"), parser)
    env: dict = {}
    for el in root.iter(f"{{{HMI_NS}}}paramDef"):
        name, typ = el.get("name"), el.get("type")
        val = (overrides or {}).get(name, el.get("default"))
        env[name] = _to_rgb(val) if typ == "HmiColor" else val
    for el in root.iter(f"{{{HMI_NS}}}localDef"):
        bind = el.get(f"{{{BIND_NS}}}value")
        if bind:
            env[el.get("name")] = _eval(bind.strip().strip("{}"), env)
        else:
            v = el.get("value")
            env[el.get("name")] = _to_rgb(v) or v

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for key in list(el.attrib):
            if not key.startswith("{"):
                continue
            ns, attr = key[1:].split("}", 1)
            if ns == BIND_NS:
                expr = el.attrib[key].strip()
                if expr.startswith("{{") and expr.endswith("}}"):
                    v = _eval(expr[2:-2], env)
                    if isinstance(v, tuple):
                        el.set(attr, _css(v))
                    elif isinstance(v, (int, float)) and attr in ("offset", "opacity", "fill-opacity", "stroke-width"):
                        el.set(attr, str(v))
                    elif isinstance(v, str) and attr == "display" and v in ("inline", "none"):
                        el.set(attr, v)
                del el.attrib[key]
            elif ns.startswith("http://svg.siemens.com/hmi"):
                del el.attrib[key]
    for el in list(root.iter(f"{{{HMI_NS}}}*")):
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)
    etree.cleanup_namespaces(root)
    return etree.tostring(root, encoding="unicode")


def preview_svg(path: str, overrides: dict[str, str] | None = None) -> str:
    with open(path, encoding="utf-8", errors="ignore") as f:
        svg = f.read()
    return resolve(svg, overrides) if "hmi-bind" in svg or "<hmi:" in svg else svg
