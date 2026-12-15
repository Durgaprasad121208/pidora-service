"""PIDORA type (XV, CV, PUMP, REACTOR ...) -> exact library icon for each platform."""
from __future__ import annotations

import json
from pathlib import Path

from pidora.library.catalog import IconEntry, default_paths, load_catalog


DEFAULT_MAP = Path(__file__).with_name("default_symbol_map.json")


def map_path() -> Path:
    """Project map in storage/library/metadata; created from the default on first use."""
    p = default_paths()[1].parent / "symbol_map.json"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(DEFAULT_MAP.read_text(encoding="utf-8"), encoding="utf-8")
    return p


class SymbolMap:
    def __init__(self, path: Path | None = None, catalog: dict[str, IconEntry] | None = None):
        self.path = path or map_path()
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self.catalog = catalog if catalog is not None else load_catalog()

    def icon(self, ptype: str, platform: str) -> IconEntry | None:
        """platform: 'wincc' or 'movicon'. Follows 'same_as' links (APT -> PT)."""
        types, seen = self.data["types"], set()
        t = types.get(ptype)
        while t and "same_as" in t and t["same_as"] not in seen:
            seen.add(t["same_as"]); t = types.get(t["same_as"])
        icon_id = t.get(platform) if t else None
        return self.catalog.get(icon_id) if icon_id else None

    def missing(self) -> list[str]:
        """Types without an icon on WinCC or Movicon (need a choice)."""
        return [f"{k}:{p}" for k in self.data["types"] for p in ("wincc", "movicon") if self.icon(k, p) is None]

    def set(self, ptype: str, platform: str, icon_id: str) -> None:
        if icon_id not in self.catalog:
            raise KeyError(f"Unknown icon id: {icon_id}")
        t = self.data["types"].setdefault(ptype, {"name": ptype})
        t.pop("same_as", None)
        t[platform] = icon_id
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
