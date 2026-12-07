"""Tests for PinBridge-EDA PCB geometry, SI/PI checker and live CLI highlight."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.lceda_cli import LcedaCli, find_lceda_executable
from pinbridge.models import (
    BoardSpec,
    PcbComponent,
    PcbCopperPour,
    PcbLayer,
    PcbNetInfo,
    PcbPad,
    PcbTrack,
    PcbVia,
    ProjectMeta,
)
from pinbridge.pcb_checker import (
    PcbCheckConfig,
    check_pcb,
    classify_pcb_net,
    decode_single_polygon,
    highlight_pcb_findings,
)

REAL_PROJECT_DIR = Path("examples/立创·地阔星STM32F103C8T6开发板")


def test_geometry_polygon_decoding() -> None:
    # 1. Rectangle
    r_poly = ["R", 100, 200, 50, 40, 0, 0]
    pts = decode_single_polygon(r_poly)
    assert len(pts) == 4
    assert pts[0] == (100.0, 200.0)
    assert pts[2] == (150.0, 160.0)

    # 2. Circle
    c_poly = ["CIRCLE", 50, 50, 20]
    c_pts = decode_single_polygon(c_poly)
    assert len(c_pts) == 24
    assert pytest.approx(c_pts[0][0], rel=1e-2) == 70.0

    # 3. Line sequence
    l_poly = [0.0, 0.0, "L", 10.0, 0.0, 10.0, 10.0, 0.0, 10.0]
    l_pts = decode_single_polygon(l_poly)
    assert len(l_pts) == 4
    assert l_pts[-1] == (0.0, 10.0)

    # 4. Arc
    arc_poly = [0.0, 0.0, "ARC", 90.0, 10.0, 10.0]
    arc_pts = decode_single_polygon(arc_poly)
    assert len(arc_pts) >= 3
    assert arc_pts[-1] == (10.0, 10.0)


def test_net_classification() -> None:
    assert classify_pcb_net("GND") == "POWER"
    assert classify_pcb_net("3V3") == "POWER"
    assert classify_pcb_net("+5V") == "POWER"
    assert classify_pcb_net("USB_D+_PA12", is_diff=True) == "USB_DIFF"
    assert classify_pcb_net("USB_DP") == "USB_DIFF"
    assert classify_pcb_net("OSC_IN") == "OSC"
    assert classify_pcb_net("OSC32_OUT") == "OSC"
    assert classify_pcb_net("SPI1_SCK") == "SPI"
    assert classify_pcb_net("SDIO_CMD") == "SDIO"
    assert classify_pcb_net("PA9/USART1_TX") == "UART"
    assert classify_pcb_net("I2C1_SDA") == "I2C"
    assert classify_pcb_net("LED1") == "SIGNAL"


def test_synthetic_pcb_violations() -> None:
    """Verify each SI/PI rule on a synthetic deterministic PCB."""
    spec = BoardSpec(
        project=ProjectMeta(
            name="SynthPCB",
            root_dir="/dummy",
            eprj3_file="/dummy/synth.eprj3",
            schematic_mode="bare_mcu",
        ),
        pcb_layers=[
            PcbLayer(layer_id=1, name="Top", layer_type="TOP", used=True),
            PcbLayer(layer_id=2, name="Bottom", layer_type="BOTTOM", used=True),
        ],
        pcb_components=[
            PcbComponent(
                id="c_u1",
                designator="U1",
                layer_id=1,
                x=500.0,
                y=500.0,
                angle=0.0,
                pads=[
                    PcbPad(pad_id="p1", num="1", world_x=450.0, world_y=500.0, layer_id=1, net="3V3", width_mil=30, height_mil=30),
                    PcbPad(pad_id="p2", num="2", world_x=550.0, world_y=500.0, layer_id=1, net="GND", width_mil=30, height_mil=30),
                    PcbPad(pad_id="p3", num="3", world_x=500.0, world_y=550.0, layer_id=1, net="DP_P", width_mil=30, height_mil=30),
                    PcbPad(pad_id="p4", num="4", world_x=500.0, world_y=450.0, layer_id=1, net="DP_N", width_mil=30, height_mil=30),
                ],
            ),
            PcbComponent(
                id="c_c1",
                designator="C1",
                layer_id=1,
                x=1500.0,
                y=1500.0,  # 1414 mil = 35.9 mm away from U1 (> 12 mm error)
                angle=0.0,
                pads=[
                    PcbPad(pad_id="cp1", num="1", world_x=1480.0, world_y=1500.0, layer_id=1, net="3V3", width_mil=30, height_mil=30),
                    PcbPad(pad_id="cp2", num="2", world_x=1520.0, world_y=1500.0, layer_id=1, net="GND", width_mil=30, height_mil=30),
                ],
            ),
        ],
        pcb_net_infos=[
            PcbNetInfo(name="DP_P", differential_name="DP", is_positive_net=True),
            PcbNetInfo(name="DP_N", differential_name="DP", is_positive_net=False),
        ],
        pcb_tracks=[
            # DP_P length = 400 mil (~10.16 mm)
            PcbTrack(id="t_dp1", kind="LINE", net="DP_P", layer_id=1, start_x=500, start_y=550, end_x=900, end_y=550, width_mil=10, length_mil=400, length_mm=10.16),
            # DP_N length = 100 mil (~2.54 mm) -> skew = 7.62 mm (> 2.5 mm error)
            PcbTrack(id="t_dn1", kind="LINE", net="DP_N", layer_id=1, start_x=500, start_y=450, end_x=600, end_y=450, width_mil=10, length_mil=100, length_mm=2.54),
            # Acute angle bend (hairpin / acid trap < 85 deg) on a signal track
            PcbTrack(id="t_act1", kind="LINE", net="SIG_A", layer_id=1, start_x=100, start_y=100, end_x=200, end_y=100, width_mil=10, length_mil=100, length_mm=2.54),
            PcbTrack(id="t_act2", kind="LINE", net="SIG_A", layer_id=1, start_x=200, start_y=100, end_x=130, end_y=140, width_mil=10, length_mil=80.6, length_mm=2.05),
            # Dangling stub on SIG_B
            PcbTrack(id="t_dang", kind="LINE", net="SIG_B", layer_id=1, start_x=300, start_y=300, end_x=400, end_y=300, width_mil=10, length_mil=100, length_mm=2.54),
            # Parallel tracks SIG_C and SIG_D violating 3W (gap = 8 mil < 20 mil) over 200 mil (5.08 mm)
            PcbTrack(id="t_3w1", kind="LINE", net="OSC_SIG", layer_id=1, start_x=100, start_y=800, end_x=300, end_y=800, width_mil=10, length_mil=200, length_mm=5.08),
            PcbTrack(id="t_3w2", kind="LINE", net="DATA_SIG", layer_id=1, start_x=100, start_y=818, end_x=300, end_y=818, width_mil=10, length_mil=200, length_mm=5.08),
        ],
        pcb_vias=[
            # Signal via on DP_P with no GND return via
            PcbVia(id="v_dp1", net="DP_P", x=900, y=550, hole_diameter_mil=12, via_diameter_mil=24),
        ],
        pcb_pours=[
            # Small GND pour far away from via v_dp1
            PcbCopperPour(
                id="pr1",
                name="POUR_GND",
                net="GND",
                layer_id=2,
                order=1,
                pour_type="SOLID",
                outline_path=["R", 0, 100, 100, 100, 0, 0],
                filled_paths_mil=[[["R", 0, 100, 100, 100, 0, 0]]],
                bbox_mil=[0, 0, 100, 100],
            )
        ],
    )

    report = check_pcb(spec)
    rule_ids = {f.rule_id for f in report.errors + report.warnings}

    # Verify key rules triggered
    assert "PCB_DIFF_PAIR_SKEW" in rule_ids
    assert "PCB_DANGLING_TRACK" in rule_ids
    assert "PCB_ACUTE_ANGLE" in rule_ids
    assert "PCB_MISSING_RETURN_VIA" in rule_ids
    assert "PCB_DECOUPLING_DISTANCE" in rule_ids
    assert "PCB_3W_VIOLATION" in rule_ids

    # Verify JSON serialization
    report_dict = report.to_dict()
    assert report_dict["project_name"] == "SynthPCB"
    assert len(report.highlight_primitive_ids) > 0


def test_real_board_pcb_check() -> None:
    if not REAL_PROJECT_DIR.exists():
        pytest.skip("Real project directory not found")

    spec = parse_eprj3(REAL_PROJECT_DIR)
    report = check_pcb(spec)

    assert report.layer_count == 2
    assert report.summary["total_tracks"] == 661
    assert report.summary["total_vias"] == 85

    # Differential Pair metrics
    dp_names = [dp.pair_name for dp in report.diff_pair_metrics]
    assert "DP1" in dp_names
    dp1 = next(dp for dp in report.diff_pair_metrics if dp.pair_name == "DP1")
    assert dp1.pos_net == "USB_D+_PA12"
    assert dp1.neg_net == "USB_D-_PA11"
    assert pytest.approx(dp1.pos_length_mm, rel=1e-2) == 39.64
    assert pytest.approx(dp1.neg_length_mm, rel=1e-2) == 39.44
    assert dp1.skew_mm < 0.25

    # Check that unrouted net 3V3 (disconnected R11.2) is detected
    unrouted_nets = [f.net for f in report.errors if f.rule_id == "PCB_UNROUTED_NET"]
    assert "3V3" in unrouted_nets

    # Check missing return via on USB vias e136 / e131
    missing_return_via_ids = [
        pid for f in report.errors if f.rule_id == "PCB_MISSING_RETURN_VIA" for pid in f.primitive_ids
    ]
    assert "e136" in missing_return_via_ids
    assert "e131" in missing_return_via_ids

    # Check firmware hints generated
    assert len(report.firmware_hints) >= 1
    hint_buses = [h.bus for h in report.firmware_hints]
    assert "USB" in hint_buses


def test_live_lceda_cli_pcb_highlight() -> None:
    if not REAL_PROJECT_DIR.exists():
        pytest.skip("Real project directory not found")

    try:
        cli = LcedaCli()
        doc = cli.doctor()
        if not doc.ok or not doc.value.get("connected"):
            pytest.skip("JLCEDA Pro client endpoint is not running")
    except Exception:
        pytest.skip("lceda-pro CLI not available in test environment")

    spec = parse_eprj3(REAL_PROJECT_DIR)
    report = check_pcb(spec)
    assert len(report.highlight_primitive_ids) > 0

    # Test selecting top 8 primitives in the PCB view
    res = highlight_pcb_findings(REAL_PROJECT_DIR, report, cli=cli, max_ids=8)
    assert res.get("ok") is True
    assert res.get("requested") <= 8
    assert len(res.get("selectedIds", [])) > 0
