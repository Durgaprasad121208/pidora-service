"""A clean, uncluttered screen: value boxes on free space next to their instrument (never on a pipe, a valve,
equipment or a name), and valve names on the free side of each valve."""
from __future__ import annotations

from pidora.core.models.screen import Pipe, Screen, ScreenObject

W, H = 1920, 1080
GAP = 12               # px kept free around every value box
INSTR_SYMBOL_FNS = {"MFT", "RM", "FT", "FI", "FIT", "FQ"}

Box = tuple[float, float, float, float]


def display_box(o: ScreenObject) -> Box:
    """What a value display really covers when drawn: (meter symbol) + tag + value field + unit."""
    left = o.x - (36 if o.symbol_id in INSTR_SYMBOL_FNS else 15)
    right = o.x + (188 if o.unit else 136)
    return left, o.y, right, o.y + 31


def valve_box(o: ScreenObject) -> Box:
    cx, cy = o.x + o.width / 2, o.y + o.height / 2
    r = max(o.width, o.height) * 0.95
    return cx - r, cy - r, cx + r, cy + r


def equip_box(o: ScreenObject) -> Box:
    try:
        from pidora.export import svgicon
        if not o.icon and svgicon.builtin_svg(o.symbol_id, o.shape):
            x, y, w, h = svgicon.builtin_box(o.symbol_id, o.x, o.y, o.width, o.height, shape=o.shape)
            return x, y, x + w, y + h
    except Exception:
        pass
    return o.x, o.y, o.x + o.width, o.y + o.height


def _hit(a: Box, b: Box, gap: float = 0) -> float:
    """Overlap area of a (grown by gap) and b; 0 when apart."""
    ox = min(a[2] + gap, b[2]) - max(a[0] - gap, b[0])
    oy = min(a[3] + gap, b[3]) - max(a[1] - gap, b[1])
    return ox * oy if ox > 0 and oy > 0 else 0.0


def _pipe_boxes(pipes: list[Pipe], pad: float = 3) -> list[Box]:
    out = []
    for p in pipes:
        for (ax, ay), (bx, by) in zip(p.points, p.points[1:]):
            out.append((min(ax, bx) - pad, min(ay, by) - pad, max(ax, bx) + pad, max(ay, by) + pad))
    return out


def _text_boxes(screen: Screen) -> list[Box]:
    out = []
    for t in screen.texts:
        w = len(t.text) * t.size * 0.6
        x0 = t.x - w / 2 if t.anchor == "middle" else t.x - w if t.anchor == "end" else t.x
        out.append((x0 - 4, t.y - t.size - 2, x0 + w + 4, t.y + 4))
    return out


def _equip_label_boxes(screen: Screen) -> list[Box]:
    out = []
    for o in screen.objects:
        if o.kind == "equipment" and o.label:
            x0, y0, x1, y1 = equip_box(o)
            cx = (x0 + x1) / 2
            w = max(60.0, len(o.label) * 9.0)
            out.append((cx - w / 2, y1, cx + w / 2, y1 + 24))
    return out


VALVE_GAP = 22          # px of free pipe between two valves on the same line


def space_valves(s: Screen) -> int:
    """Valves sitting (almost) on top of each other on the same line slide apart along that line - they stay
    on the pipe, which the pipe tidy-up keeps connected. Returns how many valves moved."""
    valves = [o for o in s.objects if o.kind == "valve"]
    moved: set[str] = set()
    for _ in range(12):
        changed = False
        for i, a in enumerate(valves):
            for b in valves[i + 1:]:
                ax, ay = a.x + a.width / 2, a.y + a.height / 2
                bx, by = b.x + b.width / 2, b.y + b.height / 2
                need = max(a.width, a.height) * 0.8 + max(b.width, b.height) * 0.8 + VALVE_GAP
                if abs(ay - by) < 12 and abs(ax - bx) < need:          # same horizontal line
                    d = (need - abs(ax - bx)) / 2 + 0.5
                    sgn = 1 if bx >= ax else -1
                    a.x -= sgn * d
                    b.x += sgn * d
                elif abs(ax - bx) < 12 and abs(ay - by) < need:        # same vertical line
                    d = (need - abs(ay - by)) / 2 + 0.5
                    sgn = 1 if by >= ay else -1
                    a.y -= sgn * d
                    b.y += sgn * d
                else:
                    continue
                moved |= {a.id, b.id}
                changed = True
        if not changed:
            break
    for o in valves:
        o.x, o.y = round(o.x, 1), round(o.y, 1)
    return len(moved)


