"""Unified CLI entrypoint for PinBridge-EDA.

Provides end-to-end hardware-software co-verification, schematic self-healing,
PCB SI/PI auditing, multi-MCU CMake firmware generation, board revision diffing,
compiler self-healing, and MCP server launch.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from pinbridge.board_diff import diff_eprj3
from pinbridge.build_runner import BuildRunner, CompilerSelfHealer
from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.firmware_generator import FirmwareGenerator
from pinbridge.llm_adapter import (
    LlmClient,
    list_providers,
    make_compiler_heal_callback,
    summarize_audit_with_llm,
)
from pinbridge.pcb_checker import check_pcb, highlight_pcb_findings
from pinbridge.sch_checker import _format_report as format_sch_report, check_schematic, heal_schematic


def _cmd_parse(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(board.to_json(indent=2), encoding="utf-8")
        print(f"Wrote board_spec.json -> {out}")
    else:
        print(board.to_json(indent=2))
    return 0


def _cmd_check_sch(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    report = check_schematic(board)
    print(format_sch_report(report))

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report.to_json(), encoding="utf-8")

    if args.heal:
        res = heal_schematic(args.project, dry_run=args.dry_run)
        print(
            f"\n[Heal Result] dry_run={res.dry_run} | updated_labels={res.updated_labels} | "
            f"errors: {res.before_errors} -> {res.after_errors}"
        )
        for act in res.applied_actions:
            print(f"  Applied: {act}")
        return 0 if res.after_errors == 0 else 1

    return 0 if report.error_count == 0 else 1


def _cmd_check_pcb(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    report = check_pcb(board)
    print(report.format_text())

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report.to_json(), encoding="utf-8")

    if args.highlight:
        res = highlight_pcb_findings(
            args.project,
            report,
            include_warnings=not args.no_warnings_highlight,
        )
        print(f"\nCLI highlight result: {json.dumps(res, ensure_ascii=False)}")

    return 1 if report.errors else 0


def _cmd_diff(args: argparse.Namespace) -> int:
    report = diff_eprj3(args.old_project, args.new_project)
    print(report.format_markdown())
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report.to_json(), encoding="utf-8")
    if args.md_out:
        out = Path(args.md_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report.format_markdown(), encoding="utf-8")
    return 0


def _cmd_gen_fw(args: argparse.Namespace) -> int:
    board = parse_eprj3(args.project)
    sch_report = check_schematic(board)
    pcb_report = check_pcb(board)
    diff_md = None
    if args.diff_from:
        diff_report = diff_eprj3(args.diff_from, args.project)
        diff_md = diff_report.format_markdown()

    gen = FirmwareGenerator(
        board=board,
        topology=sch_report.topology,
        pcb_report=pcb_report,
        target_mcu=args.target_mcu,
        diff_summary=diff_md,
    )
    files = gen.generate(args.output)
    print(f"Generated {len(files)} firmware files in {Path(args.output).resolve()} (MCU={gen.target_mcu})")

    if args.build or args.heal_build:
        runner = BuildRunner()
        if args.heal_build:
            callback = None
            if args.llm_provider:
                client = LlmClient(
                    provider=args.llm_provider,
                    model=args.llm_model,
                    base_url=args.llm_base_url,
                )
                if client.is_configured():
                    callback = make_compiler_heal_callback(client)
            healer = CompilerSelfHealer(runner)
            ok, repairs, results = healer.heal_and_build(
                args.output,
                max_iterations=args.max_heal_iters,
                llm_repair_callback=callback,
            )
            for rep in repairs:
                print(f"  [Compiler Heal] {rep}")
            for r in results:
                print(f"  [{r.phase}] {r.summary}")
            return 0 if ok else 1
        else:
            results = runner.full_build_and_check(args.output)
            for r in results:
                print(f"  [{r.phase}] {r.summary}")
            return 0 if all(r.success for r in results) else 1
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    """Full end-to-end closed loop: parse -> SCH check/heal -> PCB check/highlight -> FW gen & build."""
    project_path = args.project
    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Schematic check (+ optional CLI heal)
    board = parse_eprj3(project_path)
    sch_report = check_schematic(board)
    print(format_sch_report(sch_report))

    if args.heal_sch and sch_report.healable_count > 0:
        heal_res = heal_schematic(project_path)
        print(
            f"\n[CLI Self-Heal] updated_labels={heal_res.updated_labels} | "
            f"errors: {heal_res.before_errors} -> {heal_res.after_errors}"
        )
        board = parse_eprj3(project_path)
        sch_report = check_schematic(board)

    # 2. PCB SI/PI check (+ optional CLI highlight)
    pcb_report = check_pcb(board)
    print("\n" + pcb_report.format_text())
    if args.highlight_pcb and pcb_report.highlight_primitive_ids:
        hl_res = highlight_pcb_findings(project_path, pcb_report)
        print(f"\n[CLI PCB Highlight] {json.dumps(hl_res, ensure_ascii=False)}")

    # 3. Optional revision diff
    diff_md = None
    if args.diff_from:
        diff_report = diff_eprj3(args.diff_from, project_path)
        diff_md = diff_report.format_markdown()
        (out_dir / "board_diff.md").write_text(diff_md, encoding="utf-8")

    # 4. Optional LLM advisory summary
    if args.llm_provider:
        client = LlmClient(
            provider=args.llm_provider,
            model=args.llm_model,
            base_url=args.llm_base_url,
        )
        if client.is_configured():
            try:
                llm_resp = summarize_audit_with_llm(
                    client,
                    board.project.name,
                    format_sch_report(sch_report),
                    pcb_report.format_text(),
                )
                (out_dir / "llm_review.md").write_text(llm_resp.content, encoding="utf-8")
                print(f"\n[LLM Review ({llm_resp.provider}/{llm_resp.model})]\n{llm_resp.content}")
            except Exception as exc:
                print(f"\n[LLM Warning] Advisory review skipped: {exc}")

    # 5. Firmware generation + build (+ self-heal)
    fw_dir = out_dir / "firmware"
    gen = FirmwareGenerator(
        board=board,
        topology=sch_report.topology,
        pcb_report=pcb_report,
        target_mcu=args.target_mcu,
        diff_summary=diff_md,
    )
    gen.generate(fw_dir)
    (out_dir / "sch_report.json").write_text(sch_report.to_json(), encoding="utf-8")

    build_ok = True
    if args.build or args.heal_build:
        runner = BuildRunner()
        if args.heal_build:
            callback = None
            if args.llm_provider:
                client = LlmClient(
                    provider=args.llm_provider,
                    model=args.llm_model,
                    base_url=args.llm_base_url,
                )
                if client.is_configured():
                    callback = make_compiler_heal_callback(client)
            healer = CompilerSelfHealer(runner)
            build_ok, repairs, results = healer.heal_and_build(
                fw_dir, llm_repair_callback=callback
            )
            for rep in repairs:
                print(f"  [Compiler Heal] {rep}")
        else:
            results = runner.full_build_and_check(fw_dir)
            build_ok = all(r.success for r in results)

        for r in results:
            print(f"  [{r.phase}] {r.summary}")

    return 0 if (sch_report.error_count == 0 and build_ok) else 1


def _cmd_providers(_args: argparse.Namespace) -> int:
    rows = list_providers()
    print(f"{'Provider':<12} {'Configured':<12} {'Protocol':<12} {'Default Model':<24} {'Env Key'}")
    print("-" * 82)
    for r in rows:
        print(
            f"{r['name']:<12} {r['configured']:<12} {r['protocol']:<12} "
            f"{r['default_model']:<24} {r['env_key']}"
        )
    return 0


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from pinbridge.mcp_server import run_stdio_server

    run_stdio_server()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pinbridge",
        description="PinBridge-EDA: JLCEDA Pro hardware-software co-verification & firmware agent.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_parse = sub.add_parser("parse", help="Parse .eprj3 into board_spec.json IR")
    p_parse.add_argument("project", help="Path to .eprj3 folder or file")
    p_parse.add_argument("-o", "--output", help="Output JSON path")
    p_parse.set_defaults(func=_cmd_parse)

    p_sch = sub.add_parser("check-sch", help="Run schematic HW/SW verification & CLI self-healing")
    p_sch.add_argument("project", help="Path to .eprj3 folder or file")
    p_sch.add_argument("--heal", action="store_true", help="Apply in-situ fixes via lceda-pro CLI")
    p_sch.add_argument("--dry-run", action="store_true", help="Preview heal actions only")
    p_sch.add_argument("--json-out", help="Write JSON report")
    p_sch.set_defaults(func=_cmd_check_sch)

    p_pcb = sub.add_parser("check-pcb", help="Run PCB SI/PI compliance audit & CLI highlighting")
    p_pcb.add_argument("project", help="Path to .eprj3 folder or file")
    p_pcb.add_argument("--highlight", action="store_true", help="Highlight violations in JLCEDA Pro")
    p_pcb.add_argument("--no-warnings-highlight", action="store_true")
    p_pcb.add_argument("--json-out", help="Write JSON report")
    p_pcb.set_defaults(func=_cmd_check_pcb)

    p_diff = sub.add_parser("diff", help="Compare two .eprj3 revisions for pin/net/PCB deltas")
    p_diff.add_argument("old_project", help="Baseline .eprj3 project")
    p_diff.add_argument("new_project", help="Updated .eprj3 project")
    p_diff.add_argument("--json-out", help="Write JSON diff report")
    p_diff.add_argument("--md-out", help="Write Markdown diff report")
    p_diff.set_defaults(func=_cmd_diff)

    p_fw = sub.add_parser("gen-fw", help="Generate CMake firmware project (+ optional build/heal)")
    p_fw.add_argument("project", help="Path to .eprj3 folder or file")
    p_fw.add_argument("-o", "--output", required=True, help="Output firmware directory")
    p_fw.add_argument("--target-mcu", help="Override target MCU (e.g. GD32F103C8T6, STM32F411CEU6, ESP32-S3-WROOM-1)")
    p_fw.add_argument("--diff-from", help="Optional baseline .eprj3 to embed migration summary")
    p_fw.add_argument("--build", action="store_true", help="Run CMake+Ninja+Cppcheck verification")
    p_fw.add_argument("--heal-build", action="store_true", help="Run iterative compiler self-healing loop")
    p_fw.add_argument("--max-heal-iters", type=int, default=5)
    p_fw.add_argument("--llm-provider", help="Optional LLM provider for compiler repair")
    p_fw.add_argument("--llm-model", help="Optional LLM model override")
    p_fw.add_argument("--llm-base-url", help="Optional OpenAI-compat base URL override")
    p_fw.set_defaults(func=_cmd_gen_fw)

    p_run = sub.add_parser("run", help="Run full closed-loop pipeline on a .eprj3 project")
    p_run.add_argument("project", help="Path to .eprj3 folder or file")
    p_run.add_argument("-o", "--output", required=True, help="Output directory for reports and firmware")
    p_run.add_argument("--heal-sch", action="store_true", help="Self-heal schematic via lceda-pro CLI")
    p_run.add_argument("--highlight-pcb", action="store_true", help="Highlight PCB issues via lceda-pro CLI")
    p_run.add_argument("--target-mcu", help="Target MCU override")
    p_run.add_argument("--diff-from", help="Baseline .eprj3 for revision migration diff")
    p_run.add_argument("--build", action="store_true", help="Build generated firmware")
    p_run.add_argument("--heal-build", action="store_true", help="Build with compiler self-healing")
    p_run.add_argument("--llm-provider", help="LLM provider (deepseek, qwen, glm, kimi, openai, claude, gemini, mock, ...)")
    p_run.add_argument("--llm-model", help="LLM model override")
    p_run.add_argument("--llm-base-url", help="LLM base URL override")
    p_run.set_defaults(func=_cmd_run)

    p_prov = sub.add_parser("providers", help="List supported LLM providers and configuration status")
    p_prov.set_defaults(func=_cmd_providers)

    p_mcp = sub.add_parser("mcp", help="Start stdio MCP server for Coding Agents")
    p_mcp.set_defaults(func=_cmd_mcp)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
