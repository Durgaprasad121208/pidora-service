"""Index the whole SVG icon library (WinCC Industry Graphic Library, Movicon symbols, custom).

The icon files are used exactly as they are. The catalog only records where each file is and
what it is, so PIDORA can show it in the preview and reference the same icon in exports.

CLI:  python -m pidora.library.catalog            (scans storage/library/svg)
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from pydantic import BaseModel

LIBRARIES = {  # top folder -> library id
    "IndustryGraphicLibraryV2.0": "wincc_igl_v2",
    "IndustryGraphicLibrary": "wincc_igl_v1",
    "Symbols": "movicon",
    "Built-in Custom": "custom",
}
PLATFORM = {"wincc_igl_v2": "wincc", "wincc_igl_v1": "wincc", "movicon": "movicon", "custom": "custom"}


class IconParam(BaseModel):
    name: str
    type: str
    default: str | None = None


class IconEntry(BaseModel):
    id: str                    # stable id from the relative path
    name: str                  # file name without .svg
    library: str               # wincc_igl_v2 | wincc_igl_v1 | movicon | custom
    platform: str              # wincc | movicon | custom
    category: str              # e.g. "Valves", "General/Pumps"
    path: str                  # relative to the svg root, forward slashes
    width: float | None = None
    height: float | None = None
    dynamic: bool = False      # WinCC dynamic SVG (hmi-bind parameters)
    params: list[IconParam] = []
    bytes: int = 0


_VIEWBOX = re.compile(r'viewBox\s*=\s*"\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)')
_W = re.compile(r'<svg[^>]*?\swidth\s*=\s*"([\d.]+)')
_H = re.compile(r'<svg[^>]*?\sheight\s*=\s*"([\d.]+)')
_PARAM = re.compile(r'<hmi:paramDef\s+name="([^"]+)"\s+type="([^"]+)"(?:\s+default="([^"]*)")?')


def slug(rel: str) -> str:
    s = re.sub(r"\.svg$", "", rel, flags=re.I)
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    return s


def index_file(root: Path, f: Path) -> IconEntry | None:
    rel = f.relative_to(root).as_posix()
    parts = rel.split("/")
    lib = LIBRARIES.get(parts[0])
    if lib is None:
        lib, cat = "custom", "/".join(parts[:-1]) or "Custom"
    else:
        cat = "/".join(parts[1:-1]) or parts[0]
    try:
        head = f.read_text(encoding="utf-8", errors="ignore")[:20000]
    except OSError:
        return None
    w = h = None
    m = _VIEWBOX.search(head)
    if m:
        w, h = float(m.group(1)), float(m.group(2))
    else:
        mw, mh = _W.search(head), _H.search(head)
        if mw and mh:
            w, h = float(mw.group(1)), float(mh.group(1))
    dynamic = "<hmi:self" in head
    params = [IconParam(name=n, type=t, default=d) for n, t, d in _PARAM.findall(head)] if dynamic else []
    return IconEntry(id=slug(rel), name=f.stem, library=lib, platform=PLATFORM[lib], category=cat,
                     path=rel, width=w, height=h, dynamic=dynamic, params=params, bytes=f.stat().st_size)


def build_catalog(svg_root: Path) -> list[IconEntry]:
    out, seen = [], set()
    for f in sorted(svg_root.rglob("*.svg")):
        e = index_file(svg_root, f)
        if e is None:
            continue
        base, n = e.id, 2
        while e.id in seen:            # keep ids unique
            e.id = f"{base}_{n}"; n += 1
        seen.add(e.id)
        out.append(e)
    return out


def default_paths() -> tuple[Path, Path]:
    try:
        from pidora.config import get_settings
        lib = get_settings().storage_path / "library"
    except Exception:
        lib = Path(__file__).resolve().parents[2] / "storage" / "library"
    return lib / "svg", lib / "metadata" / "catalog.json"


def load_catalog(path: Path | None = None) -> dict[str, IconEntry]:
    path = path or default_paths()[1]
    data = json.loads(path.read_text(encoding="utf-8"))
    return {d["id"]: IconEntry(**d) for d in data["icons"]}


if __name__ == "__main__":
    root, out = default_paths()
    if len(sys.argv) > 1:
        root = Path(sys.argv[1])
    if not root.exists():
        print(f"SVG folder not found: {root}"); sys.exit(1)
    icons = build_catalog(root)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"root": str(root), "count": len(icons),
                               "icons": [i.model_dump() for i in icons]}, indent=1), encoding="utf-8")
    from collections import Counter
    print(f"Indexed {len(icons)} icons from {root}")
    for lib, n in Counter(i.library for i in icons).most_common():
        print(f"  {lib:14} {n}")
    print(f"  dynamic WinCC icons: {sum(i.dynamic for i in icons)}")
    print(f"Saved: {out}")
