"""Vector geometry of a P&ID page: real equipment outlines, valve symbols, instrument bubbles,
continuous pipe runs and stream labels. Used to build HMI screens that follow the drawing.

All coordinates: PDF points, top-left origin (pdfplumber page space).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

Box = tuple[float, float, float, float]   # x0, y0, x1, y1

STREAM_RE = re.compile(
    r"^(feed|n2|steam|condensate|drain|drain point|vent|rtw\.?[sr]?|hw\.?[sr]|chbr\.?\s?[sr]|ctw\.?[sr]|"
    r"sampling|sample|water\s?jet\s?ejector|ejector|h2 bank|h2 supply|rt\s?(in|out|inlet|outlet)|chw\.?[sr]?|ch\s?(in|out)|"
    r"inst\.?\s?air|air|water|nitrogen|unloading|loading|vacuum|to .+|from .+|fr\.? .+|h/w .+|cw[sr]|brine.*|hot water|"
    r"cooling water.*|chilled water.*|raw material|product|solvent in|solvent out)$", re.I)
CAPACITY_RE = re.compile(r"^\d+(\.\d+)?\s?(kl|l|m3|lit)$", re.I)


@dataclass
class ValveSymbol:
    box: Box
    orientation: str          # "h" (pipe horizontal) | "v"


@dataclass
class PageGeometry:
    shapes: list[Box] = field(default_factory=list)          # closed outlines (curves / rects) >= 3 pt
    valves: list[ValveSymbol] = field(default_factory=list)
    pipes: list[tuple[tuple[float, float], tuple[float, float]]] = field(default_factory=list)
    raw: list[tuple[tuple[float, float], tuple[float, float]]] = field(default_factory=list)   # every straight piece
    hlines: list[tuple[float, float, float]] = field(default_factory=list)                     # (y, x0, x1) single lines


def make_transform(angle: int, W: float, H: float):
    """(to_upright, to_page) point transforms for a drawing whose text runs at `angle`."""
    if angle == -90:
        return (lambda x, y: (y, W - x)), (lambda u, v: (W - v, u))
    if angle == 90:
        return (lambda x, y: (H - y, x)), (lambda u, v: (v, H - u))
    if angle in (180, -180):
        return (lambda x, y: (W - x, H - y)), (lambda u, v: (W - u, H - v))
    ident = lambda x, y: (x, y)  # noqa: E731
    return ident, ident


def box_to_page(b: Box, to_page) -> Box:
    (ax, ay), (bx, by) = to_page(b[0], b[1]), to_page(b[2], b[3])
    return (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))


class _Obj(dict):
    """A pdfplumber object with its points moved to the upright frame."""


def _upright(objs, T):
    out = []
    for o in objs:
        pts = o.get("pts") or [(o["x0"], o["top"]), (o["x1"], o["bottom"])]
        if o.get("object_type") == "rect":
            pts = [(o["x0"], o["top"]), (o["x1"], o["top"]), (o["x1"], o["bottom"]), (o["x0"], o["bottom"]), (o["x0"], o["top"])]
        tp = [T(x, y) for x, y in pts]
        xs = [p[0] for p in tp]; ys = [p[1] for p in tp]
        n = _Obj(o)
        n.update(pts=tp, x0=min(xs), x1=max(xs), top=min(ys), bottom=max(ys), width=max(xs) - min(xs), height=max(ys) - min(ys))
        out.append(n)
    return out


def _bb(o) -> Box:
    return (o["x0"], o["top"], o["x1"], o["bottom"])


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _touch(a: Box, b: Box, gap: float) -> bool:
    return not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1])


def _contains(b: Box, x: float, y: float, pad: float = 0) -> bool:
    return b[0] - pad <= x <= b[2] + pad and b[1] - pad <= y <= b[3] + pad


def _dist(b: Box, x: float, y: float) -> float:
    dx = max(b[0] - x, 0, x - b[2])
    dy = max(b[1] - y, 0, y - b[3])
    return math.hypot(dx, dy)


def _segments(lines, curves) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Axis-aligned straight pieces of all lines and polylines (curves) on the page."""
    segs = []
    for o in list(lines) + list(curves):
        pts = o.get("pts") or []
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            if abs(ax - bx) < 0.35 or abs(ay - by) < 0.35:
                if abs(ax - bx) + abs(ay - by) >= 0.6:
                    segs.append(((ax, ay), (bx, by)))
    return segs


