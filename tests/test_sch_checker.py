"""Unit & integration tests for mcu_db, lceda_cli, and sch_checker."""

from __future__ import annotations

from pathlib import Path
import shutil
import uuid

import pytest

from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.lceda_cli import LcedaCli
from pinbridge.mcu_db import McuDatabase, extract_peripheral_signals
from pinbridge.models import (
    BoardSpec,
    NetConnection,
    NetPinRef,
    ProjectMeta,
    SchematicComponent,
    SchematicNetLabel,
    SchematicPin,
)
from pinbridge.sch_checker import check_schematic, heal_schematic

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
DIKUOXING_DIR = EXAMPLES_DIR / "立创·地阔星STM32F103C8T6开发板"


def _make_stm32_comp(pin_nets: dict[str, str]) -> SchematicComponent:
    pin_defs = [
        ("5", "PD0-OSC_IN"),
        ("6", "PD1-OSC_OUT"),
        ("7", "NRST"),
        ("24", "VDD_1"),
        ("23", "VSS_1"),
        ("30", "PA9"),
        ("31", "PA10"),
        ("32", "PA11"),
        ("33", "PA12"),
        ("34", "PA13"),
        ("37", "PA14"),
        ("42", "PB6"),
        ("43", "PB7"),
        ("44", "BOOT0"),
    ]
    pins = [
        SchematicPin(
            pin_id=f"p{num}",
            pin_number=num,
            pin_name=name,
            pin_type="Undefined",
            world_x=0.0,
            world_y=float(num) * 10.0,
            net=pin_nets.get(num, ""),
        )
        for num, name in pin_defs
    ]
    return SchematicComponent(
        id="u1",
        designator="U1",
        name="STM32F103C8T6",
        value="STM32F103C8T6",
        sheet="main",
        x=0.0,
        y=0.0,
        rotation=0.0,
        is_mirror=False,
        lcsc_part="C8734",
        manufacturer_part="STM32F103C8T6",
        pins=pins,
    )


def _build_nets(comps: list[SchematicComponent]) -> list[NetConnection]:
    by_net: dict[str, list[NetPinRef]] = {}
    for c in comps:
        for p in c.pins:
            if p.net:
                by_net.setdefault(p.net, []).append(
                    NetPinRef(
                        designator=c.designator,
                        pin_number=p.pin_number,
                        pin_name=p.pin_name,
                        sheet=c.sheet,
                    )
                )
    return [NetConnection(net_name=k, nodes=v) for k, v in sorted(by_net.items())]


def test_mcu_db_lookup_and_signal_matching() -> None:
    db = McuDatabase()
    stm = db.get("STM32F103C8T6")
    assert stm is not None
    assert stm.max_sysclk_mhz == 72

    assert db.get("GD32F103C8T6") is not None
    assert db.get("STM32F411CEU6") is not None
    assert db.get("ESP32-S3-WROOM-1") is not None

    assert extract_peripheral_signals("PA9/USART1_TX") == ["USART1_TX"]
    assert extract_peripheral_signals("USB_D+_PA12") == ["USB_DP"]
    assert extract_peripheral_signals("UART2_RX") == ["USART2_RX"]

    pin_pa9 = SchematicPin("p30", "30", "PA9", "io", 0, 0, net="USART1_TX")
    ok, remap, _alts = stm.check_signal_on_pin(pin_pa9, "USART1_TX")
    assert ok is True and remap is False

    # Remap check on PB6 for USART1_TX
    pin_pb6 = SchematicPin("p42", "42", "PB6", "io", 0, 0, net="USART1_TX")
    ok_r, remap_r, _alts_r = stm.check_signal_on_pin(pin_pb6, "USART1_TX")
    assert ok_r is True and remap_r is True

    # Illegal check: USART1_TX on PA10
    pin_pa10 = SchematicPin("p31", "31", "PA10", "io", 0, 0, net="USART1_TX")
    ok_bad, _r, alts_bad = stm.check_signal_on_pin(pin_pa10, "USART1_TX")
    assert ok_bad is False
    assert [a.port for a in alts_bad] == ["PA9", "PB6"]


