"""Build HMI screens (neutral Screen model) from an extracted P&ID.

The screen follows the drawing like a hand-made WinCC / Movicon screen:
  * pipes   = the P&ID's own pipe runs (joined lines + polylines), drawn as HMI pipes
  * equipment = library icon stretched to the vessel's real outline on the P&ID
  * valves  = on the pipe at the P&ID valve symbol, turned with the pipe
  * instruments = tag + value box with unit (I/O field), at the instrument bubble
  * stream names (Feed, N2, Steam, Condensate, Vent ...) as text at the pipe ends
The screen stores PIDORA types; the exact icon per platform comes from the symbol map.
"""
from __future__ import annotations

import math
import re

from pidora.core.models.screen import Pipe, Screen, ScreenObject, TagBinding, TextLabel
from pidora.extraction.geometry import make_transform

SCREEN_W, SCREEN_H = 1920, 1080
MARGIN, TOP = 30, 60
VALVES = {"XV", "CV", "MV", "PCV", "SRV", "PSV", "IV", "IBV", "NRV", "SOV"}
UNITS = {
    "TT": "°C", "TE": "°C", "TI": "°C", "RTD": "°C",
    "PT": "bar", "APT": "bar", "GPT": "bar", "DPT": "mbar", "PG": "bar", "PS": "",
    "RLT": "%", "LT": "%", "LS": "", "LG": "%",
    "MFT": "kg/h", "VFT": "m³/h", "FT": "m³/h", "RM": "LPH",
    "PH": "pH", "PRS": "", "RD": "",
}
EQUIP_GROW = {"DISTILLATION_COLUMN": 1.05, "HEAT_EXCHANGER": 1.25, "PUMP": 1.5}
FILL_TYPES = {"REACTOR", "KETTLE", "RECEIVER", "REFLUX_DRUM", "TANK", "VESSEL", "DECANTER",
              "DISTILLATION_COLUMN", "HEAT_EXCHANGER", "REBOILER", "FILTER_DRYER"}


def hmi_tag(text: str) -> str:
    """'H/ANFD-001/XV03' -> 'H_ANFD_001_XV03' (safe for WinCC and Movicon)."""
    return re.sub(r"[^A-Za-z0-9_]", "_", text).strip("_")[:64]


def _overlaps(a: ScreenObject, b: ScreenObject, gap: float) -> tuple[float, float, float, float]:
    dx = (b.x + b.width / 2) - (a.x + a.width / 2)
    dy = (b.y + b.height / 2) - (a.y + a.height / 2)
    return (a.width + b.width) / 2 + gap - abs(dx), (a.height + b.height) / 2 + gap - abs(dy), dx, dy


def _spread_displays(objs: list[ScreenObject], gap: float = 6) -> None:
    """Put each value display on the nearest free spot around its P&ID position: valves and
    equipment stay where the drawing has them, displays do not cover them or each other."""
    def solid(o: ScreenObject) -> tuple[float, float, float, float]:
        if o.kind == "valve":       # the drawn symbol with actuator and tag is bigger than its box
            g = max(o.width, o.height) * 0.45
            return o.x - g, o.y - g, o.x + o.width + g, o.y + o.height + g + 14
        if o.kind == "equipment":   # a little overlap on the vessel edge is fine
            m = min(o.width, o.height) * 0.12
            return o.x + m, o.y + m, o.x + o.width - m, o.y + o.height - m
        return o.x, o.y, o.x + o.width, o.y + o.height

    def hits(b, boxes) -> bool:
        return any(b[0] < c[2] + gap and c[0] < b[2] + gap and b[1] < c[3] + gap and c[1] < b[3] + gap for c in boxes)

    placed = [solid(o) for o in objs if o.kind != "display"]
    for o in objs:                  # agitator motor on top of reactors
        if o.kind == "equipment" and o.symbol_id in ("REACTOR", "KETTLE"):
            cx = o.x + o.width / 2
            placed.append((cx - max(20, o.width * 0.1), o.y - max(45, o.height * 0.22), cx + max(20, o.width * 0.1), o.y))
    disp = sorted((o for o in objs if o.kind == "display"), key=lambda o: (o.y, o.x))
    for o in disp:
        best = None
        for r in range(0, 400, 8):
            for dx, dy in ((0, 0),) if r == 0 else ((r, 0), (-r, 0), (0, r), (0, -r), (r, r), (-r, r), (r, -r), (-r, -r),
                                                    (r * 2, 0), (-r * 2, 0)):
                x, y = o.x + dx, o.y + dy
                if x < 2 or y < 50 or x + o.width > SCREEN_W - 2 or y + o.height > SCREEN_H - 2:
                    continue
                b = (x, y, x + o.width, y + o.height)
                if not hits(b, placed):
                    best = (x, y)
                    break
            if best:
                break
        if best:
            o.x, o.y = round(best[0], 1), round(best[1], 1)
        placed.append(solid(o))


