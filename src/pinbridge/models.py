"""Chip-agnostic intermediate representation (IR) for PinBridge-EDA (board_spec.json)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

MIL_TO_MM = 0.0254


def mil_to_mm(mil: float) -> float:
    """Convert mils (0.001 inch) to millimeters."""
    return round(mil * MIL_TO_MM, 4)


@dataclass
class ProjectMeta:
    name: str
    root_dir: str
    eprj3_file: str
    format_type: str = "folder"
    edit_version: str = ""
    schematic_mode: str = "unknown"  # "bare_mcu" | "core_board" | "empty" | "unknown"
    schematic_sheets: list[str] = field(default_factory=list)
    pcb_files: list[str] = field(default_factory=list)


@dataclass
class SchematicPin:
    pin_id: str
    pin_number: str
    pin_name: str
    pin_type: str
    world_x: float
    world_y: float
    net: str = ""
    no_connect: bool = False


@dataclass
class SchematicComponent:
    id: str
    designator: str
    name: str
    value: str
    sheet: str
    x: float
    y: float
    rotation: float
    is_mirror: bool
    device_uuid: str = ""
    symbol_uuid: str = ""
    footprint_uuid: str = ""
    lcsc_part: str = ""
    manufacturer_part: str = ""
    footprint_name: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)
    pins: list[SchematicPin] = field(default_factory=list)


@dataclass
class NetPinRef:
    designator: str
    pin_number: str
    pin_name: str
    sheet: str


@dataclass
class NetConnection:
    net_name: str
    nodes: list[NetPinRef] = field(default_factory=list)


@dataclass
class SchematicNetLabel:
    primitive_id: str
    wire_id: str
    net_name: str
    schematic_name: str
    page_name: str
    x: float
    y: float
    rotation: float = 0.0
    visible: bool = True
    attached_pins: list[str] = field(default_factory=list)


@dataclass
class PcbLayer:
    layer_id: int
    name: str
    layer_type: str
    used: bool


@dataclass
class PcbPad:
    pad_id: str
    num: str
    world_x: float
    world_y: float
    layer_id: int
    net: str
    shape: str = ""
    width_mil: float = 0.0
    height_mil: float = 0.0
    hole_mil: float = 0.0
    plated: bool = True


@dataclass
class PcbComponent:
    id: str
    designator: str
    layer_id: int
    x: float
    y: float
    angle: float
    device_uuid: str = ""
    footprint_uuid: str = ""
    lcsc_part: str = ""
    pads: list[PcbPad] = field(default_factory=list)


@dataclass
class PcbTrack:
    id: str
    kind: str  # "LINE" | "ARC"
    net: str
    layer_id: int
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    width_mil: float
    length_mil: float
    length_mm: float
    angle: float = 0.0
    arc_type: str = ""


@dataclass
class PcbVia:
    id: str
    net: str
    x: float
    y: float
    hole_diameter_mil: float
    via_diameter_mil: float
    via_type: str = "NORMAL"


@dataclass
class PcbCopperPour:
    id: str
    name: str
    net: str
    layer_id: int
    order: int
    pour_type: str
    outline_path: list[Any] = field(default_factory=list)
    # Each pourFill island is [outer_ring, hole_ring_1, ...], scaled to mil
    filled_paths_mil: list[list[list[Any]]] = field(default_factory=list)
    bbox_mil: list[float] = field(default_factory=list)  # [min_x, min_y, max_x, max_y]


@dataclass
class PcbRegion:
    id: str
    layer_id: int
    prohibit_types: list[str] = field(default_factory=list)
    path: list[Any] = field(default_factory=list)


@dataclass
class PcbNetInfo:
    name: str
    differential_name: str | None = None
    is_positive_net: bool = False
    equal_length_group: str | None = None
    total_length_mil: float = 0.0
    total_length_mm: float = 0.0
    via_count: int = 0


@dataclass
class BoardSpec:
    project: ProjectMeta
    schematic_components: list[SchematicComponent] = field(default_factory=list)
    schematic_nets: list[NetConnection] = field(default_factory=list)
    schematic_net_labels: list[SchematicNetLabel] = field(default_factory=list)
    pcb_layers: list[PcbLayer] = field(default_factory=list)
    pcb_board_outlines: list[list[Any]] = field(default_factory=list)
    pcb_net_infos: list[PcbNetInfo] = field(default_factory=list)
    pcb_components: list[PcbComponent] = field(default_factory=list)
    pcb_tracks: list[PcbTrack] = field(default_factory=list)
    pcb_vias: list[PcbVia] = field(default_factory=list)
    pcb_pours: list[PcbCopperPour] = field(default_factory=list)
    pcb_regions: list[PcbRegion] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def write_json(self, output_path: str | Path) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(self.to_json(), encoding="utf-8")
        return out
