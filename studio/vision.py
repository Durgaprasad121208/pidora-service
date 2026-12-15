"""AI drawing and seeing: SVG icons from a prompt, and HMI screens from a screenshot (OpenAI)."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from pidora.core.models.screen import Pipe, Screen, ScreenObject, TagBinding, TextLabel
from pidora.export import svgicon
from studio import db, icons, llm
from studio.settings import settings

# ---------------------------------------------------------------- chat images

MAX_IMAGE_BYTES = 8 * 1024 * 1024
import threading as _threading

PDF_LOCK = _threading.Lock()     # pdfium must not render from two threads at once


def image_dir() -> Path:
    p = settings().storage / "chat_images"
    p.mkdir(parents=True, exist_ok=True)
    return p


def store_images(data_urls: list[str]) -> list[str]:
    """Save pasted / attached screenshots (data URLs); returns their file names."""
    names = []
    for u in data_urls[:3]:
        pm = re.match(r"data:application/pdf;base64,(.+)$", u or "", re.S)
        if pm:                       # a P&ID as PDF: the first page as an image
            names.append(_pdf_page_png(base64.b64decode(pm.group(1))))
            continue
        m = re.match(r"data:image/(png|jpe?g|webp|gif);base64,(.+)$", u or "", re.S)
        if not m:
            raise ValueError("Attach images (PNG, JPG, WEBP, GIF) or a PDF")
        raw = base64.b64decode(m.group(2))
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("Image too large (max 8 MB)")
        ext = "jpg" if m.group(1).startswith("jp") else m.group(1)
        name = f"{db.new_id()}.{ext}"
        (image_dir() / name).write_bytes(raw)
        names.append(name)
    return names


def _pdf_page_png(raw: bytes) -> str:
    import io

    import pypdfium2 as pdfium
    if len(raw) > 40 * 1024 * 1024:
        raise ValueError("PDF too large (max 40 MB)")
    with PDF_LOCK:
        doc = pdfium.PdfDocument(raw)
        page = doc[0]
        w, h = page.get_size()
        img = page.render(scale=min(4.0, 2400 / max(w, h))).to_pil().convert("RGB")
        doc.close()
    buf = io.BytesIO()
    img.save(buf, "PNG")
    name = f"{db.new_id()}.png"
    (image_dir() / name).write_bytes(buf.getvalue())
    return name


def image_url(name: str) -> str:
    """data URL of a stored chat image, for the model."""
    p = image_dir() / Path(name).name
    ext = p.suffix.lstrip(".").replace("jpg", "jpeg")
    return f"data:image/{ext};base64," + base64.b64encode(p.read_bytes()).decode()


def _client():
    from openai import OpenAI
    return OpenAI(api_key=settings().openai_api_key)


def _json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"\{[\s\S]*\}", text)
    return json.loads(m.group(0) if m else text)


# ---------------------------------------------------------------- icons from a prompt

ICON_RULES = """You draw industrial HMI icons (Siemens WinCC / Movicon style) as SVG for process plants
(pharma / chemical): vessels, reactors with agitators, tanks, pumps, valves, heat exchangers, columns,
filters, motors, instruments.

Rules for every SVG:
- <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 W H"> with W and H between 60 and 200; the object
  fills the viewBox (small margin), transparent background.
- Only these elements: g, rect, circle, ellipse, line, polyline, polygon, path, defs, linearGradient, stop.
  No text, no images, no filters, no masks, no clipPath, no CSS classes, no <style>.