Box = tuple[float, float, float, float]


def _box(o: ScreenObject) -> Box:
    return o.x, o.y, o.x + o.width, o.y + o.height


def _center(o: ScreenObject) -> tuple[float, float]:
    return o.x + o.width / 2, o.y + o.height / 2


def _bdist(b: Box, x: float, y: float) -> float:
    return math.hypot(max(b[0] - x, 0, x - b[2]), max(b[1] - y, 0, y - b[3]))


def _route(c: tuple[float, float], b: Box, vertical_first: bool = False, m: float = 12) -> list[tuple[float, float]]:
    """Orthogonal route from point c to the edge of box b (WinCC style: straight or one bend)."""
    x, y = c
    ix0, ix1 = b[0] + m, b[2] - m
    iy0, iy1 = b[1] + m, b[3] - m
    if iy0 <= y <= iy1 and not (ix0 <= x <= ix1):
        return [c, (b[0] if x < b[0] else b[2], y)]
    if ix0 <= x <= ix1 and not (iy0 <= y <= iy1):
        return [c, (x, b[1] if y < b[1] else b[3])]
    if vertical_first:      # down/up to the vessel's height, then across to its side
        ty = min(max(y, iy0), iy1)
        return [c, (x, ty), (b[0] if x < b[0] else b[2], ty)]
    tx = min(max(x, ix0), ix1)   # across above/below the vessel, then into its top/bottom
    return [c, (tx, y), (tx, b[1] if y < b[1] else b[3])]


def _segments_of(points) -> list[Pipe]:
    return [Pipe(points=[a, b], flow_arrow=False) for a, b in zip(points, points[1:]) if math.dist(a, b) >= 2]


