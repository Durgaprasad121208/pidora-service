"""Screen, ScreenObject, Pipe, TagBinding: the neutral screen model every exporter reads."""
from __future__ import annotations

from uuid import uuid4

from pydantic import BaseModel, Field

__all__ = ["StateRule", "TagBinding", "ScreenObject", "Pipe", "TextLabel", "Screen"]


def _id() -> str:
    return uuid4().hex[:12]


class StateRule(BaseModel):
    """When the bound tag matches `condition`, show symbol state `state`."""
    condition: str            # e.g. "== 1", "> 80"
    state: str                # e.g. "running", "alarm"


class TagBinding(BaseModel):
    tag: str                  # HMI tag name, e.g. "TT_101_PV"
    property: str = "value"   # value | state | setpoint
    rules: list[StateRule] = []


class ScreenObject(BaseModel):
    id: str = Field(default_factory=_id)
    kind: str = "symbol"      # equipment | valve | display | symbol
    symbol_id: str            # PIDORA type (XV, PUMP, TT ...); icon comes from the symbol map
    x: float                  # screen pixels
    y: float
    width: float
    height: float
    rotation: float = 0.0
    label: str | None = None  # e.g. "P-101"
    bindings: list[TagBinding] = []
    source_symbol: str | None = None   # PID Symbol.id it came from (traceability)
    unit: str | None = None            # displays: engineering unit (°C, bar, %, kg/h)
    fit: str = "contain"               # icon scaling: contain | fill (equipment follows the P&ID outline)
    color: str | None = None           # colour override, '#22c55e' (valves/pumps: closed-state colour)
    icon: str | None = None            # icon override: 'movicon:VESSEL' or 'lib:<library icon id>'
    description: str | None = None     # service text, e.g. from the MIL ('N2 Inlet')
    shape: str | None = None           # body read from the P&ID: horizontal | horizontal_coil | vertical


class Pipe(BaseModel):
    id: str = Field(default_factory=_id)
    points: list[tuple[float, float]]
    from_object: str | None = None
    to_object: str | None = None
    medium: str | None = None          # e.g. WFI, steam
    flow_arrow: bool = True


class TextLabel(BaseModel):
    id: str = Field(default_factory=_id)
    text: str
    x: float
    y: float
    size: float = 12
    kind: str = "text"        # title | stream | text
    anchor: str = "start"     # start | middle | end


class Screen(BaseModel):
    id: str = Field(default_factory=_id)
    name: str
    width: int = 1920
    height: int = 1080
    background: str = "#D9D9D9"        # ISA-101 style grey
    pipe_width: float = 4
    pipe_color: str = "#000000"
    objects: list[ScreenObject] = []
    pipes: list[Pipe] = []             # the pipes shown / exported (one of the two below)
    clean_pipes: list[Pipe] = []       # simplified HMI routing: stream -> valve -> vessel
    drawing_pipes: list[Pipe] = []     # pipes traced from the P&ID, as drawn
    routing: str = "clean"             # which set `pipes` holds: clean | drawing
    texts: list[TextLabel] = []
    source_pid: str | None = None
    version: int = 1
