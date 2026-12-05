"""Schematic hardware-software co-verification, topology extraction, and CLI self-healing."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import sys
from typing import Any

from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.lceda_cli import LcedaCli
from pinbridge.mcu_db import (
    McuDatabase,
    McuSpec,
    extract_peripheral_signals,
    normalize_signal_token,
)
from pinbridge.models import BoardSpec, SchematicComponent, SchematicNetLabel, SchematicPin

_POWER_NET_PAT = re.compile(
    r"^(\+?\d+(\.\d+)?V\d*|3V3|3\.3V|5V|\+5V|VCC.*|VDD.*|VBAT|AVDD|DVDD|VBUS)$",
    re.IGNORECASE,
)
_GND_NET_PAT = re.compile(r"^(GND|AGND|DGND|PGND|VSS.*|VSSA)$", re.IGNORECASE)


def _is_power_rail(net_name: str) -> bool:
    return bool(_POWER_NET_PAT.match(net_name.strip()))


def _is_gnd_rail(net_name: str) -> bool:
    return bool(_GND_NET_PAT.match(net_name.strip()))


def _is_passive_connector(comp: SchematicComponent) -> bool:
    des = comp.designator.upper()
    text = f"{comp.name} {comp.value} {comp.footprint_name}".upper()
    if any(tok in text for tok in ("HDR", "HEADER", "PINHEAD", "CONN", "JUMPER", "TESTPOINT")):
        return True
    if des.startswith("H") and "HDR" in text:
        return True
    return False


def _is_resistor(comp: SchematicComponent) -> bool:
    des = comp.designator.upper()
    text = f"{comp.name} {comp.value}".upper()
    return des.startswith("R") or "OHM" in text or "Ω" in text


def _is_led(comp: SchematicComponent) -> bool:
    des = comp.designator.upper()
    text = f"{comp.name} {comp.value}".upper()
    return des.startswith("LED") or des.startswith("D") and "LED" in text or "LED_" in text


def _is_crystal(comp: SchematicComponent) -> bool:
    des = comp.designator.upper()
    text = f"{comp.name} {comp.value} {comp.manufacturer_part}".upper()
    return des.startswith("X") or des.startswith("Y") or "MHZ" in text or "KHZ" in text or "XTAL" in text


def _is_button(comp: SchematicComponent) -> bool:
    des = comp.designator.upper()
    text = f"{comp.name} {comp.value}".upper()
    return des.startswith("SW") or des.startswith("KEY") or des.startswith("BTN") or "BUTTON" in text


def _parse_freq_hz(text: str) -> tuple[float, str]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(MHZ|KHZ|HZ)", text, re.IGNORECASE)
    if not m:
        return 0.0, ""
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "MHZ":
        return val * 1_000_000.0, f"{m.group(1)}MHz"
    if unit == "KHZ":
        return val * 1_000.0, f"{m.group(1)}kHz"
    return val, f"{m.group(1)}Hz"


@dataclass
class CrystalInfo:
    designator: str
    part: str
    freq_hz: float
    freq_label: str
    role: str  # "HSE" | "LSE" | "UNKNOWN"
    nets: list[str] = field(default_factory=list)


@dataclass
class I2cDeviceInfo:
    designator: str
    name: str
    bus_nets: list[str] = field(default_factory=list)
    addr_pins: dict[str, str] = field(default_factory=dict)  # pin_name -> "HIGH" | "LOW" | "FLOAT"


@dataclass
class LedInfo:
    designator: str
    net: str
    drive_polarity: str  # "active_high" | "active_low" | "power_indicator"


@dataclass
class ButtonInfo:
    designator: str
    net: str
    active_level: str  # "active_low" | "active_high"


@dataclass
class SchematicTopology:
    schematic_mode: str
    mcu_part: str | None
    mcu_designator: str | None
    power_rails: list[str] = field(default_factory=list)
    crystals: list[CrystalInfo] = field(default_factory=list)
    i2c_devices: list[I2cDeviceInfo] = field(default_factory=list)
    leds: list[LedInfo] = field(default_factory=list)
    buttons: list[ButtonInfo] = field(default_factory=list)
    peripheral_nets: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class NetLabelUpdate:
    primitive_id: str
    schematic_name: str
    page_name: str
    old_net: str
    new_net: str
    x: float
    y: float
    rotation: float = 0.0
    attached_pins: list[str] = field(default_factory=list)


@dataclass
class HealAction:
    action_type: str  # "swap_net_labels" | "rename_net_label"
    description: str
    updates: list[NetLabelUpdate] = field(default_factory=list)


@dataclass
class SchematicIssue:
    code: str
    severity: str  # "error" | "warning" | "info"
    category: str
    message: str
    component: str = ""
    net: str = ""
    pin: str = ""
    sheet: str = ""
    fix_hint: str = ""
    heal_action: HealAction | None = None


@dataclass
class SchematicCheckReport:
    project_name: str
    schematic_mode: str
    mcu_part: str | None
    topology: SchematicTopology
    issues: list[SchematicIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warning")

    @property
    def healable_count(self) -> int:
        return sum(1 for i in self.issues if i.heal_action is not None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


@dataclass
class HealResult:
    dry_run: bool
    applied_actions: list[str] = field(default_factory=list)
    updated_labels: int = 0
    before_errors: int = 0
    after_errors: int = 0
    remaining_issues: list[SchematicIssue] = field(default_factory=list)


def _trace_other_resistor_net(
    comp_by_des: dict[str, SchematicComponent],
    net_to_pins: dict[str, list[tuple[SchematicComponent, SchematicPin]]],
    start_net: str,
    visited: set[str] | None = None,
) -> set[str]:
    """Follow series resistors from `start_net` (never traversing across GND/power rails)."""
    seen = visited if visited is not None else set()
    if start_net in seen or not start_net:
        return set()
    seen.add(start_net)
    reached: set[str] = {start_net}
    if _is_power_rail(start_net) or _is_gnd_rail(start_net):
        return reached
    for comp, _pin in net_to_pins.get(start_net, ()):
        if _is_resistor(comp):
            for other_pin in comp.pins:
                if other_pin.net and other_pin.net != start_net:
                    reached.update(
                        _trace_other_resistor_net(comp_by_des, net_to_pins, other_pin.net, seen)
                    )
    return reached


def _find_mcu(
    spec: BoardSpec, db: McuDatabase
) -> tuple[SchematicComponent | None, McuSpec | None]:
    for comp in spec.schematic_components:
        matched = db.match_component(comp)
        if matched is not None:
            return comp, matched
    return None, None


def extract_circuit_topology(
    spec: BoardSpec, db: McuDatabase | None = None
) -> SchematicTopology:
    """Extract embedded hardware topology parameters from `BoardSpec`."""
    mcu_db = db or McuDatabase()
    mcu_comp, mcu_spec = _find_mcu(spec, mcu_db)

    comp_by_des = {c.designator: c for c in spec.schematic_components}
    net_to_pins: dict[str, list[tuple[SchematicComponent, SchematicPin]]] = defaultdict(list)
    for comp in spec.schematic_components:
        for pin in comp.pins:
            if pin.net:
                net_to_pins[pin.net].append((comp, pin))

    power_rails = sorted(
        {
            n.net_name
            for n in spec.schematic_nets
            if _is_power_rail(n.net_name) or _is_gnd_rail(n.net_name)
        }
    )

    crystals: list[CrystalInfo] = []
    i2c_devices: list[I2cDeviceInfo] = []
    leds: list[LedInfo] = []
    buttons: list[ButtonInfo] = []
    peripheral_nets: dict[str, list[str]] = defaultdict(list)

    for net in spec.schematic_nets:
        sigs = extract_peripheral_signals(net.net_name)
        for s in sigs:
            prefix = s.split("_", 1)[0]
            if net.net_name not in peripheral_nets[prefix]:
                peripheral_nets[prefix].append(net.net_name)

    for comp in spec.schematic_components:
        if _is_crystal(comp):
            freq_hz, freq_label = _parse_freq_hz(
                f"{comp.value} {comp.name} {comp.manufacturer_part}"
            )
            pin_nets = [p.net for p in comp.pins if p.net and not _is_gnd_rail(p.net)]
            joined = " ".join(pin_nets).upper()
            role = "UNKNOWN"
            if "32" in freq_label or "OSC32" in joined or "32.768" in freq_label:
                role = "LSE"
            elif "OSC" in joined or freq_hz >= 1_000_000:
                role = "HSE"
            crystals.append(
                CrystalInfo(
                    designator=comp.designator,
                    part=comp.manufacturer_part or comp.name or comp.value,
                    freq_hz=freq_hz,
                    freq_label=freq_label or comp.value,
                    role=role,
                    nets=sorted(set(pin_nets)),
                )
            )

        if _is_led(comp):
            pin_nets = [p.net for p in comp.pins if p.net]
            reached: set[str] = set()
            for pn in pin_nets:
                reached.update(_trace_other_resistor_net(comp_by_des, net_to_pins, pn))
            has_pwr = any(_is_power_rail(n) for n in reached)
            has_gnd = any(_is_gnd_rail(n) for n in reached)
            # Filter out intermediate unnamed nets that only connect the LED and its series resistor
            gpio_nets = [
                n
                for n in reached
                if not _is_power_rail(n)
                and not _is_gnd_rail(n)
                and any(
                    not _is_led(c) and not _is_resistor(c)
                    for c, _p in net_to_pins.get(n, ())
                )
            ]
            if not gpio_nets and has_pwr and has_gnd:
                leds.append(
                    LedInfo(
                        designator=comp.designator,
                        net="PWR",
                        drive_polarity="power_indicator",
                    )
                )
            elif gpio_nets:
                named = [n for n in gpio_nets if not n.startswith("NET_UNNAMED_")]
                chosen = sorted(named or gpio_nets)[0]
                pol = "active_low" if has_pwr and not has_gnd else "active_high"
                leds.append(
                    LedInfo(
                        designator=comp.designator,
                        net=chosen,
                        drive_polarity=pol,
                    )
                )

        if _is_button(comp):
            pin_nets = [p.net for p in comp.pins if p.net]
            has_gnd = any(_is_gnd_rail(n) for n in pin_nets)
            sig_nets = [n for n in pin_nets if not _is_gnd_rail(n) and not _is_power_rail(n)]
            if sig_nets:
                buttons.append(
                    ButtonInfo(
                        designator=comp.designator,
                        net=sig_nets[0],
                        active_level="active_low" if has_gnd else "active_high",
                    )
                )

        # Detect I2C peripheral address straps (SA0/AD0/A0/A1/A2/ADDR)
        scl_sda_nets = [
            p.net
            for p in comp.pins
            if p.net and any(tok in p.net.upper() or tok in p.pin_name.upper() for tok in ("SCL", "SDA"))
        ]
        if scl_sda_nets and comp is not mcu_comp and not _is_passive_connector(comp):
            addr_pins: dict[str, str] = {}
            for p in comp.pins:
                pname = p.pin_name.upper()
                if any(k in pname for k in ("SA0", "AD0", "A0", "A1", "A2", "ADDR")):
                    if not p.net:
                        addr_pins[p.pin_name] = "FLOAT"
                    else:
                        reached = _trace_other_resistor_net(comp_by_des, net_to_pins, p.net)
                        if any(_is_power_rail(n) for n in reached):
                            addr_pins[p.pin_name] = "HIGH"
                        elif any(_is_gnd_rail(n) for n in reached):
                            addr_pins[p.pin_name] = "LOW"
                        else:
                            addr_pins[p.pin_name] = f"NET:{p.net}"
            i2c_devices.append(
                I2cDeviceInfo(
                    designator=comp.designator,
                    name=comp.name,
                    bus_nets=sorted(set(scl_sda_nets)),
                    addr_pins=addr_pins,
                )
            )

    return SchematicTopology(
        schematic_mode=spec.project.schematic_mode,
        mcu_part=mcu_spec.part_number if mcu_spec else None,
        mcu_designator=mcu_comp.designator if mcu_comp else None,
        power_rails=power_rails,
        crystals=crystals,
        i2c_devices=i2c_devices,
        leds=leds,
        buttons=buttons,
        peripheral_nets=dict(peripheral_nets),
    )


def _find_visible_label_for_pin(
    spec: BoardSpec, designator: str, pin_number: str, net_name: str
) -> SchematicNetLabel | None:
    target_ref = f"{designator}.{pin_number}"
    candidates = [
        lbl
        for lbl in spec.schematic_net_labels
        if lbl.visible and lbl.net_name == net_name and target_ref in lbl.attached_pins
    ]
    if candidates:
        return candidates[0]
    # Fallback: closest visible net label on the same net to the pin coordinates
    comp = next((c for c in spec.schematic_components if c.designator == designator), None)
    pin = next((p for p in comp.pins if p.pin_number == pin_number), None) if comp else None
    vis = [lbl for lbl in spec.schematic_net_labels if lbl.visible and lbl.net_name == net_name]
    if vis and pin is not None:
        return min(
            vis,
            key=lambda l: (l.x - pin.world_x) ** 2 + (l.y - pin.world_y) ** 2,
        )
    return vis[0] if vis else None


def _label_to_update(lbl: SchematicNetLabel, new_net: str) -> NetLabelUpdate:
    return NetLabelUpdate(
        primitive_id=lbl.primitive_id,
        schematic_name=lbl.schematic_name,
        page_name=lbl.page_name,
        old_net=lbl.net_name,
        new_net=new_net,
        x=lbl.x,
        y=lbl.y,
        rotation=lbl.rotation,
        attached_pins=list(lbl.attached_pins),
    )


def _classify_uart_pin_role(comp: SchematicComponent, pin: SchematicPin, is_mcu: bool) -> str | None:
    """Return `'TX'`, `'RX'`, or `None` for a pin on a UART net."""
    if _is_passive_connector(comp) or _is_resistor(comp):
        return None
    pname = pin.pin_name.upper()
    if is_mcu:
        sigs = extract_peripheral_signals(pin.net)
        for s in sigs:
            if s.endswith("_TX"):
                return "TX"
            if s.endswith("_RX"):
                return "RX"
    if re.search(r"\b(TXD?\d*|UART\d*_TX|USART\d*_TX|TXO)\b", pname):
        return "TX"
    if re.search(r"\b(RXD?\d*|UART\d*_RX|USART\d*_RX|RXI)\b", pname):
        return "RX"
    return None


def check_schematic(spec: BoardSpec, mcu_db: McuDatabase | None = None) -> SchematicCheckReport:
    """Run deterministic embedded hardware-software schematic checks."""
    db = mcu_db or McuDatabase()
    topo = extract_circuit_topology(spec, db)
    mcu_comp, mcu_spec = _find_mcu(spec, db)
    issues: list[SchematicIssue] = []

    if spec.project.schematic_mode == "empty":
        return SchematicCheckReport(
            project_name=spec.project.name,
            schematic_mode=spec.project.schematic_mode,
            mcu_part=None,
            topology=topo,
            issues=[],
        )

    net_to_pins: dict[str, list[tuple[SchematicComponent, SchematicPin]]] = defaultdict(list)
    for comp in spec.schematic_components:
        for pin in comp.pins:
            if pin.net:
                net_to_pins[pin.net].append((comp, pin))

    # 1. MCU pin-mux legality + SWD / Strapping checks
    if mcu_comp is not None and mcu_spec is not None:
        swapped_pair_candidates: list[tuple[SchematicPin, str, list[str]]] = []

        for pin in mcu_comp.pins:
            if not pin.net or _is_power_rail(pin.net) or _is_gnd_rail(pin.net):
                continue

            spec_pin = mcu_spec.find_pin(pin)
            port_name = spec_pin.port if spec_pin else pin.pin_name
            signals = extract_peripheral_signals(pin.net)

            # 1a. SWD debug pin conflict check (PA13/PA14)
            if port_name in mcu_spec.debug_pins:
                expected_dbg = mcu_spec.debug_pins[port_name]
                upper_net = pin.net.upper()
                # Ignore benign port-name-only nets like "PA13" or "PA13/SWDIO"
                if expected_dbg not in upper_net and port_name not in upper_net:
                    issues.append(
                        SchematicIssue(
                            code="SWD_DEBUG_PIN_CONFLICT",
                            severity="error",
                            category="debug_pin",
                            message=(
                                f"{mcu_comp.designator}.{pin.pin_number} ({port_name}/{expected_dbg}) "
                                f"is assigned to '{pin.net}', blocking SWD debugging/flashing."
                            ),
                            component=mcu_comp.designator,
                            net=pin.net,
                            pin=pin.pin_number,
                            sheet=mcu_comp.sheet,
                            fix_hint=f"Move '{pin.net}' to another GPIO and reserve {port_name} for {expected_dbg}.",
                        )
                    )
                elif expected_dbg not in upper_net and any(
                    k in upper_net for k in ("I2C", "SPI", "UART", "USART", "LED", "PWM", "KEY", "TIM")
                ):
                    issues.append(
                        SchematicIssue(
                            code="SWD_DEBUG_PIN_CONFLICT",
                            severity="error",
                            category="debug_pin",
                            message=(
                                f"{mcu_comp.designator}.{pin.pin_number} ({port_name}/{expected_dbg}) "
                                f"shares net '{pin.net}', risking SWD debug lockup."
                            ),
                            component=mcu_comp.designator,
                            net=pin.net,
                            pin=pin.pin_number,
                            sheet=mcu_comp.sheet,
                            fix_hint=f"Keep {port_name} dedicated to {expected_dbg}.",
                        )
                    )

            # 1b. Peripheral Alternate-Function (AF) legality check
            for sig in signals:
                if sig in ("OSC_IN", "OSC_OUT", "OSC32_IN", "OSC32_OUT"):
                    # Clock pins still validated
                    pass
                is_legal, is_remap, alts = mcu_spec.check_signal_on_pin(pin, sig)
                if not is_legal:
                    alt_ports = [a.port for a in alts]
                    swapped_pair_candidates.append((pin, sig, alt_ports))
                    issues.append(
                        SchematicIssue(
                            code="MCU_PIN_MUX_CONFLICT",
                            severity="error",
                            category="pin_mux",
                            message=(
                                f"{mcu_comp.designator}.{pin.pin_number} ({port_name}) does not support "
                                f"peripheral signal '{sig}' on net '{pin.net}'. "
                                f"Legal pins on {mcu_spec.part_number}: {alt_ports}."
                            ),
                            component=mcu_comp.designator,
                            net=pin.net,
                            pin=pin.pin_number,
                            sheet=mcu_comp.sheet,
                            fix_hint=f"Reassign '{sig}' to one of {alt_ports}.",
                        )
                    )
                elif is_remap:
                    issues.append(
                        SchematicIssue(
                            code="MCU_PIN_MUX_REMAP",
                            severity="info",
                            category="pin_mux",
                            message=(
                                f"{mcu_comp.designator}.{pin.pin_number} ({port_name}) uses REMAP "
                                f"alternate function for '{sig}' (net '{pin.net}'). Firmware must enable AFIO remap."
                            ),
                            component=mcu_comp.designator,
                            net=pin.net,
                            pin=pin.pin_number,
                            sheet=mcu_comp.sheet,
                            fix_hint=f"Enable peripheral remap in firmware for {port_name} ({sig}).",
                        )
                    )

        # Attach swap_net_labels heal action when two MCU pins on the same peripheral bus are swapped
        # (e.g., USART1_TX on PA10 and USART1_RX on PA9)
        if len(swapped_pair_candidates) >= 2:
            for i in range(len(swapped_pair_candidates)):
                for j in range(i + 1, len(swapped_pair_candidates)):
                    p1, sig1, alts1 = swapped_pair_candidates[i]
                    p2, sig2, alts2 = swapped_pair_candidates[j]
                    sp1 = mcu_spec.find_pin(p1)
                    sp2 = mcu_spec.find_pin(p2)
                    if (
                        sp1
                        and sp2
                        and sp1.port in alts2
                        and sp2.port in alts1
                        and p1.net != p2.net
                    ):
                        lbl1 = _find_visible_label_for_pin(
                            spec, mcu_comp.designator, p1.pin_number, p1.net
                        )
                        lbl2 = _find_visible_label_for_pin(
                            spec, mcu_comp.designator, p2.pin_number, p2.net
                        )
                        if lbl1 and lbl2 and lbl1.primitive_id != lbl2.primitive_id:
                            heal = HealAction(
                                action_type="swap_net_labels",
                                description=(
                                    f"Swap swapped MCU net labels '{p1.net}' ({sp1.port}) "
                                    f"and '{p2.net}' ({sp2.port})"
                                ),
                                updates=[
                                    _label_to_update(lbl1, p2.net),
                                    _label_to_update(lbl2, p1.net),
                                ],
                            )
                            # Attach to the first corresponding MCU_PIN_MUX_CONFLICT issue
                            for iss in issues:
                                if (
                                    iss.code == "MCU_PIN_MUX_CONFLICT"
                                    and iss.component == mcu_comp.designator
                                    and iss.pin == p1.pin_number
                                    and iss.heal_action is None
                                ):
                                    iss.heal_action = heal
                                    break

        # 1c. Mode B (bare_mcu) minimal-system checks: BOOT0, NRST, HSE
        if spec.project.schematic_mode == "bare_mcu":
            for boot_name, binfo in mcu_spec.boot_pins.items():
                pnum = str(binfo.get("pin_number", "")) if isinstance(binfo, dict) else ""
                bpin = mcu_spec.pin_by_number(pnum) if pnum else None
                sch_bpin = next(
                    (
                        p
                        for p in mcu_comp.pins
                        if p.pin_number == pnum or boot_name.upper() in p.pin_name.upper()
                    ),
                    None,
                )
                if sch_bpin is not None:
                    if not sch_bpin.net or len(net_to_pins.get(sch_bpin.net, ())) <= 1:
                        issues.append(
                            SchematicIssue(
                                code="BOOT_PIN_FLOATING",
                                severity="warning",
                                category="boot",
                                message=(
                                    f"{mcu_comp.designator}.{sch_bpin.pin_number} ({boot_name}) "
                                    f"appears floating without a pull-down/strapping resistor."
                                ),
                                component=mcu_comp.designator,
                                net=sch_bpin.net,
                                pin=sch_bpin.pin_number,
                                sheet=mcu_comp.sheet,
                                fix_hint=f"Tie {boot_name} through a 10kΩ pull-down resistor to GND (or boot switch).",
                            )
                        )
                elif bpin and mcu_spec.family.startswith("ESP32"):
                    pass

            # NRST pull-up check
            for r_pnum in mcu_spec.reset_pins:
                rpin = next((p for p in mcu_comp.pins if p.pin_number == r_pnum), None)
                if rpin and (not rpin.net or len(net_to_pins.get(rpin.net, ())) <= 1):
                    issues.append(
                        SchematicIssue(
                            code="NRST_UNCONNECTED",
                            severity="warning",
                            category="reset",
                            message=f"{mcu_comp.designator}.{rpin.pin_number} ({rpin.pin_name}) has no external reset pull-up/RC network.",
                            component=mcu_comp.designator,
                            net=rpin.net,
                            pin=rpin.pin_number,
                            sheet=mcu_comp.sheet,
                            fix_hint="Connect a 10kΩ pull-up to 3V3 and 100nF capacitor to GND on NRST.",
                        )
                    )

            # HSE crystal range check
            hse_crystals = [c for c in topo.crystals if c.role == "HSE"]
            if mcu_spec.hse_range_mhz and hse_crystals:
                lo, hi = mcu_spec.hse_range_mhz[0], mcu_spec.hse_range_mhz[-1]
                for xtal in hse_crystals:
                    if xtal.freq_hz > 0:
                        mhz = xtal.freq_hz / 1_000_000.0
                        if mhz < lo or mhz > hi:
                            issues.append(
                                SchematicIssue(
                                    code="HSE_FREQ_OUT_OF_RANGE",
                                    severity="error",
                                    category="clock",
                                    message=(
                                        f"Crystal {xtal.designator} ({xtal.freq_label}) is outside "
                                        f"{mcu_spec.part_number} HSE range [{lo}, {hi}] MHz."
                                    ),
                                    component=xtal.designator,
                                    fix_hint=f"Use a crystal within {lo}-{hi} MHz (recommended {mcu_spec.default_hse_mhz} MHz).",
                                )
                            )

    # 2. UART TX/RX crossover check across all nets
    uart_peer_nets: dict[str, list[tuple[SchematicComponent, SchematicPin, str]]] = {}
    for net in spec.schematic_nets:
        roles: list[tuple[SchematicComponent, SchematicPin, str]] = []
        for comp_ref in net.nodes:
            comp = next(
                (c for c in spec.schematic_components if c.designator == comp_ref.designator),
                None,
            )
            if comp is None:
                continue
            pin = next(
                (p for p in comp.pins if p.pin_number == comp_ref.pin_number),
                None,
            )
            if pin is None:
                continue
            role = _classify_uart_pin_role(comp, pin, is_mcu=(comp is mcu_comp))
            if role:
                roles.append((comp, pin, role))
        if len(roles) >= 2:
            uart_peer_nets[net.net_name] = roles
            role_set = {r[2] for r in roles}
            if len(role_set) == 1:
                same_role = next(iter(role_set))
                participants = ", ".join(f"{c.designator}.{p.pin_number}({p.pin_name})" for c, p, _ in roles)
                issues.append(
                    SchematicIssue(
                        code="UART_TX_RX_CROSSOVER",
                        severity="error",
                        category="uart",
                        message=(
                            f"UART net '{net.net_name}' connects {same_role}-to-{same_role} "
                            f"({participants}) instead of TX-to-RX."
                        ),
                        net=net.net_name,
                        component=roles[0][0].designator,
                        sheet=roles[0][1].net and roles[0][0].sheet or "",
                        fix_hint="Cross-connect TX to RX between MCU and UART peripheral.",
                    )
                )

    # Pair TX-TX and RX-RX issues on peripheral side for deterministic swap heal
    tx_bad_nets = [
        (n, r)
        for n, r in uart_peer_nets.items()
        if len({x[2] for x in r}) == 1 and r[0][2] == "TX"
    ]
    rx_bad_nets = [
        (n, r)
        for n, r in uart_peer_nets.items()
        if len({x[2] for x in r}) == 1 and r[0][2] == "RX"
    ]
    if tx_bad_nets and rx_bad_nets:
        tx_net, tx_roles = tx_bad_nets[0]
        rx_net, rx_roles = rx_bad_nets[0]
        # Prefer swapping labels on the non-MCU peripheral pins so MCU pins stay fixed
        tx_periph = next(((c, p) for c, p, _ in tx_roles if c is not mcu_comp), None)
        rx_periph = next(((c, p) for c, p, _ in rx_roles if c is not mcu_comp), None)
        if tx_periph and rx_periph:
            lbl_tx = _find_visible_label_for_pin(
                spec, tx_periph[0].designator, tx_periph[1].pin_number, tx_net
            )
            lbl_rx = _find_visible_label_for_pin(
                spec, rx_periph[0].designator, rx_periph[1].pin_number, rx_net
            )
            if lbl_tx and lbl_rx and lbl_tx.primitive_id != lbl_rx.primitive_id:
                heal = HealAction(
                    action_type="swap_net_labels",
                    description=(
                        f"Cross-swap peripheral UART labels '{tx_net}' ({tx_periph[0].designator}.{tx_periph[1].pin_number}) "
                        f"and '{rx_net}' ({rx_periph[0].designator}.{rx_periph[1].pin_number})"
                    ),
                    updates=[
                        _label_to_update(lbl_tx, rx_net),
                        _label_to_update(lbl_rx, tx_net),
                    ],
                )
                for iss in issues:
                    if iss.code == "UART_TX_RX_CROSSOVER" and iss.net == tx_net and iss.heal_action is None:
                        iss.heal_action = heal
                        break

    # 3. I2C pull-up resistor check
    comp_by_des = {c.designator: c for c in spec.schematic_components}
    for net in spec.schematic_nets:
        upper = net.net_name.upper()
        is_i2c_line = bool(re.search(r"I2C\d*_(SCL|SDA)|\b(SCL|SDA)\b", upper))
        if not is_i2c_line:
            continue
        # Only require pull-up when >=2 active components share the bus (not just a breakout header)
        active_comps = {
            n.designator
            for n in net.nodes
            if n.designator in comp_by_des
            and not _is_passive_connector(comp_by_des[n.designator])
            and not _is_resistor(comp_by_des[n.designator])
        }
        if len(active_comps) < 2 and mcu_comp is None:
            continue
        if len(net.nodes) < 2:
            continue
        has_pullup = False
        for comp, _pin in net_to_pins.get(net.net_name, ()):
            if _is_resistor(comp):
                other_nets = [p.net for p in comp.pins if p.net and p.net != net.net_name]
                if any(_is_power_rail(on) for on in other_nets):
                    has_pullup = True
                    break
        if not has_pullup and len(active_comps) >= 2:
            issues.append(
                SchematicIssue(
                    code="I2C_MISSING_PULLUP",
                    severity="error",
                    category="i2c",
                    message=f"I2C net '{net.net_name}' (devices: {sorted(active_comps)}) lacks a pull-up resistor to a power rail.",
                    net=net.net_name,
                    component=",".join(sorted(active_comps)),
                    fix_hint=f"Add a 2.2kΩ–4.7kΩ pull-up resistor from '{net.net_name}' to 3V3.",
                )
            )

    return SchematicCheckReport(
        project_name=spec.project.name,
        schematic_mode=spec.project.schematic_mode,
        mcu_part=mcu_spec.part_number if mcu_spec else None,
        topology=topo,
        issues=issues,
    )


def heal_schematic(
    eprj3_path: str | Path,
    *,
    cli: LcedaCli | None = None,
    mcu_db: McuDatabase | None = None,
    dry_run: bool = False,
    headless: bool = True,
) -> HealResult:
    """Detect healable schematic errors and apply in-situ fixes via `lceda-pro` CLI."""
    db = mcu_db or McuDatabase()
    spec_before = parse_eprj3(eprj3_path)
    report_before = check_schematic(spec_before, db)

    actions = [iss.heal_action for iss in report_before.issues if iss.heal_action is not None]
    all_updates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    applied_desc: list[str] = []

    for act in actions:
        batch: list[dict[str, Any]] = []
        for u in act.updates:
            if u.primitive_id in seen_ids:
                continue
            seen_ids.add(u.primitive_id)
            batch.append(
                {
                    "primitiveId": u.primitive_id,
                    "schematicName": u.schematic_name,
                    "pageName": u.page_name,
                    "net": u.new_net,
                    "x": u.x,
                    "y": u.y,
                    "rotation": u.rotation,
                }
            )
        if batch:
            all_updates.extend(batch)
            applied_desc.append(act.description)

    if dry_run or not all_updates:
        return HealResult(
            dry_run=dry_run,
            applied_actions=applied_desc,
            updated_labels=len(all_updates),
            before_errors=report_before.error_count,
            after_errors=report_before.error_count,
            remaining_issues=report_before.issues,
        )

    client = cli or LcedaCli()
    with client.session(spec_before.project.eprj3_file, headless=headless) as sid:
        client.update_net_labels(sid, all_updates, wait_persist=True)

    spec_after = parse_eprj3(eprj3_path)
    report_after = check_schematic(spec_after, db)

    return HealResult(
        dry_run=False,
        applied_actions=applied_desc,
        updated_labels=len(all_updates),
        before_errors=report_before.error_count,
        after_errors=report_after.error_count,
        remaining_issues=report_after.issues,
    )


def _format_report(report: SchematicCheckReport) -> str:
    lines: list[str] = [
        f"=== PinBridge-EDA Schematic Check: {report.project_name} ===",
        f"Mode: {report.schematic_mode} | MCU: {report.mcu_part or 'None'} | "
        f"Errors: {report.error_count} | Warnings: {report.warning_count} | "
        f"Healable: {report.healable_count}",
        f"Power rails: {report.topology.power_rails}",
    ]
    if report.topology.crystals:
        xtals = ", ".join(f"{c.designator}({c.role}:{c.freq_label})" for c in report.topology.crystals)
        lines.append(f"Crystals: {xtals}")
    if report.topology.leds:
        leds = ", ".join(f"{l.designator}({l.net}:{l.drive_polarity})" for l in report.topology.leds)
        lines.append(f"LEDs: {leds}")
    if report.topology.buttons:
        btns = ", ".join(f"{b.designator}({b.net}:{b.active_level})" for b in report.topology.buttons)
        lines.append(f"Buttons: {btns}")
    if report.topology.i2c_devices:
        devs = ", ".join(f"{d.designator}({d.name}:{d.addr_pins})" for d in report.topology.i2c_devices)
        lines.append(f"I2C Devices: {devs}")

    if not report.issues:
        lines.append("\n[OK] 0 schematic issues found.")
    else:
        lines.append("\n[Issues]")
        for iss in report.issues:
            heal_tag = " [AUTO-HEALABLE]" if iss.heal_action else ""
            lines.append(f"  [{iss.severity.upper()}] {iss.code}{heal_tag}: {iss.message}")
            if iss.fix_hint:
                lines.append(f"    -> Hint: {iss.fix_hint}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check & self-heal a JLCEDA Pro .eprj3 schematic.")
    parser.add_argument("target", help="Path to .eprj3 folder or .eprj3 file.")
    parser.add_argument("--heal", action="store_true", help="Apply auto-heal fixes via lceda-pro CLI.")
    parser.add_argument("--dry-run", action="store_true", help="Preview heal actions without editing.")
    parser.add_argument("--json-out", help="Optional path to write JSON check report.")
    args = parser.parse_args(argv)

    spec = parse_eprj3(args.target)
    report = check_schematic(spec)
    print(_format_report(report))

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report.to_json(), encoding="utf-8")

    if args.heal:
        res = heal_schematic(args.target, dry_run=args.dry_run)
        print(
            f"\n[Heal Result] dry_run={res.dry_run} | updated_labels={res.updated_labels} | "
            f"errors: {res.before_errors} -> {res.after_errors}"
        )
        for act in res.applied_actions:
            print(f"  Applied: {act}")
        return 0 if res.after_errors == 0 else 1

    return 0 if report.error_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
