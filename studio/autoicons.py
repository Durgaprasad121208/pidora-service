"""AI icons from the P&ID: for equipment the icon library does not show well (columns, condensers, filter
dryers ...), cut the symbol out of the P&ID and let the AI draw HMI icons of exactly that equipment.

One icon per equipment TYPE (same tag code = same icon: SR/HE-01 and SR/HE-02 share one), applied on every
screen of the drawing and remembered for the project, so the next P&ID reuses it without new AI calls.
"""
from __future__ import annotations

import io
import re
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from studio import db, processing, screens, vision

# equipment whose library icon is far from how plants draw it on their HMI
AI_TYPES = {"DISTILLATION_COLUMN", "COLUMN", "HEAT_EXCHANGER", "CONDENSER", "REBOILER", "FILTER_DRYER", "ANFD",
            "DRYER", "FILTER", "NUTSCHE_FILTER", "CENTRIFUGE", "SCRUBBER", "EJECTOR", "COOLER"}
AI_CODES = re.compile(r"(^|/)(HE|DC|CL|COL|COND|ANFD|NF|FD|CF|SCR|EJ)\b", re.I)

NAMES = {"DISTILLATION_COLUMN": "packed distillation column", "COLUMN": "packed column",
         "HEAT_EXCHANGER": "horizontal shell-and-tube heat exchanger / condenser with flanged heads",
         "CONDENSER": "shell-and-tube condenser", "FILTER_DRYER": "agitated nutsche filter dryer (ANFD)",
         "REFLUX_DRUM": "reflux drum", "RECEIVER": "receiver vessel", "REACTOR": "jacketed reactor with agitator",
         "PUMP": "centrifugal pump", "VESSEL": "vessel", "TANK": "storage tank", "KETTLE": "jacketed kettle"}

_running: set[str] = set()
_lock = threading.Lock()
_apply_lock = threading.Lock()          # screens are read-modify-written: one type at a time


def tag_of(label: str | None) -> str:
    """'SR/REC-02  2.0 KL' -> 'SR/REC-02' (drop capacity / notes after the tag)."""
    t = re.split(r"\s{2,}|\s+\d+(?:\.\d+)?\s*(?:KL|L|M3|CAP)\b|\s+CAP", (label or "").upper().strip())[0]
    return t.strip()


def type_code(label: str | None) -> str:
    """'SR/HE-01' -> 'SR/HE', 'SRS/DC-01' -> 'SRS/DC', 'L/SSR-002' -> 'L/SSR'."""
    t = tag_of(label)
    t = re.sub(r"[\s-]*\d+[A-Z]?$", "", t)
    return re.sub(r"[\s-]+$", "", t) or (label or "?")


def has_icon(symbol_id: str | None, shape: str | None = None) -> bool:
    """Does PIDORA have a proper drawing for this equipment (Movicon template or its own built-in)?"""
    from pidora.export import movscr, svgicon
    return (symbol_id or "").upper() in movscr.EQUIP_KEYS or bool(svgicon.builtin_key(symbol_id, shape))


def _groups(drawing: dict, include_all: bool, only_missing: bool = False) -> list[dict]:
    """Equipment of the drawing grouped by type code, with the P&ID symbol to draw from."""
    rep = processing.load_extraction(drawing) or {}
    syms = {s["tag_id"].upper(): s for s in (rep.get("document") or {}).get("symbols", []) if s.get("tag_id")}
    groups: dict[str, dict] = {}
    for sd in db.col("screens").find({"drawing_id": drawing["_id"]}):
        for o in sd["data"].get("objects", []):
            if o.get("kind") != "equipment" or not o.get("label"):
                continue
            code = type_code(o["label"])
            g = groups.setdefault(code, {"code": code, "symbol_id": o["symbol_id"], "labels": [], "sym": None,
                                         "shape": o.get("shape"), "has_icon": bool(o.get("icon"))})
            if tag_of(o["label"]) not in g["labels"]:
                g["labels"].append(tag_of(o["label"]))
            s = syms.get(tag_of(o["label"])) or syms.get(o["label"].upper())
            if s and (g["sym"] is None or s["bbox"]["w"] * s["bbox"]["h"] > g["sym"]["bbox"]["w"] * g["sym"]["bbox"]["h"]):
                g["sym"] = s
    out = []
    for g in groups.values():
        if only_missing:                # automatic run: only equipment PIDORA cannot draw itself
            wanted = not g["has_icon"] and not has_icon(g["symbol_id"], g["shape"])
        else:
            wanted = include_all or g["symbol_id"] in AI_TYPES or bool(AI_CODES.search(g["code"]))
        if wanted and g["sym"] is not None:
            out.append(g)
    return sorted(out, key=lambda g: g["code"])


def _crop(drawing: dict, sym: dict) -> str:
    """The symbol's area of the P&ID page as a PNG in the chat-image store; returns its name."""
    import pypdfium2 as pdfium
    b = sym["bbox"]
    pad = max(0.45 * max(b["w"], b["h"]), 28)
    x0, y0, x1, y1 = b["x"] - pad, b["y"] - pad, b["x"] + b["w"] + pad, b["y"] + b["h"] + pad
    with vision.PDF_LOCK:
        pdf = pdfium.PdfDocument(drawing["pdf_path"])
        try:
            page = pdf[int(sym.get("page", 0))]
            scale = max(2.0, min(8.0, 900 / max(x1 - x0, y1 - y0)))
            img = page.render(scale=scale).to_pil().convert("RGB")
        finally:
            pdf.close()
    box = (max(0, int(x0 * scale)), max(0, int(y0 * scale)), min(img.width, int(x1 * scale)), min(img.height, int(y1 * scale)))
    buf = io.BytesIO()
    img.crop(box).save(buf, "PNG")
    name = f"{db.new_id()}.png"
    (vision.image_dir() / name).write_bytes(buf.getvalue())
    return name


