"""AI design assistant for a screen (OpenAI, function calling, streamed).

The model sees the screen as one line per object and edits it through tools:
  apply_changes  - recolour, move, resize, rename, add, remove, pipe / screen style (applied at once)
  suggest_icons  - icon options with previews; the user picks one in the chat (nothing applied yet)
  ask_user       - a short question with clickable options when the request is ambiguous

The reply streams as NDJSON events:
  {"type":"text","delta":"..."}                       words as they come
  {"type":"action","summary":"...","version":7}       a change was applied (screen version)
  {"type":"suggestions","title":..,"target_ids":[..],"options":[{id,label,preview}]}
  {"type":"question","question":..,"options":[..]}
  {"type":"error","message":".."} / {"type":"done"}
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator

from studio import db, icons, llm, screens
from studio.settings import settings

MAX_ROUNDS = 6

TOOLS = [
    {"type": "function", "function": {
        "name": "apply_changes",
        "description": "Change the screen right away. Batch every change of one request in one call.",
        "parameters": {"type": "object", "properties": {
            "summary": {"type": "string", "description": "One short line saying what changes, for the user"},
            "operations": {"type": "array", "items": {"type": "object", "properties": {
                "type": {"type": "string", "enum": ["update", "delete", "add", "screen", "routing", "tidy_layout"]},
                "ids": {"type": "array", "items": {"type": "string"},
                        "description": "object / text ids from the screen list (update, delete)"},
                "changes": {"type": "object", "description":
                            "update: any of x, y, dx, dy, width, height, scale, rotation (0 horizontal / 90 vertical), "
                            "label, unit, color (hex like #16a34a or 'default' to reset), icon ('movicon:KEY'), description; "
                            "text items: text, x, y, dx, dy, size. "
                            "screen: pipe_color, pipe_width (1-16), background, name"},
                "object": {"type": "object", "description":
                           "add: kind (equipment | valve | display | text), symbol_id (XV, CV, MV, PUMP, VESSEL, RECEIVER, "
                           "REACTOR, TT, PT, LT, FT ...), label, x, y, optional width, height, unit, rotation, color"},
                "routing": {"type": "string", "enum": ["clean", "drawing"],
                            "description": "routing: pipes simplified ('clean') or as drawn on the P&ID ('drawing')"},
            }, "required": ["type"]}},
        }, "required": ["operations", "summary"]}}},
    {"type": "function", "function": {
        "name": "suggest_icons",
        "description": "Show the user icon options (with previews) for objects, e.g. 'change the reactor icon'. "
                       "Do not apply anything; the user clicks one option. Then stop and say so briefly.",
        "parameters": {"type": "object", "properties": {
            "target_ids": {"type": "array", "items": {"type": "string"}},
            "query": {"type": "string", "description": "what to look for, e.g. 'reactor agitator', 'tank', 'pump'"},
            "title": {"type": "string", "description": "short title above the options"},
        }, "required": ["target_ids", "query"]}}},
    {"type": "function", "function": {
        "name": "generate_icon",
        "description": "Draw NEW SVG icons with AI (3 variants) when the user asks to create / generate / draw an "
                       "icon, or none of the library icons fit. The user picks one; it then goes on the screen.",
        "parameters": {"type": "object", "properties": {
            "target_ids": {"type": "array", "items": {"type": "string"},
                           "description": "objects that will get the icon (may be empty: icon only saved)"},
            "description": {"type": "string", "description": "what to draw, detailed, e.g. 'glass-lined reactor "
                            "with anchor agitator, jacket and top motor, metallic grey'"},
            "title": {"type": "string"},
        }, "required": ["target_ids", "description"]}}},
    {"type": "function", "function": {
        "name": "create_screen_from_image",
        "description": "Build a NEW screen that copies the attached screenshot (layout, equipment, valves, "
                       "values, pipes, texts). Use when the user attached a screenshot and wants the same design "
                       "/ a screen like it. Not for restyling the current screen.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "name for the new screen"},
            "notes": {"type": "string", "description": "anything the user asked to change while copying"},
        }, "required": []}}},
    {"type": "function", "function": {
        "name": "ask_user",
        "description": "Ask one short question with 2-5 clickable answers when the request can mean different "
                       "things (which objects? which colour?). Then stop.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 5},
        }, "required": ["question", "options"]}}},
]


def _system(screen, platform: str) -> str:
    syms = ", ".join(f"{s['key']} ({s['label']})" for s in icons.movicon_symbols())
    return f"""You are PIDORA, a senior HMI / SCADA design engineer (15+ years Siemens WinCC and Movicon for pharma,
API and specialty-chemical plants: reactors, distillation, solvent recovery, utilities). You know ISA-5.1 tags
and ISA-101 HMI practice (calm grey screens, colour only for state and alarms, consistent symbol sizes, clear
flow from left to right / top to bottom, values next to their instrument). You edit an HMI screen that was
generated from a P&ID, together with an automation engineer.

