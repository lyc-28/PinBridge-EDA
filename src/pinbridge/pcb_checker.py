"""Deterministic PCB geometry, signal-integrity (SI), and power-integrity (PI) checker.

Checks implemented (aligned with DESIGN_SPEC.md Section 3.3):
1. Connectivity & Ratline completeness (`PCB_UNROUTED_NET`)
2. Dangling tracks & high-speed branch stubs (`PCB_DANGLING_TRACK`, `PCB_HIGH_SPEED_STUB`)
3. Acute-angle track bends (`PCB_ACUTE_ANGLE`)
4. Decoupling capacitor & series-resistor placement distance (`PCB_DECOUPLING_DISTANCE`, `PCB_SERIES_RES_DISTANCE`)
5. High-speed differential pair & bus length/skew (`PCB_DIFF_PAIR_SKEW`, `PCB_BUS_LENGTH_SKEW`, `PCB_HIGH_SPEED_LENGTH`)
6. Layer-transition via count & 2.0 mm GND return stitching via (`PCB_EXCESSIVE_VIAS`, `PCB_MISSING_RETURN_VIA`)
7. Cross-split / reference plane continuity (`PCB_CROSS_SPLIT`, `PCB_NO_REFERENCE_PLANE`)
8. 3W spacing rule, long parallel crosstalk, and power/inductor interference
   (`PCB_3W_VIOLATION`, `PCB_PARALLEL_CROSSTALK`, `PCB_POWER_INTERFERENCE`)

Also generates hardware-to-software `FirmwareConstraintHint` records and supports
highlighting offending primitive IDs in JLCEDA Pro via `LcedaCli.pcb_select_primitives`.
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.lceda_cli import LcedaCli
from pinbridge.models import (
    MIL_TO_MM,
    BoardSpec,
    PcbComponent,
    PcbCopperPour,
    PcbPad,
    PcbTrack,
    PcbVia,
    mil_to_mm,
)

MM_TO_MIL = 1.0 / MIL_TO_MM


# --------------------------------------------------------------------------- #
# Configuration & Report Data Models
# --------------------------------------------------------------------------- #


@dataclass
class PcbCheckConfig:
    """Configurable engineering thresholds (millimeters / degrees / counts)."""

    # Connectivity & Stubs
    connect_tol_mil: float = 2.5
    hs_branch_stub_warn_mm: float = 1.5
    hs_branch_stub_error_mm: float = 4.0

    # Bends
    acute_angle_min_deg: float = 85.0

    # Component placement proximity
    decoupling_warn_mm: float = 6.0
    decoupling_error_mm: float = 12.0
    series_res_warn_mm: float = 12.0
    series_res_error_mm: float = 25.0

    # Differential pairs & high-speed buses
    diff_skew_warn_mm: float = 1.0
    diff_skew_error_mm: float = 2.5
    diff_hs_skew_warn_mm: float = 0.25
    diff_hs_skew_error_mm: float = 0.8
    bus_skew_warn_mm: float = 10.0
    bus_skew_error_mm: float = 25.0
    hs_max_length_warn_mm: float = 60.0
    hs_max_length_error_mm: float = 120.0

    # Vias & Stitching
    hs_max_vias_warn: int = 2
    hs_max_vias_error: int = 4
    return_via_radius_mm: float = 2.0

    # Reference plane & Cross-Split
    cross_split_sample_step_mil: float = 15.0
    cross_split_min_span_mm: float = 1.2
    cross_split_error_span_mm: float = 3.0

    # 3W & Crosstalk & Power Interference
    three_w_min_parallel_mm: float = 1.5
    crosstalk_max_gap_mm: float = 0.35
    crosstalk_min_parallel_mm: float = 10.0
    power_interference_radius_mm: float = 1.5


@dataclass
class PcbFinding:
    rule_id: str
    severity: str  # "error" | "warning" | "info"
    net: str
    layer: str
    message: str
    location_mm: tuple[float, float] = (0.0, 0.0)
    location_mil: tuple[float, float] = (0.0, 0.0)
    primitive_ids: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    recommendation: str = ""


@dataclass
class NetRoutingMetric:
    net: str
    category: str  # "USB_DIFF" | "OSC" | "SPI" | "SDIO" | "QSPI" | "RMII" | "CAN" | "I2C" | "UART" | "POWER" | "SIGNAL"
    total_length_mil: float
    total_length_mm: float
    p2p_length_mm: float | None
    track_count: int
    via_count: int
    layers: list[int]
    min_width_mil: float
    max_width_mil: float
    connected_components: int = 1


@dataclass
class DiffPairMetric:
    pair_name: str
    pos_net: str
    neg_net: str
    pos_length_mm: float
    neg_length_mm: float
    skew_mm: float
    pos_p2p_mm: float | None = None
    neg_p2p_mm: float | None = None
    p2p_skew_mm: float | None = None
    pos_vias: int = 0
    neg_vias: int = 0


@dataclass
class BusGroupMetric:
    bus_name: str
    nets: list[str]
    lengths_mm: dict[str, float]
    min_length_mm: float
    max_length_mm: float
    skew_mm: float


@dataclass
class FirmwareConstraintHint:
    bus: str
    nets: list[str]
    action: str  # e.g., "DERATE_CLOCK" | "USE_STANDARD_MODE" | "VERIFY_USB_FS_INTEGRITY"
    reason: str
    recommended_params: dict[str, Any] = field(default_factory=dict)


@dataclass
class PcbCheckReport:
    project_name: str
    layer_count: int
    summary: dict[str, Any] = field(default_factory=dict)
    net_metrics: list[NetRoutingMetric] = field(default_factory=list)
    diff_pair_metrics: list[DiffPairMetric] = field(default_factory=list)
    bus_metrics: list[BusGroupMetric] = field(default_factory=list)
    errors: list[PcbFinding] = field(default_factory=list)
    warnings: list[PcbFinding] = field(default_factory=list)
    infos: list[PcbFinding] = field(default_factory=list)
    firmware_hints: list[FirmwareConstraintHint] = field(default_factory=list)
    highlight_primitive_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def format_text(self) -> str:
        lines: list[str] = []
        lines.append(f"=== PinBridge-EDA PCB SI/PI Check: {self.project_name} ===")
        lines.append(
            f"CopperLayers={self.layer_count} | "
            f"Errors={len(self.errors)} | Warnings={len(self.warnings)} | "
            f"Infos={len(self.infos)} | FirmwareHints={len(self.firmware_hints)}"
        )

        if self.diff_pair_metrics:
            lines.append("\n[Differential Pairs]")
            for dp in self.diff_pair_metrics:
                p2p_note = (
                    f", p2p_skew={dp.p2p_skew_mm:.3f}mm" if dp.p2p_skew_mm is not None else ""
                )
                lines.append(
                    f"  {dp.pair_name}: {dp.pos_net}={dp.pos_length_mm:.3f}mm, "
                    f"{dp.neg_net}={dp.neg_length_mm:.3f}mm, skew={dp.skew_mm:.3f}mm"
                    f"{p2p_note}, vias=({dp.pos_vias},{dp.neg_vias})"
                )

        if self.bus_metrics:
            lines.append("\n[High-Speed Bus Groups]")
            for bm in self.bus_metrics:
                lines.append(
                    f"  {bm.bus_name} ({len(bm.nets)} nets): "
                    f"min={bm.min_length_mm:.2f}mm, max={bm.max_length_mm:.2f}mm, skew={bm.skew_mm:.2f}mm"
                )

        for label, items in (("ERRORS", self.errors), ("WARNINGS", self.warnings)):
            if not items:
                continue
            lines.append(f"\n[{label}] ({len(items)})")
            for idx, f in enumerate(items, 1):
                ids_str = f" ids={f.primitive_ids[:6]}" if f.primitive_ids else ""
                lines.append(
                    f"  {idx}. [{f.rule_id}] net={f.net or '-'} {f.layer} "
                    f"@({f.location_mm[0]:.2f},{f.location_mm[1]:.2f})mm: {f.message}{ids_str}"
                )
                if f.recommendation:
                    lines.append(f"     -> {f.recommendation}")

        if self.firmware_hints:
            lines.append(f"\n[Firmware Constraint Hints] ({len(self.firmware_hints)})")
            for h in self.firmware_hints:
                lines.append(f"  - [{h.bus}] {h.action}: {h.reason} | params={h.recommended_params}")

        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Deterministic 2D Geometry & Polygon Engine (mil units)
# --------------------------------------------------------------------------- #


def _sample_arc_points(
    sx: float,
    sy: float,
    ex: float,
    ey: float,
    angle_deg: float,
    steps_per_90deg: int = 8,
) -> list[tuple[float, float]]:
    """Sample intermediate and end points along an arc (CCW positive angle in Y-up)."""
    if abs(angle_deg) < 1e-4:
        return [(ex, ey)]
    dx = ex - sx
    dy = ey - sy
    chord = math.hypot(dx, dy)
    if chord < 1e-6:
        return [(ex, ey)]
    theta = math.radians(angle_deg)
    half_tan = math.tan(theta / 2.0)
    if abs(half_tan) < 1e-9:
        return [(ex, ey)]

    mx = 0.5 * (sx + ex)
    my = 0.5 * (sy + ey)
    cx = mx - (dy * 0.5) / half_tan
    cy = my + (dx * 0.5) / half_tan
    r = math.hypot(sx - cx, sy - cy)
    start_ang = math.atan2(sy - cy, sx - cx)

    n_steps = max(2, int(math.ceil(abs(angle_deg) / 90.0 * steps_per_90deg)))
    pts: list[tuple[float, float]] = []
    for k in range(1, n_steps + 1):
        t = k / n_steps
        if k == n_steps:
            pts.append((ex, ey))
        else:
            ang = start_ang + theta * t
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def decode_single_polygon(path: list[Any]) -> list[tuple[float, float]]:
    """Decode a JLCEDA `TPcbSinglePolygon` array into a closed list of 2D vertices."""
    if not path:
        return []
    head = path[0]
    if head == "R" and len(path) >= 6:
        x = float(path[1])
        y = float(path[2])
        w = float(path[3])
        h = float(path[4])
        rot_deg = float(path[5])
        cr = float(path[6]) if len(path) >= 7 else 0.0
        # Rect in Y-up: top-left (x, y), bottom-right (x + w, y - h)
        if cr > 1e-3 and cr * 2 < min(w, h):
            pts = [
                (x + cr, y),
                (x + w - cr, y),
                (x + w, y - cr),
                (x + w, y - h + cr),
                (x + w - cr, y - h),
                (x + cr, y - h),
                (x, y - h + cr),
                (x, y - cr),
            ]
        else:
            pts = [(x, y), (x + w, y), (x + w, y - h), (x, y - h)]
        if abs(rot_deg) > 1e-4:
            rad = math.radians(rot_deg)
            ca, sa = math.cos(rad), math.sin(rad)
            pts = [(x + (px - x) * ca - (py - y) * sa, y + (px - x) * sa + (py - y) * ca) for px, py in pts]
        return pts

    if head == "CIRCLE" and len(path) >= 4:
        cx, cy, r = float(path[1]), float(path[2]), float(path[3])
        return [
            (cx + r * math.cos(2.0 * math.pi * k / 24), cy + r * math.sin(2.0 * math.pi * k / 24))
            for k in range(24)
        ]

    if len(path) < 2 or not isinstance(head, (int, float)):
        return []

    pts = [(float(path[0]), float(path[1]))]
    i = 2
    mode = "L"
    while i < len(path):
        tok = path[i]
        if isinstance(tok, str):
            mode = tok.upper()
            i += 1
            continue
        if mode == "L":
            if i + 1 >= len(path):
                break
            pts.append((float(path[i]), float(path[i + 1])))
            i += 2
        elif mode in ("ARC", "CARC"):
            if i + 2 >= len(path):
                break
            ang = float(path[i])
            ex = float(path[i + 1])
            ey = float(path[i + 2])
            sx, sy = pts[-1]
            pts.extend(_sample_arc_points(sx, sy, ex, ey, ang, steps_per_90deg=6))
            i += 3
        elif mode == "C":
            if i + 5 >= len(path):
                break
            x0, y0 = pts[-1]
            x1, y1 = float(path[i]), float(path[i + 1])
            x2, y2 = float(path[i + 2]), float(path[i + 3])
            x3, y3 = float(path[i + 4]), float(path[i + 5])
            for k in range(1, 9):
                t = k / 8.0
                mt = 1.0 - t
                pts.append(
                    (
                        mt**3 * x0 + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3,
                        mt**3 * y0 + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3,
                    )
                )
            i += 6
        else:
            i += 1
    return pts


def _ring_bbox(pts: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _point_in_ring(x: float, y: float, poly: list[tuple[float, float]], bbox: tuple[float, float, float, float]) -> bool:
    if len(poly) < 3:
        return False
    min_x, min_y, max_x, max_y = bbox
    if x < min_x or x > max_x or y < min_y or y > max_y:
        return False
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


@dataclass
class _CompiledPourIsland:
    pour_id: str
    net: str
    layer_id: int
    outer_bbox: tuple[float, float, float, float]
    rings: list[tuple[list[tuple[float, float]], tuple[float, float, float, float]]]

    def contains(self, x: float, y: float) -> bool:
        min_x, min_y, max_x, max_y = self.outer_bbox
        if x < min_x or x > max_x or y < min_y or y > max_y:
            return False
        # Odd-even parity rule across outer ring + inner cutouts
        par = 0
        for pts, bbox in self.rings:
            if _point_in_ring(x, y, pts, bbox):
                par ^= 1
        return par == 1


def _compile_pours(pours: list[PcbCopperPour]) -> dict[int, list[_CompiledPourIsland]]:
    """Precompile all copper pour islands indexed by `layer_id`."""
    by_layer: dict[int, list[_CompiledPourIsland]] = defaultdict(list)
    for pour in pours:
        for island_rings in pour.filled_paths_mil:
            compiled_rings: list[tuple[list[tuple[float, float]], tuple[float, float, float, float]]] = []
            for r in island_rings:
                pts = decode_single_polygon(r)
                if len(pts) >= 3:
                    compiled_rings.append((pts, _ring_bbox(pts)))
            if not compiled_rings:
                continue
            xs = [bb[0] for _, bb in compiled_rings] + [bb[2] for _, bb in compiled_rings]
            ys = [bb[1] for _, bb in compiled_rings] + [bb[3] for _, bb in compiled_rings]
            by_layer[pour.layer_id].append(
                _CompiledPourIsland(
                    pour_id=pour.id,
                    net=pour.net,
                    layer_id=pour.layer_id,
                    outer_bbox=(min(xs), min(ys), max(xs), max(ys)),
                    rings=compiled_rings,
                )
            )
    return by_layer


def _point_to_segment_distance(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx = x2 - x1
    dy = y2 - y1
    len_sq = dx * dx + dy * dy
    if len_sq < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len_sq))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_intersect(
    ax: float, ay: float, bx: float, by: float, cx: float, cy: float, dx: float, dy: float
) -> bool:
    if max(ax, bx) < min(cx, dx) - 1e-6 or max(cx, dx) < min(ax, bx) - 1e-6:
        return False
    if max(ay, by) < min(cy, dy) - 1e-6 or max(cy, dy) < min(ay, by) - 1e-6:
        return False
    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    return False


def _segment_to_segment_distance(
    ax: float, ay: float, bx: float, by: float, cx: float, cy: float, dx: float, dy: float
) -> float:
    if _segments_intersect(ax, ay, bx, by, cx, cy, dx, dy):
        return 0.0
    return min(
        _point_to_segment_distance(ax, ay, cx, cy, dx, dy),
        _point_to_segment_distance(bx, by, cx, cy, dx, dy),
        _point_to_segment_distance(cx, cy, ax, ay, bx, by),
        _point_to_segment_distance(dx, dy, ax, ay, bx, by),
    )


def _sample_track_points(tr: PcbTrack, step_mil: float = 15.0) -> list[tuple[float, float]]:
    """Sample points along a `LINE` or `ARC` track in mil."""
    if tr.kind == "ARC" and abs(tr.angle) > 1e-3:
        pts = [(tr.start_x, tr.start_y)]
        n_steps = max(3, int(math.ceil(tr.length_mil / max(5.0, step_mil))))
        steps_per_90 = max(3, int(math.ceil(n_steps * 90.0 / max(1.0, abs(tr.angle)))))
        pts.extend(
            _sample_arc_points(
                tr.start_x, tr.start_y, tr.end_x, tr.end_y, tr.angle, steps_per_90deg=steps_per_90
            )
        )
        return pts

    n = max(1, int(math.ceil(tr.length_mil / max(5.0, step_mil))))
    pts = [(tr.start_x, tr.start_y)]
    for k in range(1, n + 1):
        t = k / n
        pts.append((tr.start_x + (tr.end_x - tr.start_x) * t, tr.start_y + (tr.end_y - tr.start_y) * t))
    return pts


def _parallel_overlap_mil(t1: PcbTrack, t2: PcbTrack, max_angle_diff_deg: float = 12.0) -> float:
    """Return overlapping projection length (mil) if two `LINE` tracks are nearly parallel."""
    dx1, dy1 = t1.end_x - t1.start_x, t1.end_y - t1.start_y
    dx2, dy2 = t2.end_x - t2.start_x, t2.end_y - t2.start_y
    l1 = math.hypot(dx1, dy1)
    l2 = math.hypot(dx2, dy2)
    if l1 < 1e-4 or l2 < 1e-4:
        return 0.0
    ux1, uy1 = dx1 / l1, dy1 / l1
    ux2, uy2 = dx2 / l2, dy2 / l2
    dot = max(-1.0, min(1.0, abs(ux1 * ux2 + uy1 * uy2)))
    ang_deg = math.degrees(math.acos(dot))
    if ang_deg > max_angle_diff_deg:
        return 0.0

    # Project t2 endpoints onto t1 unit axis
    p1 = (t2.start_x - t1.start_x) * ux1 + (t2.start_y - t1.start_y) * uy1
    p2 = (t2.end_x - t1.start_x) * ux1 + (t2.end_y - t1.start_y) * uy1
    lo = max(0.0, min(p1, p2))
    hi = min(l1, max(p1, p2))
    return max(0.0, hi - lo)


# --------------------------------------------------------------------------- #
# Net Classification & Layer Stackup Helpers
# --------------------------------------------------------------------------- #


_POWER_NET_RE = re.compile(
    r"^(GND|AGND|PGND|DGND|VSS|VSSA|VCC|VDD|VDDA|VBUS|VIN|VBAT|3V3|5V|1V8|2V5|12V|\+\d+V\d*|\d+V\d*)$",
    re.IGNORECASE,
)


def classify_pcb_net(net_name: str, is_diff: bool = False) -> str:
    u = net_name.upper()
    if not u:
        return "SIGNAL"
    if _POWER_NET_RE.match(u) or u.startswith(("+", "GND", "VCC", "VDD", "VSS")):
        return "POWER"
    if is_diff or any(k in u for k in ("USB_D", "USBD", "D+", "D-", "_DP", "_DM", "USB_P", "USB_N")):
        return "USB_DIFF"
    if any(k in u for k in ("MIPI", "DSI_", "CSI_", "HDMI", "LVDS", "TMDS")):
        return "MIPI_DIFF" if is_diff else "HIGH_SPEED"
    if any(k in u for k in ("OSC", "XTAL", "HSE", "LSE", "MCLK", "XIN", "XOUT")):
        return "OSC"
    if any(k in u for k in ("QSPI", "OSPI")):
        return "QSPI"
    if any(k in u for k in ("SDIO", "SDMMC", "SD_CLK", "SD_CMD", "SD_D")):
        return "SDIO"
    if any(k in u for k in ("SPI", "MOSI", "MISO", "SCK", "SCLK", "NSS")):
        return "SPI"
    if any(k in u for k in ("RMII", "RGMII", "MII_", "ETH_")):
        return "RMII"
    if any(k in u for k in ("CAN_H", "CAN_L", "CANH", "CANL", "CANTX", "CANRX")):
        return "CAN"
    if any(k in u for k in ("I2C", "SCL", "SDA")):
        return "I2C"
    if any(k in u for k in ("UART", "USART", "TXD", "RXD", "_TX", "_RX")):
        return "UART"
    return "SIGNAL"


def _is_high_speed_category(cat: str) -> bool:
    return cat in {"USB_DIFF", "MIPI_DIFF", "HIGH_SPEED", "OSC", "QSPI", "SDIO", "SPI", "RMII", "CAN"}


def _is_ground_net(net_name: str) -> bool:
    u = net_name.upper().strip()
    return u in {"GND", "AGND", "PGND", "DGND", "VSS", "VSSA", "GNDD"} or u.startswith(("GND_", "GND"))


def _get_copper_layers(spec: BoardSpec) -> list[int]:
    """Return ordered list of physical copper layer IDs (Top -> Inner... -> Bottom)."""
    used = [l for l in spec.pcb_layers if l.used]
    copper: list[int] = []
    inner: list[int] = []
    has_top = False
    has_bot = False
    for l in used:
        lt = l.layer_type.upper()
        if lt == "TOP" or l.layer_id == 1:
            has_top = True
        elif lt == "BOTTOM" or l.layer_id == 2:
            has_bot = True
        elif "INNER" in lt or (15 <= l.layer_id <= 46):
            inner.append(l.layer_id)
    if has_top:
        copper.append(1)
    copper.extend(sorted(set(inner)))
    if has_bot:
        copper.append(2)
    if not copper:
        # Infer from tracks/pours
        seen = sorted({t.layer_id for t in spec.pcb_tracks if t.layer_id in (1, 2) or 15 <= t.layer_id <= 46})
        return seen or [1, 2]
    return copper


def _adjacent_reference_layers(layer_id: int, copper_layers: list[int]) -> list[int]:
    if layer_id not in copper_layers or len(copper_layers) < 2:
        return []
    idx = copper_layers.index(layer_id)
    adj: list[int] = []
    if idx - 1 >= 0:
        adj.append(copper_layers[idx - 1])
    if idx + 1 < len(copper_layers):
        adj.append(copper_layers[idx + 1])
    return adj


# --------------------------------------------------------------------------- #
# Per-Net Copper Topology Graph (Pads + Tracks + Vias + Pours)
# --------------------------------------------------------------------------- #


class _DisjointSet:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _pad_touches_layers(pad: PcbPad, copper_layers: list[int]) -> list[int]:
    if pad.layer_id == 12 or pad.hole_mil > 0.0:
        return list(copper_layers)
    return [pad.layer_id]


def _pad_touches_pour(
    pad: PcbPad, island: _CompiledPourIsland
) -> bool:
    """True if pad center or thermal-relief spoke radius hits the pour island."""
    px, py = pad.world_x, pad.world_y
    if island.contains(px, py):
        return True
    r = max(pad.width_mil, pad.height_mil) * 0.5 + 14.0
    for k in range(8):
        ang = k * (math.pi / 4.0)
        if island.contains(px + r * math.cos(ang), py + r * math.sin(ang)):
            return True
    return False


def _via_touches_pour(via: PcbVia, island: _CompiledPourIsland) -> bool:
    if island.contains(via.x, via.y):
        return True
    r = via.via_diameter_mil * 0.5 + 14.0
    for k in range(8):
        ang = k * (math.pi / 4.0)
        if island.contains(via.x + r * math.cos(ang), via.y + r * math.sin(ang)):
            return True
    return False


def _build_net_track_graph(
    tracks: list[PcbTrack],
    pads: list[PcbPad],
    vias: list[PcbVia],
    copper_layers: list[int],
    tol_mil: float = 2.5,
) -> tuple[
    list[tuple[int, float, float]],  # node (layer, x, y)
    list[list[tuple[int, int, float]]],  # adj: node_idx -> [(nbr_idx, track_idx, len_mil)]
    list[tuple[int, int]],  # track_endpoints: (u_node, v_node) per track
    dict[int, set[int]],  # pad_idx -> set of node_idx
    dict[int, set[int]],  # via_idx -> set of node_idx
]:
    """Build geometric graph of track endpoints, pads, and vias for a single net."""
    nodes: list[tuple[int, float, float]] = []

    def get_or_add_node(layer: int, x: float, y: float, r_tol: float = tol_mil) -> int:
        best_i = -1
        best_d = r_tol
        for idx, (nl, nx, ny) in enumerate(nodes):
            if nl != layer:
                continue
            d = math.hypot(x - nx, y - ny)
            if d <= best_d:
                best_d = d
                best_i = idx
        if best_i >= 0:
            return best_i
        nodes.append((layer, x, y))
        return len(nodes) - 1

    track_endpoints: list[tuple[int, int]] = []
    for tr in tracks:
        r_tol = max(tol_mil, tr.width_mil * 0.45)
        u = get_or_add_node(tr.layer_id, tr.start_x, tr.start_y, r_tol)
        v = get_or_add_node(tr.layer_id, tr.end_x, tr.end_y, r_tol)
        track_endpoints.append((u, v))

    adj: list[list[tuple[int, int, float]]] = [[] for _ in range(len(nodes))]
    for t_idx, (u, v) in enumerate(track_endpoints):
        if u != v:
            w = tracks[t_idx].length_mil
            adj[u].append((v, t_idx, w))
            adj[v].append((u, t_idx, w))

    # Connect vias across layers at (via.x, via.y)
    via_nodes: dict[int, set[int]] = defaultdict(set)
    for v_idx, via in enumerate(vias):
        vr = max(tol_mil, via.via_diameter_mil * 0.5 + 1.5)
        matched = [
            idx
            for idx, (_nl, nx, ny) in enumerate(nodes)
            if math.hypot(via.x - nx, via.y - ny) <= vr
        ]
        if matched:
            via_nodes[v_idx].update(matched)
            # Zero-length bridge across layers on the same via
            anchor = matched[0]
            for other in matched[1:]:
                adj[anchor].append((other, -1, 0.0))
                adj[other].append((anchor, -1, 0.0))

    # Connect pads to nearby track nodes (or track segments passing over the pad)
    pad_nodes: dict[int, set[int]] = defaultdict(set)
    for p_idx, pad in enumerate(pads):
        p_layers = set(_pad_touches_layers(pad, copper_layers))
        pr = max(tol_mil, max(pad.width_mil, pad.height_mil) * 0.55 + 2.0)
        for idx, (nl, nx, ny) in enumerate(nodes):
            if nl in p_layers and math.hypot(pad.world_x - nx, pad.world_y - ny) <= pr:
                pad_nodes[p_idx].add(idx)
        # Also if a track passes right through the pad center without ending there
        if not pad_nodes[p_idx]:
            for t_idx, tr in enumerate(tracks):
                if tr.layer_id not in p_layers:
                    continue
                if (
                    _point_to_segment_distance(
                        pad.world_x, pad.world_y, tr.start_x, tr.start_y, tr.end_x, tr.end_y
                    )
                    <= pr
                ):
                    u, v = track_endpoints[t_idx]
                    pad_nodes[p_idx].add(u)
                    pad_nodes[p_idx].add(v)

    return nodes, adj, track_endpoints, pad_nodes, via_nodes


def _shortest_p2p_length_mm(
    adj: list[list[tuple[int, int, float]]],
    pad_nodes: dict[int, set[int]],
    pads: list[PcbPad],
    pad_to_comp: dict[int, str],
) -> float | None:
    """Compute shortest routed distance between primary endpoints (e.g., MCU/IC <-> Connector/IC).

    Returns None when <2 distinct pad groups exist in the track graph.
    """
    if len(pads) < 2 or not pad_nodes:
        return None

    # Prefer longest shortest path between two distinct component pads (handles MCU->Connector while ignoring short ESD stub)
    # Specifically, find driver/IC pad(s) vs connector/other pad(s) or max pairwise shortest path among connected pads
    active_pads = [pi for pi, nset in pad_nodes.items() if nset]
    if len(active_pads) < 2:
        return None

    import heapq

    def dijkstra(starts: set[int]) -> list[float]:
        dist = [math.inf] * len(adj)
        pq: list[tuple[float, int]] = []
        for s in starts:
            dist[s] = 0.0
            heapq.heappush(pq, (0.0, s))
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u]:
                continue
            for v, _ti, w in adj[u]:
                nd = d + w
                if nd < dist[v]:
                    dist[v] = nd
                    heapq.heappush(pq, (nd, v))
        return dist

    best_mm: float | None = None
    for i, pi in enumerate(active_pads):
        dist = dijkstra(pad_nodes[pi])
        ci = pad_to_comp.get(pi, "")
        for pj in active_pads[i + 1 :]:
            if ci and pad_to_comp.get(pj, "") == ci:
                continue
            d_min = min((dist[n] for n in pad_nodes[pj]), default=math.inf)
            if math.isfinite(d_min):
                mm = mil_to_mm(d_min)
                if best_mm is None or mm > best_mm:
                    best_mm = mm
    return best_mm


# --------------------------------------------------------------------------- #
# Main Checker Entrypoint
# --------------------------------------------------------------------------- #


def check_pcb(spec: BoardSpec, config: PcbCheckConfig | None = None) -> PcbCheckReport:
    """Run all deterministic PCB geometry & SI/PI checks on a parsed `BoardSpec`."""
    cfg = config or PcbCheckConfig()
    copper_layers = _get_copper_layers(spec)

    errors: list[PcbFinding] = []
    warnings: list[PcbFinding] = []
    infos: list[PcbFinding] = []
    hints: list[FirmwareConstraintHint] = []

    def add_finding(f: PcbFinding) -> None:
        if f.severity == "error":
            errors.append(f)
        elif f.severity == "warning":
            warnings.append(f)
        else:
            infos.append(f)

    # Index PCB data
    tracks_by_net: dict[str, list[PcbTrack]] = defaultdict(list)
    for tr in spec.pcb_tracks:
        tracks_by_net[tr.net].append(tr)

    vias_by_net: dict[str, list[PcbVia]] = defaultdict(list)
    for v in spec.pcb_vias:
        vias_by_net[v.net].append(v)

    pads_by_net: dict[str, list[tuple[PcbComponent, PcbPad]]] = defaultdict(list)
    pad_lookup: dict[tuple[str, str], tuple[PcbComponent, PcbPad]] = {}
    comp_by_des: dict[str, PcbComponent] = {}
    for comp in spec.pcb_components:
        comp_by_des[comp.designator] = comp
        for pad in comp.pads:
            pad_lookup[(comp.designator, pad.num)] = (comp, pad)
            if pad.net:
                pads_by_net[pad.net].append((comp, pad))

    net_info_map = {n.name: n for n in spec.pcb_net_infos}
    compiled_pours = _compile_pours(spec.pcb_pours)
    gnd_vias = [v for v in spec.pcb_vias if _is_ground_net(v.net)]

    all_net_names = sorted(
        set(tracks_by_net.keys()) | set(vias_by_net.keys()) | set(pads_by_net.keys())
    )
    all_net_names = [n for n in all_net_names if n]

    net_metrics: list[NetRoutingMetric] = []
    net_graphs: dict[str, tuple[Any, Any, Any, Any, Any]] = {}

    # ------------------------------------------------------------------ #
    # 1. Connectivity, Stubs, Acute Angles & Per-Net Metrics
    # ------------------------------------------------------------------ #
    sch_net_map = {n.net_name: n for n in spec.schematic_nets}

    for net_name in all_net_names:
        ntracks = tracks_by_net.get(net_name, [])
        nvias = vias_by_net.get(net_name, [])
        npads_pairs = pads_by_net.get(net_name, [])
        npads = [p for _, p in npads_pairs]
        pad_to_comp = {idx: comp.designator for idx, (comp, _) in enumerate(npads_pairs)}

        ninfo = net_info_map.get(net_name)
        is_diff = bool(ninfo and ninfo.differential_name)
        cat = classify_pcb_net(net_name, is_diff=is_diff)

        nodes, adj, tr_eps, pad_nodes, via_nodes = _build_net_track_graph(
            ntracks, npads, nvias, copper_layers, tol_mil=cfg.connect_tol_mil
        )
        net_graphs[net_name] = (nodes, adj, tr_eps, pad_nodes, via_nodes)

        total_mil = round(sum(t.length_mil for t in ntracks), 4)
        total_mm = mil_to_mm(total_mil)
        p2p_mm = _shortest_p2p_length_mm(adj, pad_nodes, npads, pad_to_comp)
        widths = [t.width_mil for t in ntracks if t.width_mil > 0]

        # Connectivity via DSU across pads + track nodes + vias + same-net copper pour islands
        # Nodes: [0..P-1] pads, [P..P+N-1] track nodes, [P+N..P+N+V-1] vias, [P+N+V..] pour islands
        net_islands: list[_CompiledPourIsland] = []
        for lid, islands in compiled_pours.items():
            for isl in islands:
                if isl.net == net_name:
                    net_islands.append(isl)

        P = len(npads)
        N = len(nodes)
        V = len(nvias)
        I = len(net_islands)
        dsu = _DisjointSet(P + N + V + I)

        for _ti, (u, v) in enumerate(tr_eps):
            dsu.union(P + u, P + v)
        for p_idx, nset in pad_nodes.items():
            for n_idx in nset:
                dsu.union(p_idx, P + n_idx)
        for v_idx, nset in via_nodes.items():
            for n_idx in nset:
                dsu.union(P + n_idx, P + N + v_idx)

        # Pad / via / track node -> pour islands
        for i_idx, isl in enumerate(net_islands):
            isl_id = P + N + V + i_idx
            for p_idx, pad in enumerate(npads):
                if isl.layer_id in _pad_touches_layers(pad, copper_layers) and _pad_touches_pour(pad, isl):
                    dsu.union(p_idx, isl_id)
            for v_idx, via in enumerate(nvias):
                if _via_touches_pour(via, isl):
                    dsu.union(P + N + v_idx, isl_id)
            for n_idx, (nl, nx, ny) in enumerate(nodes):
                if nl == isl.layer_id and isl.contains(nx, ny):
                    dsu.union(P + n_idx, isl_id)

        pad_roots = {dsu.find(p_idx) for p_idx in range(P)} if P > 0 else set()
        # Filter schematic expectation: only flag unrouted if net has >=2 pads on PCB
        if P >= 2 and len(pad_roots) > 1:
            # Group disconnected pads for crisp reporting
            groups: dict[int, list[str]] = defaultdict(list)
            for p_idx, (comp, pad) in enumerate(npads_pairs):
                groups[dsu.find(p_idx)].append(f"{comp.designator}.{pad.num}")
            first_pad = npads[0]
            add_finding(
                PcbFinding(
                    rule_id="PCB_UNROUTED_NET",
                    severity="error",
                    net=net_name,
                    layer=f"L{first_pad.layer_id}",
                    location_mm=(mil_to_mm(first_pad.world_x), mil_to_mm(first_pad.world_y)),
                    location_mil=(round(first_pad.world_x, 2), round(first_pad.world_y, 2)),
                    primitive_ids=[t.id for t in ntracks[:4]],
                    metrics={"islands": len(pad_roots), "groups": list(groups.values())},
                    message=(
                        f"Net `{net_name}` has {len(pad_roots)} disconnected pad islands on PCB: "
                        f"{list(groups.values())[:4]}"
                    ),
                    recommendation="Complete routing or add via/copper pour bridge between disconnected pads.",
                )
            )

        net_metrics.append(
            NetRoutingMetric(
                net=net_name,
                category=cat,
                total_length_mil=total_mil,
                total_length_mm=total_mm,
                p2p_length_mm=p2p_mm,
                track_count=len(ntracks),
                via_count=len(nvias),
                layers=sorted({t.layer_id for t in ntracks}),
                min_width_mil=min(widths) if widths else 0.0,
                max_width_mil=max(widths) if widths else 0.0,
                connected_components=max(1, len(pad_roots)),
            )
        )

        # Skip geometric trace checks for pure GND/power pours unless explicit tracks exist
        if cat == "POWER" and not ntracks:
            continue

        # 1b. Dangling tracks (open ends not touching any pad, via, or pour)
        if cat != "POWER":
            pad_node_all = set().union(*pad_nodes.values()) if pad_nodes else set()
            via_node_all = set().union(*via_nodes.values()) if via_nodes else set()
            for n_idx, nbrs in enumerate(adj):
                if len(nbrs) != 1:
                    continue
                if n_idx in pad_node_all or n_idx in via_node_all:
                    continue
                nl, nx, ny = nodes[n_idx]
                # Ignore if sitting inside a same-net pour island
                if any(isl.layer_id == nl and isl.contains(nx, ny) for isl in net_islands):
                    continue
                _nbr, tr_idx, _w = nbrs[0]
                tr = ntracks[tr_idx]
                add_finding(
                    PcbFinding(
                        rule_id="PCB_DANGLING_TRACK",
                        severity="error" if _is_high_speed_category(cat) else "warning",
                        net=net_name,
                        layer=f"L{nl}",
                        location_mm=(mil_to_mm(nx), mil_to_mm(ny)),
                        location_mil=(round(nx, 2), round(ny, 2)),
                        primitive_ids=[tr.id],
                        metrics={"track_length_mm": tr.length_mm},
                        message=(
                            f"Dangling open-ended track on `{net_name}` at "
                            f"({mil_to_mm(nx):.2f}, {mil_to_mm(ny):.2f}) mm (len={tr.length_mm:.2f} mm)"
                        ),
                        recommendation="Remove floating antenna stub or connect endpoint to target pad/via.",
                    )
                )

        # 1c. High-speed T-branch Stubs (e.g. ESD/unterminated branch off USB/OSC/SPI)
        if cat in {"USB_DIFF", "MIPI_DIFF", "OSC", "QSPI", "SDIO", "RMII"} and len(ntracks) >= 3:
            pad_node_all = set().union(*pad_nodes.values()) if pad_nodes else set()
            seen_branch_sets: set[frozenset[str]] = set()

            for n_idx, nbrs in enumerate(adj):
                if len(nbrs) < 3:
                    continue
                for first_nbr, first_ti, first_len in nbrs:
                    branch_len_mil = first_len
                    branch_ids = [ntracks[first_ti].id]
                    prev = n_idx
                    curr = first_nbr
                    steps = 0
                    hit_junction = False
                    while steps < 30:
                        steps += 1
                        c_nbrs = [e for e in adj[curr] if e[0] != prev and e[1] >= 0]
                        if len(c_nbrs) == 0:
                            break
                        if len(c_nbrs) > 1:
                            hit_junction = True
                            break
                        nxt, ti, seg_len = c_nbrs[0]
                        branch_len_mil += seg_len
                        branch_ids.append(ntracks[ti].id)
                        prev, curr = curr, nxt

                    if hit_junction:
                        continue

                    branch_key = frozenset(branch_ids)
                    if branch_key in seen_branch_sets:
                        continue
                    seen_branch_sets.add(branch_key)

                    branch_mm = mil_to_mm(branch_len_mil)
                    if branch_mm < cfg.hs_branch_stub_warn_mm:
                        continue

                    # Identify which pad the branch terminates at
                    term_pad_idx: int | None = None
                    for pi, nset in pad_nodes.items():
                        if curr in nset:
                            term_pad_idx = pi
                            break

                    term_desc = "open end"
                    term_des = ""
                    if term_pad_idx is not None and term_pad_idx < len(npads_pairs):
                        comp, pad = npads_pairs[term_pad_idx]
                        term_des = comp.designator.upper()
                        term_desc = f"{comp.designator}.{pad.num}"

                    # If the branch terminates at another pin of the same connector (e.g. USB reversible bridge)
                    # check if the junction node touches the same component
                    is_connector_internal_bridge = False
                    if term_des.startswith(("USB", "J", "CON", "TYPEC")):
                        junction_comps = {
                            pad_to_comp[pi] for pi, nset in pad_nodes.items() if n_idx in nset
                        }
                        if term_des in junction_comps:
                            is_connector_internal_bridge = True

                    if is_connector_internal_bridge:
                        infos.append(
                            PcbFinding(
                                rule_id="PCB_CONNECTOR_PIN_BRIDGE",
                                severity="info",
                                net=net_name,
                                layer=f"L{nodes[n_idx][0]}",
                                location_mm=(mil_to_mm(nodes[n_idx][1]), mil_to_mm(nodes[n_idx][2])),
                                location_mil=(round(nodes[n_idx][1], 2), round(nodes[n_idx][2], 2)),
                                primitive_ids=branch_ids,
                                metrics={"bridge_length_mm": branch_mm, "connector": term_desc},
                                message=f"Reversible connector pin jumper on `{net_name}` to {term_desc} ({branch_mm:.2f} mm)",
                            )
                        )
                        continue

                    # Check if it branches to an edge pin header (H*, P*, JP*)
                    is_header = term_des.startswith(("H", "P", "JP"))
                    is_passive = term_des.startswith(("C", "R", "L", "D"))

                    if p2p_mm and branch_mm < p2p_mm * 0.7:
                        nl, nx, ny = nodes[n_idx]
                        sev = "error" if (branch_mm >= cfg.hs_branch_stub_error_mm and not is_passive) else "warning"
                        msg_target = f" leading to {term_desc}" if term_pad_idx is not None else ""
                        rec = (
                            f"Avoid branching high-speed signal to pin header {term_desc} or isolate with jumper/resistor."
                            if is_header
                            else "Use fly-by daisy-chain routing through pad instead of T-stub."
                        )
                        add_finding(
                            PcbFinding(
                                rule_id="PCB_HIGH_SPEED_STUB",
                                severity=sev,
                                net=net_name,
                                layer=f"L{nl}",
                                location_mm=(mil_to_mm(nx), mil_to_mm(ny)),
                                location_mil=(round(nx, 2), round(ny, 2)),
                                primitive_ids=branch_ids,
                                metrics={"stub_length_mm": branch_mm, "p2p_length_mm": p2p_mm, "terminator": term_desc},
                                message=(
                                    f"High-speed branch stub on `{net_name}` of length {branch_mm:.2f} mm{msg_target} "
                                    f"branching off main path ({p2p_mm:.2f} mm)"
                                ),
                                recommendation=rec,
                            )
                        )

        # 1d. Acute-angle bends (< 85 deg interior angle on same layer)
        if cat != "POWER":
            for n_idx, nbrs in enumerate(adj):
                same_layer_edges = [(nbr, ti) for nbr, ti, _w in nbrs if ti >= 0 and ntracks[ti].kind == "LINE"]
                if len(same_layer_edges) < 2:
                    continue
                nl, nx, ny = nodes[n_idx]
                vecs: list[tuple[float, float, str]] = []
                for nbr, ti in same_layer_edges:
                    _, x2, y2 = nodes[nbr]
                    vx, vy = x2 - nx, y2 - ny
                    mag = math.hypot(vx, vy)
                    if mag > 2.0:  # ignore micro segments < 2 mil
                        vecs.append((vx / mag, vy / mag, ntracks[ti].id))
                for i in range(len(vecs)):
                    for j in range(i + 1, len(vecs)):
                        dot = max(-1.0, min(1.0, vecs[i][0] * vecs[j][0] + vecs[i][1] * vecs[j][1]))
                        ang = math.degrees(math.acos(dot))
                        if ang < cfg.acute_angle_min_deg:
                            add_finding(
                                PcbFinding(
                                    rule_id="PCB_ACUTE_ANGLE",
                                    severity="error" if _is_high_speed_category(cat) else "warning",
                                    net=net_name,
                                    layer=f"L{nl}",
                                    location_mm=(mil_to_mm(nx), mil_to_mm(ny)),
                                    location_mil=(round(nx, 2), round(ny, 2)),
                                    primitive_ids=[vecs[i][2], vecs[j][2]],
                                    metrics={"interior_angle_deg": round(ang, 1)},
                                    message=(
                                        f"Acute bend ({ang:.1f} deg < {cfg.acute_angle_min_deg:.0f} deg) "
                                        f"on `{net_name}` at ({mil_to_mm(nx):.2f}, {mil_to_mm(ny):.2f}) mm"
                                    ),
                                    recommendation="Replace sharp/acute bend with 45-deg chamfer or arc miter.",
                                )
                            )

    # ------------------------------------------------------------------ #
    # 2. Differential Pair & High-Speed Bus Skew / Length Checks
    # ------------------------------------------------------------------ #
    diff_groups: dict[str, list[PcbNetInfo]] = defaultdict(list)
    for ni in spec.pcb_net_infos:
        if ni.differential_name:
            diff_groups[ni.differential_name].append(ni)

    # Fallback: auto-pair USB D+ / D- even if PCB differentialName wasn't set
    if not diff_groups:
        usb_pos = [n for n in all_net_names if any(k in n.upper() for k in ("D+", "DP", "USB_P")) and "USB" in n.upper()]
        usb_neg = [n for n in all_net_names if any(k in n.upper() for k in ("D-", "DM", "USB_N")) and "USB" in n.upper()]
        if len(usb_pos) == 1 and len(usb_neg) == 1:
            diff_groups["AUTO_USB_DP"] = [
                PcbNetInfo(name=usb_pos[0], differential_name="AUTO_USB_DP", is_positive_net=True),
                PcbNetInfo(name=usb_neg[0], differential_name="AUTO_USB_DP", is_positive_net=False),
            ]

    metric_by_net = {m.net: m for m in net_metrics}
    diff_metrics: list[DiffPairMetric] = []

    for dp_name, members in sorted(diff_groups.items()):
        if len(members) < 2:
            continue
        pos = next((m for m in members if m.is_positive_net), members[0])
        neg = next((m for m in members if m.name != pos.name), members[1])
        pm = metric_by_net.get(pos.name)
        nm = metric_by_net.get(neg.name)
        if not pm or not nm:
            continue
        skew_mm = round(abs(pm.total_length_mm - nm.total_length_mm), 4)
        p2p_skew = (
            round(abs(pm.p2p_length_mm - nm.p2p_length_mm), 4)
            if (pm.p2p_length_mm is not None and nm.p2p_length_mm is not None)
            else None
        )
        dp_m = DiffPairMetric(
            pair_name=dp_name,
            pos_net=pos.name,
            neg_net=neg.name,
            pos_length_mm=pm.total_length_mm,
            neg_length_mm=nm.total_length_mm,
            skew_mm=skew_mm,
            pos_p2p_mm=pm.p2p_length_mm,
            neg_p2p_mm=nm.p2p_length_mm,
            p2p_skew_mm=p2p_skew,
            pos_vias=pm.via_count,
            neg_vias=nm.via_count,
        )
        diff_metrics.append(dp_m)

        is_mipi_or_hs = any(k in f"{pos.name} {neg.name}".upper() for k in ("MIPI", "DSI", "CSI", "HDMI", "LVDS"))
        w_thr = cfg.diff_hs_skew_warn_mm if is_mipi_or_hs else cfg.diff_skew_warn_mm
        e_thr = cfg.diff_hs_skew_error_mm if is_mipi_or_hs else cfg.diff_skew_error_mm
        effective_skew = p2p_skew if (p2p_skew is not None and p2p_skew > skew_mm) else skew_mm

        if effective_skew >= w_thr:
            sev = "error" if effective_skew >= e_thr else "warning"
            shorter = pos.name if pm.total_length_mm < nm.total_length_mm else neg.name
            all_ids = [t.id for t in tracks_by_net.get(pos.name, []) + tracks_by_net.get(neg.name, [])]
            first_tr = (tracks_by_net.get(pos.name) or tracks_by_net.get(neg.name) or [None])[0]
            loc_mil = (first_tr.start_x, first_tr.start_y) if first_tr else (0.0, 0.0)
            add_finding(
                PcbFinding(
                    rule_id="PCB_DIFF_PAIR_SKEW",
                    severity=sev,
                    net=f"{pos.name}/{neg.name}",
                    layer=",".join(f"L{l}" for l in sorted(set(pm.layers + nm.layers))) or "L1",
                    location_mm=(mil_to_mm(loc_mil[0]), mil_to_mm(loc_mil[1])),
                    location_mil=loc_mil,
                    primitive_ids=all_ids,
                    metrics={
                        "pair": dp_name,
                        "pos_mm": pm.total_length_mm,
                        "neg_mm": nm.total_length_mm,
                        "total_skew_mm": skew_mm,
                        "p2p_skew_mm": p2p_skew,
                    },
                    message=(
                        f"Differential pair `{dp_name}` skew={effective_skew:.3f} mm exceeds "
                        f"{w_thr:.2f} mm ({pos.name}={pm.total_length_mm:.2f} mm, {neg.name}={nm.total_length_mm:.2f} mm)"
                    ),
                    recommendation=f"Add serpentine length tuning on shorter net `{shorter}` to match within {w_thr:.2f} mm.",
                )
            )
            if sev == "error" and "USB" in f"{pos.name} {neg.name}".upper():
                hints.append(
                    FirmwareConstraintHint(
                        bus="USB",
                        nets=[pos.name, neg.name],
                        action="VERIFY_USB_FS_INTEGRITY",
                        reason=f"USB differential skew {effective_skew:.2f} mm exceeds target budget",
                        recommended_params={"usb_speed": "FULL_SPEED_12M", "enable_sof_retry": True},
                    )
                )

    # Bus group skew & length checks (SPI, QSPI, SDIO, RMII)
    bus_groups: dict[str, list[NetRoutingMetric]] = defaultdict(list)
    for m in net_metrics:
        if m.category in {"SPI", "QSPI", "SDIO", "RMII"} and m.total_length_mm > 0:
            # Group by prefix like SPI1, SPI2, SDIO, QSPI, RMII
            match = re.match(r"^(QSPI\d*|SDIO\d*|SDMMC\d*|SPI\d*|RMII\d*)", m.net.upper())
            bname = match.group(1) if match else m.category
            bus_groups[bname].append(m)

    bus_metrics: list[BusGroupMetric] = []
    for bname, members in sorted(bus_groups.items()):
        if len(members) >= 2:
            lens = {m.net: m.total_length_mm for m in members}
            mn = min(lens.values())
            mx = max(lens.values())
            skew = round(mx - mn, 4)
            bus_metrics.append(
                BusGroupMetric(
                    bus_name=bname,
                    nets=list(lens.keys()),
                    lengths_mm=lens,
                    min_length_mm=mn,
                    max_length_mm=mx,
                    skew_mm=skew,
                )
            )
            if skew >= cfg.bus_skew_warn_mm:
                sev = "error" if skew >= cfg.bus_skew_error_mm else "warning"
                all_ids = [t.id for m in members for t in tracks_by_net.get(m.net, [])]
                first_tr = next((t for m in members for t in tracks_by_net.get(m.net, [])), None)
                loc_mil = (first_tr.start_x, first_tr.start_y) if first_tr else (0.0, 0.0)
                add_finding(
                    PcbFinding(
                        rule_id="PCB_BUS_LENGTH_SKEW",
                        severity=sev,
                        net=",".join(lens.keys()),
                        layer=",".join(f"L{l}" for l in sorted({l for m in members for l in m.layers})) or "L1",
                        location_mm=(mil_to_mm(loc_mil[0]), mil_to_mm(loc_mil[1])),
                        location_mil=loc_mil,
                        primitive_ids=all_ids[:16],
                        metrics={"bus": bname, "skew_mm": skew, "lengths_mm": lens},
                        message=f"Bus `{bname}` trace length skew={skew:.2f} mm (min={mn:.2f} mm, max={mx:.2f} mm)",
                        recommendation=f"Length-match `{bname}` signals or derate peripheral clock in firmware.",
                    )
                )
                hints.append(
                    FirmwareConstraintHint(
                        bus=bname,
                        nets=list(lens.keys()),
                        action="DERATE_CLOCK",
                        reason=f"Bus `{bname}` length mismatch ({skew:.2f} mm) risks setup/hold margin at max clock",
                        recommended_params={
                            "prescaler": "SPI_BAUDRATEPRESCALER_16" if "SPI" in bname else "CLK_DIV_4",
                            "gpio_speed": "GPIO_SPEED_FREQ_MEDIUM",
                        },
                    )
                )

        for m in members:
            if m.total_length_mm >= cfg.hs_max_length_warn_mm:
                sev = "error" if m.total_length_mm >= cfg.hs_max_length_error_mm else "warning"
                trs = tracks_by_net.get(m.net, [])
                loc_mil = (trs[0].start_x, trs[0].start_y) if trs else (0.0, 0.0)
                add_finding(
                    PcbFinding(
                        rule_id="PCB_HIGH_SPEED_LENGTH",
                        severity=sev,
                        net=m.net,
                        layer=",".join(f"L{l}" for l in m.layers) or "L1",
                        location_mm=(mil_to_mm(loc_mil[0]), mil_to_mm(loc_mil[1])),
                        location_mil=loc_mil,
                        primitive_ids=[t.id for t in trs],
                        metrics={"length_mm": m.total_length_mm},
                        message=f"High-speed net `{m.net}` total length={m.total_length_mm:.2f} mm exceeds {cfg.hs_max_length_warn_mm:.0f} mm",
                        recommendation="Shorten trace or lower bus clock speed in firmware.",
                    )
                )
                hints.append(
                    FirmwareConstraintHint(
                        bus=bname,
                        nets=[m.net],
                        action="DERATE_CLOCK",
                        reason=f"Long high-speed trace `{m.net}` ({m.total_length_mm:.1f} mm)",
                        recommended_params={"prescaler": "SPI_BAUDRATEPRESCALER_16", "gpio_speed": "GPIO_SPEED_FREQ_MEDIUM"},
                    )
                )

    # ------------------------------------------------------------------ #
    # 3. High-Speed Vias & 2.0 mm Return Stitching Via Check
    # ------------------------------------------------------------------ #
    for m in net_metrics:
        if not _is_high_speed_category(m.category):
            continue
        nvias = vias_by_net.get(m.net, [])
        if m.category in {"USB_DIFF", "MIPI_DIFF", "OSC"} and len(nvias) > cfg.hs_max_vias_warn:
            sev = "error" if len(nvias) > cfg.hs_max_vias_error else "warning"
            add_finding(
                PcbFinding(
                    rule_id="PCB_EXCESSIVE_VIAS",
                    severity=sev,
                    net=m.net,
                    layer="MULTI",
                    location_mm=(mil_to_mm(nvias[0].x), mil_to_mm(nvias[0].y)),
                    location_mil=(nvias[0].x, nvias[0].y),
                    primitive_ids=[v.id for v in nvias],
                    metrics={"via_count": len(nvias)},
                    message=f"High-speed net `{m.net}` uses {len(nvias)} layer-transition vias (> {cfg.hs_max_vias_warn})",
                    recommendation="Keep differential/clock nets on a single reference layer whenever possible.",
                )
            )

        for via in nvias:
            if not gnd_vias:
                nearest_mm = math.inf
            else:
                nearest_mm = min(math.hypot(via.x - gv.x, via.y - gv.y) * MIL_TO_MM for gv in gnd_vias)
            if nearest_mm > cfg.return_via_radius_mm:
                sev = "error" if m.category in {"USB_DIFF", "MIPI_DIFF"} else "warning"
                add_finding(
                    PcbFinding(
                        rule_id="PCB_MISSING_RETURN_VIA",
                        severity=sev,
                        net=m.net,
                        layer="MULTI",
                        location_mm=(mil_to_mm(via.x), mil_to_mm(via.y)),
                        location_mil=(round(via.x, 2), round(via.y, 2)),
                        primitive_ids=[via.id],
                        metrics={
                            "nearest_gnd_via_mm": round(nearest_mm, 3) if math.isfinite(nearest_mm) else None,
                            "limit_mm": cfg.return_via_radius_mm,
                        },
                        message=(
                            f"Signal via {via.id} on `{m.net}` has no GND stitching via within "
                            f"{cfg.return_via_radius_mm:.1f} mm "
                            f"(nearest={'none' if not math.isfinite(nearest_mm) else f'{nearest_mm:.2f} mm'})"
                        ),
                        recommendation=f"Place a GND return via within {cfg.return_via_radius_mm:.1f} mm of signal via {via.id}.",
                    )
                )
                if m.category in {"USB_DIFF", "MIPI_DIFF"}:
                    hints.append(
                        FirmwareConstraintHint(
                            bus="USB" if "USB" in m.net.upper() else "MIPI",
                            nets=[m.net],
                            action="VERIFY_USB_FS_INTEGRITY",
                            reason=f"Signal via {via.id} on `{m.net}` lacks adjacent GND stitching via ({nearest_mm:.2f} mm > {cfg.return_via_radius_mm:.1f} mm)",
                            recommended_params={"usb_speed": "FULL_SPEED_12M", "enable_sof_retry": True},
                        )
                    )

    # ------------------------------------------------------------------ #
    # 4. Cross-Split / Reference Plane Continuity Check
    # ------------------------------------------------------------------ #
    ref_pours_by_layer: dict[int, list[_CompiledPourIsland]] = defaultdict(list)
    for lid, islands in compiled_pours.items():
        for isl in islands:
            if _is_ground_net(isl.net) or len(copper_layers) >= 4:
                ref_pours_by_layer[lid].append(isl)

    no_ref_layers_reported: set[int] = set()
    for m in net_metrics:
        if not _is_high_speed_category(m.category):
            continue
        for tr in tracks_by_net.get(m.net, []):
            adj_layers = _adjacent_reference_layers(tr.layer_id, copper_layers)
            if not adj_layers:
                continue
            # Check if ANY adjacent reference layer has poured reference copper
            candidate_pours = [isl for al in adj_layers for isl in ref_pours_by_layer.get(al, [])]
            if not candidate_pours:
                if tr.layer_id not in no_ref_layers_reported:
                    no_ref_layers_reported.add(tr.layer_id)
                    add_finding(
                        PcbFinding(
                            rule_id="PCB_NO_REFERENCE_PLANE",
                            severity="warning",
                            net=m.net,
                            layer=f"L{tr.layer_id}",
                            location_mm=(mil_to_mm(tr.start_x), mil_to_mm(tr.start_y)),
                            location_mil=(tr.start_x, tr.start_y),
                            primitive_ids=[tr.id],
                            metrics={"adjacent_layers": adj_layers},
                            message=(
                                f"Adjacent reference layer(s) {adj_layers} for L{tr.layer_id} have no reference copper pour"
                            ),
                            recommendation="Add continuous GND copper pour on adjacent reference layer.",
                        )
                    )
                continue

            pts = _sample_track_points(tr, step_mil=cfg.cross_split_sample_step_mil)
            uncovered = [not any(isl.contains(px, py) for isl in candidate_pours) for px, py in pts]
            if not any(uncovered):
                continue

            # Measure longest contiguous unreferenced span
            max_run = 0
            cur_run = 0
            best_mid_idx = 0
            cur_start = 0
            for idx, miss in enumerate(uncovered):
                if miss:
                    if cur_run == 0:
                        cur_start = idx
                    cur_run += 1
                    if cur_run > max_run:
                        max_run = cur_run
                        best_mid_idx = (cur_start + idx) // 2
                else:
                    cur_run = 0

            span_mm = (max_run / max(1, len(pts) - 1)) * tr.length_mm if len(pts) > 1 else tr.length_mm
            if span_mm >= cfg.cross_split_min_span_mm:
                mx, my = pts[best_mid_idx]
                is_crit = m.category in {"USB_DIFF", "MIPI_DIFF"}
                is_2layer = len(copper_layers) <= 2
                sev = "error" if (is_crit and span_mm >= cfg.cross_split_error_span_mm) else "warning"
                rec = (
                    "Re-route over continuous GND reference copper or add stitching vias/pour bridge."
                    if not is_2layer
                    else "On 2-layer board, cross-layer routing fragments GND return copper; consider 4-layer stackup or re-route critical traces over unbroken GND."
                )
                add_finding(
                    PcbFinding(
                        rule_id="PCB_CROSS_SPLIT",
                        severity=sev,
                        net=m.net,
                        layer=f"L{tr.layer_id}",
                        location_mm=(mil_to_mm(mx), mil_to_mm(my)),
                        location_mil=(round(mx, 2), round(my, 2)),
                        primitive_ids=[tr.id],
                        metrics={
                            "unreferenced_span_mm": round(span_mm, 3),
                            "track_length_mm": tr.length_mm,
                            "reference_layers": adj_layers,
                            "is_2layer": is_2layer,
                        },
                        message=(
                            f"Track {tr.id} on `{m.net}` (L{tr.layer_id}) crosses reference-plane split/void "
                            f"for {span_mm:.2f} mm (adj layers={adj_layers})"
                        ),
                        recommendation=rec,
                    )
                )
                if m.category in {"SPI", "QSPI", "SDIO"}:
                    hints.append(
                        FirmwareConstraintHint(
                            bus=m.category,
                            nets=[m.net],
                            action="DERATE_CLOCK",
                            reason=f"Net `{m.net}` crosses reference plane split ({span_mm:.2f} mm)",
                            recommended_params={
                                "prescaler": "SPI_BAUDRATEPRESCALER_16",
                                "gpio_speed": "GPIO_SPEED_FREQ_MEDIUM",
                            },
                        )
                    )

    # ------------------------------------------------------------------ #
    # 5. Decoupling Capacitor & Series Matching Resistor Proximity
    # ------------------------------------------------------------------ #
    ic_comps = [c for c in spec.pcb_components if c.designator.upper().startswith("U") and len(c.pads) >= 4]
    cap_comps = [c for c in spec.pcb_components if c.designator.upper().startswith("C") and len(c.pads) == 2]
    res_comps = [c for c in spec.pcb_components if c.designator.upper().startswith("R") and len(c.pads) == 2]

    for cap in cap_comps:
        p0, p1 = cap.pads[0], cap.pads[1]
        nets = {p0.net, p1.net}
        if not any(_is_ground_net(n) for n in nets):
            continue
        pwr_pad = p1 if _is_ground_net(p0.net) else p0
        if not pwr_pad.net or classify_pcb_net(pwr_pad.net) != "POWER":
            continue
        # Find nearest IC power pad on the same power net
        best_dist_mm = math.inf
        best_ic = ""
        for ic in ic_comps:
            for ip in ic.pads:
                if ip.net == pwr_pad.net:
                    d_mm = math.hypot(pwr_pad.world_x - ip.world_x, pwr_pad.world_y - ip.world_y) * MIL_TO_MM
                    if d_mm < best_dist_mm:
                        best_dist_mm = d_mm
                        best_ic = f"{ic.designator}.{ip.num}"
        if math.isfinite(best_dist_mm) and best_dist_mm > cfg.decoupling_warn_mm:
            sev = "error" if best_dist_mm > cfg.decoupling_error_mm else "warning"
            add_finding(
                PcbFinding(
                    rule_id="PCB_DECOUPLING_DISTANCE",
                    severity=sev,
                    net=pwr_pad.net,
                    layer=f"L{cap.layer_id}",
                    location_mm=(mil_to_mm(cap.x), mil_to_mm(cap.y)),
                    location_mil=(round(cap.x, 2), round(cap.y, 2)),
                    primitive_ids=[cap.id],
                    metrics={"distance_mm": round(best_dist_mm, 2), "target_pad": best_ic},
                    message=(
                        f"Decoupling cap `{cap.designator}` ({pwr_pad.net}) is {best_dist_mm:.2f} mm "
                        f"from nearest IC power pin {best_ic} (> {cfg.decoupling_warn_mm:.1f} mm)"
                    ),
                    recommendation=f"Move `{cap.designator}` closer to {best_ic} to minimize loop inductance.",
                )
            )

    for res in res_comps:
        p0, p1 = res.pads[0], res.pads[1]
        for rp in (p0, p1):
            if not rp.net:
                continue
            rcat = classify_pcb_net(rp.net)
            if not _is_high_speed_category(rcat):
                continue
            best_mm = math.inf
            best_ic = ""
            for ic in ic_comps:
                for ip in ic.pads:
                    if ip.net == rp.net:
                        d_mm = math.hypot(rp.world_x - ip.world_x, rp.world_y - ip.world_y) * MIL_TO_MM
                        if d_mm < best_mm:
                            best_mm = d_mm
                            best_ic = f"{ic.designator}.{ip.num}"
            if math.isfinite(best_mm) and best_mm > cfg.series_res_warn_mm:
                sev = "error" if best_mm > cfg.series_res_error_mm else "warning"
                add_finding(
                    PcbFinding(
                        rule_id="PCB_SERIES_RES_DISTANCE",
                        severity=sev,
                        net=rp.net,
                        layer=f"L{res.layer_id}",
                        location_mm=(mil_to_mm(res.x), mil_to_mm(res.y)),
                        location_mil=(round(res.x, 2), round(res.y, 2)),
                        primitive_ids=[res.id],
                        metrics={"distance_mm": round(best_mm, 2), "target_pad": best_ic},
                        message=(
                            f"Series resistor `{res.designator}` on `{rp.net}` is {best_mm:.2f} mm from {best_ic}"
                        ),
                        recommendation=f"Place series termination/damping resistor `{res.designator}` near source driver pin.",
                    )
                )

    # ------------------------------------------------------------------ #
    # 6. 3W Rule, Long Parallel Crosstalk, and Power/Inductor Interference
    # ------------------------------------------------------------------ #
    tracks_by_layer: dict[int, list[PcbTrack]] = defaultdict(list)
    for tr in spec.pcb_tracks:
        if tr.kind == "LINE" and tr.net:
            tracks_by_layer[tr.layer_id].append(tr)

    # Precompute bboxes
    reported_3w: set[tuple[str, str]] = set()
    reported_xtalk: set[tuple[str, str]] = set()

    for lid, ltracks in tracks_by_layer.items():
        boxes = [
            (
                min(t.start_x, t.end_x),
                min(t.start_y, t.end_y),
                max(t.start_x, t.end_x),
                max(t.start_y, t.end_y),
            )
            for t in ltracks
        ]
        for i, t1 in enumerate(ltracks):
            cat1 = classify_pcb_net(t1.net, is_diff=bool(net_info_map.get(t1.net) and net_info_map[t1.net].differential_name))
            if cat1 == "POWER":
                continue
            hs1 = _is_high_speed_category(cat1)
            dp1 = net_info_map[t1.net].differential_name if t1.net in net_info_map else None
            b1 = boxes[i]
            search_pad_mil = max(t1.width_mil * 3.5 + 15.0, cfg.crosstalk_max_gap_mm * MM_TO_MIL + 15.0)

            for j in range(i + 1, len(ltracks)):
                t2 = ltracks[j]
                if t2.net == t1.net:
                    continue
                # Ground guard traces are intentional coplanar shielding, not 3W aggressors or crosstalk
                if _is_ground_net(t1.net) or _is_ground_net(t2.net):
                    continue

                dp2 = net_info_map[t2.net].differential_name if t2.net in net_info_map else None
                # Skip intentional intra-differential-pair coupling
                if dp1 and dp2 and dp1 == dp2:
                    continue
                b2 = boxes[j]
                if (
                    b2[0] > b1[2] + search_pad_mil
                    or b2[2] < b1[0] - search_pad_mil
                    or b2[1] > b1[3] + search_pad_mil
                    or b2[3] < b1[1] - search_pad_mil
                ):
                    continue

                ov_mil = _parallel_overlap_mil(t1, t2)
                if ov_mil <= 1.0:
                    continue
                ov_mm = mil_to_mm(ov_mil)

                center_dist_mil = _segment_to_segment_distance(
                    t1.start_x, t1.start_y, t1.end_x, t1.end_y,
                    t2.start_x, t2.start_y, t2.end_x, t2.end_y,
                )
                edge_gap_mil = center_dist_mil - 0.5 * (t1.width_mil + t2.width_mil)
                edge_gap_mm = mil_to_mm(max(0.0, edge_gap_mil))

                cat2 = classify_pcb_net(t2.net, is_diff=bool(dp2))
                hs2 = _is_high_speed_category(cat2)

                # 3W rule: edge-to-edge < 2*W (i.e. center-to-center < 3*W) along parallel run >= 1.5 mm
                if (hs1 or hs2) and ov_mm >= cfg.three_w_min_parallel_mm:
                    ref_w = max(t1.width_mil if hs1 else 0.0, t2.width_mil if hs2 else 0.0)
                    if edge_gap_mil < 2.0 * ref_w:
                        pair_key = tuple(sorted((t1.net, t2.net)))
                        if pair_key not in reported_3w:
                            reported_3w.add(pair_key)
                            mx = 0.5 * (t1.start_x + t1.end_x)
                            my = 0.5 * (t1.start_y + t1.end_y)
                            hs_net = t1.net if hs1 else t2.net
                            add_finding(
                                PcbFinding(
                                    rule_id="PCB_3W_VIOLATION",
                                    severity="error" if ("OSC" in (cat1, cat2)) else "warning",
                                    net=f"{t1.net}<->{t2.net}",
                                    layer=f"L{lid}",
                                    location_mm=(mil_to_mm(mx), mil_to_mm(my)),
                                    location_mil=(round(mx, 2), round(my, 2)),
                                    primitive_ids=[t1.id, t2.id],
                                    metrics={
                                        "edge_gap_mm": edge_gap_mm,
                                        "edge_gap_mil": round(edge_gap_mil, 2),
                                        "required_2w_mil": round(2.0 * ref_w, 2),
                                        "parallel_mm": ov_mm,
                                    },
                                    message=(
                                        f"3W spacing violation near `{hs_net}` vs `{t2.net if hs_net == t1.net else t1.net}` on L{lid}: "
                                        f"edge gap={edge_gap_mil:.1f} mil (< 2W={2.0*ref_w:.1f} mil) over {ov_mm:.2f} mm"
                                    ),
                                    recommendation="Increase spacing between parallel tracks to >= 2W edge-to-edge (3W center-to-center).",
                                )
                            )

                # Long parallel crosstalk
                if ov_mm >= cfg.crosstalk_min_parallel_mm and edge_gap_mm <= cfg.crosstalk_max_gap_mm:
                    pair_key = tuple(sorted((t1.net, t2.net)))
                    if pair_key not in reported_xtalk:
                        reported_xtalk.add(pair_key)
                        mx = 0.5 * (t1.start_x + t1.end_x)
                        my = 0.5 * (t1.start_y + t1.end_y)
                        add_finding(
                            PcbFinding(
                                rule_id="PCB_PARALLEL_CROSSTALK",
                                severity="warning",
                                net=f"{t1.net}<->{t2.net}",
                                layer=f"L{lid}",
                                location_mm=(mil_to_mm(mx), mil_to_mm(my)),
                                location_mil=(round(mx, 2), round(my, 2)),
                                primitive_ids=[t1.id, t2.id],
                                metrics={"parallel_mm": ov_mm, "edge_gap_mm": edge_gap_mm},
                                message=(
                                    f"Long parallel run ({ov_mm:.2f} mm) with tight gap ({edge_gap_mm:.2f} mm) "
                                    f"between `{t1.net}` and `{t2.net}` on L{lid}"
                                ),
                                recommendation="Separate parallel runs or insert ground guard trace.",
                            )
                        )

    # Power inductor / high-current switching interference with OSC/USB/HS
    inductors = [c for c in spec.pcb_components if re.match(r"^L\d+$", c.designator.upper())]
    hs_sensitive = [m.net for m in net_metrics if m.category in {"OSC", "USB_DIFF", "MIPI_DIFF"}]
    for ind in inductors:
        ind_pts = [(p.world_x, p.world_y) for p in ind.pads] or [(ind.x, ind.y)]
        for net_name in hs_sensitive:
            for tr in tracks_by_net.get(net_name, []):
                min_d_mm = min(
                    _point_to_segment_distance(px, py, tr.start_x, tr.start_y, tr.end_x, tr.end_y) * MIL_TO_MM
                    for px, py in ind_pts
                )
                if min_d_mm < cfg.power_interference_radius_mm:
                    add_finding(
                        PcbFinding(
                            rule_id="PCB_POWER_INTERFERENCE",
                            severity="warning",
                            net=net_name,
                            layer=f"L{tr.layer_id}",
                            location_mm=(mil_to_mm(ind.x), mil_to_mm(ind.y)),
                            location_mil=(round(ind.x, 2), round(ind.y, 2)),
                            primitive_ids=[ind.id, tr.id],
                            metrics={"distance_mm": round(min_d_mm, 3), "inductor": ind.designator},
                            message=(
                                f"Sensitive net `{net_name}` passes {min_d_mm:.2f} mm from power inductor `{ind.designator}`"
                            ),
                            recommendation=f"Keep `{net_name}` >= {cfg.power_interference_radius_mm:.1f} mm away from inductor `{ind.designator}`.",
                        )
                    )
                    break

    # Deduplicate highlight IDs (errors first, then warnings)
    highlight_ids: list[str] = []
    seen_ids: set[str] = set()
    for f in errors + warnings:
        for pid in f.primitive_ids:
            if pid and pid not in seen_ids:
                seen_ids.add(pid)
                highlight_ids.append(pid)

    # Deduplicate firmware hints
    dedup_hints: list[FirmwareConstraintHint] = []
    seen_hints: set[tuple[str, str]] = set()
    for h in hints:
        k = (h.bus, h.action)
        if k not in seen_hints:
            seen_hints.add(k)
            dedup_hints.append(h)

    summary = {
        "total_nets": len(all_net_names),
        "total_tracks": len(spec.pcb_tracks),
        "total_vias": len(spec.pcb_vias),
        "total_pours": len(spec.pcb_pours),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "info_count": len(infos),
        "highlight_count": len(highlight_ids),
    }

    return PcbCheckReport(
        project_name=spec.project.name,
        layer_count=len(copper_layers),
        summary=summary,
        net_metrics=net_metrics,
        diff_pair_metrics=diff_metrics,
        bus_metrics=bus_metrics,
        errors=errors,
        warnings=warnings,
        infos=infos,
        firmware_hints=dedup_hints,
        highlight_primitive_ids=highlight_ids,
    )


# --------------------------------------------------------------------------- #
# CLI Highlighting Bridge
# --------------------------------------------------------------------------- #


def highlight_pcb_findings(
    eprj3_path: str | Path,
    report: PcbCheckReport,
    *,
    cli: LcedaCli | None = None,
    include_warnings: bool = True,
    max_ids: int = 100,
    headless: bool = True,
) -> dict[str, Any]:
    """Highlight offending PCB primitives inside JLCEDA Pro using `pcb_select_primitives`."""
    ids: list[str] = []
    seen: set[str] = set()
    pool = report.errors + (report.warnings if include_warnings else [])
    for f in pool:
        for pid in f.primitive_ids:
            if pid and pid not in seen:
                seen.add(pid)
                ids.append(pid)
                if len(ids) >= max_ids:
                    break
        if len(ids) >= max_ids:
            break

    if not ids:
        return {"requested": 0, "ok": True, "selectedIds": [], "skipped": True}

    client = cli or LcedaCli()
    with client.session(eprj3_path, headless=headless) as sid:
        return client.pcb_select_primitives(sid, ids)


# --------------------------------------------------------------------------- #
# CLI Entrypoint
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PinBridge-EDA PCB SI/PI checks on a .eprj3 project.")
    parser.add_argument("target", help="Path to .eprj3 project folder or .eprj3 file.")
    parser.add_argument("--json-out", help="Optional path to write JSON check report.")
    parser.add_argument(
        "--highlight",
        action="store_true",
        help="Invoke lceda-pro CLI to highlight offending primitives in PCB editor.",
    )
    parser.add_argument(
        "--no-warnings-highlight",
        action="store_true",
        help="Only highlight error primitives (exclude warnings).",
    )
    args = parser.parse_args(argv)

    spec = parse_eprj3(args.target)
    report = check_pcb(spec)
    print(report.format_text())

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report.to_json(), encoding="utf-8")
        print(f"\nWrote PCB check report -> {out}")

    if args.highlight:
        res = highlight_pcb_findings(
            args.target,
            report,
            include_warnings=not args.no_warnings_highlight,
        )
        print(f"\nCLI highlight result: {json.dumps(res, ensure_ascii=False)}")

    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
