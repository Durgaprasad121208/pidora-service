"""PIDORA Studio API.

  /api/projects                         projects (MongoDB)
  /api/projects/{pid}/drawings          upload a P&ID (+ optional MIL) -> processed in the background
  /api/drawings/{did}                   status, what was found, MIL check, page images
  /api/drawings/{did}/screens           generated screens
  /api/screens/{sid}                    screen data; PUT to save; /ops to change; /undo; /versions
  /api/screens/{sid}/preview.svg        the screen exactly as the export draws it (movicon | wincc)
  /api/screens/{sid}/chat               AI design assistant (streamed NDJSON)
  /api/drawings/{did}/export/{platform} WinCC / Movicon package (zip)
  /api/icons/...                        Movicon symbols, SVG library, import symbols from a .movscr
  /api/movscr/render                    show any Movicon .movscr as it looks
"""
from __future__ import annotations

import io
import re
import shutil
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from studio import ai, auth, db, icons, llm, processing, screens
from studio.settings import settings

MAX_PDF = 80 * 1024 * 1024


@asynccontextmanager
async def lifespan(_app):
    icons.init()
    db.col("users").create_index("username", unique=True)
    auth.bootstrap_admin()
    yield


app = FastAPI(title="PIDORA Studio", version="2.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings().cors_origins.split(",")],
                   allow_methods=["*"], allow_headers=["*"])


# ------------------------------------------------------------------------------------ login / users