def _apply(drawing_id: str, code: str, icon: str) -> int:
    """Put the icon on every item of this type on all screens of the drawing. Returns how many."""
    n = 0
    with _apply_lock:
        return _apply_locked(drawing_id, code, icon)


def _apply_locked(drawing_id: str, code: str, icon: str) -> int:
    n = 0
    for sd in db.col("screens").find({"drawing_id": drawing_id}):
        ids = [o["id"] for o in sd["data"].get("objects", [])
               if o.get("kind") == "equipment" and o.get("label") and type_code(o["label"]) == code]
        if ids:
            screens.apply_and_save(sd["_id"], [{"type": "update", "ids": ids, "changes": {"icon": icon}}],
                                   f"AI icon from the P&ID for {code}", "ai")
            n += len(ids)
    return n


def _set(drawing_id: str, **fields) -> None:
    db.col("drawings").update_one({"_id": drawing_id}, {"$set": {f"auto_icons.{k}": v for k, v in fields.items()}})


def start(drawing_id: str, include_all: bool = False, redraw: bool = False, only_missing: bool = False) -> dict:
    d = db.col("drawings").find_one({"_id": drawing_id})
    if not d:
        raise KeyError("drawing")
    if only_missing and not _groups(d, False, True):
        return status(drawing_id)          # every equipment already has a drawing: no AI call
    with _lock:
        if drawing_id in _running:
            return status(drawing_id)
        _running.add(drawing_id)
    groups = _groups(d, include_all, only_missing)
    state = {"status": "running", "error": None,
             "groups": [{"code": g["code"], "symbol_id": g["symbol_id"], "labels": g["labels"], "crop": None,
                         "options": [], "chosen": None, "state": "waiting", "error": None} for g in groups]}
    db.col("drawings").update_one({"_id": drawing_id}, {"$set": {"auto_icons": state}})
    threading.Thread(target=_run, args=(d, groups, redraw), daemon=True).start()
    return state


def _run(d: dict, groups: list[dict], redraw: bool) -> None:
    did, pid = d["_id"], d["project_id"]
    try:
        def one(i: int, g: dict) -> None:
            key = f"groups.{i}"
            try:
                known = db.col("project_icons").find_one({"project_id": pid, "code": g["code"]})
                if known and not redraw:                  # drawn before for this project: reuse
                    _set(did, **{f"{key}.options": known["options"], f"{key}.chosen": known["chosen"],
                                 f"{key}.crop": known.get("crop"), f"{key}.state": "reused"})
                    _apply(did, g["code"], known["chosen"])
                    return
                if i not in crops:
                    return                                # cut-out failed (already marked)
                crop = crops[i]
                _set(did, **{f"{key}.state": "drawing"})
                what = NAMES.get(g["symbol_id"], g["symbol_id"].replace("_", " ").lower())
                desc = (f"{what}, tag {g['labels'][0]}, exactly as the equipment drawn in the middle of the attached "
                        f"P&ID cut-out (ignore the pipes, valves, instruments and text around it)")
                opts = vision.generate_icons(desc, g["symbol_id"], 3, [crop])
                chosen = opts[0]["id"]
                _set(did, **{f"{key}.options": opts, f"{key}.chosen": chosen, f"{key}.state": "done"})
                _apply(did, g["code"], chosen)
                db.col("project_icons").update_one(
                    {"project_id": pid, "code": g["code"]},
                    {"$set": {"options": opts, "chosen": chosen, "crop": crop, "symbol_id": g["symbol_id"],
                              "updated_at": db.now()}}, upsert=True)
            except Exception as e:
                traceback.print_exc()
                _set(did, **{f"{key}.state": "failed", f"{key}.error": str(e)[:300]})

        crops: dict[int, str] = {}
        for i, g in enumerate(groups):          # cut the symbols out first (pdfium: one at a time)
            known = db.col("project_icons").find_one({"project_id": pid, "code": g["code"]})
            if known and not redraw:
                continue
            try:
                _set(did, **{f"groups.{i}.state": "cropping"})
                crops[i] = _crop(d, g["sym"])
                _set(did, **{f"groups.{i}.crop": crops[i]})
            except Exception as e:
                _set(did, **{f"groups.{i}.state": "failed", f"groups.{i}.error": f"could not read the P&ID: {e}"[:300]})
        with ThreadPoolExecutor(max_workers=3) as ex:
            list(ex.map(lambda a: one(*a), enumerate(groups)))
        _set(did, status="done")
    except Exception as e:
        traceback.print_exc()
        _set(did, status="failed", error=str(e)[:300])
    finally:
        with _lock:
            _running.discard(did)


def status(drawing_id: str) -> dict:
    d = db.col("drawings").find_one({"_id": drawing_id}, {"auto_icons": 1}) or {}
    st = d.get("auto_icons") or {"status": "idle", "groups": []}
    if st.get("status") == "running" and drawing_id not in _running:
        st["status"] = "done"                      # the backend was restarted while drawing
    return st


def choose(drawing_id: str, code: str, icon: str) -> int:
    """Switch the icon of one equipment type (on every screen, and for the project)."""
    d = db.col("drawings").find_one({"_id": drawing_id}) or {}
    st = d.get("auto_icons") or {}
    for i, g in enumerate(st.get("groups", [])):
        if g["code"] == code:
            _set(drawing_id, **{f"groups.{i}.chosen": icon})
    db.col("project_icons").update_one({"project_id": d.get("project_id"), "code": code},
                                       {"$set": {"chosen": icon, "updated_at": db.now()}})
    return _apply(drawing_id, code, icon)
