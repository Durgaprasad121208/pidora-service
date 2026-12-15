"""Tidy the pipes of a screen so every line really connects: no gaps in front of valves, pipes reach the
edge of the equipment, near-misses join the pipe they were meant to meet, and tiny stubs disappear.

Works on a copy at draw / export time, so it improves screens that already exist too.
"""
from __future__ import annotations

import math

from pidora.core.models.screen import Pipe, Screen, ScreenObject

VALVE_SNAP = 46        # px: a pipe end this close to a valve body goes into it
EQUIP_SNAP = 60        # px: ... to an equipment edge
PIPE_SNAP = 26         # px: ... to another pipe
STUB = 18              # px: shorter pipes are drawing leftovers


def _box(o: ScreenObject) -> tuple[float, float, float, float]:
    if o.kind == "equipment":
        try:
            from pidora.export import svgicon
            if not o.icon and svgicon.builtin_svg(o.symbol_id, o.shape):
                x, y, w, h = svgicon.builtin_box(o.symbol_id, o.x, o.y, o.width, o.height, shape=o.shape)
                return x, y, x + w, y + h
        except Exception:
            pass
    return o.x, o.y, o.x + o.width, o.y + o.height


def _length(pts) -> float:
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def _end_dir(pts, at_end: bool) -> str:
    a, b = (pts[-2], pts[-1]) if at_end else (pts[1], pts[0])
    return "h" if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else "v"


def _allowed(p, q, ax: int, new: float, inside: bool) -> bool:
    """An end may move outward (closing a gap), or back towards its neighbour only when it pokes into
    something - and never up to / past the neighbour point (that would collapse the pipe)."""
    out = p[ax] - q[ax]
    delta = new - p[ax]
    if abs(delta) < 0.01:
        return True
    if out == 0 or delta * out > 0:
        return True
    return inside and abs(delta) < abs(out) - 4


def _snap_end(pts: list[list[float]], at_end: bool, valves, equips, segs) -> None:
    i, j = (-1, -2) if at_end else (0, 1)
    p, q = pts[i], pts[j]
    d = _end_dir(pts, at_end)
    # 1) into a valve body (along the pipe)
    best = None
    for cx, cy, r in valves:
        if d == "h" and abs(p[1] - cy) <= r * 0.6:
            dist = abs(p[0] - cx)
        elif d == "v" and abs(p[0] - cx) <= r * 0.6:
            dist = abs(p[1] - cy)
        else:
            continue
        ax = 0 if d == "h" else 1
        tgt = cx if d == "h" else cy
        if dist <= VALVE_SNAP and _allowed(p, q, ax, tgt, dist <= r * 0.6) and (best is None or dist < best[0]):
            best = (dist, cx, cy)
    if best:
        _, cx, cy = best
        if d == "h":
            p[0] = cx
            if abs(q[1] - p[1]) < 1:          # keep the run straight through the valve centre
                p[1] = q[1] = cy if len(pts) == 2 else p[1]
        else:
            p[1] = cy
            if abs(q[0] - p[0]) < 1:
                p[0] = q[0] = cx if len(pts) == 2 else p[0]
        return
    # 2) to the edge of equipment (straight on)
    best = None
    for x0, y0, x1, y1 in equips:
        if d == "v" and x0 + 2 <= p[0] <= x1 - 2:
            inside = y0 < p[1] < y1
            for edge in ((y0 if q[1] < p[1] else y1),) if inside else (y0, y1):
                dist = abs(p[1] - edge)
                if (dist <= EQUIP_SNAP or inside) and _allowed(p, q, 1, edge, inside) and (best is None or dist < best[0]):
                    best = (dist, "y", edge)
        if d == "h" and y0 + 2 <= p[1] <= y1 - 2:
            inside = x0 < p[0] < x1
            for edge in ((x0 if q[0] < p[0] else x1),) if inside else (x0, x1):
                dist = abs(p[0] - edge)
                if (dist <= EQUIP_SNAP or inside) and _allowed(p, q, 0, edge, inside) and (best is None or dist < best[0]):
                    best = (dist, "x", edge)
    if best:
        _, ax, v = best
        p[0 if ax == "x" else 1] = v
        return
    # 3) onto another pipe that it nearly meets (T-joint)
    best = None
    for (ax_, ay_), (bx_, by_) in segs:
        if abs(ay_ - by_) < 1 and d == "v" and min(ax_, bx_) - 1 <= p[0] <= max(ax_, bx_) + 1:
            dist = abs(p[1] - ay_)
            if 0.5 < dist <= PIPE_SNAP and _allowed(p, q, 1, ay_, False) and (best is None or dist < best[0]):
                best = (dist, 1, ay_)
        elif abs(ax_ - bx_) < 1 and d == "h" and min(ay_, by_) - 1 <= p[1] <= max(ay_, by_) + 1:
            dist = abs(p[0] - ax_)
            if 0.5 < dist <= PIPE_SNAP and _allowed(p, q, 0, ax_, False) and (best is None or dist < best[0]):
                best = (dist, 0, ax_)
    if best:
        p[best[1]] = best[2]