def merge_runs(segs, tol: float = 0.6, gap: float = 1.4, min_len: float = 2.0):
    """Join collinear touching pieces into long horizontal / vertical runs."""
    hs: dict[int, list[tuple[float, float]]] = {}
    vs: dict[int, list[tuple[float, float]]] = {}
    for (ax, ay), (bx, by) in segs:
        if abs(ay - by) < 0.35:      # horizontal
            hs.setdefault(round((ay + by) / 2 / tol), []).append((min(ax, bx), max(ax, bx)))
        else:
            vs.setdefault(round((ax + bx) / 2 / tol), []).append((min(ay, by), max(ay, by)))
    out = []
    for groups, horizontal in ((hs, True), (vs, False)):
        for key, spans in groups.items():
            c = key * tol
            spans.sort()
            s0, s1 = spans[0]
            for a, b in spans[1:] + [(math.inf, math.inf)]:
                if a <= s1 + gap:
                    s1 = max(s1, b)
                    continue
                if s1 - s0 >= min_len:
                    out.append(((s0, c), (s1, c)) if horizontal else ((c, s0), (c, s1)))
                s0, s1 = a, b
    return out


def _color_key(o) -> tuple | None:
    c = o.get("stroking_color")
    if c is None:
        return None
    if isinstance(c, (int, float)):
        c = (c,)
    try:
        return tuple(round(float(v), 2) for v in c)
    except (TypeError, ValueError):
        return None


def _is_dark(c: tuple) -> bool:
    return all(v < 0.15 for v in c) or (len(c) == 4 and c[3] > 0.85)


def equipment_layer(pg, points: list[tuple[float, float]], reach: float = 10) -> tuple | None:
    """The colour the equipment is drawn in (an AutoCAD layer, e.g. magenta), found from the
    strokes around the equipment names. None when the drawing is not layered by colour."""
    import collections
    votes: collections.Counter = collections.Counter()
    for x, y in points:
        seen = set()
        for o in list(pg.curves) + list(pg.lines):
            if (o["x1"] - o["x0"]) > 300 or (o["bottom"] - o["top"]) > 300:
                continue                       # page frame / long runs
            if o["x0"] - reach <= x <= o["x1"] + reach and o["top"] - reach <= y <= o["bottom"] + reach:
                k = _color_key(o)
                if k is not None:
                    seen.add(k)
        votes.update(seen)
    if not votes or len(points) < 2:
        return None
    col, n = votes.most_common(1)[0]
    if _is_dark(col) or n < 0.6 * len(points):
        return None                            # black/grey everywhere: no equipment layer
    return col


def analyse_page(pg, angle: int = 0, layer: tuple | None = None) -> PageGeometry:
    """Analyse the page in the drawing's upright frame (all returned coordinates are upright).
    With `layer`, only strokes of that colour are used (the equipment layer)."""
    T, _ = make_transform(angle, pg.width, pg.height)
    keep = (lambda objs: [o for o in objs if _color_key(o) == layer]) if layer else (lambda objs: objs)
    lines, curves, rects = _upright(keep(pg.lines), T), _upright(keep(pg.curves), T), _upright(keep(pg.rects), T)
    g = PageGeometry()
    small = []
    for o in list(curves) + list(rects):
        b = _bb(o)
        w, h = b[2] - b[0], b[3] - b[1]
        if max(w, h) >= 3:
            g.shapes.append(b)
        n = len(o.get("pts") or [])
        if 2 <= w <= 10 and 2 <= h <= 10 and 3 <= n <= 5 and not o.get("fill"):
            small.append(b)
    # valve = two triangles side by side (bowtie)
    used: set[int] = set()
    for i, a in enumerate(small):
        if i in used:
            continue
        ca = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
        best = None
        for j in range(i + 1, len(small)):
            if j in used:
                continue
            b = small[j]
            cb = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            d = math.dist(ca, cb)
            if d <= 9 and _touch(a, b, 3.5) and (best is None or d < best[0]):
                best = (d, j, cb)
        if best:
            used.update({i, best[1]})
            dx, dy = abs(ca[0] - best[2][0]), abs(ca[1] - best[2][1])
            g.valves.append(ValveSymbol(_union(a, small[best[1]]), "h" if dx >= dy else "v"))
    g.pipes = merge_runs(_segments(lines, curves))
    for o in list(lines) + list(curves):
        pts = o.get("pts") or []
        g.raw.extend(((a[0], a[1]), (b[0], b[1])) for a, b in zip(pts, pts[1:]))
    g.hlines = [(o["top"], o["x0"], o["x1"]) for o in lines if o["height"] < 0.3 and o["width"] >= 8]
    return g