def _clean_routing(objs: list[ScreenObject], streams: list[tuple[str, float, float]],
                   drawn: list[Pipe], vsize: float) -> list[Pipe]:
    """HMI-style piping, WinCC look: stream -> valve(s) -> vessel and vessel -> vessel,
    drawn as straight horizontal / vertical lines (one bend at most)."""
    equips = [o for o in objs if o.kind == "equipment"]
    valves = [o for o in objs if o.kind == "valve"]
    if not equips:
        return drawn
    # pipes end a little inside the vessel box (the icon is drawn on top and hides the joint)
    boxes = {o.id: (o.x + 0.1 * o.width, o.y + 0.03 * o.height, o.x + 0.9 * o.width, o.y + 0.97 * o.height)
             for o in equips}
    out: list[Pipe] = []

    def nearest_equip(x, y):
        return min(equips, key=lambda e: _bdist(boxes[e.id], x, y))

    def half(txt):            # stream labels are centred on their point
        return 4.6 * len(txt) + 10

    target = {v.id: boxes[nearest_equip(*_center(v)).id] for v in valves}
    feed: dict[str, tuple] = {}            # valve id -> ("line", stream) | ("header", stream)
    used: set[int] = set()
    # 1) stream on the same line as the valve, on the side away from the vessel
    for v in valves:
        cx, cy = _center(v)
        eb = target[v.id]
        ex = (eb[0] + eb[2]) / 2
        cand = [(abs(sx - cx), i) for i, (t, sx, sy) in enumerate(streams)
                if abs(sy - cy) < 32 and (sx - cx) * (ex - cx) < 0 and abs(sx - cx) < 520]
        if cand:
            _, i = min(cand)
            # the nearest valve on that line takes the stream; others are in series behind it
            feed[v.id] = ("line", i)
    for i in range(len(streams)):
        vs = [v for v in valves if feed.get(v.id) == ("line", i)]
        if len(vs) > 1:
            vs.sort(key=lambda v: abs(_center(v)[0] - streams[i][1]))
            for v in vs[1:]:
                feed.pop(v.id)
        for v in vs[:1]:
            used.add(i)
            v.y = round(streams[i][2] - v.height / 2, 1)      # the stream label sits on the pipe
            v.rotation = 0
    # 2) header: a stream with valves hanging below / above it, further along the line
    for i, (t, sx, sy) in enumerate(streams):
        if i in used:
            continue
        drops = [v for v in valves if v.id not in feed and 20 < abs(_center(v)[1] - sy) < 170
                 and _center(v)[0] > sx + half(t) - 10]
        if not drops:
            continue
        used.add(i)
        xe = max(_center(v)[0] for v in drops)
        out += _segments_of([(sx + half(t), sy), (xe, sy)])
        for v in drops:
            feed[v.id] = ("header", i)
            v.rotation = 90
            cx, cy = _center(v)
            out += _segments_of([(cx, sy), (cx, cy)])
    # 3) valve -> next valve in series, or into the vessel
    for v in valves:
        cx, cy = _center(v)
        eb = target[v.id]
        vert = abs(v.rotation) % 180 == 90
        if v.id not in feed:     # free valve: orientation from where the vessel is
            if eb[1] + 12 <= cy <= eb[3] - 12:
                vert = False
            elif eb[0] + 12 <= cx <= eb[2] - 12:
                vert = True
            v.rotation = 90 if vert else 0
        nxt = None
        for u in valves:
            if u is v:
                continue
            ux, uy = _center(u)
            if not vert and abs(uy - cy) < 0.6 * vsize and _bdist(eb, ux, uy) < _bdist(eb, cx, cy) - 5:
                if min(cx, eb[2]) - 1 <= ux <= max(cx, eb[0]) + 1 and (nxt is None or abs(ux - cx) < abs(_center(nxt)[0] - cx)):
                    nxt = u
        if nxt is not None:
            out += _segments_of([(cx, cy), (_center(nxt)[0], cy)])
        elif vert and eb[1] <= cy <= eb[3] and not (eb[0] <= cx <= eb[2]):
            dy = 1.3 * vsize            # vertical valve beside the vessel: drop a little, then across
            ty = min(cy + dy, eb[3] - 12)
            out += _segments_of([(cx, cy), (cx, ty), (eb[0] if cx < eb[0] else eb[2], ty)])
        else:
            out += _segments_of(_route((cx, cy), eb, vertical_first=vert))
        kind_ = feed.get(v.id)
        if kind_ and kind_[0] == "line":
            t, sx, sy = streams[kind_[1]]
            out += _segments_of([(cx, cy), (sx + (half(t) if sx < cx else -half(t)), cy)])
        elif kind_ is None:
            behind = any(abs(_center(u)[1] - cy) < 0.6 * vsize and _center(u)[0] != cx and
                         (_center(u)[0] - cx) * ((eb[0] + eb[2]) / 2 - cx) < 0 for u in valves if u is not v) if not vert else False
            if not behind:
                away = -1 if (((eb[0] + eb[2]) / 2 - cx) if not vert else ((eb[1] + eb[3]) / 2 - cy)) > 0 else 1
                st = 1.6 * vsize
                out += _segments_of([(cx, cy), (cx + away * st, cy) if not vert else (cx, cy + away * st)])
    # 4) streams without a valve run straight into the nearest vessel
    for i, (t, sx, sy) in enumerate(streams):
        if i in used:
            continue
        eb = boxes[nearest_equip(sx, sy).id]
        if _bdist(eb, sx, sy) < 700:
            start = (sx + (half(t) if sx < eb[0] else -half(t)), sy)
            out += _segments_of(_route(start, eb))
    # 5) vessel <-> vessel where the drawing connects them
    out += _equipment_links(equips, boxes, drawn)
    return out


