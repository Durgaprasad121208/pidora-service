"""Run extraction on a P&ID PDF -> PIDDocument + check report.

CLI:  python -m pidora.extraction.pipeline path\\to\\drawing.pdf
"""
from __future__ import annotations

import collections
import re
import json
import sys
from pathlib import Path

import pdfplumber
from pydantic import BaseModel

import statistics

from pidora.core.models.pid import (Annotation, BBox, Line, PIDDocument, PIDPage, SourceKind, Symbol,
                                   SymbolCategory, Tag)
from pidora.extraction.geometry import (CAPACITY_RE, STREAM_RE, analyse_page, equipment_layer, valve_pipe_orientation, assign_valves, box_to_page,
                                       equipment_box, make_transform, pipe_orientation_near)
from pidora.extraction.drawing_info import parse_legend, parse_title_block, parse_title_text, words_to_lines
from pidora.extraction.ocr.tag_parser import parse_tag, INSTRUMENT_FUNCTIONS, classify
from pidora.extraction.pdf_reader import page_source
from pidora.extraction.vector_parser import find_bubbles, join_bubble_text, merge_split_tags, words_from_page


class LegendCheck(BaseModel):
    page: int
    function: str
    found: int
    legend: int | None
    status: str          # ok | check | not_in_legend
    tags: list[str]


class ExtractionReport(BaseModel):
    document: PIDDocument
    title_block: dict[str, str] = {}
    legend_checks: list[LegendCheck] = []
    scanned_pages: list[int] = []
    ocr_regions: list[str] = []

    @property
    def issues(self) -> list[LegendCheck]:
        return [c for c in self.legend_checks if c.status == "check"]


