"""One-click reproducible runner for all 3 PinBridge-EDA competition test cases.

Usage:
    python3 scripts/run_cases.py [--live-cli] [--llm-provider mock]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from pinbridge.board_diff import diff_eprj3
from pinbridge.build_runner import BuildRunner, CompilerSelfHealer
from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.firmware_generator import FirmwareGenerator
from pinbridge.llm_adapter import LlmClient, make_compiler_heal_callback
from pinbridge.pcb_checker import check_pcb, highlight_pcb_findings
from pinbridge.sch_checker import check_schematic, heal_schematic


def run_case1(work_dir: Path) -> dict:
    case_path = ROOT / "examples" / "case1_clean_stm32"
    board = parse_eprj3(case_path)
    sch_rep = check_schematic(board)
    pcb_rep = check_pcb(board)

    fw_dir = work_dir / "case1_fw"
    if fw_dir.exists():
        shutil.rmtree(fw_dir)
    gen = FirmwareGenerator(board, sch_rep.topology, pcb_rep)
    gen.generate(fw_dir)

    runner = BuildRunner()
    results = runner.full_build_and_check(fw_dir)
    build_ok = all(r.success for r in results)

    return {
        "case": "Case 1 (Clean STM32F103 Full Flow)",
        "mcu": sch_rep.mcu_part,
        "sch_errors": sch_rep.error_count,
        "pcb_errors": pcb_rep.summary["error_count"],
        "firmware_hints": len(pcb_rep.firmware_hints),
        "build_ok": build_ok,
        "passed": sch_rep.error_count == 0 and pcb_rep.summary["error_count"] == 0 and build_ok,
    }


def run_case2(work_dir: Path, live_cli: bool) -> dict:
    src_case = ROOT / "examples" / "case2_fault_self_heal"
    # Work on a copy inside examples/_tmp_case2 so APP_PROJECT_DIR accepts it if live_cli=True
    tmp_case = ROOT / "examples" / "_tmp_case2_run"
    if tmp_case.exists():
        shutil.rmtree(tmp_case)
    shutil.copytree(src_case, tmp_case)

    try:
        board_before = parse_eprj3(tmp_case)
        sch_before = check_schematic(board_before)
        pcb_rep = check_pcb(board_before)

        sch_after_errs = sch_before.error_count
        heal_actions: list[str] = []
        hl_result: dict = {"skipped": True}

        if live_cli:
            heal_res = heal_schematic(tmp_case)
            sch_after_errs = heal_res.after_errors
            heal_actions = heal_res.applied_actions
            hl_result = highlight_pcb_findings(tmp_case, pcb_rep, max_ids=20)
        else:
            heal_res = heal_schematic(tmp_case, dry_run=True)
            heal_actions = heal_res.applied_actions

        board_after = parse_eprj3(tmp_case)
        fw_dir = work_dir / "case2_fw"
        if fw_dir.exists():
            shutil.rmtree(fw_dir)
        gen = FirmwareGenerator(board_after, check_schematic(board_after).topology, pcb_rep)
        gen.generate(fw_dir)

        runner = BuildRunner()
        results = runner.full_build_and_check(fw_dir)
        build_ok = all(r.success for r in results)

        return {
            "case": "Case 2 (Fault Detection, CLI Self-Heal & SI/PI Firmware Linking)",
            "live_cli": live_cli,
            "sch_errors_before": sch_before.error_count,
            "sch_errors_after": sch_after_errs,
            "heal_actions": heal_actions,
            "pcb_errors": pcb_rep.summary["error_count"],
            "pcb_warnings": pcb_rep.summary["warning_count"],
            "pcb_highlight_ok": hl_result.get("ok", False) or hl_result.get("skipped", False),
            "firmware_hints": [f"{h.bus}:{h.action}" for h in pcb_rep.firmware_hints],
            "build_ok": build_ok,
            "passed": (
                sch_before.error_count == 2
                and pcb_rep.summary["error_count"] > 0
                and len(pcb_rep.firmware_hints) > 0
                and build_ok
                and (not live_cli or sch_after_errs == 0)
            ),
        }
    finally:
        if tmp_case.exists():
            shutil.rmtree(tmp_case)


def run_case3(work_dir: Path, llm_provider: str = "mock") -> dict:
    old_case = ROOT / "examples" / "case1_clean_stm32"
    new_case = ROOT / "examples" / "case3_pin_migration"

    diff_rep = diff_eprj3(old_case, new_case)
    board_new = parse_eprj3(new_case)
    sch_new = check_schematic(board_new)
    pcb_new = check_pcb(board_new)

    fw_dir = work_dir / "case3_fw_gd32"
    if fw_dir.exists():
        shutil.rmtree(fw_dir)

    gen = FirmwareGenerator(
        board=board_new,
        topology=sch_new.topology,
        pcb_report=pcb_new,
        target_mcu=sch_new.mcu_part,
        diff_summary=diff_rep.format_markdown(),
    )
    gen.generate(fw_dir)

    # Inject a realistic compiler error into board_config.c to verify compiler self-healing
    bc_path = fw_dir / "Core" / "Src" / "board_config.c"
    bc_text = bc_path.read_text(encoding="utf-8")
    bc_path.write_text(bc_text.replace("RCC_CR_HSEON", "RCC_CR_HSEON_TYPO", 1), encoding="utf-8")

    client = LlmClient(provider=llm_provider)
    callback = make_compiler_heal_callback(client) if client.is_configured() else None
    healer = CompilerSelfHealer(BuildRunner())
    heal_ok, repairs, _results = healer.heal_and_build(fw_dir, llm_repair_callback=callback)

    return {
        "case": "Case 3 (Pin Migration, GD32F103 Cross-Platform & Compiler Self-Heal)",
        "mcu_migration": f"{diff_rep.old_mcu} -> {diff_rep.new_mcu}",
        "pin_migrations_detected": len(diff_rep.pin_migrations),
        "remap_infos": [i.message for i in sch_new.issues if i.code == "MCU_PIN_MUX_REMAP"],
        "repairs_applied": repairs,
        "build_ok": heal_ok,
        "passed": diff_rep.mcu_changed and len(diff_rep.pin_migrations) >= 3 and heal_ok and len(repairs) >= 1,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run all 3 PinBridge-EDA competition cases.")
    parser.add_argument("--live-cli", action="store_true", help="Run live lceda-pro CLI heal/highlight in Case 2.")
    parser.add_argument("--llm-provider", default="mock", help="LLM provider for Case 3 compiler healing.")
    args = parser.parse_args()

    work_dir = ROOT / "build" / "cases_run"
    work_dir.mkdir(parents=True, exist_ok=True)

    results = [
        run_case1(work_dir),
        run_case2(work_dir, live_cli=args.live_cli),
        run_case3(work_dir, llm_provider=args.llm_provider),
    ]
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
