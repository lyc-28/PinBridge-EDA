"""Tests for Stage 5: board_diff, multi-MCU migration, llm_adapter, CLI, MCP server, and 3 cases."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import uuid

from pinbridge.board_diff import diff_eprj3
from pinbridge.build_runner import BuildRunner, ToolchainDetector
from pinbridge.cli import main as cli_main
from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.firmware_generator import FirmwareGenerator
from pinbridge.llm_adapter import (
    PROVIDER_REGISTRY,
    LlmClient,
    list_providers,
    make_compiler_heal_callback,
)
from pinbridge.mcp_server import handle_jsonrpc_message
from pinbridge.pcb_checker import check_pcb
from pinbridge.sch_checker import check_schematic

ROOT = Path(__file__).resolve().parent.parent
CASE1_DIR = ROOT / "examples" / "case1_clean_stm32"
CASE2_DIR = ROOT / "examples" / "case2_fault_self_heal"
CASE3_DIR = ROOT / "examples" / "case3_pin_migration"


def test_board_diff_case1_to_case3() -> None:
    report = diff_eprj3(CASE1_DIR, CASE3_DIR)
    assert report.mcu_changed is True
    assert report.old_mcu == "STM32F103C8T6"
    assert report.new_mcu == "GD32F103C8T6"
    assert len(report.pin_migrations) >= 4
    md = report.format_markdown()
    assert "STM32F103C8T6" in md
    assert "GD32F103C8T6" in md
    assert "PB12" in md


def test_multi_mcu_migration_and_live_builds() -> None:
    board = parse_eprj3(CASE3_DIR)
    sch = check_schematic(board)
    pcb = check_pcb(board)

    run_root = ROOT / "build" / f"pytest_stage5_{uuid.uuid4().hex[:8]}"
    run_root.mkdir(parents=True, exist_ok=True)
    try:
        # 1. ESP32-S3 ESP-IDF project generation
        esp_dir = run_root / "esp32s3"
        esp_gen = FirmwareGenerator(board, sch.topology, pcb, target_mcu="ESP32-S3-WROOM-1")
        esp_gen.generate(esp_dir)
        assert (esp_dir / "sdkconfig.defaults").is_file()
        assert (esp_dir / "main" / "app_main.c").is_file()
        assert (esp_dir / "main" / "board_config.h").is_file()
        assert "ESP32-S3" in (esp_dir / "main" / "board_config.h").read_text(encoding="utf-8")

        # 2. GD32F103C8T6 & STM32F411CEU6 live CMake + Ninja + GCC + Cppcheck
        if not (ToolchainDetector.find_cmake() and ToolchainDetector.find_arm_gcc()):
            return

        runner = BuildRunner()
        for mcu, expected_define in (
            ("GD32F103C8T6", "GD32F10X_MD"),
            ("STM32F411CEU6", "STM32F411xE"),
        ):
            fw_dir = run_root / mcu.lower()
            gen = FirmwareGenerator(board, sch.topology, pcb, target_mcu=mcu)
            gen.generate(fw_dir)
            hdr = (fw_dir / "Core" / "Inc" / "board_config.h").read_text(encoding="utf-8")
            cfg_c = (fw_dir / "Core" / "Src" / "board_config.c").read_text(encoding="utf-8")
            hal_c = (fw_dir / "Core" / "Src" / "pinbridge_hal.c").read_text(encoding="utf-8")
            assert expected_define in hdr
            assert "AFIO_MAPR_USART1_REMAP" in cfg_c
            assert "SystemCoreClock / 1000UL" in cfg_c
            assert "SystemCoreClock / 1000UL" in hal_c
            results = runner.full_build_and_check(fw_dir)
            assert all(r.success for r in results), [(r.phase, r.summary, r.stderr) for r in results]
            assert any(fw_dir.glob("build/*.elf"))
    finally:
        shutil.rmtree(run_root, ignore_errors=True)


def test_llm_adapter_registry_and_mock_heal(tmp_path: Path) -> None:
    for vendor in (
        "deepseek", "qwen", "glm", "kimi", "doubao",
        "minimax", "openai", "claude", "gemini", "ollama", "mock",
    ):
        assert vendor in PROVIDER_REGISTRY

    providers = list_providers()
    assert len(providers) >= 11

    client = LlmClient(provider="mock")
    assert client.is_configured() is True
    resp = client.chat([{"role": "user", "content": "Review board"}])
    assert "PinBridge-EDA" in resp.content

    cb = make_compiler_heal_callback(client)
    broken_file = tmp_path / "board_config.c"
    fixed = cb(broken_file, 10, "RCC_CR_HSEON_TYPO undeclared", "RCC->CR |= RCC_CR_HSEON_TYPO;")
    assert fixed is not None
    assert "RCC_CR_HSEON;" in fixed


def test_unified_cli_commands(tmp_path: Path) -> None:
    assert cli_main(["providers"]) == 0

    spec_out = tmp_path / "board_spec.json"
    assert cli_main(["parse", str(CASE1_DIR), "-o", str(spec_out)]) == 0
    assert spec_out.is_file()

    diff_md = tmp_path / "diff.md"
    assert cli_main(["diff", str(CASE1_DIR), str(CASE3_DIR), "--md-out", str(diff_md)]) == 0
    assert "GD32F103C8T6" in diff_md.read_text(encoding="utf-8")

    run_out = ROOT / "build" / f"pytest_cli_run_{uuid.uuid4().hex[:8]}"
    try:
        rc = cli_main([
            "run",
            str(CASE1_DIR),
            "-o",
            str(run_out),
            "--llm-provider",
            "mock",
            "--build",
        ])
        assert rc == 0
        assert (run_out / "llm_review.md").is_file()
        assert (run_out / "firmware" / "CMakeLists.txt").is_file()
    finally:
        shutil.rmtree(run_out, ignore_errors=True)


def test_mcp_server_protocol() -> None:
    init_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "pinbridge-eda"

    assert handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    tools_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools_resp is not None
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {
        "pinbridge_parse_eprj3",
        "pinbridge_check_schematic",
        "pinbridge_heal_schematic",
        "pinbridge_check_pcb",
        "pinbridge_highlight_pcb",
        "pinbridge_diff_revisions",
        "pinbridge_generate_and_build_firmware",
    }.issubset(tool_names)

    call_resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "pinbridge_diff_revisions",
                "arguments": {
                    "old_project_path": str(CASE1_DIR),
                    "new_project_path": str(CASE3_DIR),
                },
            },
        }
    )
    assert call_resp is not None
    assert call_resp["result"]["isError"] is False
    payload = json.loads(call_resp["result"]["content"][0]["text"])
    assert payload["mcu_changed"] is True


def test_three_competition_cases() -> None:
    b1 = parse_eprj3(CASE1_DIR)
    assert check_schematic(b1).error_count == 0
    assert check_pcb(b1).summary["error_count"] == 0

    b2 = parse_eprj3(CASE2_DIR)
    s2 = check_schematic(b2)
    p2 = check_pcb(b2)
    assert s2.error_count == 2
    assert s2.healable_count == 1
    assert p2.summary["error_count"] > 0

    b3 = parse_eprj3(CASE3_DIR)
    s3 = check_schematic(b3)
    assert s3.mcu_part == "GD32F103C8T6"
    assert s3.error_count == 0
    assert any(i.code == "MCU_PIN_MUX_REMAP" for i in s3.issues)