def _ray_box(g: PageGeometry, x: float, y: float, reach: float = 80, gap: float = 1) -> Box | None:
    """Walls around a point (name written inside a vessel): nearest hit left/right/up/down."""
    left = right = up = down = None
    for (ax, ay), (bx, by) in g.raw:
        if min(ay, by) <= y <= max(ay, by) and abs(ay - by) > 0.2:
            ix = ax + (y - ay) * (bx - ax) / (by - ay)
            if ix > x + gap and (right is None or ix < right):
                right = ix
            if ix < x - gap and (left is None or ix > left):
                left = ix
        if min(ax, bx) <= x <= max(ax, bx) and abs(ax - bx) > 0.2:
            iy = ay + (x - ax) * (by - ay) / (bx - ax)
            if iy > y + 1 and (down is None or iy < down):
                down = iy
            if iy < y - 1 and (up is None or iy > up):
                up = iy
    if None in (left, right, up, down):
        return None
    if right - x > reach or x - left > reach or down - y > reach or y - up > reach:
        return None
    return (left, up, right, down)


def _wall_box(g: PageGeometry, x: float, y: float, reach: float = 90) -> Box | None:
    """Vessel shell around a name written inside it: the outermost pair of long walls beside
    the name (shafts, dip pipes and coils inside are skipped), heads added at the ends.
    Tries an upright vessel (vertical walls) and a horizontal one (kettle: horizontal walls)."""
    best = None
    for horizontal in (False, True):
        if horizontal:
            walls = [(ay, min(ax, bx), max(ax, bx)) for (ax, ay), (bx, by) in g.raw
                     if abs(ay - by) < 0.4 and abs(ax - bx) >= 40 and min(ax, bx) - 2 <= x <= max(ax, bx) + 2
                     and abs(ay - y) <= reach * 0.8]
            c = y
        else:
            walls = [(ax, min(ay, by), max(ay, by)) for (ax, ay), (bx, by) in g.raw
                     if abs(ax - bx) < 0.4 and abs(ay - by) >= 30 and min(ay, by) - 2 <= y <= max(ay, by) + 2
                     and abs(ax - x) <= reach]
            c = x
        lo = [w for w in walls if w[0] < c - 2.5]
        hi = [w for w in walls if w[0] > c + 2.5]
        # shell walls come in parallel pairs of about the same length (pipes passing by do not)
        pairs = [(l, h) for l in lo for h in hi
                 if min(l[2], h[2]) - max(l[1], h[1]) >= 0.6 * min(l[2] - l[1], h[2] - h[1])
                 and max(l[2] - l[1], h[2] - h[1]) <= 1.6 * min(l[2] - l[1], h[2] - h[1])]
        if not pairs:
            continue
        lw, hw = max(pairs, key=lambda p: p[1][0] - p[0][0])
        width = hw[0] - lw[0]
        if width < 25:
            continue
        a0, a1 = min(lw[1], hw[1]), max(lw[2], hw[2])
        head = 0.22 * width
        box = (a0 - head, lw[0], a1 + head, hw[0]) if horizontal else (lw[0], a0 - head, hw[0], a1 + head)
        # prefer the reading that encloses the name best (larger shell)
        area = (box[2] - box[0]) * (box[3] - box[1])
        if best is None or area > best[0]:
            best = (area, box)
    return best[1] if best else None