PUBLIC = {"/api/health", "/api/auth/login"}
# PLC logic (control philosophy -> ladder / SCL / ST, PLC package, logic AI): switched off - built separately.
# The code stays; PLC_LOGIC_ENABLED=true in backend/.env turns it back on.
PLC_LOGIC_PATHS = re.compile(r"^/api/drawings/[^/]+/engineering/(control-philosophy|ladder|plc\.zip|code/|ai$)")


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Every /api call needs a valid login token (Authorization: Bearer ... or the pidora_token cookie)."""
    path = request.url.path
    if not settings().plc_logic_enabled and PLC_LOGIC_PATHS.match(path):
        return JSONResponse({"detail": "The PLC logic feature is switched off in PIDORA Studio"}, status_code=404)
    if request.method == "OPTIONS" or not path.startswith("/api/") or path in PUBLIC:
        return await call_next(request)
    h = request.headers.get("authorization", "")
    token = h[7:] if h.lower().startswith("bearer ") else request.cookies.get("pidora_token", "")
    user = auth.read_token(token) if token else None
    if not user:
        return JSONResponse({"detail": "Not logged in"}, status_code=401)
    if user.get("must_change_password") and path not in ("/api/auth/me", "/api/auth/change-password"):
        return JSONResponse({"detail": "Set your own password first", "code": "password_change_required"}, status_code=403)
    if path.startswith("/api/users") and user["role"] != "admin":
        return JSONResponse({"detail": "Admin only"}, status_code=403)
    request.state.user = user
    return await call_next(request)


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def auth_login(body: LoginIn) -> dict:
    try:
        u = auth.login(body.username, body.password)
    except auth.Locked as e:
        raise HTTPException(429, str(e))
    if not u:
        raise HTTPException(401, "Wrong user name or password")
    return {"token": auth.make_token(u), "user": auth.public(u), "expires_in": auth.TOKEN_HOURS * 3600}


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict:
    return auth.public(request.state.user)


class PasswordIn(BaseModel):
    current: str
    new: str


@app.post("/api/auth/change-password")
def auth_change_password(request: Request, body: PasswordIn) -> dict:
    u = request.state.user
    if not auth.verify_password(body.current, u.get("password", "")):
        raise HTTPException(400, "The current password is wrong")
    try:
        auth.set_password(u["username"], body.new)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/auth/password-rules")
def auth_password_rules() -> dict:
    return {"rules": auth.PASSWORD_RULES}


class UserIn(BaseModel):
    username: str | None = None
    password: str | None = None
    name: str | None = None
    role: str | None = None
    active: bool | None = None
    reset_password: bool | None = None       # admin: generate a new temporary password (Pidora@123)


@app.get("/api/users")
def users_list(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100), search: str = "",
               role: str = "", sort: str = "username", order: str = "asc") -> dict:
    """Users, one page at a time: {items, total, page, page_size}. search matches user name or name."""
    q: dict = {}
    if search.strip():
        rx = {"$regex": re.escape(search.strip()), "$options": "i"}
        q["$or"] = [{"username": rx}, {"name": rx}]
    if role in auth.ROLES:
        q["role"] = role
    key = sort if sort in ("username", "name", "role", "created_at", "last_login") else "username"
    users = db.col("users")
    total = users.count_documents(q)
    cur = users.find(q).sort(key, -1 if order == "desc" else 1).skip((page - 1) * page_size).limit(page_size)
    return {"items": [auth.public(u) for u in cur], "total": total, "page": page, "page_size": page_size}


@app.post("/api/users")
def users_create(body: UserIn) -> dict:
    """New user with a generated temporary password (returned ONCE as temp_password)."""
    try:
        u, temp = auth.create_user(body.username or "", None, body.role or "engineer", body.name or "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**auth.public(u), "temp_password": temp}


@app.put("/api/users/{uid}")
def users_update(uid: str, body: UserIn, request: Request) -> dict:
    u = db.col("users").find_one({"_id": uid}) or _404("User")
    me = request.state.user
    if uid == me["_id"] and (body.role not in (None, "admin") or body.active is False):
        raise HTTPException(400, "You cannot remove your own admin role or disable yourself")
    sets: dict = {}
    if body.name is not None:
        sets["name"] = body.name.strip()
    if body.role is not None:
        if body.role not in auth.ROLES:
            raise HTTPException(400, f"Role must be one of: {', '.join(auth.ROLES)}")
        sets["role"] = body.role
    if body.active is not None:
        sets["active"] = body.active
    upd: dict = {"$set": sets} if sets else {}
    if body.active is False or body.role is not None:
        upd["$inc"] = {"token_version": 1}                  # sign the user out everywhere
    if upd:
        db.col("users").update_one({"_id": uid}, upd)
    temp = auth.set_password(u["username"], None) if body.reset_password else None
    out = auth.public(db.col("users").find_one({"_id": uid}) or u)
    return {**out, "temp_password": temp} if temp else out


@app.delete("/api/users/{uid}")
def users_delete(uid: str, request: Request) -> dict:
    if uid == request.state.user["_id"]:
        raise HTTPException(400, "You cannot delete yourself")
    if not db.col("users").delete_one({"_id": uid}).deleted_count:
        _404("User")
    return {"ok": True}


def _404(what: str):
    raise HTTPException(404, f"{what} not found")


# ------------------------------------------------------------------------------------ health

@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "mongo": db.ping(), "openai": bool(settings().openai_api_key),
            "model": llm.active(settings().openai_model), "pro_model": llm.active(settings().openai_pro_model), "icons": len(icons.catalog()),
            "movicon_symbols": len(icons.movicon_symbols())}


# ------------------------------------------------------------------------------------ projects

class ProjectIn(BaseModel):
    name: str
    client: str = ""
    description: str = ""
    platform: str = "movicon"          # movicon | wincc (default look of the screens)


@app.get("/api/projects")
def list_projects(page: int = Query(1, ge=1), page_size: int = Query(12, ge=1, le=100), search: str = "",
                  platform: str = "", sort: str = "updated_at", order: str = "desc") -> dict:
    """Projects, one page at a time: {items, total, page, page_size}. search matches name, client or description."""
    q: dict = {}
    if search.strip():
        rx = {"$regex": re.escape(search.strip()), "$options": "i"}
        q["$or"] = [{"name": rx}, {"client": rx}, {"description": rx}]
    if platform in ("movicon", "wincc"):
        q["platform"] = platform
    key = sort if sort in ("updated_at", "created_at", "name", "client") else "updated_at"
    projects = db.col("projects")
    total = projects.count_documents(q)
    cur = projects.find(q).sort(key, -1 if order == "desc" else 1).skip((page - 1) * page_size).limit(page_size)
    out = []
    for p in cur:                                     # counts only for the projects on this page
        p = db.out(p)
        p["drawings"] = db.col("drawings").count_documents({"project_id": p["id"]})
        p["screens"] = db.col("screens").count_documents({"project_id": p["id"]})
        out.append(p)
    return {"items": out, "total": total, "page": page, "page_size": page_size}


@app.post("/api/projects")
def create_project(body: ProjectIn) -> dict:
    if not body.name.strip():
        raise HTTPException(400, "Project name is required")
    doc = {"_id": db.new_id(), **body.model_dump(), "created_at": db.now(), "updated_at": db.now()}
    db.col("projects").insert_one(doc)
    return db.out(doc)


@app.get("/api/projects/{pid}")
def get_project(pid: str) -> dict:
    p = db.col("projects").find_one({"_id": pid}) or _404("Project")
    return db.out(p)


@app.patch("/api/projects/{pid}")
def update_project(pid: str, body: dict) -> dict:
    allowed = {k: v for k, v in body.items() if k in ("name", "client", "description", "platform")}
    db.col("projects").update_one({"_id": pid}, {"$set": {**allowed, "updated_at": db.now()}})
    return get_project(pid)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str) -> dict:
    sids = [s["_id"] for s in db.col("screens").find({"project_id": pid}, {"_id": 1})]
    db.col("screen_versions").delete_many({"screen_id": {"$in": sids}})
    db.col("chats").delete_many({"_id": {"$in": sids}})
    db.col("screens").delete_many({"project_id": pid})
    db.col("drawings").delete_many({"project_id": pid})
    db.col("projects").delete_one({"_id": pid})
    shutil.rmtree(settings().storage / "projects" / pid, ignore_errors=True)
    return {"ok": True}


# ------------------------------------------------------------------------------------ drawings

def _drawing_out(d: dict) -> dict:
    d = db.out(d)
    for k in ("pdf_path", "mil_path"):
        d.pop(k, None)
    return d


@app.post("/api/projects/{pid}/drawings")
async def upload_drawing(pid: str, background: BackgroundTasks, pdf: UploadFile = File(...),
                         mil: UploadFile | None = File(None), title: str = Form("")) -> dict:
    db.col("projects").find_one({"_id": pid}) or _404("Project")
    data = await pdf.read()
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "The P&ID must be a PDF file")
    if len(data) > MAX_PDF:
        raise HTTPException(413, "PDF larger than 80 MB")
    did = db.new_id()
    folder = processing.drawing_dir(pid, did)
    (folder / "source.pdf").write_bytes(data)
    doc = {"_id": did, "project_id": pid, "filename": pdf.filename, "title": title or re.sub(r"\.pdf$", "", pdf.filename or "", flags=re.I),
           "pdf_path": str(folder / "source.pdf"), "mil_path": None, "mil_filename": None,
           "status": "queued", "step": "Waiting", "created_at": db.now(), "updated_at": db.now()}
    if mil is not None and mil.filename:
        mdata = await mil.read()
        if mdata[:2] != b"PK":
            raise HTTPException(400, "The MIL must be an Excel file (.xlsx)")
        (folder / "mil.xlsx").write_bytes(mdata)
        doc["mil_path"], doc["mil_filename"] = str(folder / "mil.xlsx"), mil.filename
    db.col("drawings").insert_one(doc)
    db.col("projects").update_one({"_id": pid}, {"$set": {"updated_at": db.now()}})
    background.add_task(processing.process_drawing, did)
    return _drawing_out(doc)


@app.get("/api/projects/{pid}/drawings")
def list_drawings(pid: str) -> list[dict]:
    return [_drawing_out(d) for d in db.col("drawings").find({"project_id": pid}).sort("created_at", -1)]


@app.get("/api/drawings/{did}")
def get_drawing(did: str) -> dict:
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    return _drawing_out(d)


@app.get("/api/drawings/{did}/items")
def drawing_items(did: str) -> dict:
    """What PIDORA found on the P&ID: equipment, valves, instruments, streams (for the review page)."""
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    rep = processing.load_extraction(d)
    if rep is None:
        return {"equipment": [], "tags": [], "streams": []}
    doc = rep["document"]
    return {
        "equipment": [{"tag": s.get("tag_id") or "(no name)", "type": s.get("symbol_type"), "page": s["page"] + 1,
                       "bbox": s["bbox"], "review": s.get("needs_review", False)} for s in doc.get("symbols", [])],
        "tags": [{"tag": t["text"], "function": t.get("function"), "page": t["page"] + 1, "bbox": t["bbox"],
                  "valve": (t.get("function") or "") in processing.VALVES} for t in doc.get("tags", [])],
        "streams": [{"text": a["text"], "page": a["page"] + 1} for a in doc.get("annotations", []) if a.get("kind") == "stream"],
        "pages": [{"index": p["index"] + 1, "width": p["width"], "height": p["height"]} for p in doc.get("pages", [])],
    }


@app.get("/api/drawings/{did}/page/{n}.png")
def drawing_page(did: str, n: int, scale: float = Query(1.5, ge=0.5, le=4)) -> Response:
    import pypdfium2 as pdfium
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    from studio.vision import PDF_LOCK
    with PDF_LOCK:
        pdf = pdfium.PdfDocument(d["pdf_path"])
        try:
            if not 1 <= n <= len(pdf):
                _404("Page")
            img = pdf[n - 1].render(scale=scale).to_pil()
        finally:
            pdf.close()
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/drawings/{did}/pdf")
def drawing_pdf(did: str):
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    return FileResponse(d["pdf_path"], media_type="application/pdf", filename=d.get("filename") or "pid.pdf")


@app.post("/api/drawings/{did}/regenerate")
def regenerate(did: str, background: BackgroundTasks) -> dict:
    db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    db.col("drawings").update_one({"_id": did}, {"$set": {"status": "queued", "step": "Waiting"}})
    background.add_task(processing.process_drawing, did)
    return {"ok": True}


@app.delete("/api/drawings/{did}")
def delete_drawing(did: str) -> dict:
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    sids = [s["_id"] for s in db.col("screens").find({"drawing_id": did}, {"_id": 1})]
    db.col("screen_versions").delete_many({"screen_id": {"$in": sids}})
    db.col("chats").delete_many({"_id": {"$in": sids}})
    db.col("screens").delete_many({"drawing_id": did})
    db.col("drawings").delete_one({"_id": did})
    shutil.rmtree(processing.drawing_dir(d["project_id"], did), ignore_errors=True)
    return {"ok": True}


# ------------------------------------------------------------------------------------ screens

def _screen_out(s: dict, data: bool = True) -> dict:
    o = {"id": s["_id"], "project_id": s["project_id"], "drawing_id": s["drawing_id"], "index": s["index"],
         "name": s.get("name"), "version": s.get("version", 1), "updated_at": s.get("updated_at")}
    if data:
        o["data"] = s["data"]
    else:
        d = s["data"]
        o["counts"] = {"objects": len(d.get("objects", [])), "pipes": len(d.get("pipes", []))}
    return o


@app.get("/api/drawings/{did}/screens")
def list_screens(did: str) -> list[dict]:
    return [_screen_out(s, False) for s in db.col("screens").find({"drawing_id": did}).sort("index", 1)]


@app.get("/api/screens/{sid}")
def get_screen(sid: str) -> dict:
    return _screen_out(screens.get(sid) or _404("Screen"))


class SaveIn(BaseModel):
    data: dict
    note: str = "Edited in the designer"


@app.put("/api/screens/{sid}")
def save_screen(sid: str, body: SaveIn) -> dict:
    screens.get(sid) or _404("Screen")
    from pidora.core.models.screen import Screen
    data = Screen.model_validate(body.data).model_dump(mode="json")
    v = screens.save_version(sid, data, body.note, "user")
    return {"version": v}


class OpsIn(BaseModel):
    ops: list[dict]
    note: str = ""
    log_to_chat: bool = False


@app.post("/api/screens/{sid}/ops")
def screen_ops(sid: str, body: OpsIn) -> dict:
    res = screens.apply_and_save(sid, body.ops, body.note, "user")
    if res is None:
        _404("Screen")
    v, done = res
    if body.log_to_chat and done:
        ai.log_action(sid, body.note or "; ".join(done), v)
    return {"version": v, "done": done, "screen": get_screen(sid)}


@app.post("/api/screens/{sid}/undo")
def screen_undo(sid: str) -> dict:
    res = screens.undo(sid)
    if res is None:
        raise HTTPException(400, "Nothing to undo")
    return {"version": res[0], "note": res[1], "screen": get_screen(sid)}


@app.get("/api/screens/{sid}/versions")
def screen_versions(sid: str) -> list[dict]:
    return [{"version": v["version"], "note": v["note"], "source": v["source"], "at": v["created_at"]}
            for v in db.col("screen_versions").find({"screen_id": sid}, {"data": 0}).sort("version", -1).limit(30)]


@app.get("/api/screens/{sid}/preview.svg")
def screen_preview(sid: str, platform: str = "movicon") -> Response:
    """The screen drawn by the exporter itself: Movicon = the .movscr rendered, so the UI shows
    what Movicon will show."""
    s = screens.get(sid) or _404("Screen")
    sc = screens.model(s)
    if platform == "wincc":
        from pidora.export.common import IconSet, screen_svg
        from pidora.library.symbol_map import SymbolMap
        svg = screen_svg(sc, IconSet(SymbolMap(catalog=icons.catalog()), "wincc"))
    else:
        from pidora.export.movscr import build_movscr
        from pidora.export.movscr_preview import render_svg
        svg = render_svg(build_movscr(sc))
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.get("/api/screens/{sid}/export.movscr")
def screen_movscr(sid: str) -> Response:
    from pidora.export.movscr import build_movscr
    s = screens.get(sid) or _404("Screen")
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", s.get("name") or "screen")[:60]
    return Response(build_movscr(screens.model(s)).encode("latin-1", errors="replace"), media_type="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{name}.movscr"'})


@app.get("/api/drawings/{did}/export/{platform}")
def export_drawing(did: str, platform: str) -> Response:
    from pidora.export import movicon, wincc
    from pidora.library.symbol_map import SymbolMap
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    mod = {"wincc": wincc, "movicon": movicon}.get(platform) or _404("Platform")
    scs = [screens.model(s) for s in db.col("screens").find({"drawing_id": did}).sort("index", 1)]
    if not scs:
        raise HTTPException(400, "No screens yet")
    data = mod.build_package(scs, d.get("title") or d["_id"], SymbolMap(catalog=icons.catalog()))
    fname = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"PIDORA_{platform}_{d.get('title') or did}")[:80] + ".zip"
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ------------------------------------------------------------------------------------ AI

class ChatIn(BaseModel):
    message: str = ""
    platform: str = "movicon"
    images: list[str] = []          # pasted / attached screenshots as data URLs


@app.get("/api/chat-images/{name}")
def chat_image(name: str) -> FileResponse:
    from studio import vision
    p = vision.image_dir() / re.sub(r"[^A-Za-z0-9_.-]", "", name)
    if not p.is_file():
        _404("Image")
    return FileResponse(p, headers={"Cache-Control": "max-age=86400"})


@app.get("/api/screens/{sid}/chat")
def chat_history(sid: str) -> list[dict]:
    return ai.history(sid)


@app.post("/api/screens/{sid}/chat")
def chat(sid: str, body: ChatIn):
    screens.get(sid) or _404("Screen")
    names: list[str] = []
    if body.images:
        from studio import vision
        try:
            names = vision.store_images(body.images)
        except Exception as e:
            raise HTTPException(400, str(e))
    if not body.message.strip() and not names:
        raise HTTPException(400, "Empty message")
    return StreamingResponse(ai.run_chat(sid, body.message.strip(), body.platform, names), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- engineering: lists + control logic

def _drawing_or_404(did: str) -> dict:
    return db.col("drawings").find_one({"_id": did}) or _404("Drawing")


@app.get("/api/drawings/{did}/engineering")
def engineering(did: str) -> dict:
    from studio import engineering as E, plc
    _drawing_or_404(did)
    m = E.plant(did)
    lg = plc.logic_doc(did)
    return {"model": m, "io": E.io_list(m), "alarms": E.alarms(m), "hmi_tags": E.hmi_tags(m),
            "logic": {k: lg.get(k, []) for k in ("loops", "interlocks", "sequences")},
            "procedure": lg.get("procedure", ""),
            "cp": lg.get("cp"), "setpoints": lg.get("setpoints", []), "permissives": lg.get("permissives", []),
            "cp_unmapped": lg.get("cp_unmapped", [])}


class DeviceIn(BaseModel):
    changes: dict


@app.put("/api/drawings/{did}/engineering/devices/{tag}")
def engineering_device(did: str, tag: str, body: DeviceIn) -> dict:
    """Engineer's corrections to a device (range, unit, alarm limits lim_HH / lim_H / lim_L / lim_LL, service)."""
    allowed = {"lo", "hi", "unit", "service", "lim_HH", "lim_H", "lim_L", "lim_LL", "alarms"}
    ch = {k: v for k, v in body.changes.items() if k in allowed}
    db.col("engineering").update_one({"_id": did}, {"$set": {f"overrides.{tag}.{k}": v for k, v in ch.items()}},
                                     upsert=True)
    return {"ok": True}