def extract(pdf_path: str | Path, ocr: bool = True) -> ExtractionReport:
    pdf_path = Path(pdf_path)
    doc = PIDDocument(filename=pdf_path.name)
    report = ExtractionReport(document=doc)
    with pdfplumber.open(pdf_path) as pdf:
        for pi, pg in enumerate(pdf.pages):
            src = page_source(pg)
            doc.pages.append(PIDPage(index=pi, width=pg.width, height=pg.height, source=src))
            if src is SourceKind.scanned:
                report.scanned_pages.append(pi)   # OCR path (later)
                continue
            raw_words = words_from_page(pg)
            bubbles = find_bubbles(pg)
            words = merge_split_tags(join_bubble_text(pg, bubbles, raw_words))
            W, H = pg.width, pg.height
            if words:
                # drawing orientation = how the tags read (long vertical line specs don't count)
                tag_angles = collections.Counter(w.angle for w in words if parse_tag(w.text))
                doc.pages[-1].text_angle = (tag_angles or collections.Counter(
                    w.angle for w in words for _ in w.text)).most_common(1)[0][0]
            empty = [b for b in bubbles if not b.text]
            ocr_words: list = []
            if ocr and len(empty) >= 5 and len(empty) >= 0.3 * len(bubbles):
                # tags drawn as strokes (SHX): read the bubbles and the page with OCR
                ocr_words = _ocr_stroked(pdf_path, pi, W, H, empty, words, doc.pages[-1].text_angle, report)
                words = words + ocr_words
            title = parse_title_block(words)
            legend = parse_legend(words)
            if ocr and "document_no" not in title and "document_no" not in report.title_block:  # title block drawn as strokes
                angle = collections.Counter(w.angle for w in words for _ in w.text).most_common(1)[0][0] if words else 0
                for k, v in parse_title_text(_ocr_title(pdf_path, pi, angle, report)).items():
                    title.setdefault(k, v)
            if ocr and len(legend) < 2:                      # legend descriptions drawn as strokes
                heads = [w for w in words if w.text.upper().startswith("LEGEND") and w.angle == 0]
                if heads:
                    h = heads[0]
                    box = (h.x0 - 0.08 * W, h.y0 - 0.01 * H, min(W, h.x1 + 0.12 * W), min(H, h.y0 + 0.55 * H))
                    ow = _ocr(pdf_path, pi, W, H, box, report, "legend")
                    legend = parse_legend(words + ow) or legend
            for k, v in title.items():
                report.title_block.setdefault(k, v)
            angle = doc.pages[-1].text_angle
            T, to_page = make_transform(angle, W, H)
            geo = analyse_page(pg, angle)                       # upright frame
            hits = classify(words)
            panel = _panel_box(words)
            hits += _bare_vessels(words, hits, panel)
            hits += _spaced_equipment(raw_words, hits, panel)
            hits += _bare_bubbles(words, hits, panel, bubbles, H)
            sizes = [h.size for h in hits if h.size] or [1.0]
            med = statistics.median(sizes)
            # equipment names are often written larger than bubble text: compare them with each other
            eq_sizes = [h.size for h in hits if h.kind == "equipment" and h.size]
            eq_med = max(med, statistics.median(eq_sizes)) if eq_sizes else med
            up = {id(h): T(h.x, h.y) for h in hits}             # tag positions, upright
            others = list(up.values())
            valve_syms = assign_valves(geo, [(h.tag, *up[id(h)]) for h in hits if h.kind == "valve"])
            seen: dict[str, object] = {}
            # the same equipment name more than once (page heading, title block, label on the
            # vessel): keep the copy that sits on a real outline
            # equipment drawn on its own colour layer (magenta on NexSys P&IDs): search outlines there
            layer = equipment_layer(pg, [(h.x, h.y) for h in hits if h.kind == "equipment"])
            geo_eq = analyse_page(pg, angle, layer) if layer else geo
            doc.pages[-1].equipment_layer = "rgb(%s)" % ",".join(f"{v:g}" for v in layer) if layer else None
            eq_box: dict[int, object] = {}
            best_of: dict[str, int] = {}
            for h in hits:
                if h.kind != "equipment" or h.size > 2.2 * eq_med or (panel and _inside(panel, h.x, h.y)):
                    continue
                eb = equipment_box(geo_eq, *up[id(h)], others, h.function) if geo_eq is not geo else None
                if eb is None or max(eb[2] - eb[0], eb[3] - eb[1]) < 8:
                    eb = equipment_box(geo, *up[id(h)], others, h.function)
                eq_box[id(h)] = eb
                good = eb is not None and (eb[2] - eb[0]) > 6 and (eb[3] - eb[1]) > 6
                score = (good, -(h.size or 0))
                cur = best_of.get(h.tag)
                if cur is None or score > best_of[h.tag + "#s"]:
                    best_of[h.tag] = id(h)
                    best_of[h.tag + "#s"] = score
            dedup: set[str] = set()
            # bubble tags first: the same tag written in a note ('CV-01') must not win over the bubble
            hits = sorted(hits, key=lambda h: not _is_bubble_word(words, h))
            for h in hits:
                if h.kind == "equipment" and best_of.get(h.tag) != id(h):
                    continue
                if h.kind != "equipment":
                    num = str(int(h.number)) if h.number.isdigit() else h.number
                    key = f"{h.prefix or ''}|{h.function}|{num}"
                    if key in dedup:
                        continue
                    dedup.add(key)
                if h.tag in seen:
                    continue
                if h.kind == "equipment" and (h.size > 2.2 * eq_med or (panel and _inside(panel, h.x, h.y))):
                    continue          # page heading or title-block copy, not a piece of equipment
                seen[h.tag] = h
                ux, uy = up[id(h)]
                box = BBox(x=h.x - 5, y=h.y - 5, w=10, h=10)   # centre of the tag text
                if h.kind == "equipment":
                    eb = eq_box.get(id(h))
                    if eb and (eb[2] - eb[0]) > 6 and (eb[3] - eb[1]) > 6:
                        pb = box_to_page(eb, to_page)
                        box = BBox(x=pb[0], y=pb[1], w=pb[2] - pb[0], h=pb[3] - pb[1])
                    doc.symbols.append(Symbol(category=SymbolCategory.equipment, symbol_type=h.function,
                                              bbox=box, page=pi, tag_id=h.tag, needs_review=eb is None))
                else:
                    anchor, orient = ("bubble" if _is_bubble_word(words, h) else "text"), None
                    vs = valve_syms.get(h.tag)
                    if vs:
                        pb = box_to_page(vs.box, to_page)
                        box = BBox(x=pb[0], y=pb[1], w=pb[2] - pb[0], h=pb[3] - pb[1])
                        # the HMI valve follows the pipe it sits on (the P&ID symbol may be drawn turned)
                        anchor, orient = "symbol", valve_pipe_orientation(geo, vs.box) or vs.orientation
                    elif h.kind == "valve":
                        orient = pipe_orientation_near(geo, ux, uy)
                    doc.tags.append(Tag(text=h.tag, function=h.function, loop=h.number, bbox=box, page=pi,
                                        anchor=anchor, orientation=orient))
            # continuous pipe runs (lines + polylines, joined), stored in page coordinates
            for a, b in geo.pipes:
                (ax, ay), (bx, by) = to_page(*a), to_page(*b)
                if not (panel and _inside(panel, ax, ay) and _inside(panel, bx, by)):
                    doc.lines.append(Line(points=[(round(ax, 2), round(ay, 2)), (round(bx, 2), round(by, 2))],
                                          kind="pipe", page=pi))
            # stream names and capacities (phrases rebuilt from words on one line)
            for text, x, y, ang, size in _phrases(raw_words + [w for w in ocr_words if w.u1]):
                kind = "stream" if STREAM_RE.match(text) else "capacity" if CAPACITY_RE.match(text) else None
                if kind and len(text) <= 28 and size <= 2.2 * med and not (panel and _inside(panel, x, y)):
                    doc.annotations.append(Annotation(text=text, kind=kind, x=round(x, 2), y=round(y, 2),
                                                      angle=ang, size=round(size, 2), page=pi))
            # 'TT01' next to 'H/ANFD-001/TT01' is the same instrument
            prefixed = {h.tag.rsplit("/", 1)[-1] for h in seen.values() if getattr(h, "prefix", None) and "/" in h.tag}
            for t in [t for t, h in seen.items() if not getattr(h, "prefix", None) and t in prefixed]:
                del seen[t]
            doc.tags = [t for t in doc.tags if not (t.page == pi and t.text in prefixed)]
            counts = collections.Counter(h.function for h in seen.values())
            for fn in sorted(set(counts) | set(legend)):
                found, leg = counts.get(fn, 0), legend.get(fn)
                status = "not_in_legend" if leg is None else ("ok" if found == leg else "check")
                report.legend_checks.append(LegendCheck(
                    page=pi, function=fn, found=found, legend=leg, status=status,
                    tags=sorted(t for t, h in seen.items() if h.function == fn)))
        # every pump / receiver / condenser is a copy of the same CAD block: learn the blocks from
        # the named equipment, snap each one to its exact outline and add copies without a name
        try:
            from pidora.extraction.blocks import default_library, refine_equipment
            lib = default_library()
            st = refine_equipment(pdf, doc, lib)
            if lib is not None:
                lib.save()
            report.ocr_regions.append(f"blocks: {st['blocks']} learned, {st['snapped']} outlines snapped, "
                                      f"{st['added']} unnamed equipment found")
        except Exception as e:  # pragma: no cover - never lose the extraction for this step
            report.ocr_regions.append(f"blocks: skipped ({e.__class__.__name__})")
    t = report.title_block
    doc.drawing_number, doc.revision = t.get("document_no"), t.get("revision")
    return report