def _equipment_links(equips, boxes, drawn: list[Pipe], reach: float = 14) -> list[Pipe]:
    n = len(drawn)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def near(p, q, tol=4.0):
        (ax, ay), (bx, by) = p.points[0], p.points[-1]
        return any(min(ax, bx) - tol <= x <= max(ax, bx) + tol and min(ay, by) - tol <= y <= max(ay, by) + tol
                   for x, y in (q.points[0], q.points[-1]))

    for i in range(n):
        for j in range(i + 1, n):
            if near(drawn[i], drawn[j]) or near(drawn[j], drawn[i]):
                parent[find(i)] = find(j)
    touch: dict[int, set[str]] = {}
    for i, p in enumerate(drawn):
        for e in equips:
            b = boxes[e.id]
            if any(_bdist(b, x, y) <= reach for x, y in (p.points[0], p.points[-1])):
                touch.setdefault(find(i), set()).add(e.id)
    pairs: set[tuple[str, str]] = set()
    for ids in touch.values():
        ids_ = sorted(ids)
        if len(ids_) > 4:        # a header feeding everything: not a direct link
            continue
        for a in range(len(ids_)):
            for b in range(a + 1, len(ids_)):
                pairs.add((ids_[a], ids_[b]))
    out: list[Pipe] = []
    for a, b in pairs:
        A, B = boxes[a], boxes[b]
        oy0, oy1 = max(A[1], B[1]), min(A[3], B[3])
        ox0, ox1 = max(A[0], B[0]), min(A[2], B[2])
        if oy1 - oy0 > 10:
            y = (oy0 + oy1) / 2
            x0, x1 = (A[2], B[0]) if A[2] <= B[0] else (B[2], A[0])
            pts = [(x0, y), (x1, y)]
        elif ox1 - ox0 > 10:
            x = (ox0 + ox1) / 2
            y0, y1 = (A[3], B[1]) if A[3] <= B[1] else (B[3], A[1])
            pts = [(x, y0), (x, y1)]
        else:   # from the top of the higher vessel, across, down into the other
            hi, lo = (A, B) if A[1] < B[1] else (B, A)
            sx = (hi[0] + hi[2]) / 2
            top = hi[1] - 25
            tx = (lo[0] + lo[2]) / 2
            pts = [(sx, hi[1]), (sx, top), (tx, top), (tx, lo[1])] if top < lo[1] else \
                  [((hi[2] if hi[2] < lo[0] else hi[0]), (hi[1] + hi[3]) / 2), (tx, (hi[1] + hi[3]) / 2), (tx, lo[1])]
        out += _segments_of(pts)
    return out


def _drop_inside_valves(pipes: list[Pipe], objs: list[ScreenObject]) -> list[Pipe]:
    """Flange / bowtie strokes of the P&ID valve symbol traced as tiny pipes: drop them."""
    boxes = [(o.x - 2, o.y - 2, o.x + o.width + 2, o.y + o.height + 2) for o in objs if o.kind == "valve"]

    def inside(pt, b):
        return b[0] <= pt[0] <= b[2] and b[1] <= pt[1] <= b[3]

    return [p for p in pipes if not any(inside(p.points[0], b) and inside(p.points[-1], b) for b in boxes)]


