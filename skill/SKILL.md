---
name: pinbridge-eda
description: Use when auditing JLCEDA Pro (.eprj3) schematics and PCBs, running CLI in-situ schematic self-healing, highlighting PCB SI/PI violations in lceda-pro, diffing hardware revisions, or generating and self-healing CMake embedded firmware from hardware designs.
---

# PinBridge-EDA Skill

PinBridge-EDA bridges **JLCEDA Pro (嘉立创EDA专业版 `.eprj3` + `lceda-pro` CLI)** and **native CMake + Ninja + arm-none-eabi-gcc + Cppcheck** embedded firmware development.

## Core Capabilities

1. **Parse `.eprj3` to Unified IR (`board_spec.json`)**
   - Supports Mode A (system/core board) and Mode B (bare MCU minimum system).
   - Extracts schematic pins, netlists, crystals, LEDs, buttons, I2C address straps, net label primitive IDs, PCB layers, pads, tracks, vias, and copper pours.
2. **Schematic HW/SW Audit & CLI Self-Healing**
   - Checks MCU AF pin-mux legality (`STM32F103C8T6`, `GD32F103C8T6`, `STM32F411CEU6`, `ESP32-S3-WROOM-1`), UART TX/RX crossover, I2C pull-ups, SWD/BOOT conflicts, and crystal ranges.
   - Calls `lceda-pro invoke` to swap/update net labels in-situ on disk and re-verifies.
3. **PCB Signal & Power Integrity (SI/PI) Audit & Highlighting**
   - Deterministic 2D geometry checks: unrouted nets, differential pair skew (`USB D+/D-`, `MIPI`), bus skew (`SPI`/`SDIO`/`QSPI`), missing 2mm GND return vias, cross-split reference planes, dangling stubs, T-branch stubs, and 3W crosstalk.
   - Highlights offending primitives inside JLCEDA Pro PCB view via `pcb_select_primitives`.
4. **Hardware-to-Software Physical Linking & Compiler Self-Healing**
   - Injects PCB `FirmwareConstraintHint` macros (e.g., `BOARD_USB_FS_ENABLE_SOF_RETRY`, `BOARD_SPI1_CLOCK_DERATED`) into `board_config.h`.
   - Preserves user business code inside `/* USER CODE BEGIN ... */` blocks across revisions and MCU migrations (`STM32F103` -> `GD32F103` / `STM32F411` / `ESP32-S3`).
   - Runs `cmake -G Ninja`, `ninja`, and `cppcheck`, automatically repairing compiler/static-analysis errors until `0 Error`.

## Quick Commands

```bash
# Full closed-loop audit + CLI self-heal + PCB highlight + firmware build
pinbridge run <project.eprj3> -o <output_dir> --heal-sch --highlight-pcb --build

# Individual stages
pinbridge parse <project.eprj3> -o board_spec.json
pinbridge check-sch <project.eprj3> --heal
pinbridge check-pcb <project.eprj3> --highlight
pinbridge diff <old.eprj3> <new.eprj3>
pinbridge gen-fw <project.eprj3> -o <fw_dir> --target-mcu GD32F103C8T6 --heal-build
```

## MCP Server Integration

Add to `.mcp.json` / `opencode.json`:

```json
{
  "mcp": {
    "pinbridge-eda": {
      "type": "local",
      "command": ["python3", "-m", "pinbridge.mcp_server"]
    }
  }
}
```
