"""Screen editing: operations (shared by the designer and the AI), versions / undo, previews."""
from __future__ import annotations

import copy
import re

from pidora.core.models.screen import Screen, ScreenObject, TextLabel
from studio import db

MAX_VERSIONS = 60


def get(screen_id: str) -> dict | None:
    return db.col("screens").find_one({"_id": screen_id})


def model(doc: dict) -> Screen:
    return Screen.model_validate(doc["data"])


def save_version(screen_id: str, data: dict, note: str, source: str) -> int:
    scol = db.col("screens")
    doc = scol.find_one({"_id": screen_id}, {"version": 1})
    v = (doc or {}).get("version", 0) + 1
    scol.update_one({"_id": screen_id}, {"$set": {"data": data, "version": v, "name": data.get("name"),
                                                  "updated_at": db.now()}})
    vc = db.col("screen_versions")
    vc.insert_one({"_id": db.new_id(), "screen_id": screen_id, "version": v, "data": data, "note": note,
                   "source": source, "created_at": db.now()})
    old = list(vc.find({"screen_id": screen_id}, {"_id": 1}).sort("version", -1).skip(MAX_VERSIONS))
    if old:
        vc.delete_many({"_id": {"$in": [o["_id"] for o in old]}})
    return v


def undo(screen_id: str) -> tuple[int, str] | None:
    """Back to the version before the current one (saved as a new version, so undo is undoable)."""
    doc = get(screen_id)
    if not doc:
        return None
    prev = db.col("screen_versions").find_one({"screen_id": screen_id, "version": {"$lt": doc["version"]}},
                                              sort=[("version", -1)])
    if not prev:
        return None
    note = f"Undo: back to v{prev['version']} ({prev['note']})"
    return save_version(screen_id, prev["data"], note, "undo"), note


# ------------------------------------------------------------------------------------------ ops

OBJ_FIELDS = {"x", "y", "width", "height", "rotation", "label", "unit", "color", "icon", "description", "fit"}
TEXT_FIELDS = {"text", "x", "y", "size"}
SCREEN_FIELDS = {"pipe_color", "pipe_width", "background", "name"}
COLOR_NAMES = {
    "red": "#dc2626", "green": "#16a34a", "blue": "#2563eb", "yellow": "#eab308", "orange": "#f97316",
    "grey": "#9ca3af", "gray": "#9ca3af", "black": "#000000", "white": "#ffffff", "purple": "#9333ea",
    "cyan": "#06b6d4", "brown": "#92400e", "pink": "#ec4899", "dark blue": "#1e3a8a", "light grey": "#d9d9d9",
}


def _color(v):
    if v in (None, "", "default", "none", "reset"):
        return None
    v = str(v).strip().lower()
    if v in COLOR_NAMES:
        return COLOR_NAMES[v]
    if re.fullmatch(r"#?[0-9a-f]{6}|#?[0-9a-f]{3}", v):
        return v if v.startswith("#") else "#" + v
    return None


def _icon(v) -> str | None:
    """'MV_V' / 'movicon:MV_V' / 'lib:abc' / library id -> canonical 'movicon:KEY' or 'lib:ID'."""
    if not v:
        return None
    v = str(v).strip()
    if v.startswith(("movicon:", "lib:", "gen:")):
        return v
    from pidora.export.movscr import load_templates
    tpl = load_templates()
    for k in (v, v.upper(), f"{v.upper()}_H"):
        if k in tpl:
            return f"movicon:{k}"
    return f"lib:{v}"


def _icon_aspect(icon: str | None) -> float | None:
    """width / height of an SVG icon (library or AI drawn), from its viewBox."""
    from pidora.export import svgicon
    svg = svgicon.resolve(icon)
    if not svg:
        return None
    m = re.search(r"viewBox\s*=\s*[\"']\s*[-\d.]+[ ,]+[-\d.]+[ ,]+([\d.]+)[ ,]+([\d.]+)", svg)
    try:
        w, h = float(m.group(1)), float(m.group(2))
        return w / h if w > 0 and h > 0 else None
    except (AttributeError, ValueError):
        return None


def _fit_box_to_icon(o: ScreenObject) -> None:
    """Give an item that gets an SVG icon the icon's proportions (around the same centre), and a size an
    operator can see. From then on the icon follows the box, so taller / wider / bigger do what they say."""
    if o.kind != "equipment":
        return
    a = _icon_aspect(o.icon)
    if not a:
        return
    cx, cy = o.x + o.width / 2, o.y + o.height / 2
    side = max(o.width, o.height, 140.0)          # the longer side, at least 140 px
    w, h = (side, side / a) if a >= 1 else (side * a, side)
    o.width, o.height = round(w, 1), round(h, 1)
    o.x = round(min(max(cx - w / 2, 4), 1920 - w - 4), 1)          # stay on the screen, below the title
    o.y = round(min(max(cy - h / 2, 50), 1080 - h - 4), 1)
    o.fit = "fill"