def _clip_to_equipment(pipes: list[Pipe], equips: list[ScreenObject], pad: float = 1.0) -> list[Pipe]:
    """The vessel icon replaces the drawn outline: drop strokes inside it, cut pipes at its edge."""
    out: list[Pipe] = []
    boxes = [(o.x + pad, o.y + pad, o.x + o.width - pad, o.y + o.height - pad) for o in equips]
    # jacket / nozzle strokes just outside the vessel: drop pieces lying wholly in a 12 % margin
    near = [(o.x - 0.12 * o.width, o.y - 0.04 * o.height, o.x + 1.12 * o.width, o.y + 1.04 * o.height) for o in equips]
    pipes = [p for p in pipes if not any(
        b[0] <= p.points[0][0] <= b[2] and b[1] <= p.points[0][1] <= b[3] and
        b[0] <= p.points[-1][0] <= b[2] and b[1] <= p.points[-1][1] <= b[3] and
        math.dist(p.points[0], p.points[-1]) < 0.5 * max(b[2] - b[0], b[3] - b[1]) for b in near)]

    def inside(pt, b):
        return b[0] <= pt[0] <= b[2] and b[1] <= pt[1] <= b[3]

    for p in pipes:
        a, b_ = p.points[0], p.points[-1]
        keep = True
        for bx in boxes:
            ia, ib = inside(a, bx), inside(b_, bx)
            if ia and ib:
                keep = False
                break
            if ia or ib:   # cut the part inside the vessel (pipes are horizontal / vertical)
                inner, outer = (a, b_) if ia else (b_, a)
                if abs(inner[0] - outer[0]) < 0.5:
                    edge = (inner[0], bx[1] if outer[1] < inner[1] else bx[3])
                elif abs(inner[1] - outer[1]) < 0.5:
                    edge = (bx[0] if outer[0] < inner[0] else bx[2], inner[1])
                else:
                    continue
                a, b_ = outer, edge
        if keep and math.dist(a, b_) >= 3:
            out.append(Pipe(points=[a, b_], flow_arrow=p.flow_arrow))
    return out


def _clean_pipes(pipes: list[Pipe], objs: list[ScreenObject], min_len: float = 12, reach: float = 22) -> list[Pipe]:
    """Drop flange stubs and pipe groups that connect to nothing (legend boxes, frames)."""
    pipes = [p for p in pipes if math.dist(p.points[0], p.points[-1]) >= min_len]
    n = len(pipes)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def near_seg(p, q, tol=4.0):
        (ax, ay), (bx, by) = p.points[0], p.points[-1]
        for (x, y) in (q.points[0], q.points[-1]):
            if min(ax, bx) - tol <= x <= max(ax, bx) + tol and min(ay, by) - tol <= y <= max(ay, by) + tol:
                return True
        return False

    for i in range(n):
        for j in range(i + 1, n):
            if near_seg(pipes[i], pipes[j]) or near_seg(pipes[j], pipes[i]):
                parent[find(i)] = find(j)
    boxes = [(o.x - reach, o.y - reach, o.x + o.width + reach, o.y + o.height + reach) for o in objs]

    def touches(p):
        return any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for x, y in (p.points[0], p.points[-1]) for b in boxes)

    keep_roots = {find(i) for i in range(n) if touches(pipes[i])}
    return [p for i, p in enumerate(pipes) if find(i) in keep_roots]


NO_DISPLAY = {"TE", "PE", "FE", "LE"}          # primary elements: no own value on the HMI
LABEL_ONLY = {"RD", "SG", "FA"}                 # rupture disc, sight glass, flame arrester: a name only


SHAPED = {"KETTLE", "REACTOR", "RECEIVER", "TANK", "VESSEL", "REFLUX_DRUM", "DECANTER", "FILTER_DRYER", "EQUIPMENT"}


def vessel_shape(segs: list[tuple[tuple[float, float], tuple[float, float]]], box) -> tuple[str | None, tuple | None]:
    """How the vessel is drawn on the P&ID, from the straight lines inside its box (upright coordinates):
    long parallel horizontal lines in a band wider than tall = a horizontal shell; five or more of them =
    a coil inside (kettle / reboiler). Returns (shape, shell box) or (None, None) for upright vessels."""
    x0, y0, x1, y1 = box
    bw, bh = max(x1 - x0, 1), max(y1 - y0, 1)
    hor = [(a, b) for a, b in segs if abs(a[1] - b[1]) < 1.5 and abs(a[0] - b[0]) >= 0.55 * bw]
    if len(hor) < 2:
        return None, None
    xs = [p[0] for a, b in hor for p in (a, b)]
    ys = [a[1] for a, b in hor]
    sw, sh = max(xs) - min(xs), max(ys) - min(ys)
    if sh < 0.2 * bh or sw < 1.3 * sh:
        return None, None
    ver = [(a, b) for a, b in segs if abs(a[0] - b[0]) < 1.5 and abs(a[1] - b[1]) >= 0.8 * bh]
    if len(ver) >= 2 and len(hor) < 5:          # tall walls: an upright vessel with tangent lines
        return None, None
    shape = "horizontal_coil" if len(hor) >= 5 else "horizontal"
    return shape, (min(xs), min(ys), max(xs), max(ys))



