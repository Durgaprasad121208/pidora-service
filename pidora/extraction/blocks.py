"""Equipment blocks: the same AutoCAD block is copied for every pump, receiver, condenser ...

A block is learned from the equipment PIDORA has found with a name (the strokes that repeat
in every copy), then every copy of it is found on the drawing, with or without a readable name:
exact outline of the symbol, and the asset type for free.

  learn_block([...strokes of each copy...]) -> Block (strokes shared by all copies)
  find_block(page strokes, block)          -> boxes of every copy (moved, scaled, turned)

Blocks are kept in storage/library/metadata/pid_blocks.json so every new P&ID benefits from
the ones seen before.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

Point = tuple[float, float]
Stroke = tuple[Point, ...]
Box = tuple[float, float, float, float]

TOL = 0.06          # shape tolerance, as a share of the block size


@dataclass
class Block:
    type: str
    strokes: list[Stroke]                   # normalised: block's own top-left at (0, 0)
    size: float                             # max(width, height) when learned (pt)
    sources: list[str] = field(default_factory=list)
    copies: int = 0

    @property
    def wh(self) -> tuple[float, float]:
        xs = [p[0] for s in self.strokes for p in s]
        ys = [p[1] for s in self.strokes for p in s]
        return max(xs) - min(xs), max(ys) - min(ys)

    def to_json(self) -> dict:
        return {"type": self.type, "size": round(self.size, 2), "sources": self.sources[-10:], "copies": self.copies,
                "strokes": [[[round(x, 2), round(y, 2)] for x, y in s] for s in self.strokes]}

    @staticmethod
    def from_json(d: dict) -> "Block":
        return Block(d["type"], [tuple((x, y) for x, y in s) for s in d["strokes"]], d["size"],
                     d.get("sources", []), d.get("copies", 0))


# ---------------------------------------------------------------------------------- strokes

def _color_ok(o, layer) -> bool:
    if layer is None:
        return True
    c = o.get("stroking_color")
    try:
        return c is not None and tuple(round(float(v), 2) for v in (c if isinstance(c, (list, tuple)) else (c,))) == layer
    except (TypeError, ValueError):
        return False


def page_strokes(pg, layer: tuple | None = None, max_len: float = 120) -> list[Stroke]:
    """Strokes (poly-lines) of the page, optionally of one colour layer; long pipe runs dropped."""
    out: list[Stroke] = []
    for o in list(pg.lines) + list(pg.curves) + list(pg.rects):
        if not _color_ok(o, layer):
            continue
        if (o["x1"] - o["x0"]) > max_len or (o["bottom"] - o["top"]) > max_len:
            continue
        if o.get("object_type") == "rect":
            x0, t, x1, b = o["x0"], o["top"], o["x1"], o["bottom"]
            pts = [(x0, t), (x1, t), (x1, b), (x0, b), (x0, t)]
        else:
            pts = o.get("pts") or [(o["x0"], o["top"]), (o["x1"], o["bottom"])]
        if len(pts) >= 2:
            out.append(tuple((float(x), float(y)) for x, y in pts))
    return out


def _bbox(strokes) -> Box:
    xs = [p[0] for s in strokes for p in s]
    ys = [p[1] for s in strokes for p in s]
    return min(xs), min(ys), max(xs), max(ys)


def _len(s: Stroke) -> float:
    return sum(math.dist(a, b) for a, b in zip(s, s[1:]))


def _shift(s: Stroke, dx: float, dy: float) -> Stroke:
    return tuple((x + dx, y + dy) for x, y in s)


def _rot(s: Stroke, r: int) -> Stroke:
    """Turn by r * 90 degrees around the origin."""
    for _ in range(r % 4):
        s = tuple((-y, x) for x, y in s)
    return s


def _same(a: Stroke, b: Stroke, tol: float) -> bool:
    if len(a) != len(b):
        return False
    if all(abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol for p, q in zip(a, b)):
        return True
    rb = b[::-1]                                        # same stroke drawn the other way round
    return all(abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol for p, q in zip(a, rb))


def strokes_in(strokes: list[Stroke], box: Box, pad: float = 0.5) -> list[Stroke]:
    x0, y0, x1, y1 = box
    return [s for s in strokes if all(x0 - pad <= x <= x1 + pad and y0 - pad <= y <= y1 + pad for x, y in s)]


# ---------------------------------------------------------------------------------- learning

def _align(a: list[Stroke], b: list[Stroke], tol: float) -> tuple[float, float, int]:
    """Translation that puts most strokes of b onto strokes of a (votes from same-shaped pairs)."""
    votes: dict[tuple[int, int], int] = defaultdict(int)
    q = max(tol, 0.2)
    for sa in a:
        for sb in b:
            if len(sa) != len(sb) or abs(_len(sa) - _len(sb)) > 2 * tol * max(1, len(sa)):
                continue
            for sb2 in (sb, sb[::-1]):
                dx, dy = sa[0][0] - sb2[0][0], sa[0][1] - sb2[0][1]
                if _same(sa, _shift(sb2, dx, dy), tol):
                    votes[(round(dx / q), round(dy / q))] += 1
                    break
    if not votes:
        return 0.0, 0.0, 0
    (kx, ky), n = max(votes.items(), key=lambda kv: kv[1])
    return kx * q, ky * q, n


def learn_block(type_: str, copies: list[list[Stroke]], source: str = "", tol: float = 0.4,
                support: float = 0.5) -> Block | None:
    """The block = strokes found in most copies (majority vote, so one copy with a wrong outline or
    a different block of the same type does not spoil it). Each copy is tried as the reference;
    the one that agrees with the most others wins."""
    copies = [c for c in copies if c][:12]
    if len(copies) < 2:
        return None
    best: tuple[int, list[Stroke], int] | None = None
    for i, base in enumerate(copies):
        counts = [0] * len(base)
        agree = 0
        for j, other in enumerate(copies):
            if i == j:
                continue
            dx, dy, n = _align(base, other, tol)
            if n < 3:
                continue
            agree += 1
            moved = [_shift(s, dx, dy) for s in other]
            for k, st in enumerate(base):
                if any(_same(st, m, tol) for m in moved):
                    counts[k] += 1
        if agree == 0:
            continue
        need = max(1, int(math.ceil(support * agree)))
        keep = [st for st, c in zip(base, counts) if c >= need]
        if len(keep) >= 3 and (best is None or (agree, len(keep)) > (best[0], len(best[1]))):
            best = (agree, keep, agree + 1)
    if best is None:
        return None
    keep = best[1]
    x0, y0, x1, y1 = _bbox(keep)
    if max(x1 - x0, y1 - y0) < 4:
        return None
    strokes = [_shift(st, -x0, -y0) for st in keep]
    return Block(type_, strokes, max(x1 - x0, y1 - y0), [source] if source else [], best[2])


# ---------------------------------------------------------------------------------- finding

def _grid(strokes: list[Stroke], cell: float):
    g: dict[tuple[int, int], list[Stroke]] = defaultdict(list)
    for s in strokes:
        g[(int(s[0][0] // cell), int(s[0][1] // cell))].append(s)
        g[(int(s[-1][0] // cell), int(s[-1][1] // cell))].append(s)
    return g


def find_block(strokes: list[Stroke], block: Block, scales: tuple[float, ...] | None = None,
               min_share: float = 0.8) -> list[tuple[Box, float, int]]:
    """Every copy of the block among the page strokes: (box, scale, quarter turns).
    Copies may be moved, scaled (blocks inserted at another scale) and turned by 90 degrees."""
    if not block.strokes or not strokes:
        return []
    # anchor = the block stroke with the most points (rarest shape)
    anchor = max(block.strokes, key=lambda s: (len(s), _len(s)))
    alen = _len(anchor)
    found: list[tuple[Box, float, int]] = []
    cell = max(2.0, block.size / 4)
    for cand in strokes:
        if len(cand) != len(anchor) or alen <= 0:
            continue
        k = _len(cand) / alen
        if k < 0.2 or k > 5 or (scales and not any(abs(k - sc) < 0.08 * sc for sc in scales)):
            continue
        for r in range(4):
            a = _rot(tuple((x * k, y * k) for x, y in anchor), r)
            for c2 in (cand, cand[::-1]):
                dx, dy = c2[0][0] - a[0][0], c2[0][1] - a[0][1]
                tol = max(0.35, TOL * block.size * k * 0.25)
                if not _same(_shift(a, dx, dy), c2, tol):
                    continue
                placed = [_shift(_rot(tuple((x * k, y * k) for x, y in s), r), dx, dy) for s in block.strokes]
                box = _bbox(placed)
                near = strokes_in(strokes, box, 1.0)
                hit = sum(1 for p in placed if any(_same(p, s, tol) for s in near))
                if hit >= min_share * len(placed):
                    if not any(_overlap(box, f[0]) > 0.6 for f in found):
                        found.append((box, k, r))
                break
    return found


def _overlap(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])) or 1
    return inter / small


# ---------------------------------------------------------------------------------- library

class BlockLibrary:
    """Blocks learned from earlier P&IDs, kept on disk."""

    def __init__(self, path: Path | None):
        self.path = path
        self.blocks: list[Block] = []
        if path and path.exists():
            try:
                self.blocks = [Block.from_json(d) for d in json.loads(path.read_text(encoding="utf-8"))["blocks"]]
            except (ValueError, KeyError):
                self.blocks = []

    def add(self, b: Block) -> None:
        for old in self.blocks:          # same block learned again: count it, keep the first
            if old.type == b.type and len(old.strokes) == len(b.strokes) and abs(old.size - b.size) < 0.05 * old.size:
                old.copies += b.copies
                old.sources = (old.sources + b.sources)[-10:]
                return
        self.blocks.append(b)

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"blocks": [b.to_json() for b in self.blocks]}, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------------- pipeline step

def _layer_of(page) -> tuple | None:
    s = getattr(page, "equipment_layer", None)
    if not s or not s.startswith("rgb("):
        return None
    return tuple(round(float(v), 2) for v in s[4:-1].split(","))


def _dist(a: Box, b: Box) -> float:
    dx = max(a[0] - b[2], 0, b[0] - a[2])
    dy = max(a[1] - b[3], 0, b[1] - a[3])
    return math.hypot(dx, dy)


VESSEL_TYPES = {"KETTLE", "REACTOR", "RECEIVER", "TANK", "VESSEL", "FILTER_DRYER", "REFLUX_DRUM", "DECANTER"}


def refine_equipment(pdf, doc, library: BlockLibrary | None = None, add_unnamed: bool = True) -> dict:
    """Learn each equipment type's block from its named copies (all pages, plus blocks learned on
    earlier P&IDs), find every copy, snap each named equipment to its block's exact outline and
    add copies that have no readable name. Returns counts for the report."""
    from pidora.core.models.pid import BBox, Symbol, SymbolCategory
    strokes: dict[int, list[Stroke]] = {}
    for p in doc.pages:
        if p.index < len(pdf.pages) and p.source.value != "scanned":
            strokes[p.index] = page_strokes(pdf.pages[p.index], _layer_of(p))
    by_type: dict[str, list[list[Stroke]]] = defaultdict(list)
    sizes: dict[str, list[float]] = defaultdict(list)
    for s in doc.symbols:
        if s.category != SymbolCategory.equipment or s.page not in strokes or not s.symbol_type:
            continue
        b = s.bbox
        pad = 0.3 * max(b.w, b.h) + 4
        by_type[s.symbol_type].append(strokes_in(strokes[s.page], (b.x - pad, b.y - pad, b.x + b.w + pad, b.y + b.h + pad)))
        sizes[s.symbol_type].append(max(b.w, b.h))
    blocks: list[Block] = []
    for t, cs in by_type.items():
        blk = learn_block(t, cs, doc.filename)
        # a block must be most of the equipment, not a shared leg / nozzle / flange
        if blk is not None and blk.size >= 0.55 * sorted(sizes[t])[len(sizes[t]) // 2] and len(blk.strokes) >= 4:
            blocks.append(blk)
            if library is not None:
                library.add(blk)
    learned_types = {b.type for b in blocks}
    if library is not None:          # blocks from earlier drawings, for types not learned here
        blocks += [b for b in library.blocks if b.type not in learned_types]
    stats = {"blocks": len(blocks), "snapped": 0, "added": 0}
    for pi, S in strokes.items():
        cands: list[tuple[Box, str]] = []
        for blk in blocks:
            for box, _k, _r in find_block(S, blk):
                cands.append((box, blk.type))
        named = [s for s in doc.symbols if s.page == pi and s.category == SymbolCategory.equipment]
        used: set[int] = set()
        for s in sorted(named, key=lambda s: s.bbox.w * s.bbox.h):
            sb = (s.bbox.x, s.bbox.y, s.bbox.x + s.bbox.w, s.bbox.y + s.bbox.h)
            best = None
            for i, (cb, t) in enumerate(cands):
                if i in used or t != s.symbol_type:
                    continue
                d = _dist(sb, cb)
                if d <= 20 and (best is None or d < best[0]):
                    best = (d, i)
            if best is not None:
                cb = cands[best[1]][0]
                if (cb[2] - cb[0]) < 0.5 * s.bbox.w or (cb[3] - cb[1]) < 0.5 * s.bbox.h:
                    continue           # only part of the equipment (drive, leg, nozzle): keep the outline
                if (s.symbol_type in VESSEL_TYPES and
                        (cb[2] - cb[0]) * (cb[3] - cb[1]) > 1.8 * max(s.bbox.w * s.bbox.h, 1)):
                    continue           # the block also holds motor / nozzles / instruments: keep the vessel shell
                used.add(best[1])
                s.bbox = BBox(x=round(cb[0], 2), y=round(cb[1], 2), w=round(cb[2] - cb[0], 2), h=round(cb[3] - cb[1], 2))
                s.confidence = 1.0
                stats["snapped"] += 1
        if not add_unnamed:
            continue
        for i, (cb, t) in enumerate(cands):
            if i in used:
                continue
            boxes = [(s.bbox.x, s.bbox.y, s.bbox.x + s.bbox.w, s.bbox.y + s.bbox.h)
                     for s in doc.symbols if s.page == pi and s.category == SymbolCategory.equipment]
            if any(_overlap(cb, b) > 0.3 for b in boxes):
                continue
            doc.symbols.append(Symbol(category=SymbolCategory.equipment, symbol_type=t, page=pi,
                                      bbox=BBox(x=round(cb[0], 2), y=round(cb[1], 2), w=round(cb[2] - cb[0], 2),
                                                h=round(cb[3] - cb[1], 2)),
                                      tag_id=None, confidence=0.8, needs_review=True))
            stats["added"] += 1
    return stats


def default_library() -> BlockLibrary | None:
    try:
        from pidora.config import get_settings
        return BlockLibrary(get_settings().storage_path / "library" / "metadata" / "pid_blocks.json")
    except Exception:  # pragma: no cover
        return None
