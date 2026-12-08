"""Parser for JLCEDA Pro / EasyEDA Pro `.eprj3` folder-based projects.

Verified format rules (against JLCEDA Pro V4.1.126 `doc format` & real boards):
1. Source files (`.esch2`, `.epcb2`) are multi-document DOCHEAD streams where each
   line is `<header_json>||<payload_json>|` (trailing `|` may be omitted on last line).
2. Embedded library documents (`SYMBOL`, `FOOTPRINT`, `DEVICE`, `BLOB`, `FONT`)
   precede the main `SCH_PAGE` or `PCB` document inside the same stream.
3. Schematic coordinates are in `0.01 inch` (`10 mil`), Y-up (`yAxisDirection: "up"`).
   Component pin transform: mirror X first (`x = -lx if isMirror else lx`),
   then rotate CCW by `rotation` degrees, then translate by `(cx, cy)`.
4. PCB coordinates are in `mil` (`0.001 inch`, 1 mil = 0.0254 mm), Y-up.
   Bottom-layer (`layerId == 2`) footprint pad transform: mirror Y locally (`ly = -ly`),
   then rotate CCW by `angle` degrees, then translate by `(cx, cy)`.
5. `POURED` cached fill polygons are stored in `10-mil` units (multiply coordinates by
   10.0 to align with PCB `mil` coordinates).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys
from typing import Any

from pinbridge.models import (
    BoardSpec,
    NetConnection,
    NetPinRef,
    PcbComponent,
    PcbCopperPour,
    PcbLayer,
    PcbNetInfo,
    PcbPad,
    PcbRegion,
    PcbTrack,
    PcbVia,
    ProjectMeta,
    SchematicComponent,
    SchematicNetLabel,
    SchematicPin,
    mil_to_mm,
)

# Symbolic / non-electronic docType markers inside SYMBOL META records
SYMBOL_DOC_ELECTRONIC = 2
SYMBOL_DOC_NETFLAG = 18
SYMBOL_DOC_SHEET = 20

_COORD_SCALE = 1000  # 0.001 unit snap precision for schematic spatial matching


@dataclass
class _DocSection:
    doc_type: str
    head: dict[str, Any]
    records: list[tuple[dict[str, Any], dict[str, Any]]]


def _parse_stream_docs(file_path: Path) -> list[_DocSection]:
    """Parse a `.esch2` or `.epcb2` DOCHEAD-delimited record stream."""
    docs: list[_DocSection] = []
    current: _DocSection | None = None
    text = file_path.read_text(encoding="utf-8")

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.rstrip("|").strip()
        if not line:
            continue
        if "||" in line:
            h_str, p_str = line.split("||", 1)
            header = json.loads(h_str)
            payload = json.loads(p_str)
        else:
            header = json.loads(line)
            payload = {}

        if header.get("type") == "DOCHEAD":
            current = _DocSection(
                doc_type=str(payload.get("docType", "UNKNOWN")),
                head=payload,
                records=[],
            )
            docs.append(current)
        elif current is not None:
            current.records.append((header, payload))
        else:
            raise ValueError(f"{file_path}:{line_no}: record found before DOCHEAD")

    return docs


def _normalize_input_path(target: str | Path) -> Path:
    """Translate Windows drive paths (e.g. D:\\...) to /mnt/d/... when running under Linux/WSL."""
    raw = str(target)
    if sys.platform != "win32":
        norm = raw.replace("\\", "/")
        if len(norm) >= 3 and norm[1] == ":" and norm[2] == "/" and norm[0].isalpha():
            return Path(f"/mnt/{norm[0].lower()}/{norm[3:]}")
    return Path(target)


def _resolve_project_paths(target: str | Path) -> tuple[Path, Path]:
    """Accept either a `.eprj3` file path or the project root folder."""
    p = _normalize_input_path(target)
    if p.is_file() and p.suffix == ".eprj3":
        return p.parent, p
    if p.is_dir():
        direct = p / f"{p.name}.eprj3"
        if direct.is_file():
            return p, direct
        matches = sorted(p.glob("*.eprj3"))
        if matches:
            return p, matches[0]
    raise FileNotFoundError(f"Cannot locate .eprj3 project at: {target}")


def _transform_sch_point(
    lx: float, ly: float, cx: float, cy: float, rotation_deg: float, is_mirror: bool
) -> tuple[float, float]:
    x = -lx if is_mirror else lx
    y = ly
    rad = math.radians(rotation_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    return (
        round(cx + x * cos_a - y * sin_a, 4),
        round(cy + x * sin_a + y * cos_a, 4),
    )


def _transform_pcb_pad(
    lx: float, ly: float, cx: float, cy: float, angle_deg: float, comp_layer_id: int
) -> tuple[float, float]:
    x = lx
    y = -ly if comp_layer_id == 2 else ly
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    return (
        round(cx + x * cos_a - y * sin_a, 4),
        round(cy + x * sin_a + y * cos_a, 4),
    )


def _snap_key(x: float, y: float) -> tuple[int, int]:
    return (round(x * _COORD_SCALE), round(y * _COORD_SCALE))


def _point_on_axis_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float, tol: float = 0.05
) -> bool:
    """Check whether point (px, py) lies on line segment (x1,y1)-(x2,y2)."""
    min_x, max_x = min(x1, x2) - tol, max(x1, x2) + tol
    min_y, max_y = min(y1, y2) - tol, max(y1, y2) + tol
    if not (min_x <= px <= max_x and min_y <= py <= max_y):
        return False
    dx, dy = x2 - x1, y2 - y1
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq < 1e-9:
        return math.hypot(px - x1, py - y1) <= tol
    cross = abs((px - x1) * dy - (py - y1) * dx)
    return (cross / math.sqrt(seg_len_sq)) <= tol


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        if x not in self.parent:
            self.parent[x] = x
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _compute_arc_length(
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    angle_deg: float,
    arc_type: str,
) -> float:
    """Compute PCB ARC length in mils."""
    theta = abs(math.radians(angle_deg))
    if theta < 1e-9:
        return math.hypot(end_x - start_x, end_y - start_y)
    if arc_type == "CENT":
        # start is center, end is point on arc
        radius = math.hypot(end_x - start_x, end_y - start_y)
        return radius * theta
    # DOT (default): start & end are arc endpoints, angle is included sweep angle
    chord = math.hypot(end_x - start_x, end_y - start_y)
    half_sin = math.sin(theta / 2.0)
    if abs(half_sin) < 1e-9:
        return chord
    radius = chord / (2.0 * half_sin)
    return radius * theta


def _extract_path_bbox(paths: list[list[Any]]) -> list[float]:
    """Compute [min_x, min_y, max_x, max_y] from TPcbSinglePolygon paths (in mil)."""
    xs: list[float] = []
    ys: list[float] = []
    for path in paths:
        if not path:
            continue
        if path[0] == "R" and len(path) >= 5:
            rx, ry, rw, rh = float(path[1]), float(path[2]), float(path[3]), float(path[4])
            xs.extend([rx, rx + rw])
            ys.extend([ry - rh, ry])
            continue
        if path[0] == "CIRCLE" and len(path) >= 4:
            cx, cy, r = float(path[1]), float(path[2]), float(path[3])
            xs.extend([cx - r, cx + r])
            ys.extend([cy - r, cy + r])
            continue
        i = 0
        while i < len(path):
            tok = path[i]
            if isinstance(tok, str):
                if tok == "ARC" or tok == "CARC":
                    # ARC angle endX endY
                    if i + 3 < len(path):
                        xs.append(float(path[i + 2]))
                        ys.append(float(path[i + 3]))
                    i += 4
                else:
                    i += 1
            elif i + 1 < len(path) and isinstance(path[i + 1], (int, float)):
                xs.append(float(tok))
                ys.append(float(path[i + 1]))
                i += 2
            else:
                i += 1
    if not xs or not ys:
        return []
    return [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)]


def _scale_path_coords(path: list[Any], scale: float) -> list[Any]:
    """Scale coordinate numbers inside a TPcbSinglePolygon path while keeping ARC angles intact."""
    if not path:
        return path
    if path[0] == "R" and len(path) >= 7:
        return [
            "R",
            round(float(path[1]) * scale, 4),
            round(float(path[2]) * scale, 4),
            round(float(path[3]) * scale, 4),
            round(float(path[4]) * scale, 4),
            path[5],
            round(float(path[6]) * scale, 4),
        ]
    if path[0] == "CIRCLE" and len(path) >= 4:
        return [
            "CIRCLE",
            round(float(path[1]) * scale, 4),
            round(float(path[2]) * scale, 4),
            round(float(path[3]) * scale, 4),
        ]
    out: list[Any] = []
    i = 0
    while i < len(path):
        tok = path[i]
        if isinstance(tok, str):
            out.append(tok)
            if tok in ("ARC", "CARC") and i + 3 < len(path):
                out.append(path[i + 1])  # angle stays in degrees
                out.append(round(float(path[i + 2]) * scale, 4))
                out.append(round(float(path[i + 3]) * scale, 4))
                i += 4
            else:
                i += 1
        elif i + 1 < len(path) and isinstance(path[i + 1], (int, float)):
            out.append(round(float(tok) * scale, 4))
            out.append(round(float(path[i + 1]) * scale, 4))
            i += 2
        else:
            out.append(tok)
            i += 1
    return out


def _parse_schematic_sheet(
    sheet_path: Path,
    uf: _UnionFind,
    point_to_nodes: dict[tuple[int, int], list[NetPinRef]],
    explicit_net_points: dict[str, list[tuple[int, int]]],
    all_segments: list[tuple[str, float, float, float, float, str | None]],
) -> tuple[list[SchematicComponent], list[SchematicNetLabel], str]:
    """Parse one `.esch2` sheet and contribute components & connectivity to project graph."""
    docs = _parse_stream_docs(sheet_path)
    symbols: dict[str, _DocSection] = {}
    devices: dict[str, dict[str, Any]] = {}
    footprints_meta: dict[str, str] = {}
    sch_pages: list[_DocSection] = []
    edit_version = ""

    for d in docs:
        if d.head.get("editVersion") and not edit_version:
            edit_version = str(d.head["editVersion"])
        if d.doc_type == "SYMBOL":
            symbols[str(d.head.get("uuid", ""))] = d
        elif d.doc_type == "DEVICE":
            metas = [p for h, p in d.records if h.get("type") == "META"]
            if metas:
                devices[str(d.head.get("uuid", ""))] = metas[0]
        elif d.doc_type == "FOOTPRINT":
            metas = [p for h, p in d.records if h.get("type") == "META"]
            if metas:
                footprints_meta[str(d.head.get("uuid", ""))] = str(metas[0].get("title", ""))
        elif d.doc_type == "SCH_PAGE":
            sch_pages.append(d)

    components: list[SchematicComponent] = []
    net_labels: list[SchematicNetLabel] = []
    sheet_name = sheet_path.stem
    schematic_name = sheet_path.parent.name

    for page in sch_pages:
        attrs_by_parent: dict[str, dict[str, Any]] = defaultdict(dict)
        raw_comps: dict[str, dict[str, Any]] = {}
        raw_wires: dict[str, dict[str, Any]] = {}
        raw_lines: list[dict[str, Any]] = []
        page_net_labels: list[SchematicNetLabel] = []
        wire_points: dict[str, set[tuple[int, int]]] = defaultdict(set)
        page_pin_points: dict[tuple[int, int], list[str]] = defaultdict(list)

        for h, p in page.records:
            rtype = h.get("type")
            if rtype == "COMPONENT":
                raw_comps[str(h.get("id", ""))] = p
            elif rtype == "ATTR":
                parent_id = str(p.get("parentId", ""))
                key = str(p.get("key", ""))
                val = p.get("value")
                attrs_by_parent[parent_id][key] = val
                if key == "NET" and val:
                    page_net_labels.append(
                        SchematicNetLabel(
                            primitive_id=str(h.get("id", "")),
                            wire_id=parent_id,
                            net_name=str(val),
                            schematic_name=schematic_name,
                            page_name=sheet_name,
                            x=float(p.get("x", 0.0)),
                            y=float(p.get("y", 0.0)),
                            rotation=float(p.get("rotation", 0.0)),
                            visible=bool(p.get("valueVisible", True)),
                        )
                    )
            elif rtype == "WIRE":
                raw_wires[str(h.get("id", ""))] = p
            elif rtype == "LINE":
                raw_lines.append(p)

        # Register wires & line segments for connectivity
        for seg in raw_lines:
            wid = str(seg.get("lineGroup", ""))
            if not wid or wid not in raw_wires:
                continue
            sx, sy = float(seg.get("startX", 0.0)), float(seg.get("startY", 0.0))
            ex, ey = float(seg.get("endX", 0.0)), float(seg.get("endY", 0.0))
            net_attr = attrs_by_parent[wid].get("NET")
            net_name = str(net_attr) if net_attr else None
            p1 = _snap_key(sx, sy)
            p2 = _snap_key(ex, ey)
            uf.union(p1, p2)
            wire_points[wid].add(p1)
            wire_points[wid].add(p2)
            if net_name:
                explicit_net_points[net_name].append(p1)
            all_segments.append((sheet_name, sx, sy, ex, ey, net_name))

        # Parse components & netflags
        for cid, comp in raw_comps.items():
            inst_attrs = attrs_by_parent[cid]
            device_uuid = str(inst_attrs.get("Device") or "")
            dev_meta = devices.get(device_uuid, {})
            dev_attrs = dev_meta.get("attributes", {}) if isinstance(dev_meta, dict) else {}

            merged_attrs = dict(dev_attrs)
            for k, v in inst_attrs.items():
                if v is not None:
                    merged_attrs[k] = v

            sym_uuid = str(merged_attrs.get("Symbol") or "")
            sym_doc = symbols.get(sym_uuid)
            sym_doc_type = SYMBOL_DOC_ELECTRONIC
            if sym_doc is not None:
                sym_metas = [p for h, p in sym_doc.records if h.get("type") == "META"]
                if sym_metas and sym_metas[0].get("docType") is not None:
                    sym_doc_type = int(sym_metas[0]["docType"])

            # Skip sheet frame / title block
            if sym_doc_type == SYMBOL_DOC_SHEET:
                continue

            cx = float(comp.get("x", 0.0))
            cy = float(comp.get("y", 0.0))
            rot = float(comp.get("rotation", 0.0))
            mirror = bool(comp.get("isMirror", False))

            # Collect symbol pins
            sym_pins: list[tuple[str, dict[str, Any]]] = []
            sym_pin_attrs: dict[str, dict[str, Any]] = defaultdict(dict)
            if sym_doc is not None:
                for h, p in sym_doc.records:
                    rt = h.get("type")
                    if rt == "PIN":
                        sym_pins.append((str(h.get("id", "")), p))
                    elif rt == "ATTR":
                        sym_pin_attrs[str(p.get("parentId", ""))][str(p.get("key", ""))] = p.get(
                            "value"
                        )

            # Power/Ground flag symbols (e.g. GND, +5V, 3V3)
            if sym_doc_type == SYMBOL_DOC_NETFLAG or "Designator" not in inst_attrs:
                flag_net = (
                    inst_attrs.get("Global Net Name")
                    or inst_attrs.get("Name")
                    or dev_attrs.get("Global Net Name")
                    or dev_attrs.get("Name")
                )
                if flag_net:
                    for _pid, pdata in sym_pins:
                        wx, wy = _transform_sch_point(
                            float(pdata.get("x", 0.0)),
                            float(pdata.get("y", 0.0)),
                            cx,
                            cy,
                            rot,
                            mirror,
                        )
                        explicit_net_points[str(flag_net)].append(_snap_key(wx, wy))
                continue

            designator = str(inst_attrs.get("Designator", ""))
            value = str(merged_attrs.get("Value") or dev_meta.get("title") or "")
            name = str(dev_meta.get("title") or merged_attrs.get("Manufacturer Part") or value)
            if value == f"={name}" or value.startswith("={"):
                value = str(merged_attrs.get("Value") or name)
            fp_uuid = str(merged_attrs.get("Footprint") or "")

            pins_out: list[SchematicPin] = []
            for pid, pdata in sym_pins:
                pa = sym_pin_attrs[pid]
                pnum = str(pa.get("Pin Number") or "")
                pname = str(pa.get("Pin Name") or pnum)
                ptype = str(pa.get("Pin Type") or "")
                wx, wy = _transform_sch_point(
                    float(pdata.get("x", 0.0)),
                    float(pdata.get("y", 0.0)),
                    cx,
                    cy,
                    rot,
                    mirror,
                )
                sk = _snap_key(wx, wy)
                uf.find(sk)
                page_pin_points[sk].append(f"{designator}.{pnum}")
                point_to_nodes[sk].append(
                    NetPinRef(
                        designator=designator,
                        pin_number=pnum,
                        pin_name=pname,
                        sheet=sheet_name,
                    )
                )
                pins_out.append(
                    SchematicPin(
                        pin_id=pid,
                        pin_number=pnum,
                        pin_name=pname,
                        pin_type=ptype,
                        world_x=wx,
                        world_y=wy,
                    )
                )

            components.append(
                SchematicComponent(
                    id=cid,
                    designator=designator,
                    name=name,
                    value=value,
                    sheet=sheet_name,
                    x=cx,
                    y=cy,
                    rotation=rot,
                    is_mirror=mirror,
                    device_uuid=device_uuid,
                    symbol_uuid=sym_uuid,
                    footprint_uuid=fp_uuid,
                    lcsc_part=str(merged_attrs.get("Supplier Part") or ""),
                    manufacturer_part=str(merged_attrs.get("Manufacturer Part") or ""),
                    footprint_name=footprints_meta.get(
                        fp_uuid, str(merged_attrs.get("Supplier Footprint") or "")
                    ),
                    attributes={
                        k: v
                        for k, v in merged_attrs.items()
                        if k not in ("Symbol", "Device", "Footprint") and v not in (None, "")
                    },
                    pins=pins_out,
                )
            )

        # Link each net label's wire to directly attached component pins
        for lbl in page_net_labels:
            attached: list[str] = []
            for pt in wire_points.get(lbl.wire_id, ()):
                attached.extend(page_pin_points.get(pt, ()))
            lbl.attached_pins = sorted(set(attached))
        net_labels.extend(page_net_labels)

    return components, net_labels, edit_version


def _build_schematic_nets(
    components: list[SchematicComponent],
    uf: _UnionFind,
    point_to_nodes: dict[tuple[int, int], list[NetPinRef]],
    explicit_net_points: dict[str, list[tuple[int, int]]],
    all_segments: list[tuple[str, float, float, float, float, str | None]],
) -> list[NetConnection]:
    """Resolve schematic netlist by merging connected segments, T-junctions, and net labels."""
    # Merge T-junctions: any known point (pin, netflag, wire endpoint) lying on a segment
    known_points = list(uf.parent.keys())
    for _sheet, sx, sy, ex, ey, _net_name in all_segments:
        seg_key = _snap_key(sx, sy)
        min_x = round((min(sx, ex) - 0.1) * _COORD_SCALE)
        max_x = round((max(sx, ex) + 0.1) * _COORD_SCALE)
        min_y = round((min(sy, ey) - 0.1) * _COORD_SCALE)
        max_y = round((max(sy, ey) + 0.1) * _COORD_SCALE)
        for pk in known_points:
            if min_x <= pk[0] <= max_x and min_y <= pk[1] <= max_y:
                px = pk[0] / _COORD_SCALE
                py = pk[1] / _COORD_SCALE
                if _point_on_axis_segment(px, py, sx, sy, ex, ey):
                    uf.union(seg_key, pk)

    # Global net names merge across all sheets/points with identical net label
    root_to_name: dict[Any, str] = {}
    for net_name, pts in explicit_net_points.items():
        if not pts:
            continue
        anchor = pts[0]
        for pt in pts[1:]:
            uf.union(anchor, pt)
    # Assign names after all unions settle
    for net_name, pts in explicit_net_points.items():
        for pt in pts:
            root = uf.find(pt)
            root_to_name.setdefault(root, net_name)

    # Map every root that touches >=1 pin to a net name
    root_to_pins: dict[Any, list[NetPinRef]] = defaultdict(list)
    for pt, refs in point_to_nodes.items():
        root = uf.find(pt)
        root_to_pins[root].extend(refs)

    # Also write resolved net back onto each SchematicPin
    pin_net_lookup: dict[tuple[str, str, str], str] = {}
    nets_by_name: dict[str, list[NetPinRef]] = defaultdict(list)
    anon_idx = 1

    # Deterministic ordering
    for root, refs in sorted(root_to_pins.items(), key=lambda kv: str(kv[0])):
        net_name = root_to_name.get(root)
        if not net_name:
            if len(refs) <= 1:
                continue
            net_name = f"NET_UNNAMED_{anon_idx}"
            anon_idx += 1
        for ref in refs:
            nets_by_name[net_name].append(ref)
            pin_net_lookup[(ref.sheet, ref.designator, ref.pin_number)] = net_name

    for comp in components:
        for pin in comp.pins:
            pin.net = pin_net_lookup.get((comp.sheet, comp.designator, pin.pin_number), "")

    return [
        NetConnection(net_name=name, nodes=nodes)
        for name, nodes in sorted(nets_by_name.items(), key=lambda kv: kv[0])
    ]


def _detect_schematic_mode(components: list[SchematicComponent]) -> str:
    """Detect whether the schematic is Mode A (core_board) or Mode B (bare_mcu)."""
    if not components:
        return "empty"
    for comp in components:
        text = f"{comp.name} {comp.value} {comp.manufacturer_part}".upper()
        if any(tok in text for tok in ("STM32", "GD32", "ESP32", "RP2040", "CH32", "NRF52")):
            if "CORE" in text or "BOARD" in text or "核心板" in text or "开发板" in text:
                return "core_board"
            return "bare_mcu"
    if any(c.designator.startswith("U") for c in components):
        return "bare_mcu"
    return "core_board"


def _parse_pcb_file(
    pcb_path: Path,
) -> tuple[
    list[PcbLayer],
    list[list[Any]],
    list[PcbNetInfo],
    list[PcbComponent],
    list[PcbTrack],
    list[PcbVia],
    list[PcbCopperPour],
    list[PcbRegion],
    str,
]:
    docs = _parse_stream_docs(pcb_path)
    footprints: dict[str, _DocSection] = {}
    devices: dict[str, dict[str, Any]] = {}
    pcb_docs: list[_DocSection] = []
    edit_version = ""

    for d in docs:
        if d.head.get("editVersion") and not edit_version:
            edit_version = str(d.head["editVersion"])
        if d.doc_type == "FOOTPRINT":
            footprints[str(d.head.get("uuid", ""))] = d
        elif d.doc_type == "DEVICE":
            metas = [p for h, p in d.records if h.get("type") == "META"]
            if metas:
                devices[str(d.head.get("uuid", ""))] = metas[0]
        elif d.doc_type == "PCB":
            pcb_docs.append(d)

    if not pcb_docs:
        return [], [], [], [], [], [], [], [], edit_version

    pcb = pcb_docs[0]
    layers: list[PcbLayer] = []
    board_outlines: list[list[Any]] = []
    net_meta_map: dict[str, PcbNetInfo] = {}
    raw_comps: dict[str, dict[str, Any]] = {}
    attrs_by_parent: dict[str, dict[str, Any]] = defaultdict(dict)
    pad_nets: dict[tuple[str, str], str] = {}
    tracks: list[PcbTrack] = []
    vias: list[PcbVia] = []
    raw_pours: dict[str, dict[str, Any]] = {}
    poured_map: dict[str, dict[str, Any]] = {}
    regions: list[PcbRegion] = []

    for h, p in pcb.records:
        rtype = h.get("type")
        rid = str(h.get("id", ""))

        if rtype == "LAYER":
            try:
                lid = int(json.loads(rid)[1])
            except (ValueError, IndexError, TypeError):
                continue
            layers.append(
                PcbLayer(
                    layer_id=lid,
                    name=str(p.get("layerName", "")),
                    layer_type=str(p.get("layerType", "")),
                    used=bool(p.get("use", False)),
                )
            )
        elif rtype == "NET":
            try:
                net_name = str(json.loads(rid)[1])
            except (ValueError, IndexError, TypeError):
                continue
            if net_name:
                net_meta_map[net_name] = PcbNetInfo(
                    name=net_name,
                    differential_name=p.get("differentialName"),
                    is_positive_net=bool(p.get("isPositiveNet", False)),
                    equal_length_group=p.get("equalLengthGroupName"),
                )
        elif rtype == "POLY" and p.get("polyType") == "BOARD_OUTLINE":
            board_outlines.append(list(p.get("path", [])))
        elif rtype == "COMPONENT":
            raw_comps[rid] = p
        elif rtype == "ATTR":
            attrs_by_parent[str(p.get("parentId", ""))][str(p.get("key", ""))] = p.get("value")
        elif rtype == "PAD_NET":
            try:
                parts = json.loads(rid)
                pad_nets[(str(parts[1]), str(parts[2]))] = str(p.get("padNet", ""))
            except (ValueError, IndexError, TypeError):
                pass
        elif rtype == "LINE":
            sx, sy = float(p.get("startX", 0.0)), float(p.get("startY", 0.0))
            ex, ey = float(p.get("endX", 0.0)), float(p.get("endY", 0.0))
            length_mil = round(math.hypot(ex - sx, ey - sy), 4)
            tracks.append(
                PcbTrack(
                    id=rid,
                    kind="LINE",
                    net=str(p.get("netName", "")),
                    layer_id=int(p.get("layerId", 0)),
                    start_x=sx,
                    start_y=sy,
                    end_x=ex,
                    end_y=ey,
                    width_mil=float(p.get("width", 0.0)),
                    length_mil=length_mil,
                    length_mm=mil_to_mm(length_mil),
                )
            )
        elif rtype == "ARC":
            sx, sy = float(p.get("startX", 0.0)), float(p.get("startY", 0.0))
            ex, ey = float(p.get("endX", 0.0)), float(p.get("endY", 0.0))
            ang = float(p.get("angle", 0.0))
            atype = str(p.get("arcType", "DOT"))
            length_mil = round(_compute_arc_length(sx, sy, ex, ey, ang, atype), 4)
            tracks.append(
                PcbTrack(
                    id=rid,
                    kind="ARC",
                    net=str(p.get("netName", "")),
                    layer_id=int(p.get("layerId", 0)),
                    start_x=sx,
                    start_y=sy,
                    end_x=ex,
                    end_y=ey,
                    width_mil=float(p.get("width", 0.0)),
                    length_mil=length_mil,
                    length_mm=mil_to_mm(length_mil),
                    angle=ang,
                    arc_type=atype,
                )
            )
        elif rtype == "VIA":
            vias.append(
                PcbVia(
                    id=rid,
                    net=str(p.get("netName", "")),
                    x=float(p.get("centerX", 0.0)),
                    y=float(p.get("centerY", 0.0)),
                    hole_diameter_mil=float(p.get("holeDiameter", 0.0)),
                    via_diameter_mil=float(p.get("viaDiameter", 0.0)),
                    via_type=str(p.get("viaType", "NORMAL")),
                )
            )
        elif rtype == "POUR":
            raw_pours[rid] = p
        elif rtype == "POURED":
            try:
                pour_id = str(json.loads(rid)[1])
                poured_map[pour_id] = p
            except (ValueError, IndexError, TypeError):
                pass
        elif rtype == "REGION":
            regions.append(
                PcbRegion(
                    id=rid,
                    layer_id=int(p.get("layerId", 0)),
                    prohibit_types=[str(x) for x in p.get("prohibitType", [])],
                    path=list(p.get("path", [])),
                )
            )

    # Resolve PCB components & world pad coordinates
    pcb_components: list[PcbComponent] = []
    for cid, comp in raw_comps.items():
        inst_attrs = attrs_by_parent[cid]
        comp_attrs_dict = comp.get("attrs") or {}
        dev_uuid = str(inst_attrs.get("Device") or "")
        dev_attrs = devices.get(dev_uuid, {}).get("attributes", {})
        fp_uuid = str(inst_attrs.get("Footprint") or dev_attrs.get("Footprint") or "")
        designator = str(inst_attrs.get("Designator") or cid)
        comp_layer = int(comp.get("layerId", 1))
        cx, cy = float(comp.get("x", 0.0)), float(comp.get("y", 0.0))
        angle = float(comp.get("angle", 0.0))

        pads_out: list[PcbPad] = []
        fp_doc = footprints.get(fp_uuid)
        if fp_doc is not None:
            for h, p in fp_doc.records:
                if h.get("type") != "PAD":
                    continue
                pad_num = str(p.get("num", ""))
                wx, wy = _transform_pcb_pad(
                    float(p.get("centerX", 0.0)),
                    float(p.get("centerY", 0.0)),
                    cx,
                    cy,
                    angle,
                    comp_layer,
                )
                pad_layer = int(p.get("layerId", 1))
                if comp_layer == 2:
                    if pad_layer == 1:
                        pad_layer = 2
                    elif pad_layer == 2:
                        pad_layer = 1
                default_pad = p.get("defaultPad") or {}
                hole = p.get("hole") or {}
                hole_size = float(hole.get("width") or hole.get("diameter") or 0.0) if hole else 0.0
                pads_out.append(
                    PcbPad(
                        pad_id=str(h.get("id", "")),
                        num=pad_num,
                        world_x=wx,
                        world_y=wy,
                        layer_id=pad_layer,
                        net=pad_nets.get((cid, pad_num), ""),
                        shape=str(default_pad.get("padType", "")),
                        width_mil=float(default_pad.get("width", 0.0) or 0.0),
                        height_mil=float(default_pad.get("height", 0.0) or 0.0),
                        hole_mil=hole_size,
                        plated=bool(p.get("plated", True)),
                    )
                )

        pcb_components.append(
            PcbComponent(
                id=cid,
                designator=designator,
                layer_id=comp_layer,
                x=cx,
                y=cy,
                angle=angle,
                device_uuid=dev_uuid,
                footprint_uuid=fp_uuid,
                lcsc_part=str(comp_attrs_dict.get("Supplier Part") or dev_attrs.get("Supplier Part") or ""),
                pads=pads_out,
            )
        )

    # Assemble pours with scaled POURED geometries
    pours_out: list[PcbCopperPour] = []
    for pid, pr in raw_pours.items():
        outline_paths = list(pr.get("path", []))
        poured = poured_map.get(pid, {})
        filled_scaled = [
            [_scale_path_coords(list(ring), 10.0) for ring in pf.get("path", []) if ring]
            for pf in poured.get("pourFill", [])
            if pf.get("path")
        ]
        p_type_obj = pr.get("pourType") or {}
        pours_out.append(
            PcbCopperPour(
                id=pid,
                name=str(pr.get("name", "")),
                net=str(pr.get("netName", "")),
                layer_id=int(pr.get("layerId", 0)),
                order=int(pr.get("order", 0)),
                pour_type=str(p_type_obj.get("pourType", "SOLID")),
                outline_path=outline_paths,
                filled_paths_mil=filled_scaled,
                bbox_mil=_extract_path_bbox(outline_paths),
            )
        )

    # Aggregate track length & via counts onto PcbNetInfo
    for tr in tracks:
        if not tr.net:
            continue
        info = net_meta_map.setdefault(tr.net, PcbNetInfo(name=tr.net))
        info.total_length_mil = round(info.total_length_mil + tr.length_mil, 4)
        info.total_length_mm = mil_to_mm(info.total_length_mil)
    for via in vias:
        if not via.net:
            continue
        info = net_meta_map.setdefault(via.net, PcbNetInfo(name=via.net))
        info.via_count += 1

    return (
        layers,
        board_outlines,
        sorted(net_meta_map.values(), key=lambda x: x.name),
        pcb_components,
        tracks,
        vias,
        pours_out,
        regions,
        edit_version,
    )


def parse_eprj3(target: str | Path) -> BoardSpec:
    """Parse a JLCEDA Pro `.eprj3` project folder into a standardized `BoardSpec`."""
    root_dir, eprj3_file = _resolve_project_paths(target)
    manifest = json.loads(eprj3_file.read_text(encoding="utf-8"))

    sch_files = sorted(root_dir.glob("sch/**/*.esch2"))
    pcb_files = sorted(root_dir.glob("pcb/**/*.epcb2"))

    uf = _UnionFind()
    point_to_nodes: dict[tuple[int, int], list[NetPinRef]] = defaultdict(list)
    explicit_net_points: dict[str, list[tuple[int, int]]] = defaultdict(list)
    all_segments: list[tuple[str, float, float, float, float, str | None]] = []
    sch_components: list[SchematicComponent] = []
    sch_net_labels: list[SchematicNetLabel] = []
    edit_version = ""

    for sf in sch_files:
        comps, labels, ver = _parse_schematic_sheet(
            sf, uf, point_to_nodes, explicit_net_points, all_segments
        )
        sch_components.extend(comps)
        sch_net_labels.extend(labels)
        if ver and not edit_version:
            edit_version = ver

    sch_nets = _build_schematic_nets(
        sch_components, uf, point_to_nodes, explicit_net_points, all_segments
    )
    sch_mode = _detect_schematic_mode(sch_components)

    pcb_layers: list[PcbLayer] = []
    pcb_outlines: list[list[Any]] = []
    pcb_net_infos: list[PcbNetInfo] = []
    pcb_components: list[PcbComponent] = []
    pcb_tracks: list[PcbTrack] = []
    pcb_vias: list[PcbVia] = []
    pcb_pours: list[PcbCopperPour] = []
    pcb_regions: list[PcbRegion] = []

    if pcb_files:
        (
            pcb_layers,
            pcb_outlines,
            pcb_net_infos,
            pcb_components,
            pcb_tracks,
            pcb_vias,
            pcb_pours,
            pcb_regions,
            pcb_ver,
        ) = _parse_pcb_file(pcb_files[0])
        if pcb_ver and not edit_version:
            edit_version = pcb_ver

    meta = ProjectMeta(
        name=str(manifest.get("name") or root_dir.name),
        root_dir=str(root_dir.resolve()),
        eprj3_file=str(eprj3_file.resolve()),
        format_type=str(manifest.get("format") or "folder"),
        edit_version=edit_version,
        schematic_mode=sch_mode,
        schematic_sheets=[str(p.relative_to(root_dir)) for p in sch_files],
        pcb_files=[str(p.relative_to(root_dir)) for p in pcb_files],
    )

    return BoardSpec(
        project=meta,
        schematic_components=sch_components,
        schematic_nets=sch_nets,
        schematic_net_labels=sch_net_labels,
        pcb_layers=pcb_layers,
        pcb_board_outlines=pcb_outlines,
        pcb_net_infos=pcb_net_infos,
        pcb_components=pcb_components,
        pcb_tracks=pcb_tracks,
        pcb_vias=pcb_vias,
        pcb_pours=pcb_pours,
        pcb_regions=pcb_regions,
    )


def _format_summary(spec: BoardSpec) -> str:
    lines: list[str] = []
    lines.append(f"=== PinBridge-EDA eprj3 Summary: {spec.project.name} ===")
    lines.append(
        f"EditVersion: {spec.project.edit_version or 'N/A'} | "
        f"SchematicMode: {spec.project.schematic_mode} | "
        f"Sheets: {len(spec.project.schematic_sheets)} | PCBs: {len(spec.project.pcb_files)}"
    )

    lines.append(f"\n[Schematic Components] ({len(spec.schematic_components)})")
    for c in spec.schematic_components[:15]:
        lines.append(
            f"  {c.designator:<6} | {c.name:<22} | val={c.value:<10} | "
            f"LCSC={c.lcsc_part or '-':<8} | pins={len(c.pins)} | pos=({c.x}, {c.y})"
        )
    if len(spec.schematic_components) > 15:
        lines.append(f"  ... ({len(spec.schematic_components) - 15} more)")

    lines.append(f"\n[Schematic Nets] ({len(spec.schematic_nets)})")
    for n in spec.schematic_nets[:15]:
        node_preview = ", ".join(f"{r.designator}.{r.pin_number}" for r in n.nodes[:5])
        suffix = f", +{len(n.nodes) - 5}" if len(n.nodes) > 5 else ""
        lines.append(f"  {n.net_name:<18} ({len(n.nodes):>2} pins): {node_preview}{suffix}")
    if len(spec.schematic_nets) > 15:
        lines.append(f"  ... ({len(spec.schematic_nets) - 15} more)")

    used_layers = [l for l in spec.pcb_layers if l.used]
    lines.append(
        f"\n[PCB Overview] layers_used={len(used_layers)}, components={len(spec.pcb_components)}, "
        f"tracks={len(spec.pcb_tracks)}, vias={len(spec.pcb_vias)}, "
        f"pours={len(spec.pcb_pours)}, regions={len(spec.pcb_regions)}"
    )

    diff_nets = [n for n in spec.pcb_net_infos if n.differential_name]
    if diff_nets:
        lines.append("\n[PCB Differential Pair Nets]")
        for n in diff_nets:
            pol = "P+" if n.is_positive_net else "N-"
            lines.append(
                f"  {n.differential_name} [{pol}] {n.name:<18}: "
                f"len={n.total_length_mil:.2f} mil ({n.total_length_mm:.3f} mm), vias={n.via_count}"
            )

    lines.append("\n[Sample PCB Tracks (first 8)]")
    for tr in spec.pcb_tracks[:8]:
        lines.append(
            f"  {tr.kind:<4} L{tr.layer_id} {tr.net:<16} "
            f"({tr.start_x:.2f},{tr.start_y:.2f})->({tr.end_x:.2f},{tr.end_y:.2f}) "
            f"w={tr.width_mil}mil len={tr.length_mil:.2f}mil ({tr.length_mm:.3f}mm)"
        )

    lines.append("\n[Sample PCB Vias (first 8)]")
    for v in spec.pcb_vias[:8]:
        lines.append(
            f"  VIA {v.id:<8} net={v.net:<14} ({v.x:.2f},{v.y:.2f}) "
            f"hole={v.hole_diameter_mil:.2f}mil pad={v.via_diameter_mil:.2f}mil"
        )

    lines.append("\n[PCB Copper Pours]")
    for p in spec.pcb_pours:
        lines.append(
            f"  {p.name:<6} ({p.id}) L{p.layer_id} net={p.net:<8} "
            f"bbox_mil={p.bbox_mil} filled_polys={len(p.filled_paths_mil)}"
        )

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse a JLCEDA Pro .eprj3 project.")
    parser.add_argument("target", help="Path to .eprj3 folder or .eprj3 file.")
    parser.add_argument("--json-out", help="Optional path to write board_spec.json.")
    args = parser.parse_args(argv)

    spec = parse_eprj3(args.target)
    print(_format_summary(spec))
    if args.json_out:
        out_path = spec.write_json(args.json_out)
        print(f"\nWrote board_spec.json -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