def _bundle_box(g: PageGeometry, x: float, y: float, reach: float = 40) -> Box | None:
    """Heat exchanger tube bundle: >= 4 stacked equal horizontal lines near the name."""
    groups: dict[tuple[int, int], list[float]] = {}
    for ly, x0, x1 in g.hlines:
        groups.setdefault((round(x0), round(x1)), []).append(ly)
    best = None
    for (x0, x1), ys in groups.items():
        ys.sort()
        run = [ys[0]]
        for v in ys[1:] + [1e9]:
            if v - run[-1] <= 3.5:
                run.append(v)
                continue
            if len(run) >= 4:
                b = (x0, run[0], x1, run[-1])
                d = _dist(b, x, y)
                if d <= reach and (best is None or d < best[0]):
                    best = (d, b)
            run = [v]
    if not best:
        return None
    b = best[1]
    for s in g.shapes:       # flanges and end caps
        if _touch(b, s, 4.5) and (s[2] - s[0]) <= 12 and (s[3] - s[1]) <= 40:
            b = _union(b, s)
    return b


def equipment_box(g: PageGeometry, x: float, y: float, others: list[tuple[float, float]] | None = None,
                  kind: str | None = None, max_size: float = 260) -> Box | None:
    box = _equipment_box(g, x, y, others, kind, max_size)
    if box is not None and kind in ("KETTLE", "REACTOR", "RECEIVER", "TANK", "VESSEL", "FILTER_DRYER",
                                    "REFLUX_DRUM", "DECANTER"):
        box = vessel_body(g, box) or box
    return box


def _equipment_box(g: PageGeometry, x: float, y: float, others: list[tuple[float, float]] | None = None,
                   kind: str | None = None, max_size: float = 260) -> Box | None:
    """Real outline of the equipment whose name is at (x, y).

    `others` = positions of all other tags on the page: an outline that contains another tag is
    not this equipment's outline (scope frames, panels, neighbouring items)."""
    others = others or []

    def clean(b: Box) -> bool:
        return not any(_contains(b, ox, oy, -0.5) for ox, oy in others if (ox, oy) != (x, y))

    if kind in ("HEAT_EXCHANGER", "REBOILER"):
        hb = _bundle_box(g, x, y)
        if hb and clean(hb):
            return hb
    box = _shape_box(g, x, y, clean, kind, max_size)
    if box is None or max(box[2] - box[0], box[3] - box[1]) < 20:
        cb = _cluster_box(g, x, y, max_size=40 if kind == "PUMP" else max_size)   # exploded outlines (loose lines)
        if cb:
            return cb
    if kind not in ("PUMP", "HEAT_EXCHANGER", "REBOILER", "DISTILLATION_COLUMN") and (
            box is None or not _contains(box, x, y, 1)):
        rb = _ray_box(g, x, y)
        if rb and clean(rb) and (rb[2] - rb[0]) >= 12 and (rb[3] - rb[1]) >= 12:
            box = rb
    vessel = kind in ("KETTLE", "REACTOR", "RECEIVER", "TANK", "VESSEL", "FILTER_DRYER", "REFLUX_DRUM", "DECANTER")
    small = box is None or max(box[2] - box[0], box[3] - box[1]) < 40
    narrow = box is not None and (box[3] - box[1]) > 2.5 * max(box[2] - box[0], 1)
    if kind not in ("DISTILLATION_COLUMN", "PUMP") and (narrow or (vessel and small)):
        # caught the agitator shaft / dip pipe, not the shell: look past it
        wb = _wall_box(g, x, y)
        # a few instrument tags written on the vessel are fine; many means a frame / panel
        if wb and sum(_contains(wb, ox, oy, -0.5) for ox, oy in others if (ox, oy) != (x, y)) <= 3 and \
                (box is None or (wb[2] - wb[0]) * (wb[3] - wb[1]) > (box[2] - box[0]) * (box[3] - box[1])):
            return wb
    return box