def _drop_flags(screen: Screen, pipes: list[Pipe]) -> list[Pipe]:
    """P&IDs draw off-page stream flags: two parallel lines with the stream name between them and a short
    cap. On an HMI the line just ends at the name - drop the flag outline."""
    two = [(i, p.points[0], p.points[-1]) for i, p in enumerate(pipes) if len(p.points) == 2]
    drop: set[int] = set()
    for t in screen.texts:
        if t.kind == "title":
            continue
        w = len(t.text) * t.size * 0.6
        tx = t.x if t.anchor == "middle" else t.x + w / 2 if t.anchor == "start" else t.x - w / 2
        ty = t.y - t.size * 0.35                          # vertical middle of the text
        for i, a, b in two:
            for j, c, d in two:
                if j <= i:
                    continue
                if abs(a[1] - b[1]) < 0.5 and abs(c[1] - d[1]) < 0.5:          # horizontal pair
                    gap = abs(a[1] - c[1])
                    lo, hi = max(min(a[0], b[0]), min(c[0], d[0])), min(max(a[0], b[0]), max(c[0], d[0]))
                    if 6 <= gap <= 34 and hi - lo >= 18 and min(a[1], c[1]) - 6 <= ty <= max(a[1], c[1]) + 6 \
                            and lo - 30 <= tx <= hi + 30:
                        drop |= {i, j}
                elif abs(a[0] - b[0]) < 0.5 and abs(c[0] - d[0]) < 0.5:        # vertical pair
                    gap = abs(a[0] - c[0])
                    lo, hi = max(min(a[1], b[1]), min(c[1], d[1])), min(max(a[1], b[1]), max(c[1], d[1]))
                    if 6 <= gap <= 34 and hi - lo >= 18 and min(a[0], c[0]) - 10 <= tx <= max(a[0], c[0]) + 10 \
                            and lo - 30 <= ty <= hi + 30:
                        drop |= {i, j}
    if not drop:
        return pipes
    ends = [pt for i in drop for pt in (pipes[i].points[0], pipes[i].points[-1])]
    for i, a, b in two:                               # the cap(s) joining the two sides
        if i not in drop and math.dist(a, b) <= 36 and \
                any(math.dist(a, e) < 3 for e in ends) and any(math.dist(b, e) < 3 for e in ends):
            drop.add(i)
    return [p for i, p in enumerate(pipes) if i not in drop]


def tidy_pipes(screen: Screen, pipes: list[Pipe]) -> list[Pipe]:
    pipes = _drop_flags(screen, pipes)
    valves = []
    for o in screen.objects:
        if o.kind == "valve":
            valves.append((o.x + o.width / 2, o.y + o.height / 2, max(o.width, o.height)))
    equips = []
    for o in screen.objects:
        if o.kind == "equipment":      # aim a little inside the box: drawings have a margin around the shell
            x0, y0, x1, y1 = _box(o)
            ix, iy = min(8.0, 0.08 * (x1 - x0)), min(6.0, 0.04 * (y1 - y0))
            equips.append((x0 + ix, y0 + iy, x1 - ix, y1 - iy))
    keep = [p for p in pipes if len(p.points) >= 2 and _length(p.points) >= STUB]
    out: list[Pipe] = []
    for idx, p in enumerate(keep):
        pts = [list(map(float, pt)) for pt in p.points]
        others = [(a, b) for k, q in enumerate(keep) if k != idx for a, b in zip(q.points, q.points[1:])]
        _snap_end(pts, False, valves, equips, others)
        _snap_end(pts, True, valves, equips, others)
        # drop zero-length steps created by snapping
        clean = [pts[0]]
        for pt in pts[1:]:
            if math.dist(pt, clean[-1]) > 0.5:
                clean.append(pt)
        if len(clean) >= 2:
            out.append(p.model_copy(update={"points": [tuple(pt) for pt in clean]}))
    return connect_loose_ends(screen, out)


