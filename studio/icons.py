"""Icons: the Movicon symbols (built-in + imported from the user's .movscr files) and the
WinCC / Movicon SVG library, with previews for the designer and the AI suggestions."""
from __future__ import annotations

import copy
import re
from functools import lru_cache
from pathlib import Path

from lxml import etree

from pidora.export import movscr
from pidora.export.movscr_preview import render_child
from studio.settings import settings

LABELS = {
    "XV_H": "On/off valve (horizontal)", "XV_V": "On/off valve (vertical)",
    "CV_H": "Control valve (horizontal)", "CV_V": "Control valve (vertical)",
    "MV_H": "Hand valve (horizontal)", "MV_V": "Hand valve (vertical)",
    "PUMP": "Pump", "RECEIVER": "Receiver with legs", "VESSEL": "Tank / vessel",
    "COLUMN": "Packed column", "HEAT_EXCHANGER": "Heat exchanger", "RM": "Rotameter", "MFT": "Mass flow meter",
}
# which symbols make sense for which object type (AI suggestions start here)
FAMILY = {
    "valve": ["XV", "CV", "MV"],
    "equipment": ["VESSEL", "RECEIVER", "COLUMN", "HEAT_EXCHANGER", "PUMP"],
    "display": ["RM", "MFT"],
}


def user_templates_path() -> Path:
    return settings().storage / "library" / "movicon_user_templates.xml"


def init() -> None:
    movscr.USER_TEMPLATES = user_templates_path()
    from pidora.export import svgicon
    svgicon.ICON_SOURCE = icon_svg


def icon_svg(icon: str) -> str | None:
    """SVG text of a 'lib:<id>' library icon or a 'gen:<id>' AI-drawn icon."""
    if icon.startswith("gen:"):
        return generated_svg(icon[4:])
    if icon.startswith("lib:"):
        return _lib_cached(icon[4:])
    return None


@lru_cache(maxsize=512)
def _lib_cached(icon_id: str) -> str | None:
    return library_svg(icon_id)


# ------------------------------------------------------------------ icons drawn by the AI

def save_generated(name: str, prompt: str, svg: str, kind: str = "") -> str:
    from studio import db
    gid = db.new_id()
    db.col("gen_icons").insert_one({"_id": gid, "name": name[:60] or "AI icon", "prompt": prompt[:500],
                                    "kind": kind, "svg": svg, "created_at": db.now()})
    return gid


@lru_cache(maxsize=512)
def generated_svg(gid: str) -> str | None:
    from studio import db
    d = db.col("gen_icons").find_one({"_id": gid}, {"svg": 1})
    return d["svg"] if d else None


def list_generated(limit: int = 200) -> list[dict]:
    from studio import db
    return [{"id": d["_id"], "name": d.get("name", ""), "prompt": d.get("prompt", ""), "kind": d.get("kind", ""),
             "created_at": d.get("created_at")}
            for d in db.col("gen_icons").find({}, {"svg": 0}).sort("created_at", -1).limit(limit)]


def movicon_symbols() -> list[dict]:
    out = []
    for key, t in movscr.load_templates().items():
        g = t.find("g")
        out.append({"key": key, "label": LABELS.get(key, (t.findtext("Name") or key).replace("_", " ")),
                    "width": abs(float(g.get("width"))), "height": abs(float(g.get("height"))),
                    "builtin": key in LABELS})
    return out


def movicon_symbol_svg(key: str, color: str | None = None, size: int = 96) -> str | None:
    t = movscr.load_templates().get(key)
    if t is None:
        return None
    c = copy.deepcopy(t)
    if color:
        movscr._recolor(c, color)
    g = c.find("g")
    w, h = abs(float(g.get("width"))), abs(float(g.get("height")))
    g.set("x", "0"); g.set("y", "0"); g.set("width", str(w)); g.set("height", str(h))
    bg = c.find("BG")
    if bg is not None and not bg.get("Var"):
        bg.set("Var", "preview")                 # show the runtime (state 0) colour like the screen
    parts: list[str] = []
    render_child(c, parts, lambda x, y: (x, y))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-2 -2 {w + 4:g} {h + 4:g}" '
            f'width="{size}" height="{size}">{"".join(parts)}</svg>')


def import_movscr(data: bytes) -> list[str]:
    """Add every named symbol group of a .movscr to the user's Movicon symbols."""
    root = etree.fromstring(data)
    lst = root.find("ListSynopticDraw")
    if lst is None:
        raise ValueError("Not a Movicon screen (.movscr)")
    path = user_templates_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    store = etree.parse(str(path)).getroot() if path.exists() else etree.Element("MoviconTemplates")
    have = {t.get("key") for t in store.findall("template")} | set(LABELS)
    added = []
    for c in lst:
        if c.findtext("object") != "group":
            continue
        name = re.sub(r"[^A-Za-z0-9_ ]", "", c.findtext("Name") or "").strip().replace(" ", "_")
        if not name or name in have or c.find("childs") is None or len(c.find("childs")) < 2:
            continue
        e = etree.SubElement(store, "template", key=name)
        e.append(copy.deepcopy(c))
        have.add(name)
        added.append(name)
    path.write_bytes(etree.tostring(store, xml_declaration=True, encoding="utf-8"))
    return added


# ------------------------------------------------------------------ SVG library (WinCC / Movicon)

@lru_cache
def catalog():
    from pidora.library.catalog import load_catalog
    try:
        return load_catalog()
    except Exception:
        return {}


def search_library(q: str = "", platform: str = "", limit: int = 24) -> list[dict]:
    words = [w for w in re.split(r"\W+", q.lower()) if w]
    scored = []
    for e in catalog().values():
        if platform and e.platform != platform:
            continue
        hay = f"{e.name} {e.category} {' '.join(getattr(e, 'tags', []) or [])} {e.path}".lower()
        score = sum(2 if w in e.name.lower() else 1 for w in words if w in hay) if words else 1
        if score:
            scored.append((score, e))
    scored.sort(key=lambda x: (-x[0], x[1].name))
    return [{"id": e.id, "name": e.name, "category": e.category, "platform": e.platform, "path": e.path}
            for _, e in scored[:limit]]


def library_svg(icon_id: str) -> str | None:
    from pidora.library.catalog import default_paths
    from pidora.library.hmi_svg import preview_svg
    e = catalog().get(icon_id)
    if e is None:
        return None
    p = default_paths()[0] / e.path
    return preview_svg(str(p)) if p.exists() else None