class LogicIn(BaseModel):
    loops: list | None = None
    interlocks: list | None = None
    sequences: list | None = None
    procedure: str | None = None


@app.put("/api/drawings/{did}/engineering/logic")
def engineering_logic(did: str, body: LogicIn) -> dict:
    from studio import logic_ai
    _drawing_or_404(did)
    parts = {k: v for k, v in body.model_dump().items() if v is not None}
    lg = logic_ai.save(did, **parts)
    return {k: lg.get(k, []) for k in ("loops", "interlocks", "sequences")}


@app.post("/api/drawings/{did}/engineering/loops/propose")
def engineering_loops(did: str) -> dict:
    from studio import engineering as E, logic_ai, plc
    _drawing_or_404(did)
    return {"loops": logic_ai.save(did, loops=plc.propose_loops(E.plant(did)))["loops"]}


def _ai_ready():
    if not settings().openai_api_key:
        raise HTTPException(400, "OPENAI_API_KEY is not set in backend/.env")


@app.post("/api/drawings/{did}/engineering/interlocks/draft")
def engineering_draft_interlocks(did: str) -> dict:
    from studio import logic_ai
    _drawing_or_404(did)
    _ai_ready()
    try:
        new = logic_ai.draft_interlocks(did)
    except Exception as e:
        raise HTTPException(502, f"AI draft failed: {str(e)[:300]}")
    return {"interlocks": new}