# ---------------------------------------------------------------- second pass: join what is still loose

JOIN_RADIUS = 72       # px: a loose end gets an elbow to the nearest thing within this distance
ORPHAN = 34            # px: pipes this short that touch nothing at either end are drawing marks


def _closest_on_seg(pt, a, b):
    (x, y), (ax, ay), (bx, by) = pt, a, b
    return (min(max(x, min(ax, bx)), max(ax, bx)), min(max(y, min(ay, by)), max(ay, by)))


def _closest_on_box(pt, box):
    x0, y0, x1, y1 = box
    x, y = pt
    if x0 < x < x1 and y0 < y < y1:            # inside: nearest edge
        d = [(x - x0, (x0, y)), (x1 - x, (x1, y)), (y - y0, (x, y0)), (y1 - y, (x, y1))]
        return min(d)[1]
    return (min(max(x, x0), x1), min(max(y, y0), y1))


class _Scene:
    def __init__(self, screen: Screen, pipes: list[list[list[float]]]):
        self.valves = [((o.x + o.width / 2, o.y + o.height / 2), max(o.width, o.height)) for o in screen.objects
                       if o.kind == "valve"]
        self.equips = [_box(o) for o in screen.objects if o.kind == "equipment"]
        self.disps = [(o.x, o.y, o.x + o.width, o.y + o.height) for o in screen.objects if o.kind == "display"]
        self.texts = [(t.x, t.y, len(t.text) * t.size * 0.6) for t in screen.texts if t.kind != "title"]
        self.pipes = pipes

    def segs(self, skip: int):
        for k, pts in enumerate(self.pipes):
            if k != skip:
                for a, b in zip(pts, pts[1:]):
                    yield a, b

    def connected(self, pt, own: int) -> bool:
        for c, r in self.valves:
            if math.dist(pt, c) <= r * 0.9:
                return True
        for x0, y0, x1, y1 in self.equips + self.disps:
            if x0 - 6 <= pt[0] <= x1 + 6 and y0 - 6 <= pt[1] <= y1 + 6:
                return True
        for a, b in self.segs(own):
            if math.dist(pt, _closest_on_seg(pt, a, b)) <= 3:
                return True
        for x, y, w in self.texts:                   # a stream name at the line end (Steam, Drain, RTWR ...)
            if y - 30 <= pt[1] <= y + 14 and x - 40 - w <= pt[0] <= x + w + 40:
                return True
        return False

    def target(self, pt, own: int, d: str = ""):
        best = None
        for c, r in self.valves:
            d = math.dist(pt, c)
            if d <= JOIN_RADIUS and (best is None or d < best[0]):
                best = (d, c)
        for box in self.equips:
            c = _closest_on_box(pt, box)
            d = math.dist(pt, c)
            if d <= JOIN_RADIUS and (best is None or d < best[0]):
                best = (d, c)
        for a, b in self.segs(own):
            seg_d = "h" if abs(a[1] - b[1]) < 0.5 else "v" if abs(a[0] - b[0]) < 0.5 else ""
            if seg_d and seg_d == d:
                off = abs(pt[1] - a[1]) if d == "h" else abs(pt[0] - a[0])
                if off < 24:                     # a parallel twin line (double-drawn pipe): never box them
                    continue
            c = _closest_on_seg(pt, a, b)
            dd = math.dist(pt, c)
            if dd <= JOIN_RADIUS * 0.7 and (best is None or dd < best[0]):
                best = (dd, c)
        for box in self.disps:
            c = _closest_on_box(pt, box)
            d = math.dist(pt, c)
            if d <= 40 and (best is None or d + 10 < best[0]):
                best = (d + 10, c)
        return best[1] if best else None