def build_screens(report: dict) -> list[Screen]:
    doc = report["document"]
    tb = report.get("title_block", {})
    base = tb.get("document_no") or doc.get("filename", "P&ID").rsplit(".", 1)[0]
    screens: list[Screen] = []
    for page in doc.get("pages", []):
        pi = page["index"]
        T, _ = make_transform(page.get("text_angle", 0), page["width"], page["height"])

        def up_box(b):
            (ax, ay), (bx, by) = T(b["x"], b["y"]), T(b["x"] + b["w"], b["y"] + b["h"])
            return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)

        equip = [(s, up_box(s["bbox"])) for s in doc.get("symbols", []) if s["page"] == pi]
        tags = [(t, up_box(t["bbox"])) for t in doc.get("tags", []) if t["page"] == pi]
        notes = [(a, T(a["x"], a["y"])) for a in doc.get("annotations", []) if a["page"] == pi]
        if not equip and not tags:
            continue

        # drawing area = everything that will be on the screen
        xs, ys = [], []
        for _, b in equip + tags:
            xs += [b[0], b[2]]; ys += [b[1], b[3]]
        for _, p in notes:
            xs.append(p[0]); ys.append(p[1])
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        px, py = 0.04 * (x1 - x0) + 6, 0.04 * (y1 - y0) + 6
        x0, x1, y0, y1 = x0 - px, x1 + px, y0 - py, y1 + py
        aw, ah = max(x1 - x0, 1), max(y1 - y0, 1)
        # HMI screens use the whole 1920 x 1080: spread positions to fill it (up to 1.7x more in one
        # direction than the other), while sizes keep one scale so vessels are not distorted
        kx0, ky0 = (SCREEN_W - 2 * MARGIN) / aw, (SCREEN_H - TOP - MARGIN) / ah
        k = min(kx0, ky0)
        kx, ky = min(kx0, 1.7 * k), min(ky0, 1.7 * k)
        ox = MARGIN + ((SCREEN_W - 2 * MARGIN) - aw * kx) / 2
        oy = TOP + ((SCREEN_H - TOP - MARGIN) - ah * ky) / 2

        def S(x, y):
            return round(ox + (x - x0) * kx, 1), round(oy + (y - y0) * ky, 1)

        objs: list[ScreenObject] = []
        caps = [(a, p) for a, p in notes if a["kind"] == "capacity"]
        page_lines = [(T(*ln["points"][0]), T(*ln["points"][-1])) for ln in doc.get("lines", []) if ln.get("page") == pi]
        outlines: list[tuple[float, float, float, float]] = []   # P&ID outline of shaped vessels (screen px)
        for s, b in equip:
            shape = None
            ob = b
            if (s.get("symbol_type") or "EQUIPMENT") in SHAPED:      # read the body from the drawing
                inside = [(a, c) for a, c in page_lines
                          if all(b[0] - 2 <= q[0] <= b[2] + 2 and b[1] - 2 <= q[1] <= b[3] + 2 for q in (a, c))]
                shape, body = vessel_shape(inside, b)
                if body is not None:
                    b = body
                    (qx0, qy0), (qx1, qy1) = S(body[0], body[1]), S(body[2], body[3])
                    outlines.append((min(qx0, qx1), min(qy0, qy1), max(qx0, qx1), max(qy0, qy1)))
            (sx0, sy0), (sx1, sy1) = S(b[0], b[1]), S(b[2], b[3])
            cx_, cy_ = (sx0 + sx1) / 2, (sy0 + sy1) / 2          # size on the common scale k
            hw, hh = (b[2] - b[0]) * k / 2, (b[3] - b[1]) * k / 2
            sx0, sx1, sy0, sy1 = cx_ - hw, cx_ + hw, cy_ - hh, cy_ + hh
            code0 = s.get("symbol_type") or "EQUIPMENT"
            grow = EQUIP_GROW.get(code0, 1.3)      # HMI vessels are drawn larger than on the P&ID
            if shape:                              # lying vessels: the shell only, drawn as large as on HMI screens
                grow = max(grow, 1.6)
            cxe, cye = (sx0 + sx1) / 2, (sy0 + sy1) / 2
            w, h = max((sx1 - sx0) * grow, 40), max((sy1 - sy0) * grow, 40)
            if code0 == "DISTILLATION_COLUMN":
                w = max(w, h * 0.16)
            fit = min(1.0, 0.62 * (SCREEN_H - TOP - MARGIN) / h, 0.32 * SCREEN_W / w)   # never fill the screen
            if code0 in ("PUMP", "AGITATOR"):               # pumps are a fixed-size symbol on HMI screens
                fit = min(fit, 70 / w, 60 / h)
            w, h = w * fit, h * fit
            sx0, sy0 = cxe - w / 2, cye - h / 2
            code = s.get("symbol_type") or "EQUIPMENT"
            label = s.get("tag_id") or ""
            near = [a for a, p in caps if b[0] - 5 <= p[0] <= b[2] + 5 and b[1] - 5 <= p[1] <= b[3] + 12]
            if near and code0 not in ("PUMP", "AGITATOR", "HEAT_EXCHANGER"):   # capacities belong to vessels
                label = f"{label}  {near[0]['text']}"
            objs.append(ScreenObject(kind="equipment", symbol_id=code, x=sx0, y=sy0, width=round(w, 1), height=round(h, 1),
                                     label=label, source_symbol=s["id"], fit="fill" if code in FILL_TYPES else "contain",
                                     shape=shape))

        labels: list[TextLabel] = []
        vsize = max(30.0, min(48.0, 14.0 * k))          # valve size follows the drawing scale
        for t, b in tags:
            fn = t.get("function") or "UNKNOWN"
            cx, cy = S((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            if fn in VALVES:
                w, h = vsize, vsize * 0.9      # bowtie + actuator
                objs.append(ScreenObject(kind="valve", symbol_id=fn, x=round(cx - w / 2, 1), y=round(cy - h / 2, 1),
                                         width=round(w, 1), height=round(h, 1), label=t["text"], source_symbol=t["id"],
                                         rotation=90 if t.get("orientation") == "v" else 0,
                                         bindings=[TagBinding(tag=hmi_tag(t["text"]), property="state")]))
            elif fn in NO_DISPLAY:
                continue                       # temperature elements etc.: the transmitter shows the value
            elif fn in LABEL_ONLY:
                labels.append(TextLabel(text=t["text"].split("-")[0].split("_")[0], x=cx, y=cy + 6, size=12,
                                        kind="text", anchor="middle"))
            else:
                unit = UNITS.get(fn, "")
                w, h = (190 if unit else 140), 30   # tag box (on the P&ID bubble) + value field + unit
                objs.append(ScreenObject(kind="display", symbol_id=fn, x=round(cx - 30, 1), y=round(cy - h / 2, 1),
                                         width=w, height=h, label=t["text"], source_symbol=t["id"], unit=UNITS.get(fn, ""),
                                         bindings=[TagBinding(tag=hmi_tag(t["text"]) + "_PV", property="value")]))
        from pidora.export import svgicon
        for o in objs:                 # columns / exchangers: the box of PIDORA's own drawing
            if o.kind == "equipment" and svgicon.builtin_svg(o.symbol_id, o.shape):
                o.x, o.y, o.width, o.height = (round(v, 1) for v in svgicon.builtin_box(o.symbol_id, o.x, o.y, o.width, o.height, shape=o.shape))
        _spread_displays(objs)
        for o in objs:
            o.x = round(min(max(o.x, 2), SCREEN_W - o.width - 2), 1)
            o.y = round(min(max(o.y, TOP - 10), SCREEN_H - o.height - 2), 1)

        pipes: list[Pipe] = []
        seen: set[tuple] = set()
        cx0, cx1, cy0, cy1 = x0, x1, y0, y1          # pipes only inside the drawing area (no legend boxes)
        for ln in doc.get("lines", []):
            if ln.get("page") != pi or ln.get("kind") not in (None, "pipe", "process"):
                continue
            a, b = T(*ln["points"][0]), T(*ln["points"][-1])
            if not all(cx0 <= p[0] <= cx1 and cy0 <= p[1] <= cy1 for p in (a, b)):
                continue
            pa, pb = S(*a), S(*b)
            if math.dist(pa, pb) < 3:
                continue
            if any(q[0] - 3 <= p_[0] <= q[2] + 3 and q[1] - 3 <= p_[1] <= q[3] + 3 for q in outlines for p_ in (pa,)) and \
                    any(q[0] - 3 <= pb[0] <= q[2] + 3 and q[1] - 3 <= pb[1] <= q[3] + 3 and
                        q[0] - 3 <= pa[0] <= q[2] + 3 and q[1] - 3 <= pa[1] <= q[3] + 3 for q in outlines):
                continue                       # shell / coil lines of a vessel drawn by PIDORA itself
            key = (round(pa[0]), round(pa[1]), round(pb[0]), round(pb[1]))
            if key in seen:
                continue
            seen.add(key)
            pipes.append(Pipe(points=[pa, pb], flow_arrow=False))

        pipes = _clip_to_equipment(pipes, [o for o in objs if o.kind == "equipment"])
        drawing_pipes = _clean_pipes(_drop_inside_valves(pipes, objs), objs)
        streams = [(a["text"], *S(*p)) for a, p in notes if a["kind"] == "stream"]
        valve_tags = [t for t, _ in tags if (t.get("function") or "") in VALVES]
        on_symbol = sum(1 for t in valve_tags if t.get("anchor") == "symbol")
        clean_pipes = _clean_routing(objs, streams, drawing_pipes, vsize)
        # drawings whose valves sit on real symbols have reliable pipes: keep them as drawn
        # (hand-made HMI screens follow the P&ID pipe layout); simplified routing only when the
        # valves could not be put on their symbols
        routing = "drawing" if valve_tags and on_symbol >= 0.6 * len(valve_tags) else "clean"
        pipes = drawing_pipes if routing == "drawing" else clean_pipes
        texts = []
        # name the screen after its main equipment (each page of a multi-reactor set is its own unit)
        main = max((o for o in objs if o.kind == "equipment" and o.label),
                   key=lambda o: (o.symbol_id in ("REACTOR", "KETTLE", "FILTER_DRYER"), o.width * o.height), default=None)
        if main is not None:
            name = main.label.split("  ")[0]
        else:
            name = f"{base} – page {pi + 1}" if len(doc.get("pages", [])) > 1 else str(base)
        texts.append(TextLabel(text=name, x=MARGIN, y=34, size=20, kind="title"))
        texts += labels
        for a, p in notes:
            if a["kind"] != "stream":
                continue
            sx, sy = S(*p)
            texts.append(TextLabel(text=a["text"], x=sx, y=sy + 5, size=14, kind="stream", anchor="middle"))

        scr = Screen(name=name, objects=objs, pipes=pipes, clean_pipes=clean_pipes, drawing_pipes=drawing_pipes,
                     routing=routing, texts=texts, source_pid=doc.get("id"),
                     pipe_width=round(max(2.5, min(5.0, 0.9 * k)), 1))
        try:                               # value boxes on free space: off pipes, valves, equipment and names
            from pidora.layout.declutter import tidy_layout
            scr, _ = tidy_layout(scr)
        except Exception:
            pass
        screens.append(scr)
    return screens
