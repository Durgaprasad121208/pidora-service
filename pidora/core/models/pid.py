"""PIDDocument, Symbol, Tag, Line, Connection: what extraction produces from a P&ID."""
from __future__ import annotations

from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, Field

__all__ = ["BBox", "SourceKind", "SymbolCategory", "Tag", "Symbol", "Line",
           "Connection", "PIDPage", "PIDDocument", "Annotation"]


def _id() -> str:
    return uuid4().hex[:12]


class BBox(BaseModel):
    """Box in drawing coordinates (PDF points, origin top-left)."""
    x: float
    y: float
    w: float
    h: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2, self.y + self.h / 2)


class SourceKind(str, Enum):
    vector = "vector"
    scanned = "scanned"


class SymbolCategory(str, Enum):
    equipment = "equipment"      # tank, vessel, pump, exchanger
    valve = "valve"
    instrument = "instrument"    # TT, PT, FT, LT ...
    connector = "connector"      # off-page connector
    fitting = "fitting"          # reducer, strainer
    unknown = "unknown"


class Tag(BaseModel):
    id: str = Field(default_factory=_id)
    text: str                      # e.g. "TT-101"
    function: str | None = None    # e.g. "TT"
    loop: str | None = None        # e.g. "101"
    bbox: BBox
    confidence: float = 1.0
    page: int = 0
    anchor: str = "text"           # text | bubble | symbol  (what bbox points at)
    orientation: str | None = None # valves: "h" / "v" = direction of the pipe


class Symbol(BaseModel):
    id: str = Field(default_factory=_id)
    category: SymbolCategory = SymbolCategory.unknown
    symbol_type: str | None = None   # library id, e.g. "pump_centrifugal"
    bbox: BBox
    rotation: float = 0.0
    tag_id: str | None = None
    confidence: float = 1.0
    page: int = 0
    needs_review: bool = False


class Line(BaseModel):
    id: str = Field(default_factory=_id)
    points: list[tuple[float, float]]
    kind: str = "process"            # process | signal | pneumatic
    line_number: str | None = None   # e.g. 2"-WFI-101-SS316
    page: int = 0


class Connection(BaseModel):
    from_symbol: str
    to_symbol: str
    line_id: str | None = None
    from_port: str | None = None
    to_port: str | None = None


class Annotation(BaseModel):
    """Free text on the drawing that matters for the HMI: stream names, capacities."""
    text: str
    kind: str          # stream | capacity
    x: float
    y: float
    angle: int = 0
    size: float = 0
    page: int = 0


class PIDPage(BaseModel):
    index: int
    width: float
    height: float
    source: SourceKind
    image_path: str | None = None
    text_angle: int = 0          # dominant text direction (0, 90, -90, 180); drawing is rotated if not 0
    equipment_layer: str | None = None   # colour the equipment is drawn in (e.g. rgb(1,0,1) magenta)


class PIDDocument(BaseModel):
    id: str = Field(default_factory=_id)
    filename: str
    drawing_number: str | None = None
    revision: str | None = None
    pages: list[PIDPage] = []
    tags: list[Tag] = []
    symbols: list[Symbol] = []
    lines: list[Line] = []
    connections: list[Connection] = []
    annotations: list[Annotation] = []

    def low_confidence(self, threshold: float = 0.8) -> list[Tag | Symbol]:
        return [i for i in [*self.tags, *self.symbols]
                if i.confidence < threshold or getattr(i, "needs_review", False)]
