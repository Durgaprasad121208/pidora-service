"""Drawing processing: read the P&ID, check it against the MIL, generate the screens."""
from __future__ import annotations

import json
import logging
import traceback
from collections import Counter
from pathlib import Path

from studio import db
from studio.mil import cross_check, norm, parse_mil
from studio.settings import settings

log = logging.getLogger("studio.processing")

VALVES = {"XV", "CV", "MV", "HV", "SOV", "BV", "KV", "UV", "PCV", "TCV", "LCV", "FCV", "MOV", "NRV", "PSV", "PRV"}


def drawing_dir(project_id: str, drawing_id: str) -> Path:
    d = settings().storage / "projects" / project_id / drawing_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def extraction_path(drawing: dict) -> Path:
    return drawing_dir(drawing["project_id"], drawing["_id"]) / "extraction.json"


def load_extraction(drawing: dict) -> dict | None:
    p = extraction_path(drawing)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _summary(report: dict) -> dict:
    doc = report["document"]
    tags = doc.get("tags", [])
    funcs = Counter(t.get("function") for t in tags)
    return {
        "pages": len(doc.get("pages", [])),
        "equipment": len(doc.get("symbols", [])),
        "valves": sum(v for f, v in funcs.items() if f in VALVES),
        "instruments": sum(v for f, v in funcs.items() if f not in VALVES),
        "streams": sum(1 for a in doc.get("annotations", []) if a.get("kind") == "stream"),
        "by_function": dict(sorted(funcs.items(), key=lambda kv: -kv[1])),
        "legend": [c for c in report.get("legend_checks", [])],
        "title_block": report.get("title_block", {}),
    }


def _apply_mil(screens, check: dict) -> None:
    """Units / descriptions from the MIL onto the screen objects."""
    info = check.get("by_key", {})
    for s in screens:
        for o in s.objects:
            k = norm(o.label or "")
            r = info.get(k)
            if not r:
                continue
            if r.get("location") and not o.description:
                o.description = r["location"]
            if o.kind == "display" and r.get("units") and not o.unit:
                o.unit = r["units"]


def process_drawing(drawing_id: str) -> None:
    """Runs in the background after upload (can take minutes with OCR)."""
    from pidora.extraction.pipeline import extract
    from pidora.layout.builder import build_screens

    drawings = db.col("drawings")
    d = drawings.find_one({"_id": drawing_id})
    if d is None:
        return
    try:
        drawings.update_one({"_id": drawing_id}, {"$set": {"status": "processing", "step": "Reading the P&ID", "error": None}})
        report = extract(d["pdf_path"], ocr=True).model_dump(mode="json")
        extraction_path(d).write_text(json.dumps(report), encoding="utf-8")
        summary = _summary(report)
        mil_check = None
        if d.get("mil_path"):
            drawings.update_one({"_id": drawing_id}, {"$set": {"step": "Checking against the MIL"}})
            try:
                mil = parse_mil(d["mil_path"])
                doc = report["document"]
                mil_check = cross_check(mil, [t["text"] for t in doc.get("tags", [])],
                                        [s.get("tag_id") or "" for s in doc.get("symbols", [])])
            except Exception as e:      # a bad MIL never stops the drawing
                mil_check = {"error": str(e)}
        drawings.update_one({"_id": drawing_id}, {"$set": {"step": "Designing the screens"}})
        screens = build_screens(report)
        if mil_check and "by_key" in mil_check:
            _apply_mil(screens, mil_check)
        save_generated_screens(d, screens)
        drawings.update_one({"_id": drawing_id}, {"$set": {
            "status": "ready", "step": None, "summary": summary, "mil_check": mil_check,
            "screen_count": len(screens), "updated_at": db.now()}})
        try:        # equipment with no icon in the library / built-ins: the AI draws it from the P&ID
            from studio import autoicons
            from studio.settings import settings
            if settings().openai_api_key:
                autoicons.start(drawing_id, only_missing=True)
        except Exception:
            log.warning("automatic AI icons not started: %s", traceback.format_exc())
    except Exception as e:
        log.error("processing failed: %s", traceback.format_exc())
        drawings.update_one({"_id": drawing_id}, {"$set": {"status": "failed", "step": None, "error": str(e)}})


def save_generated_screens(d: dict, screens) -> None:
    from studio.screens import save_version
    scol = db.col("screens")
    old = list(scol.find({"drawing_id": d["_id"]}, {"_id": 1}))
    if old:
        ids = [o["_id"] for o in old]
        scol.delete_many({"_id": {"$in": ids}})
        db.col("screen_versions").delete_many({"screen_id": {"$in": ids}})
        db.col("chats").delete_many({"screen_id": {"$in": ids}})
    for i, s in enumerate(screens):
        sid = db.new_id()
        data = s.model_dump(mode="json")
        scol.insert_one({"_id": sid, "project_id": d["project_id"], "drawing_id": d["_id"], "index": i,
                         "name": s.name, "version": 0, "data": data, "created_at": db.now(), "updated_at": db.now()})
        save_version(sid, data, "Generated from the P&ID", "generate")