_PANEL_WORDS = {"PMO:", "CLIENT:", "TITLE:", "TITLE:-", "DOCUMENT", "REVISION:", "PROJECT", "LEGEND", "LEGENDS",
                "SHEET:", "PREPARED", "APPROVED", "REVIEWED"}


def _panel_box(words):
    """Bounding box of the title block / legend panel (so its texts are not treated as drawing items)."""
    ws = [w for w in words if w.text.upper() in _PANEL_WORDS]
    if len(ws) < 3:
        return None
    mx = statistics.median(w.cx for w in ws)
    my = statistics.median(w.cy for w in ws)
    spread = max(max(w.x1 for w in ws) - min(w.x0 for w in ws), max(w.y1 for w in ws) - min(w.y0 for w in ws))
    ws = [w for w in ws if abs(w.cx - mx) + abs(w.cy - my) <= 0.75 * spread] or ws   # drop far-away outliers
    return (min(w.x0 for w in ws) - 15, min(w.y0 for w in ws) - 15, max(w.x1 for w in ws) + 40, max(w.y1 for w in ws) + 15)


def _inside(b, x, y) -> bool:
    return b[0] <= x <= b[2] and b[1] <= y <= b[3]


def _is_bubble_word(words, h) -> bool:
    return any(w.text.upper() == h.tag and w.u == 0 and w.u1 == 0 for w in words)


def _phrases(words):
    """Join words on the same text line into phrases ('Drain' 'Point' -> 'Drain Point')."""
    out = []
    for ang in {w.angle for w in words}:
        ws = sorted([w for w in words if w.angle == ang], key=lambda w: w.v)
        rows: list[list] = []
        for w in ws:                     # rows: words whose baselines are close
            if rows and abs(w.v - rows[-1][-1].v) <= 0.6 * max(w.size, 1):
                rows[-1].append(w)
            else:
                rows.append([w])
        for row in rows:
            row.sort(key=lambda w: w.u)
            cur = []
            for w in row + [None]:
                if cur and (w is None or w.u - cur[-1].u1 > 1.2 * max(w.size, 1) or abs(w.size - cur[-1].size) > 0.35 * max(w.size, cur[-1].size)):
                    x0 = min(c.x0 for c in cur); x1 = max(c.x1 for c in cur)
                    y0 = min(c.y0 for c in cur); y1 = max(c.y1 for c in cur)
                    out.append((" ".join(c.text for c in cur), (x0 + x1) / 2, (y0 + y1) / 2, ang, max(c.size for c in cur)))
                    cur = []
                if w is not None:
                    cur.append(w)
    return out