@app.post("/api/drawings/{did}/engineering/sequences/draft")
async def engineering_draft_sequences(did: str, procedure: str = Form(""), file: UploadFile | None = File(None)) -> dict:
    from studio import logic_ai
    _drawing_or_404(did)
    _ai_ready()
    text = procedure
    if file is not None:
        raw = await file.read()
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(400, "File too large (max 30 MB)")
        try:
            text = (text + "\n\n" + logic_ai.extract_text(raw, file.filename or "")).strip()
        except Exception as e:
            raise HTTPException(400, f"Could not read the document: {e}")
    db.col("engineering").update_one({"_id": did}, {"$set": {"procedure": text[:100000]}}, upsert=True)
    try:
        new = logic_ai.draft_sequences(did, text)
    except Exception as e:
        raise HTTPException(502, f"AI draft failed: {str(e)[:300]}")
    return {"sequences": new}


@app.get("/api/drawings/{did}/engineering/lists.xlsx")
def engineering_lists(did: str) -> Response:
    from studio import engineering as E
    d = _drawing_or_404(did)
    name = re.sub(r"[^\w.-]+", "_", (d.get("title") or d.get("filename") or "drawing"))[:60]
    return Response(E.workbook(did), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}_engineering_lists.xlsx"'})


@app.get("/api/drawings/{did}/engineering/plc.zip")
def engineering_plc(did: str) -> Response:
    from studio import plc
    d = _drawing_or_404(did)
    _cp_or_400(did)
    name = re.sub(r"[^\w.-]+", "_", (d.get("title") or d.get("filename") or "drawing"))[:60]
    return Response(plc.package(did), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}_PLC_logic.zip"'})


