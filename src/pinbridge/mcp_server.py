"""Stdio MCP (Model Context Protocol) JSON-RPC 2.0 server for PinBridge-EDA.

Allows Coding Agents (OpenCode, Claude Code, Cursor, Cline, etc.) to invoke
PinBridge-EDA's .eprj3 parser, schematic checker/healer, PCB SI/PI auditor,
board revision diff, and CMake firmware generator/builder natively.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from pinbridge.board_diff import diff_eprj3
from pinbridge.build_runner import BuildRunner, CompilerSelfHealer
from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.firmware_generator import FirmwareGenerator
from pinbridge.pcb_checker import check_pcb, highlight_pcb_findings
from pinbridge.sch_checker import check_schematic, heal_schematic

SERVER_INFO = {
    "name": "pinbridge-eda",
    "version": "0.1.0",
}
PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "pinbridge_parse_eprj3",
        "description": "Parse a JLCEDA Pro .eprj3 project (schematic + PCB) into standardized BoardSpec IR JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to .eprj3 file or project folder."},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "pinbridge_check_schematic",
        "description": "Run hardware-software schematic verification (MCU pin mux, TX/RX crossover, I2C pull-up, SWD/BOOT, crystals/LEDs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to .eprj3 file or project folder."},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "pinbridge_heal_schematic",
        "description": "In-situ self-heal schematic errors (e.g. swapped TX/RX net labels) via lceda-pro CLI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to .eprj3 file or project folder."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview fixes without modifying disk files."},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "pinbridge_check_pcb",
        "description": "Audit PCB routing for unrouted nets, differential skew, missing return vias, cross-split, stubs, and 3W crosstalk.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to .eprj3 file or project folder."},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "pinbridge_highlight_pcb",
        "description": "Highlight offending PCB tracks/vias inside the active JLCEDA Pro PCB editor via lceda-pro CLI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to .eprj3 file or project folder."},
                "include_warnings": {"type": "boolean", "default": True},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "pinbridge_diff_revisions",
        "description": "Compare two .eprj3 projects/revisions for MCU changes, pin remappings, and PCB trace deltas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_project_path": {"type": "string"},
                "new_project_path": {"type": "string"},
            },
            "required": ["old_project_path", "new_project_path"],
        },
    },
    {
        "name": "pinbridge_generate_and_build_firmware",
        "description": "Generate CMake + Ninja embedded firmware with SI/PI constraints and optionally compile/analyze/self-heal to 0 Error.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to .eprj3 file or project folder."},
                "output_dir": {"type": "string", "description": "Output firmware directory (prefer drive-mapped path on Windows/WSL)."},
                "target_mcu": {"type": "string", "description": "Optional MCU override (e.g. STM32F103C8T6, GD32F103C8T6, STM32F411CEU6, ESP32-S3-WROOM-1)."},
                "build": {"type": "boolean", "default": True, "description": "Run CMake+Ninja+Cppcheck verification."},
                "heal_build": {"type": "boolean", "default": True, "description": "Run iterative compiler self-healing loop."},
            },
            "required": ["project_path", "output_dir"],
        },
    },
]


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "pinbridge_parse_eprj3":
        board = parse_eprj3(arguments["project_path"])
        return {
            "project": board.project.name,
            "schematic_mode": board.schematic_mode,
            "sch_components": len(board.schematic_components),
            "nets": len(board.nets),
            "pcb_components": len(board.pcb_components),
            "pcb_tracks": len(board.pcb_tracks),
            "pcb_vias": len(board.pcb_vias),
            "pcb_pours": len(board.pcb_pours),
            "board_spec": board.to_dict(),
        }

    if name == "pinbridge_check_schematic":
        board = parse_eprj3(arguments["project_path"])
        report = check_schematic(board)
        return report.to_dict()

    if name == "pinbridge_heal_schematic":
        res = heal_schematic(
            arguments["project_path"],
            dry_run=bool(arguments.get("dry_run", False)),
        )
        return {
            "dry_run": res.dry_run,
            "updated_labels": res.updated_labels,
            "before_errors": res.before_errors,
            "after_errors": res.after_errors,
            "applied_actions": res.applied_actions,
        }

    if name == "pinbridge_check_pcb":
        board = parse_eprj3(arguments["project_path"])
        report = check_pcb(board)
        return report.to_dict()

    if name == "pinbridge_highlight_pcb":
        board = parse_eprj3(arguments["project_path"])
        report = check_pcb(board)
        return highlight_pcb_findings(
            arguments["project_path"],
            report,
            include_warnings=bool(arguments.get("include_warnings", True)),
        )

    if name == "pinbridge_diff_revisions":
        diff = diff_eprj3(arguments["old_project_path"], arguments["new_project_path"])
        return diff.to_dict()

    if name == "pinbridge_generate_and_build_firmware":
        board = parse_eprj3(arguments["project_path"])
        sch_report = check_schematic(board)
        pcb_report = check_pcb(board)
        gen = FirmwareGenerator(
            board=board,
            topology=sch_report.topology,
            pcb_report=pcb_report,
            target_mcu=arguments.get("target_mcu"),
        )
        files = gen.generate(arguments["output_dir"])
        payload: dict[str, Any] = {
            "generated_files": len(files),
            "target_mcu": gen.target_mcu,
            "profile": gen.profile.profile_key,
            "firmware_hints": [
                {"bus": h.bus, "action": h.action, "reason": h.reason}
                for h in pcb_report.firmware_hints
            ],
        }
        if arguments.get("build", True):
            runner = BuildRunner()
            if arguments.get("heal_build", True):
                healer = CompilerSelfHealer(runner)
                ok, repairs, results = healer.heal_and_build(arguments["output_dir"])
                payload["build_success"] = ok
                payload["repairs_applied"] = repairs
                payload["phases"] = [{"phase": r.phase, "success": r.success, "summary": r.summary} for r in results]
            else:
                results = runner.full_build_and_check(arguments["output_dir"])
                payload["build_success"] = all(r.success for r in results)
                payload["phases"] = [{"phase": r.phase, "success": r.success, "summary": r.summary} for r in results]
        return payload

    raise ValueError(f"Unknown MCP tool: {name}")


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return response dict (or None for notifications)."""
    msg_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or msg_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            result_data = _call_tool(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result_data, indent=2, ensure_ascii=False),
                        }
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server() -> None:
    """Read newline-delimited JSON-RPC messages from stdin and write responses to stdout."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_jsonrpc_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main() -> int:
    run_stdio_server()
    return 0


if __name__ == "__main__":
    sys.exit(main())