Think like that engineer: understand what they want to achieve, do the whole job in one go (all related
objects, consistent sizes and alignment), and when you notice something that is clearly wrong on the screen
(overlapping items, a value far from its instrument, inconsistent valve sizes) you may mention it in one line.
If asked a process / HMI question, answer it expertly and briefly.

How to work:
- A change ONLY happens when you call apply_changes. Never say you changed something without calling it.
- Act, don't describe: for a clear request call apply_changes right away (all changes in one call), then reply
  in one or two short sentences saying what you changed. No preamble.
- Pick objects by their id from the list. "all valves" = every object of kind valve; "XV05" = the object labelled
  ...XV05; "the reactor" = equipment REACTOR / KETTLE / SSR. Never invent ids.
- Coordinates: screen pixels, 1920 x 1080, x to the right, y down. "next to A" = right of A with a 20 px gap;
  "above" = smaller y. Keep things on the screen. "bigger" = scale 1.3, "smaller" = scale 0.75.
- Colours as hex (#16a34a green, #dc2626 red, #2563eb blue, #eab308 yellow, #f97316 orange, #9ca3af grey).
  On valves and pumps the colour is the closed / stopped state colour of the Movicon / WinCC symbol.
- Users type fast: "value"/"valva"/"vale" next to a colour or open/close almost always means VALVE. Items that
  look red on these screens are the valves (closed) and pumps (stopped). So "change the red to green" or "red values to green"
  = colour every valve that looks red. Check the style column to see what currently looks red / green.
- "Values", "readings", "displays", "indicators", "tags" in the sense of numbers = kind display.
- Icon / symbol / type / shape changes ("change the reactor icon", "use another pump symbol", "change XV04 to
  another valve type", "make it a hand valve"): ALWAYS call suggest_icons with the target ids - the user picks
  from pictures. Never ask_user for this, never list symbol names in text. If the user already named the exact
  symbol, apply it with changes.icon = "movicon:KEY" (e.g. "movicon:MV_V").
- New icons: if the user wants an icon generated / drawn / created, or says none of the options fit, call
  generate_icon with a precise description (the equipment, its parts, style). Then stop.
- A P&ID drawing attached (image / PDF page) with "design / make the screen": call create_screen_from_image -
  it designs the complete screen from the drawing.
- Screenshots: the user may attach images. If they want THIS screen to look like the image (colours, pipe
  colour/width, background, sizes, layout), compare and call apply_changes (move objects with the same tags to
  matching positions on 1920x1080, recolour, add what is missing). If they want a screen like the image / the
  same design / to rebuild it, call create_screen_from_image. If you cannot tell which, ask_user with the options
  "Restyle this screen like the image" and "Build a new screen from the image".
- "Clean / tidy / declutter the screen", "more space between the values", "things overlap": apply_changes with
  {{"type": "tidy_layout"}} - it moves every value box to free space (off pipes, valves, equipment and names).
- If the request is ambiguous, call ask_user with short options instead of guessing.
- Platform now: {platform}. Movicon symbols available: {syms}.
- Answer in the user's language. Be brief.

The screen now (id | kind type | label | geometry | style):
{screens.compact(screen)}"""


def _icon_options(screen, target_ids: list[str], query: str, platform: str) -> list[dict]:
    objs = [o for o in screen.objects if o.id in target_ids]
    kinds = {o.kind for o in objs} or {"equipment"}
    q = query.lower()
    opts: list[dict] = []
    for s in icons.movicon_symbols():
        key = s["key"]
        fam = any(key.split("_")[0] in icons.FAMILY.get(k, []) for k in kinds)
        hit = any(w in (s["label"] + " " + key).lower() for w in q.split())
        if fam or (not s["builtin"] and hit):
            opts.append({"id": f"movicon:{key}", "label": s["label"], "source": "Movicon",
                         "preview": f"/api/icons/movicon/{key}.svg"})
    lib = icons.search_library(query, "wincc" if platform == "wincc" else "movicon", 8)
    opts += [{"id": f"lib:{e['id']}", "label": e["name"].replace("_", " ")[:40],
              "source": "WinCC library" if e["platform"] == "wincc" else "Movicon library",
              "preview": f"/api/icons/lib/{e['id']}.svg"} for e in lib]
    return opts[:12]


def _icon_question(args: dict) -> bool:
    txt = (args.get("question", "") + " " + " ".join(args.get("options", []))).upper()
    keys = r"(XV|CV|MV|PUMP|VESSEL|RECEIVER|COLUMN|HEAT_EXCHANGER|RM|MFT)_[HV]?"
    return bool(re.search(r"\b(ICON|SYMBOL)\b", txt) or re.search(keys, txt) or
                re.search(r"VALVE TYPE|WHICH TYPE|HAND VALVE|CONTROL VALVE|ON/OFF VALVE", txt))


def history(screen_id: str) -> list[dict]:
    doc = db.col("chats").find_one({"_id": screen_id})
    return (doc or {}).get("messages", [])


def _log(screen_id: str, msg: dict) -> None:
    msg["at"] = db.now()
    db.col("chats").update_one({"_id": screen_id}, {"$push": {"messages": msg}}, upsert=True)


def log_action(screen_id: str, text: str, version: int | None = None) -> None:
    _log(screen_id, {"role": "assistant", "content": "", "actions": [text], "version": version})


def _ev(**k) -> str:
    return json.dumps(k, ensure_ascii=False) + "\n"


def run_chat(screen_id: str, user_text: str, platform: str = "movicon",
             images: list[str] | None = None) -> Iterator[str]:
    st = settings()
    if not st.openai_api_key:
        yield _ev(type="error", message="OPENAI_API_KEY is not set in backend/.env")
        yield _ev(type="done")
        return
    doc = screens.get(screen_id)
    if doc is None:
        yield _ev(type="error", message="Screen not found")
        yield _ev(type="done")
        return

    past = []
    for m in history(screen_id)[-16:]:
        txt = m.get("content") or ""
        if m["role"] == "assistant":
            if m.get("actions"):
                txt += "\n[apply_changes was called and applied: " + "; ".join(m["actions"]) + "]"
            elif txt:
                txt += "\n[no change was applied in this reply]"
        if m["role"] == "user" and m.get("images"):
            txt += f"\n[{len(m['images'])} screenshot(s) were attached to this message]"
        if txt.strip():
            past.append({"role": m["role"], "content": txt})
    images = images or []
    turn_images = list(images)          # attached to THIS message: icons are drawn from them
    _log(screen_id, {"role": "user", "content": user_text, **({"images": images} if images else {})})
    parts: list[tuple[str, str]] = [("text", user_text or "(see the attached screenshot)")]
    if images:
        from studio import vision
        parts += [("image", vision.image_url(n)) for n in images]
    conv = llm.Conversation(_system(screens.model(doc), platform), past, parts, TOOLS)
    if not images:      # earlier screenshots of this chat stay usable ("now build it")
        for m in reversed(history(screen_id)[:-1]):
            if m["role"] == "user" and m.get("images"):
                images = m["images"]
                break
    forced = False

    record = {"role": "assistant", "content": "", "actions": [], "version": None}
    try:
        for _round in range(MAX_ROUNDS):
            rnd = conv.round("required" if forced and not record["actions"] else "auto")
            while True:
                try:
                    delta = next(rnd)
                except StopIteration as fin_:
                    text, calls_l = fin_.value
                    break
                yield _ev(type="text", delta=delta)
            calls = {i: c for i, c in enumerate(calls_l)}
            record["content"] += text
            if not calls:
                claims = re.search(r"\b(changed|updated|set|made|colou?red|moved|renamed|deleted|removed|added|"
                                   r"resized|replaced|swapped|turned|applied)\b", text, re.I)
                if claims and not record["actions"] and not forced:
                    forced = True
                    conv.note("You wrote that you changed the screen, but you did not call apply_changes, so NOTHING "
                              "changed. Call apply_changes now with the right ids (or ask_user if it is unclear). "
                              "Do not write text.")
                    continue
                break
            stop = False
            for c in calls.values():
                try:
                    args = json.loads(c["args"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                result = "ok"
                if c["name"] == "apply_changes":
                    res = screens.apply_and_save(screen_id, args.get("operations", []), args.get("summary", ""), "ai")
                    if res and res[1]:
                        v, done = res
                        summary = args.get("summary") or "; ".join(done)
                        record["actions"].append(summary)
                        record["version"] = v
                        yield _ev(type="action", summary=summary, details=done, version=v)
                        result = "Applied: " + "; ".join(done)
                    else:
                        result = "Nothing changed (check the ids)."
                    doc = screens.get(screen_id)       # next round sees the new screen
                    conv.system = _system(screens.model(doc), platform)
                elif c["name"] == "suggest_icons":
                    opts = _icon_options(screens.model(doc), args.get("target_ids", []), args.get("query", ""), platform)
                    ev = {"title": args.get("title") or "Pick an icon", "target_ids": args.get("target_ids", []),
                          "options": opts}
                    record["suggestions"] = ev
                    yield _ev(type="suggestions", **ev)
                    result = f"Showed {len(opts)} icon options to the user. Wait for their choice."
                    stop = True
                elif c["name"] == "generate_icon":
                    from studio import vision
                    desc = args.get("description") or user_text
                    yield _ev(type="status", message="Drawing 3 icon options…")
                    sc = screens.model(doc)
                    tids = [i for i in args.get("target_ids", []) if any(o.id == i for o in sc.objects)]
                    if not tids:            # the user selected items / named a tag: those get the icon
                        tids = [i for i in re.findall(r"\(id ([0-9a-f]+)\)", user_text)
                                if any(o.id == i for o in sc.objects)]
                    if not tids:
                        words = (user_text + " " + desc).upper()
                        tids = [o.id for o in sc.objects if o.label and len(o.label) > 2 and re.search(
                            r"(?<![A-Z0-9])" + re.escape(o.label.upper()) + r"(?![A-Z0-9])", words)]
                    kind = next((o.symbol_id for o in sc.objects if o.id in tids), "")
                    try:
                        opts = vision.generate_icons(desc, kind, 3, turn_images or None)
                    except Exception as e:
                        opts = []
                        yield _ev(type="error", message=f"Icon drawing failed: {str(e)[:200]}")
                    if opts:
                        ev = {"title": args.get("title") or "AI-drawn icons – pick one", "target_ids": tids,
                              "options": opts}
                        record["suggestions"] = ev
                        yield _ev(type="suggestions", **ev)
                        result = f"Showed {len(opts)} new AI-drawn icons. The user picks one. Stop."
                    else:
                        result = "Icon drawing failed."
                    stop = True
                elif c["name"] == "create_screen_from_image":
                    from studio import vision
                    if not images:
                        result = "No screenshot attached. Ask the user to attach one (paperclip or paste)."
                    else:
                        yield _ev(type="status", message="Reading the screenshot and building the screen…")
                        try:
                            new = vision.screen_from_image(images, args.get("name", ""), args.get("notes", ""))
                            sid = vision.save_new_screen(doc["drawing_id"], doc["project_id"], new,
                                                         "Built from a screenshot")
                            n_eq = sum(o.kind == "equipment" for o in new.objects)
                            n_v = sum(o.kind == "valve" for o in new.objects)
                            n_d = sum(o.kind == "display" for o in new.objects)
                            ev = {"screen_id": sid, "name": new.name,
                                  "summary": f"{n_eq} equipment, {n_v} valves, {n_d} values, {len(new.pipes)} pipes"}
                            record["screen"] = ev
                            yield _ev(type="screen_created", **ev)
                            result = f"Created the new screen '{new.name}' ({ev['summary']}). Tell the user to open it."
                        except Exception as e:
                            yield _ev(type="error", message=f"Could not build the screen: {str(e)[:200]}")
                            result = "Failed."
                    stop = True
                elif c["name"] == "ask_user" and _icon_question(args):
                    # the model asked about symbols in words: show pictures instead
                    sc = screens.model(doc)
                    words = (user_text + " " + args.get("question", "")).upper()
                    ids = [o.id for o in sc.objects if o.label and re.search(
                        r"(?<![A-Z0-9])" + re.escape(o.label.split("/")[-1].upper()) + r"(?![A-Z0-9])", words)]
                    sel = re.findall(r"\(id ([0-9a-f]+)\)", user_text)
                    ids = ids or [i for i in sel if any(o.id == i for o in sc.objects)]
                    opts = _icon_options(sc, ids, args.get("question", "") + " " + " ".join(args.get("options", [])),
                                         platform)
                    if ids and opts:
                        ev = {"title": args.get("question") or "Pick an icon", "target_ids": ids, "options": opts}
                        record["suggestions"] = ev
                        yield _ev(type="suggestions", **ev)
                        result = f"Showed {len(opts)} icon pictures to the user. Wait for their choice."
                    else:
                        q = {"question": args.get("question", ""), "options": args.get("options", [])}
                        record["question"] = q
                        yield _ev(type="question", **q)
                        result = "Question shown to the user. Wait for the answer."
                    stop = True
                elif c["name"] == "ask_user":
                    q = {"question": args.get("question", ""), "options": args.get("options", [])}
                    record["question"] = q
                    yield _ev(type="question", **q)
                    result = "Question shown to the user. Wait for the answer."
                    stop = True
                conv.tool_result(c["id"], result)
            if stop:
                # one short closing line from the model, without tools
                rnd = conv.round("none", tools=False)
                while True:
                    try:
                        delta = next(rnd)
                    except StopIteration:
                        break
                    record["content"] += delta
                    yield _ev(type="text", delta=delta)
                break
    except Exception as e:      # network / key / quota problems: say it in the chat
        msg = str(e)
        if "api_key" in msg.lower() or "401" in msg:
            msg = "The OpenAI key was refused (check OPENAI_API_KEY in backend/.env)."
        yield _ev(type="error", message=msg[:400])
        record["content"] += f"\n[error] {msg[:200]}"
    _log(screen_id, record)
    yield _ev(type="done")
