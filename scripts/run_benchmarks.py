"""Multi-provider benchmark runner for PinBridge-EDA.

Runs the standardized 3 competition cases across configured LLM providers using
the exact same codebase and test artifacts, recording latency, token usage,
diagnostic summary accuracy, and compiler self-heal pass rate.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from pinbridge.llm_adapter import PROVIDER_REGISTRY, LlmClient, summarize_audit_with_llm
from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.pcb_checker import check_pcb
from pinbridge.sch_checker import _format_report as format_sch_report, check_schematic
import run_cases


def benchmark_provider(provider: str, work_dir: Path, live_cli: bool = False) -> dict:
    client = LlmClient(provider=provider)
    if not client.is_configured():
        return {
            "provider": provider,
            "model": client.model,
            "status": "SKIPPED (missing API key)",
        }

    t0 = time.perf_counter()
    c1 = run_cases.run_case1(work_dir / provider)
    c2 = run_cases.run_case2(work_dir / provider, live_cli=live_cli)
    c3 = run_cases.run_case3(work_dir / provider, llm_provider=provider)

    # Measure LLM hardware-software review synthesis on Case 2
    b2 = parse_eprj3(ROOT / "examples" / "case2_fault_self_heal")
    sr2 = check_schematic(b2)
    pr2 = check_pcb(b2)
    llm_resp = summarize_audit_with_llm(
        client,
        b2.project.name,
        format_sch_report(sr2),
        pr2.format_text(),
    )

    elapsed_s = round(time.perf_counter() - t0, 2)
    return {
        "provider": provider,
        "model": llm_resp.model,
        "status": "PASS" if (c1["passed"] and c2["passed"] and c3["passed"]) else "FAIL",
        "case1_pass": c1["passed"],
        "case2_pass": c2["passed"],
        "case3_pass": c3["passed"],
        "llm_latency_ms": llm_resp.latency_ms,
        "llm_tokens": llm_resp.total_tokens,
        "total_elapsed_s": elapsed_s,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark PinBridge-EDA across LLM providers.")
    parser.add_argument(
        "--providers",
        default="auto",
        help="Comma-separated provider names (or 'auto' to run mock + all configured env keys).",
    )
    parser.add_argument("--live-cli", action="store_true")
    parser.add_argument("--json-out", help="Optional path to write JSON benchmark log.")
    args = parser.parse_args()

    if args.providers == "auto":
        selected = ["mock"]
        for name in PROVIDER_REGISTRY:
            if name in ("mock", "ollama", "custom"):
                continue
            if LlmClient(name).is_configured():
                selected.append(name)
    else:
        selected = [p.strip() for p in args.providers.split(",") if p.strip()]

    work_dir = ROOT / "build" / "benchmarks"
    work_dir.mkdir(parents=True, exist_ok=True)
    rows = [benchmark_provider(p, work_dir, live_cli=args.live_cli) for p in selected]

    print(json.dumps(rows, indent=2, ensure_ascii=False))
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