- HMI look: clean, technical, slightly 3-D: metallic grey shells with a horizontal linearGradient
  (dark edges, light middle, e.g. #6b7280 -> #e5e7eb -> #6b7280), dark outlines (#1f2937, stroke-width 1.5-2.5),
  flat colours for state parts. Valves: two triangles meeting at the centre (bowtie) on a horizontal pipe axis,
  actuator on top where it applies. Pumps: circle casing with outlet. Vessels: dished heads.
- Keep it simple: 5 to 40 shapes. Correct proportions of the real equipment.
"""


def generate_icons(description: str, kind: str = "", n: int = 3, images: list[str] | None = None) -> list[dict]:
    """n different SVG icons for the description. Returns [{id, label, source, preview}] (saved as 'gen:<id>').
    Raises with the reason when no usable icon came back."""
    text = (f"Draw {n} different icon variants for: {description}" + (f" (object type: {kind})" if kind else "") +
            ". Make the variants clearly different (shape details / proportions). "
            'Return JSON only: {"icons": [{"name": "short name", "svg": "<svg ...>...</svg>"}]}')
    parts: list[tuple[str, str]] = [("text", text)]
    if images:
        parts[0] = ("text", text + " The attached image shows the equipment to draw (a P&ID / CAD symbol, a photo or "
                    "an HMI icon): draw THAT equipment with its real shape, parts and proportions as an HMI icon.")
        parts += [("image", image_url(n_)) for n_ in images]
    raw = llm.complete_json(ICON_RULES, parts, max_tokens=16000)
    try:
        data = _json(raw)
    except Exception:
        raise RuntimeError(f"the model's answer was not valid JSON ({raw[:120]!r}…)")
    items = data.get("icons") or ([data] if data.get("svg") else [])
    out, why = [], []
    for ic in items[:n]:
        try:
            svg = svgicon.sanitize(ic.get("svg", "") if isinstance(ic, dict) else str(ic))
        except Exception as e:
            why.append(str(e))
            continue
        name = (ic.get("name") if isinstance(ic, dict) else "") or description
        gid = icons.save_generated(name, description, svg, kind)
        out.append({"id": f"gen:{gid}", "label": name[:40], "source": "AI generated",
                    "preview": f"/api/icons/gen/{gid}.svg"})
    if not out:
        raise RuntimeError("no usable SVG came back" + (f" ({'; '.join(why[:2])})" if why else
                                                           f" (answer: {raw[:120]!r})"))
    return out


# ---------------------------------------------------------------- screens from a screenshot

SCREEN_RULES = """You are a senior HMI engineer. The image is EITHER a screenshot of a process-plant HMI screen
(WinCC / Movicon / any SCADA) - then describe it so it can be rebuilt exactly - OR a P&ID drawing - then DESIGN
the operator screen for it, the way an experienced WinCC / Movicon engineer would:
  * keep the P&ID's topology and rough arrangement (left/right/top/bottom of each item stays the same),
  * main vessel / reactor big in the lower middle, utility supply headers (with their on/off valves) top-left,
    returns top-right, product lines and drains bottom, columns / condensers / receivers in their P&ID order,
  * every on/off valve (XV), control valve (CV/PCV/TCV...) and hand valve that is operated, every transmitter
    with a value field next to its tag (TT, PT, LT, FT, AT ...), pumps, stream names at line ends,
  * skip the title block, legend, notes, line numbers and the drawing frame,
  * clean orthogonal pipes connecting everything as on the P&ID.
Coordinates: a 1920 x 1080 canvas (x right, y down); for a screenshot map the whole image onto it.

Return JSON only:
{
 "name": "screen title (main equipment tag if visible)",
 "background": "#rrggbb", "pipe_color": "#rrggbb", "pipe_width": 2-8,
 "objects": [
   {"kind": "equipment", "type": "REACTOR|VESSEL|RECEIVER|TANK|COLUMN|HEAT_EXCHANGER|PUMP|FILTER_DRYER|REFLUX_DRUM",
    "label": "tag as written", "x": left, "y": top, "width": w, "height": h, "color": "#rrggbb or null"},
   {"kind": "valve", "type": "XV|CV|MV|PSV", "label": "XV01", "x": centre_x, "y": centre_y,
    "orientation": "horizontal|vertical", "color": "#rrggbb of its body or null"},
   {"kind": "display", "type": "TT|PT|LT|FT|AT|MFT|RM|GT|...", "label": "TT01", "x": left, "y": top,
    "unit": "°C|bar|%|kg/h|... or null"}
 ],
 "pipes": [{"points": [[x, y], [x, y], ...]}],
 "texts": [{"text": "Steam", "x": left, "y": baseline, "size": 12-20}]
}
Rules:
- Include EVERY valve, every piece of equipment and every value field/instrument you can see, with its tag.
  A value field (white box with a number) belongs to the instrument tag next to it.
- Valve x/y is the centre of the valve body (the bowtie). Vertical = the pipe through it runs up/down.
- Pipes: orthogonal polylines (only horizontal and vertical steps) along the lines in the image, from
  pipe end to pipe end; connect valves, equipment and stream labels as in the image.
- texts: stream names (Steam, Drain, N2, Vacuum ...), titles and notes; not the tags of valves /
  instruments / equipment (those are in objects).
- Be precise with positions: the rebuilt screen must look like the screenshot.
"""

VALVE_TYPES = {"XV", "CV", "MV", "PSV", "HV", "SOV", "BV"}
UNITS = {"TT": "°C", "TI": "°C", "PT": "bar", "PI": "bar", "LT": "%", "FT": "kg/h", "MFT": "kg/h", "RM": "LPH"}


def screen_from_image(image_names: list[str], name_hint: str = "", notes: str = "") -> Screen:
    st = settings()
    parts: list[tuple[str, str]] = [("text", "Describe this HMI screen as JSON." +
                                     (f" Screen name: {name_hint}." if name_hint else "") +
                                     (f" Notes: {notes}" if notes else ""))]
    parts += [("image", image_url(n)) for n in image_names]
    raw = llm.complete_json(SCREEN_RULES, parts, max_tokens=32000)
    try:
        data = _json(raw)
    except Exception:
        raise RuntimeError(f"the model's answer was not valid JSON ({raw[:120]!r}…)")
    if not data.get("objects"):
        raise RuntimeError("no equipment, valves or values were recognised in the image")
    return build_screen(data, name_hint)


def _num(v, d=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _hex(v) -> str | None:
    return v if isinstance(v, str) and re.match(r"^#[0-9a-fA-F]{6}$", v) else None


def build_screen(data: dict, name_hint: str = "") -> Screen:
    W, H = 1920, 1080
    cl = lambda v, hi: max(0.0, min(hi, v))  # noqa: E731
    objs: list[ScreenObject] = []
    for o in data.get("objects") or []:
        kind = (o.get("kind") or "").lower()
        typ = str(o.get("type") or "").upper().strip() or ("XV" if kind == "valve" else "VESSEL")
        label = (o.get("label") or "").strip() or None
        x, y = cl(_num(o.get("x")), W), cl(_num(o.get("y")), H)
        if kind == "valve":
            vert = str(o.get("orientation", "")).lower().startswith("v")
            objs.append(ScreenObject(kind="valve", symbol_id=typ if typ in VALVE_TYPES else "XV",
                                     x=x - 15, y=y - 13.5, width=30, height=27, rotation=90 if vert else 0,
                                     label=label, color=_hex(o.get("color")) if _hex(o.get("color")) not in
                                     ("#ff0000", "#dc2626", "#e00000") else None))
        elif kind == "display":
            unit = o.get("unit") or UNITS.get(typ, "")
            objs.append(ScreenObject(kind="display", symbol_id=typ, x=x, y=y, width=190 if unit else 140,
                                     height=30, label=label, unit=unit or None,
                                     bindings=[TagBinding(tag=re.sub(r"\W+", "_", label or typ) + "_PV")]))
        else:
            w_, h_ = max(30.0, _num(o.get("width"), 120)), max(30.0, _num(o.get("height"), 160))
            objs.append(ScreenObject(kind="equipment", symbol_id=typ, x=x, y=y, width=min(w_, W - x),
                                     height=min(h_, H - y), label=label, fit="fill" if typ not in ("PUMP",) else "contain",
                                     color=_hex(o.get("color")) if typ == "PUMP" else None))
    pipes: list[Pipe] = []
    for p in data.get("pipes") or []:
        pts = [(cl(_num(a), W), cl(_num(b), H)) for a, b in (p.get("points") or []) if True]
        if len(pts) >= 2:
            pipes.append(Pipe(points=pts))
    texts = [TextLabel(text=str(t.get("text", ""))[:60], x=cl(_num(t.get("x")), W), y=cl(_num(t.get("y")), H),
                       size=max(10, min(28, _num(t.get("size"), 12))), kind="stream")
             for t in data.get("texts") or [] if str(t.get("text", "")).strip()]
    name = (data.get("name") or name_hint or "Screen from screenshot").strip()[:60]
    texts.insert(0, TextLabel(text=name, x=40, y=34, size=20, kind="title"))
    return Screen(name=name, background=_hex(data.get("background")) or "#D9D9D9",
                  pipe_color=_hex(data.get("pipe_color")) or "#000000",
                  pipe_width=max(1, min(16, _num(data.get("pipe_width"), 4))),
                  objects=objs, pipes=pipes, clean_pipes=pipes, drawing_pipes=pipes, routing="clean", texts=texts)


def save_new_screen(drawing_id: str, project_id: str, screen: Screen, note: str) -> str:
    from studio.screens import save_version
    scol = db.col("screens")
    last = scol.find_one({"drawing_id": drawing_id}, sort=[("index", -1)])
    sid = db.new_id()
    data = screen.model_dump(mode="json")
    scol.insert_one({"_id": sid, "project_id": project_id, "drawing_id": drawing_id,
                     "index": (last or {}).get("index", -1) + 1, "name": screen.name, "version": 0, "data": data,
                     "created_at": db.now(), "updated_at": db.now()})
    save_version(sid, data, note, "ai")
    return sid