def vessel_body(g: PageGeometry, box: Box) -> Box | None:
    """The shell of a vessel inside its outline box: the box often also holds the agitator motor,
    nozzles, the bottom outlet and nearby instruments. The shell is the widest closed outline
    (plus the jacket / heads of about the same width)."""
    x0, y0, x1, y1 = box
    inside = [s for s in g.shapes if s[0] >= x0 - 2 and s[2] <= x1 + 2 and s[1] >= y0 - 2 and s[3] <= y1 + 2]
    if not inside:
        return None
    top = max(s[2] - s[0] for s in inside)
    if top < 0.3 * (x1 - x0):
        return None
    parts = [s for s in inside if (s[2] - s[0]) >= 0.45 * top and (s[3] - s[1]) >= 4]
    if not parts:
        return None
    b = parts[0]
    for s in parts[1:]:
        b = _union(b, s)
    if (b[3] - b[1]) < 0.3 * (y1 - y0) or (b[2] - b[0]) * (b[3] - b[1]) < 0.15 * (x1 - x0) * (y1 - y0):
        return None
    if (b[2] - b[0]) * (b[3] - b[1]) > 0.85 * (x1 - x0) * (y1 - y0):
        return None             # the outline was already the shell
    return b


def _cluster_box(g: PageGeometry, x: float, y: float, max_len: float = 45, cell: float = 3.0,
                 reach: float = 30, max_size: float = 260) -> Box | None:
    """Equipment drawn with loose short lines (exploded blocks): the dense blob of short strokes
    next to the name. Long pipe runs are ignored; the blob is trimmed to the shell walls."""
    try:
        import cv2
        import numpy as np
    except ImportError:   # pragma: no cover
        return None
    x0, y0 = x - max_size, y - max_size
    n_cells = int(2 * max_size / cell) + 1
    img = np.zeros((n_cells, n_cells), np.uint8)
    hit = False
    for (ax, ay), (bx, by) in g.raw:
        if math.dist((ax, ay), (bx, by)) > max_len:
            continue
        p = (int((ax - x0) / cell), int((ay - y0) / cell))
        q = (int((bx - x0) / cell), int((by - y0) / cell))
        if 0 <= p[0] < n_cells and 0 <= p[1] < n_cells:
            cv2.line(img, p, q, 255, 1)
            hit = True
    if not hit:
        return None
    img = cv2.dilate(img, np.ones((3, 3), np.uint8), iterations=2)
    n, _, st, _ = cv2.connectedComponentsWithStats(img, 8)
    best = None
    for i in range(1, n):
        l, t, w, h, a = (int(v) for v in st[i])
        b = (x0 + (l + 1) * cell, y0 + (t + 1) * cell, x0 + (l + w - 1) * cell, y0 + (t + h - 1) * cell)
        if _dist(b, x, y) > reach or b[2] - b[0] < 15 or b[3] - b[1] < 15:
            continue
        if best is None or a > best[0]:
            best = (a, b)
    if best is None:
        return None
    b = best[1]
    # shell walls: long vertical strokes either side of the name, ending near it
    # shell walls: long vertical strokes either side of the name that reach down to it
    walls = [(ax, min(ay, by), max(ay, by)) for (ax, ay), (bx, by) in g.raw
             if abs(ax - bx) < 0.3 and abs(ay - by) >= 30 and b[0] <= ax <= b[2]
             and max(ay, by) >= y - 45 and min(ay, by) <= y]
    left = [w[0] for w in walls if w[0] < x - 8]
    right = [w[0] for w in walls if w[0] > x + 8]
    if left and right:
        lx, rx = min(left), max(right)          # outermost = shell / jacket
        pad = 0.06 * (rx - lx)
        b = (max(b[0], lx - pad), b[1], min(b[2], rx + pad), b[3])
    return b


