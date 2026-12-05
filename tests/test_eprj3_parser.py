"""Unit tests for eprj3_parser and board_spec IR."""

from __future__ import annotations

import json
from pathlib import Path

from pinbridge.eprj3_parser import parse_eprj3

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
DIKUOXING_DIR = EXAMPLES_DIR / "立创·地阔星STM32F103C8T6开发板"
BLANK_DIR = EXAMPLES_DIR / "1"


def test_parse_dikuoxing_schematic_components_and_nets() -> None:
    spec = parse_eprj3(DIKUOXING_DIR)

    assert spec.project.name == "立创·地阔星STM32F103C8T6开发板"
    assert spec.project.edit_version == "4.1.126"
    assert spec.project.schematic_mode == "bare_mcu"
    assert len(spec.schematic_components) == 35

    comp_by_des = {c.designator: c for c in spec.schematic_components}
    assert "U1" in comp_by_des
    assert comp_by_des["U1"].name == "STM32F103C8T6"
    assert comp_by_des["U1"].lcsc_part == "C8734"
    assert len(comp_by_des["U1"].pins) == 48

    assert "USB1" in comp_by_des
    assert "LDO1" in comp_by_des
    assert "X3" in comp_by_des

    nets_by_name = {n.net_name: n for n in spec.schematic_nets}
    assert "USB_D+_PA12" in nets_by_name
    assert "USB_D-_PA11" in nets_by_name
    assert "3V3" in nets_by_name
    assert "GND" in nets_by_name
    assert "OSC_IN" in nets_by_name

    usb_dp_nodes = {(n.designator, n.pin_number) for n in nets_by_name["USB_D+_PA12"].nodes}
    assert ("U1", "33") in usb_dp_nodes
    assert ("USB1", "6") in usb_dp_nodes
    assert ("R11", "1") in usb_dp_nodes


def test_parse_dikuoxing_pcb_geometry_and_bottom_layer_pads() -> None:
    spec = parse_eprj3(DIKUOXING_DIR)

    assert len(spec.pcb_components) == 35
    assert len(spec.pcb_tracks) == 661
    assert len(spec.pcb_vias) == 85
    assert len(spec.pcb_pours) == 4
    assert len(spec.pcb_board_outlines) == 1

    # Verify differential pair metadata & length calculation
    net_info_map = {n.name: n for n in spec.pcb_net_infos}
    dp_p = net_info_map["USB_D+_PA12"]
    dp_n = net_info_map["USB_D-_PA11"]
    assert dp_p.differential_name == "DP1"
    assert dp_p.is_positive_net is True
    assert dp_n.differential_name == "DP1"
    assert dp_n.is_positive_net is False
    assert dp_p.total_length_mil > 1500.0
    assert dp_n.total_length_mil > 1500.0

    # Verify bottom-layer (layerId == 2) pad transformation on LDO1 (e2)
    pcb_comps = {c.designator: c for c in spec.pcb_components}
    ldo1 = pcb_comps["LDO1"]
    assert ldo1.layer_id == 2
    ldo_pads = {p.num: p for p in ldo1.pads}
    assert ldo_pads["3"].net == "+5V"
    assert abs(ldo_pads["3"].world_x - 499.58) < 0.05
    assert abs(ldo_pads["3"].world_y - 357.40) < 0.05

    # Verify POURED holes preservation and 10-mil -> mil scaling
    pour_by_name = {p.name: p for p in spec.pcb_pours}
    assert len(pour_by_name["POUR4"].filled_paths_mil[0]) == 36
    assert pour_by_name["POUR2"].bbox_mil == [550.0, 240.0, 825.0, 320.0]


def test_parse_blank_project_and_json_serialization(tmp_path: Path) -> None:
    spec = parse_eprj3(BLANK_DIR)

    assert spec.project.name == "1"
    assert spec.project.schematic_mode == "empty"
    assert spec.schematic_components == []
    assert spec.pcb_tracks == []
    assert spec.pcb_vias == []

    out_json = tmp_path / "board_spec.json"
    spec.write_json(out_json)
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded["project"]["name"] == "1"