@app.post("/api/drawings/{did}/engineering/control-philosophy")
async def upload_control_philosophy(did: str, file: UploadFile = File(...)) -> dict:
    """The plant's control philosophy (Word / PDF): the AI reads it into permissives, set points, sequences,
    interlocks and ESD on this drawing's tags - the source of the SCL, ST and ladder logic."""
    from studio import logic_ai
    _drawing_or_404(did)
    _ai_ready()
    raw = await file.read()
    if len(raw) > 30 * 1024 * 1024:
        raise HTTPException(400, "File too large (max 30 MB)")
    try:
        text = logic_ai.extract_text(raw, file.filename or "")
    except Exception as e:
        raise HTTPException(400, f"Could not read the document: {e}")
    if len(text.strip()) < 200:
        raise HTTPException(400, "The document has (almost) no text - upload the Word file or a text PDF, not a scan.")
    try:
        doc = logic_ai.parse_cp(did, text, file.filename or "")
    except Exception as e:
        raise HTTPException(502, f"AI could not read the control philosophy: {str(e)[:300]}")
    return {"sequences": len(doc["sequences"]), "interlocks": len(doc["interlocks"]),
            "setpoints": len(doc["setpoints"]), "permissives": len(doc["permissives"]), "unmapped": doc["cp_unmapped"]}


