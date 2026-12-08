"""Generate the 3 standard reproducible PinBridge-EDA competition test cases.

Derived from `examples/立创·地阔星STM32F103C8T6开发板` so all SYMBOL, FOOTPRINT,
DEVICE, BLOB, and FONT records remain 100% authentic JLCEDA Pro format.

Cases produced:
  1. `examples/case1_clean_stm32`: Clean STM32F103 board (0 SCH errors, 0 PCB errors).
  2. `examples/case2_fault_self_heal`: Fault-injected SCH (TX/RX crossover) + real PCB SI/PI defects.
  3. `examples/case3_pin_migration`: Pin-remapped & MCU-migrated revision (LED PC13->PB12,
     USART1 PA9/PA10->PB6/PB7, MCU STM32F103C8T6->GD32F103C8T6).
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent.parent
SRC_PROJECT = ROOT / "examples" / "立创·地阔星STM32F103C8T6开发板"


def _copy_base_project(dest_dir: Path, new_name: str) -> tuple[Path, Path, Path]:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(SRC_PROJECT, dest_dir)

    old_eprj = dest_dir / "立创·地阔星STM32F103C8T6开发板.eprj3"
    new_eprj = dest_dir / f"{new_name}.eprj3"
    eprj_data = json.loads(old_eprj.read_text(encoding="utf-8"))
    eprj_data["name"] = new_name
    old_eprj.unlink()
    new_eprj.write_text(json.dumps(eprj_data, ensure_ascii=False, indent=2), encoding="utf-8")

    sch_file = dest_dir / "sch" / "F103" / "core.esch2"
    pcb_file = dest_dir / "pcb" / "PCB.epcb2"
    return new_eprj, sch_file, pcb_file


def _remove_header_hs_stubs_in_sch(sch_file: Path) -> None:
    """Disconnect high-speed USB/OSC32 taps from 2.54mm headers H2/H5 on clean Case 1/3 boards."""
    remove_attr_ids = {"e2108", "e2110", "e3031", "e3032"}
    lines = sch_file.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    for ln in lines:
        if "||" in ln:
            hdr = json.loads(ln.split("||", 1)[0])
            if hdr.get("id") in remove_attr_ids:
                continue
        out.append(ln)
    sch_file.write_text("\n".join(out) + "\n", encoding="utf-8")


def _clean_pcb_for_case1(pcb_file: Path) -> None:
    """Clean PCB defects in cloned PCB.epcb2 so Case 1 achieves 0 PCB errors."""
    lines = pcb_file.read_text(encoding="utf-8").splitlines()
    new_lines: list[str] = []

    remove_ids = {
        "e21384",  # dangling stub on OSC_IN
        # Replace USB/OSC/OSC32 segments with clean point-to-point tracks below
        "e841", "e842", "e891", "e895", "e900", "e901", "e2119", "e2120", "e2121",
        "e3004", "e3013", "e3014", "e3015", "e1291", "e1292", "e2028", "e2029", "e2030", "e2031",
        "e5403", "e5399", "e117", "e118", "e135", "e137", "e163", "e168", "e4754", "e4757", "e4760",
        "e121", "e122", "e130", "e132", "e1288", "e1289", "e2062", "e2065", "e2067", "e2068",
        "e2079", "e2080", "e2081", "e2082", "e2087", "e2088", "e2089", "e2090", "e2091", "e2092",
        "e2093", "e2094", "e2095", "e2096", "e2105", "e2116", "e2117", "e2122", "e2123", "e2124",
        "e2131", "e2132", "e2992", "e2993", "e2994", "e2995", "e5410", "e4762", "e4764", "e5406",
        "e131", "e136", "e448",
        # OSC32 & OSC segments
        "e224", "e4511", "e4935", "e4965", "e6157", "e6171", "e6267", "e6276", "e6319", "e6324",
        "e20517", "e20520", "e21360", "e21362", "e21364", "e4507", "e4931", "e4960", "e6155",
        "e6165", "e6261", "e6270", "e6285", "e6317", "e20516", "e21359", "e21363",
        "e214", "e4928", "e4967", "e4971", "e6184", "e6189", "e6251", "e6253", "e6313", "e6315",
        "e20513", "e20514", "e21353", "e21355", "e4921", "e4968", "e6174", "e6182", "e6245",
        "e6254", "e6279", "e6309", "e20509", "e21351", "e21354",
        "e6226", "e6228", "e6239", "e6304", "e6306", "e21368", "e21383", "e21385",
        "e6192", "e6220", "e6232", "e6299", "e21367", "e21382",
        "e206", "e6217", "e6296", "e6297", "e21394", "e21402", "e21405",
        "e6201", "e6211", "e6290", "e21403", "e21406",
    }

    template_line: tuple[str, dict] | None = None
    template_via: tuple[str, dict] | None = None
    max_ticket = 9000

    header_pad_clear = {
        ("e7", "17"), ("e7", "18"),  # H2.17, H2.18 (OSC32)
        ("e8", "12"), ("e8", "13"),  # H5.12, H5.13 (USB)
    }

    in_pcb_doc = False
    for raw in lines:
        if "||" not in raw:
            new_lines.append(raw)
            continue
        hdr_str, body_str = raw.split("||", 1)
        hdr = json.loads(hdr_str)
        max_ticket = max(max_ticket, int(hdr.get("ticket", 0)))
        rec_id = hdr.get("id", "")
        rec_type = hdr.get("type", "")

        if rec_type == "DOCHEAD":
            body_json = json.loads(body_str[:-1] if body_str.endswith("|") else body_str)
            in_pcb_doc = body_json.get("docType") == "PCB"

        if in_pcb_doc and rec_type == "LINE" and template_line is None and body_str.endswith("|"):
            template_line = (hdr_str, json.loads(body_str[:-1]))
        if in_pcb_doc and rec_type == "VIA" and template_via is None and body_str.endswith("|"):
            template_via = (hdr_str, json.loads(body_str[:-1]))

        if in_pcb_doc and rec_type in ("LINE", "VIA", "ARC") and rec_id in remove_ids:
            continue

        if in_pcb_doc and rec_type == "TEARDROP":
            payload_str = body_str[:-1] if body_str.endswith("|") else body_str
            payload = json.loads(payload_str)
            refs = payload.get("refs") or []
            if any(r in remove_ids for r in refs):
                continue

        # Clear high-speed net assignment on H2.17/18 and H5.12/13 pads (matched with SCH)
        if in_pcb_doc and rec_type == "PAD_NET":
            try:
                id_parts = json.loads(rec_id)
                if (
                    isinstance(id_parts, list)
                    and len(id_parts) >= 3
                    and (id_parts[1], id_parts[2]) in header_pad_clear
                ):
                    payload_str = body_str[:-1] if body_str.endswith("|") else body_str
                    payload = json.loads(payload_str)
                    payload["padNet"] = ""
                    suffix = "|" if body_str.endswith("|") else ""
                    raw = f"{hdr_str}||{json.dumps(payload, ensure_ascii=False)}{suffix}"
            except json.JSONDecodeError:
                pass

        # Move C22 closer to U1.48 (1269.87, 408.25) -> place C22 at (1269.87, 450.00)
        if in_pcb_doc and rec_type == "COMPONENT" and rec_id == "e20439":
            payload_str = body_str[:-1] if body_str.endswith("|") else body_str
            payload = json.loads(payload_str)
            payload["x"] = 1269.87
            payload["y"] = 450.00
            suffix = "|" if body_str.endswith("|") else ""
            raw = f"{hdr_str}||{json.dumps(payload, ensure_ascii=False)}{suffix}"

        # On Case 1, rebuild L2 GND pour island 0 as continuous reference plane (no stale track cutouts)
        if in_pcb_doc and rec_type == "POURED" and "e3565" in rec_id:
            payload_str = body_str[:-1] if body_str.endswith("|") else body_str
            payload = json.loads(payload_str)
            fills = payload.get("pourFill") or []
            if fills and isinstance(fills[0], dict) and fills[0].get("path"):
                fills[0]["path"] = [fills[0]["path"][0]]
            suffix = "|" if body_str.endswith("|") else ""
            raw = f"{hdr_str}||{json.dumps(payload, ensure_ascii=False)}{suffix}"

        new_lines.append(raw)

    assert template_line is not None and template_via is not None

    def make_line(
        lid: str, net: str, layer: int, x1: float, y1: float, x2: float, y2: float, width: float = 8.0
    ) -> str:
        nonlocal max_ticket
        max_ticket += 1
        hdr = {"type": "LINE", "ticket": max_ticket, "id": lid}
        body = dict(template_line[1])
        body.update(
            {
                "netName": net,
                "layerId": layer,
                "startX": x1,
                "startY": y1,
                "endX": x2,
                "endY": y2,
                "width": width,
            }
        )
        return f"{json.dumps(hdr)}||{json.dumps(body, ensure_ascii=False)}|"

    def make_via(vid: str, net: str, x: float, y: float) -> str:
        nonlocal max_ticket
        max_ticket += 1
        hdr = {"type": "VIA", "ticket": max_ticket, "id": vid}
        body = dict(template_via[1])
        body.update({"netName": net, "centerX": x, "centerY": y})
        return f"{json.dumps(hdr)}||{json.dumps(body, ensure_ascii=False)}|"

    clean_records = [
        # 1. Connect R11.2 (L2: 397.04, 450.0) -> LDO1.5 (L2: 590.42, 282.60) on L2
        make_line("pb_3v3_1", "3V3", 2, 397.04, 450.00, 590.42, 450.00, 12.0),
        make_line("pb_3v3_2", "3V3", 2, 590.42, 450.00, 590.42, 282.60, 12.0),
        # Connect C22.2 (L2: 1269.87, 432.96) -> L2 fanout -> Via (1269.87, 420.0) -> L1 -> U1.48 (1269.87, 408.25)
        make_line("pb_3v3_3a", "3V3", 2, 1269.87, 432.96, 1269.87, 420.00, 10.0),
        make_via("pb_3v3_v1", "3V3", 1269.87, 420.00),
        make_line("pb_3v3_3b", "3V3", 1, 1269.87, 420.00, 1269.87, 408.25, 10.0),
        # 2. Clean USB_D+_PA12 (L1: USB1.6 -> USB1.8 -> Via (350, 450) -> L2 fanout to R11.1 (362.96, 450), and L1 -> U1.33)
        make_via("pb_dp_v1", "USB_D+_PA12", 350.00, 450.00),
        make_via("pb_gnd_v1", "GND", 350.00, 480.00),
        make_line("pb_dp_fan", "USB_D+_PA12", 2, 350.00, 450.00, 362.96, 450.00, 8.0),
        make_line("pb_dp_1", "USB_D+_PA12", 1, 274.61, 459.85, 274.61, 420.48, 8.0),
        make_line("pb_dp_2", "USB_D+_PA12", 1, 274.61, 420.48, 320.48, 420.48, 8.0),
        make_line("pb_dp_3", "USB_D+_PA12", 1, 320.48, 420.48, 350.00, 450.00, 8.0),
        make_line("pb_dp_4", "USB_D+_PA12", 1, 350.00, 450.00, 838.37, 450.00, 8.0),
        make_line("pb_dp_5", "USB_D+_PA12", 1, 838.37, 450.00, 991.48, 296.89, 8.0),
        # 3. Clean USB_D-_PA11 (L1: USB1.5 -> USB1.7 -> route at y=424.0 over solid L2 GND -> U1.32)
        make_line("pb_dm_1", "USB_D-_PA11", 1, 274.61, 479.52, 274.61, 440.15, 8.0),
        make_line("pb_dm_2", "USB_D-_PA11", 1, 274.61, 440.15, 290.76, 424.00, 8.0),
        make_line("pb_dm_3", "USB_D-_PA11", 1, 290.76, 424.00, 864.38, 424.00, 8.0),
        make_line("pb_dm_4", "USB_D-_PA11", 1, 864.38, 424.00, 977.57, 310.81, 8.0),
        # 4. Clean 8MHz crystal OSC_IN: U1.5 (1214.2, 547.4) -> C34.1 (1440.0, 519.21) -> X3.1 (1576.3, 493.9)
        make_line("pb_hse_in_1", "OSC_IN", 1, 1214.20, 547.40, 1411.81, 547.40, 8.0),
        make_line("pb_hse_in_2", "OSC_IN", 1, 1411.81, 547.40, 1440.00, 519.21, 8.0),
        make_line("pb_hse_in_3", "OSC_IN", 1, 1440.00, 519.21, 1550.99, 519.21, 8.0),
        make_line("pb_hse_in_4", "OSC_IN", 1, 1550.99, 519.21, 1576.30, 493.90, 8.0),
        # 5. Clean 8MHz crystal OSC_OUT: U1.6 (1200.3, 561.4) -> C33.2 (1440.0, 577.96) -> X3.3 (1507.4, 580.5)
        make_line("pb_hse_out_1", "OSC_OUT", 1, 1200.30, 561.40, 1216.86, 577.96, 8.0),
        make_line("pb_hse_out_2", "OSC_OUT", 1, 1216.86, 577.96, 1440.00, 577.96, 8.0),
        make_line("pb_hse_out_3", "OSC_OUT", 1, 1440.00, 577.96, 1504.86, 577.96, 8.0),
        make_line("pb_hse_out_4", "OSC_OUT", 1, 1504.86, 577.96, 1507.40, 580.50, 8.0),
        # 6. Clean 32.768kHz crystal OSC32_IN: U1.3 (1242.0, 519.6) -> C27.2 (1440.0, 327.12) -> X5.1 (1540.0, 304.8)
        make_line("pb_lse_in_1", "OSC32_IN", 1, 1242.00, 519.60, 1242.00, 327.12, 8.0),
        make_line("pb_lse_in_2", "OSC32_IN", 1, 1242.00, 327.12, 1440.00, 327.12, 8.0),
        make_line("pb_lse_in_3", "OSC32_IN", 1, 1440.00, 327.12, 1517.68, 327.12, 8.0),
        make_line("pb_lse_in_4", "OSC32_IN", 1, 1517.68, 327.12, 1540.00, 304.80, 8.0),
        # 7. Clean 32.768kHz crystal OSC32_OUT: drop south from U1.4 first to clear OSC_IN by >50 mil!
        make_line("pb_lse_out_1", "OSC32_OUT", 1, 1228.10, 533.50, 1228.10, 480.00, 8.0),
        make_line("pb_lse_out_2", "OSC32_OUT", 1, 1228.10, 480.00, 1323.60, 384.50, 8.0),
        make_line("pb_lse_out_3", "OSC32_OUT", 1, 1323.60, 384.50, 1519.30, 384.50, 8.0),
        make_line("pb_lse_out_4", "OSC32_OUT", 1, 1519.30, 384.50, 1540.00, 405.20, 8.0),
        make_via("pb_gnd_v2", "GND", 1225.0, 460.0),
    ]

    if new_lines and not new_lines[-1].endswith("|"):
        new_lines[-1] = new_lines[-1] + "|"
    new_lines.extend(clean_records)
    if new_lines and new_lines[-1].endswith("|"):
        new_lines[-1] = new_lines[-1][:-1]
    pcb_file.write_text("\n".join(new_lines), encoding="utf-8")


def _inject_sch_crossover_fault(sch_file: Path) -> None:
    """Swap PA9/USART1_TX <-> PA10/USART1_RX on U1 in core.esch2 for Case 2."""
    text = sch_file.read_text(encoding="utf-8")
    lines = text.splitlines()
    out: list[str] = []
    for ln in lines:
        if '"id":"e2925"' in ln and '"PA9/USART1_TX"' in ln:
            ln = ln.replace('"PA9/USART1_TX"', '"PA10/USART1_RX"')
        elif '"id":"e2951"' in ln and '"PA10/USART1_RX"' in ln:
            ln = ln.replace('"PA10/USART1_RX"', '"PA9/USART1_TX"')
        out.append(ln)
    sch_file.write_text("\n".join(out) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")


def _apply_pin_migration_for_case3(sch_file: Path) -> None:
    """Migrate LED2 PC13->PB12, USART1 PA9/PA10->PB6/PB7, and MCU STM32F103C8T6->GD32F103C8T6."""
    text = sch_file.read_text(encoding="utf-8")
    lines = text.splitlines()
    out: list[str] = []
    for ln in lines:
        if '"id":"e2076"' in ln and '"PC13"' in ln:
            ln = ln.replace('"PC13"', '"PB12"')
        elif '"id":"e2925"' in ln and '"PA9/USART1_TX"' in ln:
            ln = ln.replace('"PA9/USART1_TX"', '"PA9"')
        elif '"id":"e2951"' in ln and '"PA10/USART1_RX"' in ln:
            ln = ln.replace('"PA10/USART1_RX"', '"PA10"')
        elif '"id":"e2943"' in ln and '"PB6"' in ln:
            ln = ln.replace('"PB6"', '"PB6/USART1_TX"')
        elif '"id":"e2945"' in ln and '"PB7"' in ln:
            ln = ln.replace('"PB7"', '"PB7/USART1_RX"')
        elif '"STM32F103C8T6"' in ln and ('"Name"' in ln or '"Manufacturer Part"' in ln or '"Value"' in ln):
            ln = ln.replace('"STM32F103C8T6"', '"GD32F103C8T6"')
        out.append(ln)
    sch_file.write_text("\n".join(out) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")


def main() -> None:
    # Case 1: Clean STM32F103
    _, sch1, pcb1 = _copy_base_project(ROOT / "examples" / "case1_clean_stm32", "case1_clean_stm32")
    _remove_header_hs_stubs_in_sch(sch1)
    _clean_pcb_for_case1(pcb1)

    # Case 2: Fault-injected Schematic + Real PCB SI/PI defects
    _, sch2, _ = _copy_base_project(ROOT / "examples" / "case2_fault_self_heal", "case2_fault_self_heal")
    _inject_sch_crossover_fault(sch2)

    # Case 3: Pin Migration + MCU Migration (GD32F103C8T6)
    _, sch3, pcb3 = _copy_base_project(ROOT / "examples" / "case3_pin_migration", "case3_pin_migration")
    _remove_header_hs_stubs_in_sch(sch3)
    _clean_pcb_for_case1(pcb3)
    _apply_pin_migration_for_case3(sch3)
    print("Generated case1_clean_stm32, case2_fault_self_heal, case3_pin_migration.")


if __name__ == "__main__":
    main()
