"""SymbolDef, ConnectionPoint, SymbolMapping: the SVG symbol library."""
from __future__ import annotations

from pydantic import BaseModel

__all__ = ["ConnectionPoint", "SymbolState", "PlatformMapping", "SymbolDef"]


class ConnectionPoint(BaseModel):
    name: str                 # inlet, outlet, signal
    x: float                  # 0..1 relative to symbol width
    y: float                  # 0..1 relative to symbol height


class SymbolState(BaseModel):
    name: str                 # running, stopped, fault, open, closed
    fill: str | None = None   # colour applied to the SVG's state parts
    blink: bool = False


class PlatformMapping(BaseModel):
    """How this symbol is created on a target platform."""
    object_type: str          # e.g. WinCC library object or Movicon symbol name
    library_path: str | None = None
    properties: dict[str, str] = {}


class SymbolDef(BaseModel):
    id: str                   # e.g. "pump_centrifugal"
    name: str
    category: str
    svg_file: str             # file name in storage/library/svg
    default_width: float = 60
    default_height: float = 60
    connection_points: list[ConnectionPoint] = []
    states: list[SymbolState] = []
    tag_types: list[str] = [] # ISA functions it binds to, e.g. ["PT", "TT"]
    wincc: PlatformMapping | None = None
    movicon: PlatformMapping | None = None
    version: int = 1
    approved: bool = False