def tidy_layout(screen: Screen, pipes: list[Pipe] | None = None) -> tuple[Screen, int]:
    """Spread valves that touch on the same line, then move value displays to the nearest free spot around
    where they are now. Returns (screen, number of items moved)."""
    s = screen.model_copy(deep=True)
    nv = space_valves(s)
    if pipes is None:
        from pidora.layout.tidy import tidy_pipes
        pipes = tidy_pipes(s, s.pipes)
    fixed: list[Box] = []
    for o in s.objects:
        if o.kind == "valve":
            fixed.append(valve_box(o))
        elif o.kind == "equipment":
            fixed.append(equip_box(o))
    soft = _pipe_boxes(pipes) + _text_boxes(s) + _equip_label_boxes(s)
    placed: list[Box] = []
    moved = 0
    displays = sorted((o for o in s.objects if o.kind == "display"), key=lambda o: (o.y, o.x))
    dirs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1),
            (2, 1), (-2, 1), (2, -1), (-2, -1), (1, 2), (-1, 2), (1, -2), (-1, -2)]
    for o in displays:
        bx0, by0, bx1, by1 = display_box(o)
        dl, dr = o.x - bx0, bx1 - o.x
        best, best_cost = None, None
        for r in range(0, 420, 8):
            for dx, dy in ([(0, 0)] if r == 0 else dirs):
                n = max(abs(dx), abs(dy), 1)
                x = o.x + dx * r / n
                y = o.y + dy * r / n
                b = (x - dl, y, x + dr, y + 31)
                if b[0] < 4 or b[1] < 50 or b[2] > W - 4 or b[3] > H - 4:
                    continue
                cost = sum(_hit(b, f, GAP) for f in fixed) * 4 + sum(_hit(b, p_, GAP) for p_ in placed) * 4 \
                    + sum(_hit(b, q, GAP / 2) for q in soft)
                if cost == 0:
                    best, best_cost = (x, y), 0
                    break
                if best_cost is None or cost < best_cost:
                    best, best_cost = (x, y), cost
            if best_cost == 0:
                break
        if best and (abs(best[0] - o.x) > 0.5 or abs(best[1] - o.y) > 0.5):
            o.x, o.y = round(best[0], 1), round(best[1], 1)
            moved += 1
        placed.append(display_box(o))
    return s, moved + nv


def valve_label_spots(screen: Screen, pipes: list[Pipe], sizes: dict[str, tuple[float, float]] | None = None) -> dict[str, Box]:
    """For each valve, where its name goes: the side (below / right / above / left) with the least clutter."""
    sizes = sizes or {}
    taken: list[Box] = _pipe_boxes(pipes, 2) + _text_boxes(screen) + _equip_label_boxes(screen)
    for o in screen.objects:
        if o.kind == "display":
            taken.append(display_box(o))
        elif o.kind == "equipment":
            taken.append(equip_box(o))
        elif o.kind == "valve":
            taken.append(valve_box(o))
    out: dict[str, Box] = {}
    for o in sorted((o for o in screen.objects if o.kind == "valve"), key=lambda o: (o.y, o.x)):
        cx, cy = o.x + o.width / 2, o.y + o.height / 2
        vw, vh = sizes.get(o.id, (max(o.width, o.height) * 1.4, max(o.width, o.height) * 1.4))
        lw, lh = 76.0, 20.0
        own = valve_box(o)
        cands = [(cx - lw / 2, cy + vh / 2 + 1), (cx + vw / 2 + 3, cy - lh / 2),
                 (cx - lw / 2, cy - vh / 2 - lh - 1), (cx - vw / 2 - lw - 3, cy - lh / 2)]
        best, best_cost = None, None
        for i, (x, y) in enumerate(cands):
            b = (x, y, x + lw, y + lh)
            if b[0] < 0 or b[1] < 40 or b[2] > W or b[3] > H:
                continue
            # the label text is narrower than its box: test the middle part
            t = (x + 12, y + 3, x + lw - 12, y + lh - 3)
            cost = sum(_hit(t, q) for q in taken if q != own) + i * 3      # small preference: below, right, ...
            if best_cost is None or cost < best_cost:
                best, best_cost = b, cost
        out[o.id] = best or (cx - lw / 2, cy + vh / 2, cx - lw / 2 + lw, cy + vh / 2 + lh)
        taken.append(out[o.id])
    return out