_BARE_VESSELS = {"REC": "RECEIVER", "RDR": "REFLUX_DRUM", "RFD": "REFLUX_DRUM", "KETTLE": "KETTLE",
                 "DECANTER": "DECANTER", "RECEIVER": "RECEIVER", "REACTOR": "REACTOR"}
_CAPACITY = re.compile(r"^\d+(?:\.\d+)?\s?(?:KL|M3|L)$", re.I)


def _bare_vessels(words, hits, panel) -> list:
    """Vessels labelled only 'REC 3.0KL' / 'RDR 2.0KL' (no number): name them REC-1, REC-2 ..."""
    from pidora.extraction.ocr.tag_parser import TagHit
    caps = [w for w in words if _CAPACITY.match(w.text.strip())]
    taken = {h.tag for h in hits}
    count: dict[str, int] = {}
    out = []
    for w in sorted(words, key=lambda w: (w.cy, w.cx)):
        code = w.text.strip().upper()
        if code not in _BARE_VESSELS or (panel and _inside(panel, w.cx, w.cy)):
            continue
        reach = 8 * max(w.size, 2)
        if not any(abs(c.cx - w.cx) + abs(c.cy - w.cy) <= reach for c in caps):
            continue                     # a vessel name comes with its capacity
        count[code] = count.get(code, 0) + 1
        tag = f"{code}-{count[code]}"
        while tag in taken:
            count[code] += 1
            tag = f"{code}-{count[code]}"
        taken.add(tag)
        out.append(TagHit(tag, _BARE_VESSELS[code], str(count[code]), "equipment", w.cx, w.cy, None, w.size))
    return out


# sensors drawn as a bubble with only the function in it (no loop number)
_BARE_BUBBLE = {"O2", "LEL", "H2", "H2S", "RD", "PH", "CO", "NH3", "CL2"}


def _legend_column(bubbles) -> list:
    """Symbols of a legend table: 4+ circles stacked in one exact column."""
    cols: dict[int, list] = collections.defaultdict(list)
    for b in bubbles:
        cols[round(b.cx / 1.5)].append(b)
    return [b for g in cols.values() if len(g) >= 4 for b in g]


def _bare_bubbles(words, hits, panel=None, bubbles=(), page_h: float = 0) -> list:
    """'O2', 'LEL', 'H2' alone in an instrument bubble: name them O2-01, LEL-01, LEL-02 ...
    Only words inside a drawn circle count, and not the symbols of the legend table."""
    from pidora.extraction.ocr.tag_parser import TagHit
    taken = {h.tag for h in hits}
    legend = _legend_column(bubbles)
    circles = [b for b in bubbles if b not in legend]

    def in_circle(w):     # bubbles and words: page coordinates, y down
        return any(b.x0 - 1 <= w.cx <= b.x1 + 1 and b.y0 - 1 <= w.cy <= b.y1 + 1 for b in circles)

    found = [w for w in words if w.text.strip().upper() in _BARE_BUBBLE and in_circle(w)
             and not (panel and _inside(panel, w.cx, w.cy))]
    count: dict[str, int] = {}
    out = []
    for w in sorted(found, key=lambda w: (w.cy, w.cx)):
        fn = w.text.strip().upper()
        count[fn] = count.get(fn, 0) + 1
        tag = f"{fn}-{count[fn]:02d}"
        if tag in taken:
            continue
        out.append(TagHit(tag, fn, f"{count[fn]:02d}", "instrument", w.cx, w.cy, None, w.size))
    return out


def _spaced_equipment(raw_words, hits, panel) -> list:
    """Equipment names written with spaces: 'L/SSR - 001' -> L/SSR-001. Added even when the
    name was also read elsewhere (title block, heading): the copy on a real outline wins later."""
    from pidora.extraction.ocr.tag_parser import parse_tag
    taken: set[str] = set()
    out = []
    for text, x, y, _ang, size in _phrases(raw_words):
        if " " not in text or (panel and _inside(panel, x, y)):
            continue
        t = re.sub(r"\s*([-/])\s*", r"\1", text.strip())
        h = parse_tag(t)
        if h and h.kind == "equipment" and h.tag not in taken:
            h.x, h.y, h.size = x, y, size
            taken.add(h.tag)
            out.append(h)
    return out