def test_sch_checker_dikuoxing_clean_and_topology() -> None:
    spec = parse_eprj3(DIKUOXING_DIR)
    report = check_schematic(spec)

    assert report.schematic_mode == "bare_mcu"
    assert report.mcu_part == "STM32F103C8T6"
    assert report.error_count == 0
    assert report.warning_count == 0

    xtals = {c.designator: c for c in report.topology.crystals}
    assert xtals["X3"].role == "HSE"
    assert xtals["X3"].freq_hz == 8_000_000.0
    assert xtals["X5"].role == "LSE"

    leds = {l.designator: l for l in report.topology.leds}
    assert leds["LED1"].drive_polarity == "power_indicator"
    assert leds["LED2"].net == "PC13"
    assert leds["LED2"].drive_polarity == "active_high"

    btns = {b.designator: b for b in report.topology.buttons}
    assert btns["SW1"].net == "NRST"
    assert btns["SW1"].active_level == "active_low"


def test_sch_checker_detects_uart_i2c_swd_and_pin_mux_errors() -> None:
    # Build synthetic schematic with multiple planted faults:
    # 1. U1.30 (PA9) <-> USART1_TX connected to U2.TXD (TX-to-TX crossover!)
    # 2. U1.31 (PA10) <-> USART1_RX connected to U2.RXD (RX-to-RX crossover!)
    # 3. U1.42 (PB6) <-> I2C1_SCL, U1.43 (PB7) <-> I2C1_SDA connected to OLED U3 without pull-up
    # 4. U1.34 (PA13/SWDIO) occupied by SPI1_MOSI (SWD conflict + pin-mux conflict!)
    u1 = _make_stm32_comp(
        {
            "7": "NRST",
            "30": "USART1_TX",
            "31": "USART1_RX",
            "34": "SPI1_MOSI",
            "37": "SWCLK",
            "42": "I2C1_SCL",
            "43": "I2C1_SDA",
            "44": "BOOT0",
        }
    )
    u2 = SchematicComponent(
        id="u2",
        designator="U2",
        name="CH340N",
        value="CH340N",
        sheet="main",
        x=100.0,
        y=0.0,
        rotation=0.0,
        is_mirror=False,
        pins=[
            SchematicPin("u2_5", "5", "TXD", "Output", 100, 10, net="USART1_TX"),
            SchematicPin("u2_6", "6", "RXD", "Input", 100, 20, net="USART1_RX"),
        ],
    )
    u3 = SchematicComponent(
        id="u3",
        designator="U3",
        name="OLED_SSD1306",
        value="0.96_OLED",
        sheet="main",
        x=200.0,
        y=0.0,
        rotation=0.0,
        is_mirror=False,
        pins=[
            SchematicPin("u3_1", "1", "SCL", "Input", 200, 10, net="I2C1_SCL"),
            SchematicPin("u3_2", "2", "SDA", "Bi", 200, 20, net="I2C1_SDA"),
            SchematicPin("u3_3", "3", "SA0", "Input", 200, 30, net="GND"),
        ],
    )
    r_nrst = SchematicComponent(
        id="r1",
        designator="R1",
        name="10k",
        value="10kΩ",
        sheet="main",
        x=50.0,
        y=50.0,
        rotation=0.0,
        is_mirror=False,
        pins=[
            SchematicPin("r1_1", "1", "1", "Passive", 50, 50, net="3V3"),
            SchematicPin("r1_2", "2", "2", "Passive", 50, 60, net="NRST"),
        ],
    )
    r_boot = SchematicComponent(
        id="r2",
        designator="R2",
        name="10k",
        value="10kΩ",
        sheet="main",
        x=50.0,
        y=80.0,
        rotation=0.0,
        is_mirror=False,
        pins=[
            SchematicPin("r2_1", "1", "1", "Passive", 50, 80, net="GND"),
            SchematicPin("r2_2", "2", "2", "Passive", 50, 90, net="BOOT0"),
        ],
    )

    comps = [u1, u2, u3, r_nrst, r_boot]
    labels = [
        SchematicNetLabel("lbl_tx", "w1", "USART1_TX", "Sch", "main", 100, 10, attached_pins=["U2.5"]),
        SchematicNetLabel("lbl_rx", "w2", "USART1_RX", "Sch", "main", 100, 20, attached_pins=["U2.6"]),
    ]
    spec = BoardSpec(
        project=ProjectMeta(
            name="faulty_board",
            root_dir="/tmp/faulty",
            eprj3_file="/tmp/faulty/faulty.eprj3",
            schematic_mode="bare_mcu",
            schematic_sheets=["sch/Sch/main.esch2"],
        ),
        schematic_components=comps,
        schematic_nets=_build_nets(comps),
        schematic_net_labels=labels,
    )

    report = check_schematic(spec)
    codes = {i.code for i in report.issues}
    assert "UART_TX_RX_CROSSOVER" in codes
    assert "I2C_MISSING_PULLUP" in codes
    assert "SWD_DEBUG_PIN_CONFLICT" in codes
    assert "MCU_PIN_MUX_CONFLICT" in codes

    # Verify UART crossover heal action proposes swapping U2's TXD/RXD net labels
    uart_heal = next(
        i.heal_action for i in report.issues if i.code == "UART_TX_RX_CROSSOVER" and i.heal_action
    )
    assert {u.primitive_id for u in uart_heal.updates} == {"lbl_tx", "lbl_rx"}

    # Verify I2C address strap extraction on U3
    assert report.topology.i2c_devices[0].addr_pins["SA0"] == "LOW"