def apply_ops(screen: Screen, ops: list[dict]) -> tuple[Screen, list[str]]:
    """Apply operations; returns the new screen and a plain-language line per change."""
    s = copy.deepcopy(screen)
    objs = {o.id: o for o in s.objects}
    texts = {t.id: t for t in s.texts}
    done: list[str] = []
    for op in ops or []:
        t = op.get("type")
        ids = [i for i in op.get("ids", []) if i]
        ch = dict(op.get("changes") or {})
        if t == "update":
            hit_o = [objs[i] for i in ids if i in objs]
            hit_t = [texts[i] for i in ids if i in texts]
            for o in hit_o:
                for k, v in ch.items():
                    if k == "dx":
                        o.x += float(v)
                    elif k == "dy":
                        o.y += float(v)
                    elif k == "scale":
                        f = float(v)
                        cx, cy = o.x + o.width / 2, o.y + o.height / 2
                        o.width, o.height = o.width * f, o.height * f
                        o.x, o.y = cx - o.width / 2, cy - o.height / 2
                    elif k == "color":
                        o.color = _color(v)
                    elif k == "icon":
                        o.icon = _icon(v)
                        _fit_box_to_icon(o)
                    elif k in OBJ_FIELDS:
                        setattr(o, k, float(v) if k in ("x", "y", "width", "height", "rotation") else (v or None))
            for tl in hit_t:
                for k, v in ch.items():
                    if k == "dx":
                        tl.x += float(v)
                    elif k == "dy":
                        tl.y += float(v)
                    elif k in TEXT_FIELDS:
                        setattr(tl, k, float(v) if k in ("x", "y", "size") else str(v))
            n = len(hit_o) + len(hit_t)
            if n:
                done.append(f"Updated {n} item{'s' if n > 1 else ''} ({', '.join(sorted(ch))})")
        elif t == "delete":
            gone = [i for i in ids if i in objs or i in texts]
            s.objects = [o for o in s.objects if o.id not in ids]
            s.texts = [x for x in s.texts if x.id not in ids]
            if gone:
                done.append(f"Removed {len(gone)} item{'s' if len(gone) > 1 else ''}")
        elif t == "add":
            spec = dict(op.get("object") or {})
            if spec.get("kind") == "text":
                tl = TextLabel(text=str(spec.get("label") or spec.get("text") or "Text"), x=float(spec.get("x", 100)),
                               y=float(spec.get("y", 100)), size=float(spec.get("size", 14)), kind="stream")
                s.texts.append(tl)
                done.append(f"Added text '{tl.text}'")
                continue
            kind = spec.get("kind") or "equipment"
            sid = (spec.get("symbol_id") or spec.get("type") or ("XV" if kind == "valve" else "TT" if kind == "display" else "VESSEL")).upper()
            w = float(spec.get("width") or (40 if kind == "valve" else 136 if kind == "display" else 70 if sid == "PUMP" else 120))
            h = float(spec.get("height") or (36 if kind == "valve" else 30 if kind == "display" else 60 if sid == "PUMP" else 160))
            o = ScreenObject(kind=kind, symbol_id=sid, x=float(spec.get("x", 200)), y=float(spec.get("y", 200)),
                             width=w, height=h, label=spec.get("label"), unit=spec.get("unit"),
                             rotation=float(spec.get("rotation", 0)), color=_color(spec.get("color")),
                             icon=_icon(spec.get("icon")), fit="fill" if kind == "equipment" else "contain")
            s.objects.append(o)
            objs[o.id] = o
            done.append(f"Added {kind} {o.label or sid}")
        elif t == "screen":
            for k, v in ch.items():
                if k == "pipe_color":
                    s.pipe_color = _color(v) or "#000000"
                elif k == "pipe_width":
                    s.pipe_width = max(1.0, min(16.0, float(v)))
                elif k == "background":
                    s.background = _color(v) or "#D9D9D9"
                elif k == "name":
                    s.name = str(v)
            if ch:
                done.append(f"Screen: {', '.join(f'{k} → {v}' for k, v in ch.items())}")
        elif t == "tidy_layout":         # clean up: value boxes to free space, nothing on pipes or names
            from pidora.layout.declutter import tidy_layout
            s, n = tidy_layout(s)
            objs = {o.id: o for o in s.objects}
            done.append(f"Cleaned up the layout ({n} items moved: valves spaced on their lines, value boxes to free space)")
        elif t == "routing":
            r = op.get("routing") or ch.get("routing")
            if r in ("clean", "drawing"):
                s.routing = r
                s.pipes = s.clean_pipes if r == "clean" else s.drawing_pipes
                done.append(f"Pipes: {'simplified routing' if r == 'clean' else 'as drawn on the P&ID'}")
    return s, done


def apply_and_save(screen_id: str, ops: list[dict], note: str, source: str) -> tuple[int, list[str]] | None:
    doc = get(screen_id)
    if not doc:
        return None
    new, done = apply_ops(model(doc), ops)
    if not done:
        return doc["version"], []
    v = save_version(screen_id, new.model_dump(mode="json"), note or "; ".join(done), source)
    return v, done


def compact(screen: Screen) -> str:
    """The screen as short lines for the AI: one object per line."""
    lines = [f"screen '{screen.name}' {screen.width}x{screen.height} background {screen.background} "
             f"pipes {screen.pipe_color} width {screen.pipe_width} routing {screen.routing}"]
    for o in screen.objects:
        extra = []
        if o.color:
            extra.append(f"color {o.color}")
        elif o.kind == "valve":
            extra.append("looks RED (closed-state colour, default)")
        elif o.kind == "display":
            extra.append("white value box (default)")
        elif o.symbol_id == "PUMP":
            extra.append("looks RED (stopped-state colour, default)")
        else:
            extra.append("grey (default)")
        if o.icon:
            extra.append(f"icon {o.icon}")
        if o.unit:
            extra.append(f"unit {o.unit}")
        if o.description:
            extra.append(f"service '{o.description}'")
        rot = " vertical" if abs(o.rotation or 0) % 180 == 90 else ""
        lines.append(f"{o.id} | {o.kind} {o.symbol_id}{rot} | {o.label or '-'} | x {o.x:.0f} y {o.y:.0f} "
                     f"w {o.width:.0f} h {o.height:.0f}" + (" | " + ", ".join(extra) if extra else ""))
    for t in screen.texts:
        lines.append(f"{t.id} | text ({t.kind}) | '{t.text}' | x {t.x:.0f} y {t.y:.0f} size {t.size:.0f}")
    return "\n".join(lines)