def _elbow(pts: list[list[float]], at_end: bool, tgt) -> None:
    """Join the end to tgt with at most one right-angle bend, first going on in the pipe's direction."""
    p = pts[-1] if at_end else pts[0]
    d = _end_dir(pts, at_end)
    tx, ty = tgt
    if abs(tx - p[0]) < 1 or abs(ty - p[1]) < 1:
        new = [[tx, ty]]
    elif d == "h":
        new = [[tx, p[1]], [tx, ty]]
    else:
        new = [[p[0], ty], [tx, ty]]
    if at_end:
        pts.extend(new)
    else:
        for q in new:
            pts.insert(0, q)


def connect_loose_ends(screen: Screen, pipes: list[Pipe]) -> list[Pipe]:
    pts_all = [[list(map(float, pt)) for pt in p.points] for p in pipes]
    sc = _Scene(screen, pts_all)
    drop = set()
    for k, pts in enumerate(pts_all):            # drawing marks: short and touching nothing
        if _length(pts) < ORPHAN and not sc.connected(pts[0], k) and not sc.connected(pts[-1], k):
            drop.add(k)
    sc.pipes = [p for k, p in enumerate(pts_all) if k not in drop]
    keep_idx = [k for k in range(len(pts_all)) if k not in drop]
    for k in range(len(sc.pipes)):
        pts = sc.pipes[k]
        for at_end in (False, True):
            p = pts[-1] if at_end else pts[0]
            if sc.connected(p, k):
                continue
            tgt = sc.target(p, k, _end_dir(pts, at_end))
            if tgt is not None:
                _elbow(pts, at_end, tgt)
    extra = _header_drops(screen, sc.pipes)
    out = []
    for k, pts in zip(keep_idx, sc.pipes):
        clean = [pts[0]]
        for pt in pts[1:]:
            if math.dist(pt, clean[-1]) > 0.5:
                clean.append(pt)
        if len(clean) >= 2:
            out.append(pipes[k].model_copy(update={"points": [tuple(pt) for pt in clean]}))
    return out + extra


HEADER_GAP = 75        # px: a header running this close above / below a vessel is its nozzle header


def _header_drops(screen: Screen, pipes: list[list[list[float]]]) -> list[Pipe]:
    """A horizontal header just above (or below) a vessel, with nothing joining the two, gets a nozzle
    line into the vessel - on the P&ID the header sits on the vessel's nozzles."""
    extra: list[Pipe] = []
    for o in screen.objects:
        if o.kind != "equipment":
            continue
        x0, y0, x1, y1 = _box(o)
        cx = (x0 + x1) / 2
        for top in (True, False):
            edge = y0 if top else y1
            best = None
            for pts in pipes:
                for a, b in zip(pts, pts[1:]):
                    if abs(a[1] - b[1]) > 0.5:
                        continue
                    gap = (edge - a[1]) if top else (a[1] - edge)
                    lo, hi = max(min(a[0], b[0]), x0 + 12), min(max(a[0], b[0]), x1 - 12)
                    if 4 < gap <= HEADER_GAP and hi - lo >= 24 and (best is None or gap < best[0]):
                        best = (gap, a[1], lo, hi)
            if not best:
                continue
            _, hy, lo, hi = best
            # already joined? (a vertical pipe between header and vessel inside the overlap)
            joined = any(abs(a[0] - b[0]) < 0.5 and lo - 2 <= a[0] <= hi + 2 and
                         min(a[1], b[1]) <= min(hy, edge) + 3 and max(a[1], b[1]) >= max(hy, edge) - 3
                         for pts in pipes for a, b in zip(pts, pts[1:]))
            if joined:
                continue
            # a nozzle off the centre line (agitator / manhole sit in the middle)
            mx = lo + (hi - lo) * 0.3 if lo < cx < hi else (lo + hi) / 2
            extra.append(Pipe(points=[(round(mx, 1), hy), (round(mx, 1), edge)], flow_arrow=False))
    return extra