def _shape_box(g: PageGeometry, x: float, y: float, clean, kind, max_size) -> Box | None:

    cand = [b for b in g.shapes if max(b[2] - b[0], b[3] - b[1]) >= 8 and _area(b) < max_size ** 2 and clean(b)]
    seeds = sorted((b for b in cand if _dist(b, x, y) <= 16), key=lambda b: (_dist(b, x, y), -_area(b)))
    if not seeds:
        near = [b for b in cand if _dist(b, x, y) <= 35]
        if not near:
            return _column_box(g, x, y) if kind == "DISTILLATION_COLUMN" else None
        seeds = [min(near, key=lambda b: _dist(b, x, y))]
    box = seeds[0]
    for b in seeds[1:]:
        if clean(_union(box, b)) and max(_union(box, b)[2] - _union(box, b)[0], _union(box, b)[3] - _union(box, b)[1]) <= 140:
            box = _union(box, b)
    for _ in range(8):   # grow with touching outline parts (heads, jacket, casing, legs)
        A = max(_area(box), 1.0)
        grown = box
        for b in g.shapes:
            if not _touch(box, b, 1.2):
                continue
            u = _union(grown, b)
            if _area(b) <= max(1.3 * A, 600) and _area(u) <= max(2.2 * A, 1600) and clean(u):
                grown = u
        if grown == box:
            break
        box = grown
    w, h = box[2] - box[0], box[3] - box[1]
    if kind == "DISTILLATION_COLUMN" and h < 3 * max(w, 1):
        return _column_box(g, x, y) or box
    if w > max_size or h > max_size:
        return seeds[0]
    return box


def _column_box(g: PageGeometry, x: float, y: float) -> Box | None:
    """Columns are often drawn with plain lines: find the tall pair of parallel verticals near the name."""
    verts = [((a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])) for a, b in g.pipes
             if a[0] == b[0] and abs(a[1] - b[1]) >= 60 and abs(a[0] - x) <= 30]
    if len(verts) < 2:
        return None
    verts.sort(key=lambda v: abs(v[0] - x))
    xs = [v[0] for v in verts[:4]]
    top = min(v[1] for v in verts[:4]); bot = max(v[2] for v in verts[:4])
    return (min(xs), top, max(xs), bot)


def assign_valves(g: PageGeometry, tags: list[tuple[str, float, float]], max_d: float = 26) -> dict[str, ValveSymbol]:
    """Match valve tags (name, x, y) to the nearest free bowtie symbol."""
    pairs = sorted(
        ((math.dist((x, y), ((v.box[0] + v.box[2]) / 2, (v.box[1] + v.box[3]) / 2)), name, i)
         for name, x, y in tags for i, v in enumerate(g.valves)),
        key=lambda t: t[0])
    out: dict[str, ValveSymbol] = {}
    taken: set[int] = set()
    for d, name, i in pairs:
        if d > max_d:
            break
        if name in out or i in taken:
            continue
        out[name] = g.valves[i]
        taken.add(i)
    return out


def valve_pipe_orientation(g: PageGeometry, box: Box, reach: float = 4) -> str | None:
    """Which way the pipe runs through a valve symbol: pipes ending on its left/right sides
    (horizontal) or on its top/bottom (vertical). None when it cannot be told."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    min_len = 1.5 * max(x1 - x0, y1 - y0, 4)       # real pipe runs, not flanges / actuator stems
    h = v = 0
    for (ax, ay), (bx, by) in g.pipes:
        if math.dist((ax, ay), (bx, by)) < min_len:
            continue
        if abs(ay - by) < 0.3 and abs(ay - cy) <= (y1 - y0) / 2 + 1:          # horizontal run
            if min(abs(ax - x0), abs(ax - x1), abs(bx - x0), abs(bx - x1)) <= reach or \
                    (min(ax, bx) < x0 - 1 and max(ax, bx) > x1 + 1):
                h += 1
        elif abs(ax - bx) < 0.3 and abs(ax - cx) <= (x1 - x0) / 2 + 1:         # vertical run
            if min(abs(ay - y0), abs(ay - y1), abs(by - y0), abs(by - y1)) <= reach or \
                    (min(ay, by) < y0 - 1 and max(ay, by) > y1 + 1):
                v += 1
    if h == v:
        return None
    return "h" if h > v else "v"


def pipe_orientation_near(g: PageGeometry, x: float, y: float, r: float = 12) -> str | None:
    best = None
    for (ax, ay), (bx, by) in g.pipes:
        if ay == by:
            d = math.hypot(max(ax - x, 0, x - bx), y - ay)
            o = "h"
        else:
            d = math.hypot(x - ax, max(ay - y, 0, y - by))
            o = "v"
        if d <= r and (best is None or d < best[0]):
            best = (d, o)
    return best[1] if best else None