class EngAiIn(BaseModel):
    message: str
    history: list[dict] = []


@app.post("/api/drawings/{did}/engineering/ai")
def engineering_ai(did: str, body: EngAiIn) -> dict:
    """AI assistant of the Engineering page: changes the logic / loops / devices from a prompt; the PLC code,
    ladder and lists are regenerated from it."""
    from studio import logic_ai
    _drawing_or_404(did)
    _ai_ready()
    if not body.message.strip():
        raise HTTPException(400, "Empty request")
    try:
        return logic_ai.ai_edit(did, body.message, body.history)
    except Exception as e:
        raise HTTPException(502, f"AI request failed: {str(e)[:300]}")


def _cp_or_400(did: str) -> None:
    from studio import plc
    if not plc.logic_doc(did).get("cp"):
        raise HTTPException(400, "Upload the control philosophy first - the PLC logic is generated from it.")


@app.get("/api/drawings/{did}/engineering/ladder.zip")
def engineering_ladder_zip(did: str) -> Response:
    """The ladder program as a TIA Portal V19 Version Control Interface workspace (zip)."""
    import io as _io
    import zipfile as _zip

    from studio import ladder
    d = _drawing_or_404(did)
    _cp_or_400(did)
    files, _ = ladder.vci_files(did)
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w", _zip.ZIP_DEFLATED) as z:
        for name, txt in files.items():
            z.writestr(f"TIA_V19_Ladder/{name}", txt)
    name = re.sub(r"[^\w.-]+", "_", (d.get("title") or d.get("filename") or "drawing"))[:60]
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}_TIA_V19_Ladder.zip"'})