# ---------------------------------------------------------------- finishing: flow arrows and nozzle flanges

OUT_WORDS = ("condensate", "drain", "vent", "return", "rtwr", "chwr", "hwr", "chbr.r", "chbrr", " out", "outlet",
             "to ", "sampling", "dump", "vacuum", "exhaust", "recovery", "waste", "scrubber", "ejector")
IN_WORDS = ("n2", "nitrogen", "feed", "steam", "air", "supply", "rtws", "chws", "hws", "chbr.s", "chbrs", "inlet",
            " in", "water", "brine", "solvent", "charging")


def _flow_in(name: str) -> bool:
    n = f" {name.lower()} "
    if any(w in n for w in OUT_WORDS):
        return False
    return any(w in n for w in IN_WORDS)


def finishing(screen: Screen, pipes: list[Pipe]) -> tuple[list[list[tuple[float, float]]], list[tuple[float, float, float, float]]]:
    """Arrowheads at stream ends (pointing out for Drain / Vent / Return ..., in for N2 / Feed / Steam ...)
    and flange pairs where pipes meet equipment, as on hand-made HMI screens.
    Returns (arrow triangles, flange lines)."""
    texts = [(t, len(t.text) * t.size * 0.6) for t in screen.texts if t.kind == "stream" and t.text.strip()]
    equips = [_box(o) for o in screen.objects if o.kind == "equipment"]
    arrows: list[list[tuple[float, float]]] = []
    flanges: list[tuple[float, float, float, float]] = []
    for p in pipes:
        pts = p.points
        if len(pts) < 2:
            continue
        for at_end in (False, True):
            tip, prev = (pts[-1], pts[-2]) if at_end else (pts[0], pts[1])
            L = math.dist(tip, prev)
            if L < 1:
                continue
            ux, uy = (tip[0] - prev[0]) / L, (tip[1] - prev[1]) / L
            # stream name at this end?
            name, tbox = None, None
            for t, w in texts:
                tx = t.x if t.anchor == "middle" else t.x + w / 2 if t.anchor == "start" else t.x - w / 2
                ty = t.y - t.size * 0.35
                if not (t.y - 30 <= tip[1] <= t.y + 12 and tx - w / 2 - 66 <= tip[0] <= tx + w / 2 + 66):
                    continue
                if (tx - tip[0]) * ux + (ty - tip[1]) * uy < -12:     # the name must lie ahead of the line end
                    continue
                name, tbox = t.text, (tx - w / 2 - 4, t.y - t.size - 2, tx + w / 2 + 4, t.y + 4)
                break
            if name and L >= 30:
                al, hw = 16.0, 7.0
                # how far back from the end the arrow must sit to stay clear of the name
                clear = 0.0
                x0_, y0_, x1_, y1_ = tbox
                for k in range(0, int(L)):
                    qx, qy = tip[0] - ux * k, tip[1] - uy * k
                    if not (x0_ - 3 <= qx <= x1_ + 3 and y0_ - 3 <= qy <= y1_ + 3):
                        clear = k
                        break
                if _flow_in(name):                    # flows into the plant: arrow further in, pointing inward
                    off = min(clear + al + 12, L * 0.7)
                    tx_, ty_ = tip[0] - ux * off, tip[1] - uy * off
                    ux, uy = -ux, -uy
                else:
                    off = min(clear + 3, L * 0.6)
                    tx_, ty_ = tip[0] - ux * off, tip[1] - uy * off
                bx, by = tx_ - ux * al, ty_ - uy * al
                arrows.append([(tx_, ty_), (bx - uy * hw, by + ux * hw), (bx + uy * hw, by - ux * hw)])
                continue
            # nozzle on equipment: a flange pair just outside the shell
            for x0, y0, x1, y1 in equips:
                if x0 - 4 <= tip[0] <= x1 + 4 and y0 - 4 <= tip[1] <= y1 + 4 and L >= 26:
                    for k in (9.0, 14.0):
                        cx, cy = tip[0] - ux * k, tip[1] - uy * k
                        flanges.append((cx - uy * 7, cy + ux * 7, cx + uy * 7, cy - ux * 7))
                    break
    return arrows, flanges
