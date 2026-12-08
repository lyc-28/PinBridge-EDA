"""Board revision & pin-migration diff engine for PinBridge-EDA.

Compares two BoardSpec snapshots (or .eprj3 projects) to track MCU changes,
pin remappings, added/removed nets and components, and PCB routing deltas.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.models import BoardSpec
from pinbridge.sch_checker import extract_circuit_topology


def _compute_net_lengths_mm(board: BoardSpec) -> dict[str, float]:
    totals: dict[str, float] = defaultdict(float)
    for tr in board.pcb_tracks:
        if tr.net:
            totals[tr.net] += tr.length_mm
    return dict(totals)


@dataclass
class PinMigration:
    component: str
    pin_number: str
    pin_name: str
    old_net: str
    new_net: str
    change_type: str  # "net_changed" | "pin_moved" | "added" | "removed"


@dataclass
class PcbNetDelta:
    net_name: str
    old_length_mm: float
    new_length_mm: float
    delta_mm: float


@dataclass
class BoardDiffReport:
    old_project: str
    new_project: str
    old_mcu: str | None
    new_mcu: str | None
    mcu_changed: bool
    added_components: list[str] = field(default_factory=list)
    removed_components: list[str] = field(default_factory=list)
    added_nets: list[str] = field(default_factory=list)
    removed_nets: list[str] = field(default_factory=list)
    pin_migrations: list[PinMigration] = field(default_factory=list)
    pcb_track_delta: int = 0
    pcb_via_delta: int = 0
    pcb_net_deltas: list[PcbNetDelta] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def format_markdown(self) -> str:
        lines = [
            f"# PinBridge Board Revision Diff: `{self.old_project}` -> `{self.new_project}`",
            "",
            f"- **MCU**: `{self.old_mcu or 'N/A'}` -> `{self.new_mcu or 'N/A'}`"
            + (" **(CHANGED)**" if self.mcu_changed else " (unchanged)"),
            f"- **Components**: +{len(self.added_components)} / -{len(self.removed_components)}",
            f"- **Nets**: +{len(self.added_nets)} / -{len(self.removed_nets)}",
            f"- **Pin Migrations / Net Remappings**: {len(self.pin_migrations)}",
            f"- **PCB Deltas**: tracks `{self.pcb_track_delta:+d}`, vias `{self.pcb_via_delta:+d}`",
            "",
        ]
        if self.pin_migrations:
            lines.append("## Pin & Net Migrations")
            for pm in self.pin_migrations:
                lines.append(
                    f"- `{pm.component}.{pm.pin_number}` ({pm.pin_name}): "
                    f"`{pm.old_net or 'NC'}` -> `{pm.new_net or 'NC'}` [{pm.change_type}]"
                )
            lines.append("")
        if self.pcb_net_deltas:
            lines.append("## PCB Trace Length Deltas (top changes)")
            for nd in self.pcb_net_deltas[:15]:
                lines.append(
                    f"- `{nd.net_name}`: {nd.old_length_mm:.3f} mm -> {nd.new_length_mm:.3f} mm "
                    f"({nd.delta_mm:+.3f} mm)"
                )
            lines.append("")
        return "\n".join(lines)


def compare_boards(old_board: BoardSpec, new_board: BoardSpec) -> BoardDiffReport:
    """Compare two parsed BoardSpec objects."""
    old_topo = extract_circuit_topology(old_board)
    new_topo = extract_circuit_topology(new_board)

    old_mcu = old_topo.mcu_part
    new_mcu = new_topo.mcu_part
    mcu_changed = (old_mcu or "").upper() != (new_mcu or "").upper()

    old_comps = {c.designator: c for c in old_board.schematic_components if c.designator}
    new_comps = {c.designator: c for c in new_board.schematic_components if c.designator}

    added_comps = sorted(set(new_comps) - set(old_comps))
    removed_comps = sorted(set(old_comps) - set(new_comps))

    old_nets = {n.net_name for n in old_board.schematic_nets if n.net_name}
    new_nets = {n.net_name for n in new_board.schematic_nets if n.net_name}
    added_nets = sorted(new_nets - old_nets)
    removed_nets = sorted(old_nets - new_nets)

    migrations: list[PinMigration] = []
    common_comps = sorted(set(old_comps) & set(new_comps))
    for des in common_comps:
        oc = old_comps[des]
        nc = new_comps[des]
        old_pins = {p.pin_number: p for p in oc.pins}
        new_pins = {p.pin_number: p for p in nc.pins}

        # Track non-power net-to-pin movement on MCU / main ICs
        old_net_to_pin: dict[str, str] = {
            p.net: p.pin_number for p in oc.pins if p.net and p.pin_type != "power"
        }
        new_net_to_pin: dict[str, str] = {
            p.net: p.pin_number for p in nc.pins if p.net and p.pin_type != "power"
        }

        for pnum in sorted(set(old_pins) | set(new_pins)):
            op = old_pins.get(pnum)
            np_ = new_pins.get(pnum)
            old_net = op.net if op else ""
            new_net = np_.net if np_ else ""
            if old_net == new_net:
                continue
            pin_name = (np_.pin_name if np_ else op.pin_name) if (np_ or op) else ""
            if op and np_:
                change_type = "net_changed"
                if old_net and old_net in new_net_to_pin and new_net_to_pin[old_net] != pnum:
                    change_type = f"pin_moved_to_{new_net_to_pin[old_net]}"
                elif new_net and new_net in old_net_to_pin and old_net_to_pin[new_net] != pnum:
                    change_type = f"pin_moved_from_{old_net_to_pin[new_net]}"
                migrations.append(
                    PinMigration(
                        component=des,
                        pin_number=pnum,
                        pin_name=pin_name,
                        old_net=old_net,
                        new_net=new_net,
                        change_type=change_type,
                    )
                )
            elif np_ and new_net:
                migrations.append(
                    PinMigration(
                        component=des,
                        pin_number=pnum,
                        pin_name=pin_name,
                        old_net="",
                        new_net=new_net,
                        change_type="added",
                    )
                )
            elif op and old_net:
                migrations.append(
                    PinMigration(
                        component=des,
                        pin_number=pnum,
                        pin_name=pin_name,
                        old_net=old_net,
                        new_net="",
                        change_type="removed",
                    )
                )

    old_lengths = _compute_net_lengths_mm(old_board)
    new_lengths = _compute_net_lengths_mm(new_board)
    net_deltas: list[PcbNetDelta] = []
    for net in sorted(set(old_lengths) | set(new_lengths)):
        ol = old_lengths.get(net, 0.0)
        nl = new_lengths.get(net, 0.0)
        delta = nl - ol
        if abs(delta) > 0.01:
            net_deltas.append(
                PcbNetDelta(
                    net_name=net,
                    old_length_mm=round(ol, 3),
                    new_length_mm=round(nl, 3),
                    delta_mm=round(delta, 3),
                )
            )
    net_deltas.sort(key=lambda d: abs(d.delta_mm), reverse=True)

    return BoardDiffReport(
        old_project=old_board.project.name,
        new_project=new_board.project.name,
        old_mcu=old_mcu,
        new_mcu=new_mcu,
        mcu_changed=mcu_changed,
        added_components=added_comps,
        removed_components=removed_comps,
        added_nets=added_nets,
        removed_nets=removed_nets,
        pin_migrations=migrations,
        pcb_track_delta=len(new_board.pcb_tracks) - len(old_board.pcb_tracks),
        pcb_via_delta=len(new_board.pcb_vias) - len(old_board.pcb_vias),
        pcb_net_deltas=net_deltas,
    )


def diff_eprj3(old_path: str | Path, new_path: str | Path) -> BoardDiffReport:
    """Parse two .eprj3 projects and return their BoardDiffReport."""
    return compare_boards(parse_eprj3(old_path), parse_eprj3(new_path))