def _ocr_stroked(pdf_path, pi, W, H, empty_bubbles, words, angle, report) -> list:
    """OCR words for a page whose text is drawn as strokes: one per empty bubble, plus the rest
    of the page (equipment names, stream texts) where no real text is."""
    try:
        from pidora.extraction.ocr.engine import ocr_bubbles, ocr_page_words
        out = ocr_bubbles(pdf_path, pi, W, H, empty_bubbles, angle)
        taken = [(w.x0, w.y0, w.x1, w.y1) for w in words] + [(b.x0, b.y0, b.x1, b.y1) for b in empty_bubbles]

        def free(w):
            cx, cy = w.cx, w.cy
            return not any(b[0] - 1 <= cx <= b[2] + 1 and b[1] - 1 <= cy <= b[3] + 1 for b in taken)

        out += [w for w in ocr_page_words(pdf_path, pi, W, H, angle) if free(w)]
        report.ocr_regions.append(f"page {pi + 1}: drawing ({len(out)} words)")
        return out
    except Exception as e:  # Tesseract missing / failed: keep the vector result
        report.ocr_regions.append(f"page {pi + 1}: drawing OCR failed ({e.__class__.__name__})")
        return []


def _ocr(pdf_path, pi, W, H, box, report, label):
    try:
        from pidora.extraction.ocr.engine import ocr_region
        words = ocr_region(pdf_path, pi, W, H, box)
        report.ocr_regions.append(f"page {pi + 1}: {label}")
        return words
    except Exception as e:  # Tesseract missing etc. -> continue without OCR
        report.ocr_regions.append(f"page {pi + 1}: {label} OCR failed ({e.__class__.__name__})")
        return []


def _ocr_title(pdf_path, pi, angle, report) -> str:
    try:
        from pidora.extraction.ocr.engine import ocr_title_text
        report.ocr_regions.append(f"page {pi + 1}: title")
        return ocr_title_text(pdf_path, pi, angle)
    except Exception as e:
        report.ocr_regions.append(f"page {pi + 1}: title OCR failed ({e.__class__.__name__})")
        return ""


def print_report(r: ExtractionReport) -> None:
    print(f"\n{r.document.filename}")
    for k, v in r.title_block.items():
        print(f"  {k:12} {v}")
    page = None
    for c in r.legend_checks:
        if c.page != page:
            page = c.page
            print(f"\n  Page {page + 1}            found  legend")
        mark = {"ok": "OK", "check": "CHECK", "not_in_legend": ""}[c.status]
        name = INSTRUMENT_FUNCTIONS.get(c.function, c.function.lower().replace("_", " "))
        print(f"  {c.function[:6]:6} {name[:24]:24} {c.found:3}  {c.legend if c.legend is not None else '-':>4}  {mark:5} {', '.join(c.tags)}")
    print(f"\n  Tags: {len(r.document.tags)}   Equipment: {len(r.document.symbols)}   Items to check: {len(r.issues)}")
    if r.ocr_regions:
        print(f"  OCR used: {', '.join(r.ocr_regions)}")
    if r.scanned_pages:
        print(f"  Scanned pages (need OCR): {[p + 1 for p in r.scanned_pages]}")


def _collect(args: list[str]) -> list[Path]:
    files: list[Path] = []
    for a in args:
        p = Path(a)
        if p.is_dir():
            files += sorted(p.glob("*.pdf"))
        elif p.is_file():
            files.append(p)
        else:
            print(f"  Not found: {p}")
    return files


if __name__ == "__main__":
    targets = sys.argv[1:] or [str(Path(__file__).resolve().parents[2] / "storage" / "uploads")]
    pdfs = _collect(targets)
    if not pdfs:
        print("No PDF files found. Usage: python -m pidora.extraction.pipeline <file.pdf | folder>")
        print("With no argument, all PDFs in storage\\uploads are processed.")
        sys.exit(1)
    for pdf in pdfs:
        rep = extract(pdf)
        print_report(rep)
        out = pdf.with_suffix(".extraction.json")
        out.write_text(json.dumps(rep.model_dump(mode="json"), indent=2), encoding="utf-8")
        print(f"  Saved: {out}")