@app.get("/api/drawings/{did}/engineering/ladder/{block}.xml")
def engineering_ladder_block(did: str, block: str) -> Response:
    """One block of the ladder program as SimaticML (TIA Portal V19)."""
    from studio import ladder
    _drawing_or_404(did)
    _cp_or_400(did)
    files, _ = ladder.vci_files(did)
    key = next((k for k in files if k.endswith(f"/{block}.xml")), None)
    if not key:
        raise HTTPException(404, "Block not found")
    return Response(files[key], media_type="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{block}.xml"'})


@app.get("/api/drawings/{did}/engineering/ladder")
def engineering_ladder(did: str) -> dict:
    from studio import ladder
    _drawing_or_404(did)
    _cp_or_400(did)
    return ladder.view(did)


@app.get("/api/drawings/{did}/report.html")
def validation_report(did: str) -> Response:
    from studio import report
    _drawing_or_404(did)
    return Response(report.build(did), media_type="text/html; charset=utf-8")


@app.get("/api/drawings/{did}/engineering/code/{kind}")
def engineering_code(did: str, kind: str) -> Response:
    """The generated code as text, to read in the app (scl | ob | plcopen)."""
    from studio import plc
    _drawing_or_404(did)
    _cp_or_400(did)
    if kind == "plcopen":
        txt = plc.plcopen_xml(did)[0]
    else:
        blocks, ob, _ = plc.scl_source(did)
        txt = ob if kind == "ob" else blocks
    return Response(txt, media_type="text/plain; charset=utf-8")


class AutoIconsIn(BaseModel):
    include_all: bool = False       # also vessels, receivers, pumps ... (not only columns / exchangers / dryers)
    redraw: bool = False            # draw again even if the project already has icons for a type


@app.post("/api/drawings/{did}/auto-icons")
def auto_icons_start(did: str, body: AutoIconsIn) -> dict:
    from studio import autoicons
    if not settings().openai_api_key:
        raise HTTPException(400, "OPENAI_API_KEY is not set in backend/.env")
    db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    return autoicons.start(did, body.include_all, body.redraw)


@app.get("/api/drawings/{did}/auto-icons")
def auto_icons_status(did: str) -> dict:
    from studio import autoicons
    return autoicons.status(did)


class ChooseIconIn(BaseModel):
    code: str
    icon: str


@app.post("/api/drawings/{did}/auto-icons/choose")
def auto_icons_choose(did: str, body: ChooseIconIn) -> dict:
    from studio import autoicons
    return {"changed": autoicons.choose(did, body.code, body.icon)}


class AdoptIn(BaseModel):
    from_screen: str
    delete_source: bool = True


@app.post("/api/screens/{sid}/adopt")
def adopt_screen(sid: str, body: AdoptIn) -> dict:
    """Put the design of another screen (e.g. one the AI built from a screenshot / P&ID) on this screen.
    Saved as a new version, so it can be undone."""
    target = screens.get(sid) or _404("Screen")
    src = screens.get(body.from_screen) or _404("Screen")
    data = dict(src["data"])
    data["id"] = target["data"].get("id", data.get("id"))
    data["name"] = target["data"].get("name", data.get("name"))
    v = screens.save_version(sid, data, f"Design taken over from '{src.get('name')}'", "ai")
    if body.delete_source and body.from_screen != sid:
        db.col("screens").delete_one({"_id": body.from_screen})
        db.col("screen_versions").delete_many({"screen_id": body.from_screen})
        db.col("chats").delete_one({"_id": body.from_screen})
    return {"version": v, "screen": screens.get(sid)}


@app.delete("/api/screens/{sid}")
def delete_screen(sid: str) -> dict:
    screens.get(sid) or _404("Screen")
    db.col("screens").delete_one({"_id": sid})
    db.col("screen_versions").delete_many({"screen_id": sid})
    db.col("chats").delete_one({"_id": sid})
    return {"ok": True}


@app.delete("/api/screens/{sid}/chat")
def chat_clear(sid: str) -> dict:
    db.col("chats").delete_one({"_id": sid})
    return {"ok": True}


# ------------------------------------------------------------------------------------ icons

@app.get("/api/icons/movicon")
def movicon_symbols() -> list[dict]:
    return icons.movicon_symbols()


@app.get("/api/icons/movicon/{key}.svg")
def movicon_symbol(key: str, color: str | None = None) -> Response:
    svg = icons.movicon_symbol_svg(key, color) or _404("Symbol")
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=600"})


@app.post("/api/icons/movicon/import")
async def movicon_import(file: UploadFile = File(...)) -> dict:
    try:
        added = icons.import_movscr(await file.read())
    except Exception as e:
        raise HTTPException(400, f"Could not read this .movscr: {e}")
    return {"added": added}


@app.get("/api/icons/search")
def icon_search(q: str = "", platform: str = "", limit: int = Query(40, le=200)) -> list[dict]:
    return icons.search_library(q, platform, limit)


@app.get("/api/icons/gen/{gid}.svg")
def generated_icon(gid: str) -> Response:
    svg = icons.generated_svg(gid) or _404("Icon")
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/icons/generated")
def generated_icons() -> list[dict]:
    return icons.list_generated()


class IconPromptIn(BaseModel):
    prompt: str
    n: int = 3


@app.post("/api/icons/generate")
def generate_icon(body: IconPromptIn) -> list[dict]:
    """Draw new SVG icons from a prompt (Icons page)."""
    from studio import vision
    if not settings().openai_api_key:
        raise HTTPException(400, "OPENAI_API_KEY is not set in backend/.env")
    try:
        return vision.generate_icons(body.prompt.strip(), "", max(1, min(4, body.n)))
    except Exception as e:
        raise HTTPException(502, f"Icon drawing failed: {str(e)[:300]}")


@app.delete("/api/icons/gen/{gid}")
def delete_generated_icon(gid: str) -> dict:
    db.col("gen_icons").delete_one({"_id": gid})
    icons.generated_svg.cache_clear()
    return {"ok": True}


@app.post("/api/drawings/{did}/screens/from-image")
async def screen_from_image(did: str, image: UploadFile = File(...), name: str = Form("")) -> dict:
    """Build a new editable screen from a screenshot of an HMI screen."""
    import base64

    from studio import vision
    d = db.col("drawings").find_one({"_id": did}) or _404("Drawing")
    if not settings().openai_api_key:
        raise HTTPException(400, "OPENAI_API_KEY is not set in backend/.env")
    raw = await image.read()
    mime = image.content_type or "image/png"
    try:
        names = vision.store_images([f"data:{mime};base64," + base64.b64encode(raw).decode()])
        scr = vision.screen_from_image(names, name)
    except Exception as e:
        raise HTTPException(502, f"Could not build a screen from this image: {str(e)[:300]}")
    sid = vision.save_new_screen(did, d["project_id"], scr, "Built from a screenshot")
    return {"id": sid, "name": scr.name}


@app.get("/api/icons/lib/{icon_id}.svg")
def library_icon(icon_id: str) -> Response:
    svg = icons.library_svg(icon_id) or _404("Icon")
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/movscr/render")
async def movscr_render(file: UploadFile = File(...)) -> Response:
    """Show a Movicon screen file as it looks (any .movscr, e.g. a hand-made one for comparison)."""
    from pidora.export.movscr_preview import render_svg
    try:
        svg = render_svg(await file.read())
    except Exception as e:
        raise HTTPException(400, f"Could not read this .movscr: {e}")
    return Response(svg, media_type="image/svg+xml")