def _lceda_bridge_ready() -> bool:
    try:
        cli = LcedaCli()
        doc = cli.doctor()
        return bool(doc.ok and isinstance(doc.value, dict) and doc.value.get("connected"))
    except Exception:
        return False


@pytest.mark.skipif(not _lceda_bridge_ready(), reason="JLCEDA Pro desktop bridge not running")
def test_live_lceda_cli_in_situ_heal() -> None:
    """End-to-end live CLI test: inject swapped UART1 labels on a temp copy & self-heal via CLI."""
    slug = f"_pytest_heal_{uuid.uuid4().hex[:8]}"
    tmp_dir = EXAMPLES_DIR / slug
    shutil.copytree(DIKUOXING_DIR, tmp_dir)
    (tmp_dir / "立创·地阔星STM32F103C8T6开发板.eprj3").rename(tmp_dir / f"{slug}.eprj3")

    try:
        esch = tmp_dir / "sch/F103/core.esch2"
        raw = esch.read_text(encoding="utf-8")
        raw = raw.replace(
            '"id":"e2925"}||{"groupId":"","locked":false,"zIndex":384,"parentId":"e2924","key":"NET","value":"PA9/USART1_TX"',
            '"id":"e2925"}||{"groupId":"","locked":false,"zIndex":384,"parentId":"e2924","key":"NET","value":"PA10/USART1_RX"',
        )
        raw = raw.replace(
            '"id":"e2951"}||{"groupId":"","locked":false,"zIndex":410,"parentId":"e2950","key":"NET","value":"PA10/USART1_RX"',
            '"id":"e2951"}||{"groupId":"","locked":false,"zIndex":410,"parentId":"e2950","key":"NET","value":"PA9/USART1_TX"',
        )
        esch.write_text(raw, encoding="utf-8")

        res = heal_schematic(tmp_dir, headless=True)
        assert res.before_errors == 2
        assert res.updated_labels == 2
        assert res.after_errors == 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
