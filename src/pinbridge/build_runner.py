"""Build runner, diagnostic parser, and compiler self-healing engine for PinBridge-EDA.

Orchestrates CMake, Ninja, arm-none-eabi-gcc, and Cppcheck across native Linux/WSL
and Windows environments. Parses compiler/linker/static analysis diagnostics and
executes an iterative self-healing loop until 0 Errors.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

# Regular expressions for GCC / Clang / Cppcheck diagnostics
GCC_DIAGNOSTIC_RE = re.compile(
    r"^([A-Za-z]:[^\n:]+|[^:\n]+):(\d+):(?:(\d+):)?\s*(fatal error|error|warning|note):\s*(.+)$",
    re.MULTILINE,
)

LINKER_UNDEFINED_RE = re.compile(
    r"^([A-Za-z]:[^\n:]+|[^:\n]+):(?:\(\.text\+0x[0-9a-fA-F]+\))?:\s*undefined reference to ['‘]([^'’]+)['’]",
    re.MULTILINE,
)

CPPCHECK_DIAGNOSTIC_RE = re.compile(
    r"^([A-Za-z]:[^\n:]+|[^:\n]+):(\d+):(?:(\d+):)?\s*(error|warning|style|performance|portability|information):\s*(.+)$",
    re.MULTILINE,
)

HEADER_SUGGESTION_RE = re.compile(
    r"did you forget to '#include <([^>]+)>'\?",
    re.IGNORECASE,
)

TYPO_SUGGESTION_RE = re.compile(
    r"['‘]([^'’]+)['’]\s*undeclared(?:\s*\(first use in this function\))?;\s*did you mean\s*['‘]([^'’]+)['’]\?",
    re.IGNORECASE,
)


def to_wsl_path(path: str | Path) -> Path:
    r"""Convert Windows path (D:\...) to WSL path (/mnt/d/...) if running in WSL."""
    p_str = str(path).replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", p_str)
    if m:
        drive = m.group(1).lower()
        rest = m.group(2)
        return Path(f"/mnt/{drive}/{rest}")
    return Path(path)


def to_win_path(path: str | Path) -> str:
    """Convert POSIX/WSL path (/mnt/d/...) to Windows path (D:\\...) if applicable."""
    p_str = str(path).replace("\\", "/")
    m = re.match(r"^/mnt/([A-Za-z])/(.*)$", p_str)
    if m:
        drive = m.group(1).upper()
        rest = m.group(2).replace("/", "\\")
        return f"{drive}:\\{rest}"
    return str(path).replace("/", "\\")


@dataclass
class BuildDiagnostic:
    file: str
    line: int
    column: int
    severity: str  # "error" | "fatal error" | "warning" | "note" | "style"
    message: str
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BuildResult:
    phase: str  # "configure" | "build" | "static_analysis"
    success: bool
    return_code: int
    stdout: str
    stderr: str
    diagnostics: list[BuildDiagnostic] = field(default_factory=list)
    artifacts: dict[str, str] = field(default_factory=dict)
    summary: str = ""

    @property
    def error_count(self) -> int:
        return sum(1 for d in self.diagnostics if "error" in d.severity.lower())

    @property
    def warning_count(self) -> int:
        return sum(1 for d in self.diagnostics if "warning" in d.severity.lower())

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["error_count"] = self.error_count
        data["warning_count"] = self.warning_count
        return data


class ToolchainDetector:
    """Detects CMake, Ninja, GCC, and Cppcheck across WSL and Windows."""

    @classmethod
    def is_wsl(cls) -> bool:
        if platform.system() != "Linux":
            return False
        return "microsoft" in platform.uname().release.lower() or os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop")

    @classmethod
    def find_cmake(cls) -> str:
        # Check standard Linux path
        res = shutil.which("cmake")
        if res:
            return res
        # Check Windows paths
        win_candidates = [
            "/mnt/d/ST/STM32CubeCLT/STM32CubeCLT_1.20.0/CMake/bin/cmake.exe",
            "/mnt/d/ToolChain/mingw64/bin/cmake.exe",
            "cmake.exe",
        ]
        for c in win_candidates:
            if shutil.which(c) or os.path.isfile(c):
                return c
        return "cmake"

    @classmethod
    def find_ninja(cls) -> str:
        res = shutil.which("ninja")
        if res:
            return res
        win_candidates = [
            "/mnt/d/ST/STM32CubeCLT/STM32CubeCLT_1.20.0/Ninja/bin/ninja.exe",
            "/mnt/d/ToolChain/mingw64/bin/ninja.exe",
            "ninja.exe",
        ]
        for c in win_candidates:
            if shutil.which(c) or os.path.isfile(c):
                return c
        return "ninja"

    @classmethod
    def find_arm_gcc(cls) -> str:
        res = shutil.which("arm-none-eabi-gcc")
        if res:
            return res
        win_candidates = [
            "/mnt/d/ST/STM32CubeCLT/STM32CubeCLT_1.20.0/GNU-tools-for-STM32/bin/arm-none-eabi-gcc.exe",
            "/mnt/d/ToolChain/arm-gnu-toolchain-13.3.rel1-mingw-w64-i686-arm-none-eabi/bin/arm-none-eabi-gcc.exe",
            "arm-none-eabi-gcc.exe",
        ]
        for c in win_candidates:
            if shutil.which(c) or os.path.isfile(c):
                return c
        return "arm-none-eabi-gcc"

    @classmethod
    def find_cppcheck(cls) -> str:
        res = shutil.which("cppcheck")
        if res:
            return res
        win_candidates = [
            "/mnt/d/ToolChain/mingw64/bin/cppcheck.exe",
            "cppcheck.exe",
        ]
        for c in win_candidates:
            if shutil.which(c) or os.path.isfile(c):
                return c
        return "cppcheck"


class BuildRunner:
    """Executes firmware builds and static analysis."""

    def __init__(self, use_windows_cmd: bool | None = None) -> None:
        self.is_wsl = ToolchainDetector.is_wsl()
        # Default to using Windows cmd.exe if running in WSL with Windows arm-none-eabi-gcc
        if use_windows_cmd is None:
            self.use_windows_cmd = self.is_wsl
        else:
            self.use_windows_cmd = use_windows_cmd

    def _run_shell(self, cmd: str, cwd: Path | None = None) -> tuple[int, str, str]:
        """Execute a shell command either via cmd.exe /c (in WSL) or bash/sh."""
        if self.use_windows_cmd and self.is_wsl:
            win_cwd = to_win_path(cwd) if cwd else ""
            prefix = f"cd /d {win_cwd} && " if win_cwd else ""
            full_cmd = f"cmd.exe /c \"{prefix}{cmd}\""
            logger.debug("Executing Windows CMD: %s", full_cmd)
            proc = subprocess.run(
                full_cmd,
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        else:
            logger.debug("Executing Shell: %s in cwd=%s", cmd, cwd)
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        return proc.returncode, proc.stdout, proc.stderr

    def parse_diagnostics(self, output: str) -> list[BuildDiagnostic]:
        """Parse compiler, linker, and cppcheck diagnostics from combined stdout/stderr."""
        diagnostics: list[BuildDiagnostic] = []

        # 1. GCC / Clang errors and warnings
        for m in GCC_DIAGNOSTIC_RE.finditer(output):
            raw_file = m.group(1).strip()
            line = int(m.group(2))
            col = int(m.group(3)) if m.group(3) else 0
            sev = m.group(4).strip().lower()
            msg = m.group(5).strip()
            norm_file = str(to_wsl_path(raw_file)) if self.is_wsl else raw_file
            diagnostics.append(
                BuildDiagnostic(
                    file=norm_file,
                    line=line,
                    column=col,
                    severity=sev,
                    message=msg,
                    raw_text=m.group(0),
                )
            )

        # 2. Linker undefined reference errors
        for m in LINKER_UNDEFINED_RE.finditer(output):
            raw_file = m.group(1).strip()
            sym = m.group(2).strip()
            norm_file = str(to_wsl_path(raw_file)) if self.is_wsl else raw_file
            diagnostics.append(
                BuildDiagnostic(
                    file=norm_file,
                    line=0,
                    column=0,
                    severity="error",
                    message=f"Undefined reference to '{sym}'",
                    raw_text=m.group(0),
                )
            )

        # 3. Cppcheck diagnostics
        for m in CPPCHECK_DIAGNOSTIC_RE.finditer(output):
            raw_file = m.group(1).strip()
            line = int(m.group(2))
            col = int(m.group(3)) if m.group(3) else 0
            sev = m.group(4).strip().lower()
            msg = m.group(5).strip()
            norm_file = str(to_wsl_path(raw_file)) if self.is_wsl else raw_file
            diagnostics.append(
                BuildDiagnostic(
                    file=norm_file,
                    line=line,
                    column=col,
                    severity=sev,
                    message=msg,
                    raw_text=m.group(0),
                )
            )

        return diagnostics

    def _resolve_dir(self, path: str | Path) -> Path:
        if self.is_wsl:
            return to_wsl_path(path).resolve()
        return Path(path).resolve()

    def configure(
        self,
        project_dir: str | Path,
        build_dir: str | Path | None = None,
        build_type: str = "Release",
    ) -> BuildResult:
        """Run CMake configuration step."""
        p_dir = self._resolve_dir(project_dir)
        b_dir = self._resolve_dir(build_dir) if build_dir else p_dir / "build"
        b_dir.mkdir(parents=True, exist_ok=True)

        if self.use_windows_cmd:
            cmd = f"cmake -G Ninja -B {to_win_path(b_dir)} -S {to_win_path(p_dir)} -DCMAKE_BUILD_TYPE={build_type}"
        else:
            cmd = f"cmake -G Ninja -B {b_dir} -S {p_dir} -DCMAKE_BUILD_TYPE={build_type}"

        ret, stdout, stderr = self._run_shell(cmd, cwd=p_dir)
        combined = stdout + "\n" + stderr
        diags = self.parse_diagnostics(combined)
        success = ret == 0

        summary = f"CMake configure {'SUCCEEDED' if success else 'FAILED'} (code={ret})"
        return BuildResult(
            phase="configure",
            success=success,
            return_code=ret,
            stdout=stdout,
            stderr=stderr,
            diagnostics=diags,
            summary=summary,
        )

    def build(self, project_dir: str | Path, build_dir: str | Path | None = None) -> BuildResult:
        """Run Ninja build step."""
        p_dir = self._resolve_dir(project_dir)
        b_dir = self._resolve_dir(build_dir) if build_dir else p_dir / "build"

        if self.use_windows_cmd:
            cmd = f"ninja -C {to_win_path(b_dir)}"
        else:
            cmd = f"ninja -C {b_dir}"

        ret, stdout, stderr = self._run_shell(cmd, cwd=b_dir)
        combined = stdout + "\n" + stderr
        diags = self.parse_diagnostics(combined)
        success = ret == 0

        # Scan for output artifacts (.elf, .hex, .bin, .map)
        artifacts: dict[str, str] = {}
        for ext in (".elf", ".hex", ".bin", ".map"):
            for f in b_dir.glob(f"*{ext}"):
                artifacts[ext.lstrip(".")] = str(f)

        summary = f"Ninja build {'SUCCEEDED' if success else 'FAILED'} (code={ret}, {len(artifacts)} artifacts)"
        return BuildResult(
            phase="build",
            success=success,
            return_code=ret,
            stdout=stdout,
            stderr=stderr,
            diagnostics=diags,
            artifacts=artifacts,
            summary=summary,
        )

    def analyze(self, project_dir: str | Path) -> BuildResult:
        """Run Cppcheck static analysis."""
        p_dir = self._resolve_dir(project_dir)
        cppcheck_exe = ToolchainDetector.find_cppcheck()

        # Suppress non-critical library warnings and check Core/Src
        suppressions = [
            "--suppress=unusedFunction",
            "--suppress=missingIncludeSystem",
            "--suppress=constParameterPointer",
            "--suppress=staticFunction",
            "--enable=all",
            "--inconclusive",
            "--error-exitcode=1",
            "-ICore/Inc",
            "-IDrivers/CMSIS",
        ]
        suppress_args = " ".join(suppressions)

        if self.use_windows_cmd:
            cmd = f"cppcheck {suppress_args} Core/Src"
        else:
            cmd = f"{cppcheck_exe} {suppress_args} Core/Src"

        ret, stdout, stderr = self._run_shell(cmd, cwd=p_dir)
        combined = stdout + "\n" + stderr
        diags = self.parse_diagnostics(combined)
        # Inconclusive/style warnings don't fail the build unless severity == error
        has_errors = any("error" in d.severity.lower() for d in diags)
        success = ret == 0 and not has_errors

        summary = f"Cppcheck analysis {'PASSED' if success else 'FAILED'} ({len(diags)} findings)"
        return BuildResult(
            phase="static_analysis",
            success=success,
            return_code=ret,
            stdout=stdout,
            stderr=stderr,
            diagnostics=diags,
            summary=summary,
        )

    def full_build_and_check(
        self, project_dir: str | Path, build_dir: str | Path | None = None
    ) -> list[BuildResult]:
        """Execute complete pipeline: Configure -> Build -> Static Analysis."""
        results: list[BuildResult] = []

        # 1. Configure
        cfg_res = self.configure(project_dir, build_dir)
        results.append(cfg_res)
        if not cfg_res.success:
            return results

        # 2. Build
        bld_res = self.build(project_dir, build_dir)
        results.append(bld_res)
        if not bld_res.success:
            return results

        # 3. Static Analysis
        chk_res = self.analyze(project_dir)
        results.append(chk_res)
        return results


class CompilerSelfHealer:
    """Automated repair loop for C compiler and static analysis errors."""

    def __init__(self, runner: BuildRunner | None = None) -> None:
        self.runner = runner or BuildRunner()

    def _apply_rule_based_fix(
        self, project_dir: Path, diag: BuildDiagnostic, file_content: str
    ) -> tuple[bool, str, str]:
        """Attempt rule-based heuristic repair for common embedded C errors."""
        desc = ""
        msg = diag.message
        lines = file_content.splitlines(keepends=True)

        # 1. Missing standard header suggested by GCC
        match_hdr = HEADER_SUGGESTION_RE.search(msg)
        if match_hdr:
            hdr = match_hdr.group(1).strip()
            include_line = f"#include <{hdr}>\n"
            if include_line not in file_content:
                # Insert at top or after first include
                new_lines = [include_line] + lines
                return True, "".join(new_lines), f"Injected `#include <{hdr}>`"

        # 2. Typo in identifier or macro (e.g., 'RCC_CR_CSSON' vs 'RCC_CR_HSEON')
        match_typo = TYPO_SUGGESTION_RE.search(msg)
        if match_typo:
            wrong_name = match_typo.group(1).strip()
            suggested_name = match_typo.group(2).strip()
            if wrong_name in file_content:
                new_text = file_content.replace(wrong_name, suggested_name)
                return (
                    True,
                    new_text,
                    f"Replaced typo `{wrong_name}` with suggested `{suggested_name}`",
                )

        # 3. Missing basic types (uint32_t, size_t, bool, NULL)
        if "unknown type name 'uint" in msg or "unknown type name 'int" in msg:
            if "#include <stdint.h>" not in file_content:
                return True, "#include <stdint.h>\n" + file_content, "Injected `#include <stdint.h>`"
        if "unknown type name 'bool'" in msg or "'bool' undeclared" in msg:
            if "#include <stdbool.h>" not in file_content:
                return True, "#include <stdbool.h>\n" + file_content, "Injected `#include <stdbool.h>`"
        if "'NULL' undeclared" in msg:
            if "#include <stddef.h>" not in file_content:
                return True, "#include <stddef.h>\n" + file_content, "Injected `#include <stddef.h>`"

        # 4. Missing function prototype (implicit declaration)
        implicit_match = re.search(r"implicit declaration of function ['‘]([^'’]+)['’]", msg)
        if implicit_match:
            fn_name = implicit_match.group(1).strip()
            proto = f"void {fn_name}(void);\n"
            if proto not in file_content:
                # Add prototype in header or file top
                return True, proto + file_content, f"Injected prototype `void {fn_name}(void);`"

        # 5. Linker undefined reference
        undef_match = re.search(r"Undefined reference to ['‘]([^'’]+)['’]", msg)
        if undef_match:
            sym_name = undef_match.group(1).strip()
            stub = f"\n/* Auto-healed linker stub */\n__attribute__((weak)) void {sym_name}(void) {{}}\n"
            return True, file_content + stub, f"Injected weak stub for `{sym_name}`"

        return False, file_content, ""

    def heal_and_build(
        self,
        project_dir: str | Path,
        build_dir: str | Path | None = None,
        max_iterations: int = 5,
        llm_repair_callback: Callable[[Path, int, str, str], str | None] | None = None,
    ) -> tuple[bool, list[str], list[BuildResult]]:
        """Run iterative build -> parse errors -> repair -> retry loop until 0 Errors."""
        p_dir = self.runner._resolve_dir(project_dir)
        repairs_applied: list[str] = []
        all_results: list[BuildResult] = []

        for iteration in range(1, max_iterations + 1):
            logger.info("Starting self-healing iteration %d/%d", iteration, max_iterations)

            # Step 1: Configure
            cfg = self.runner.configure(p_dir, build_dir)
            all_results.append(cfg)
            if not cfg.success:
                logger.warning("Configure failed on iteration %d", iteration)
                return False, repairs_applied, all_results

            # Step 2: Build
            bld = self.runner.build(p_dir, build_dir)
            all_results.append(bld)

            # If build succeeded, also run static analysis
            if bld.success:
                chk = self.runner.analyze(p_dir)
                all_results.append(chk)
                if chk.success:
                    logger.info("Build & Static Analysis passed cleanly with 0 Errors!")
                    return True, repairs_applied, all_results
                else:
                    # Treat static analysis errors as targets for healing
                    active_errors = [d for d in chk.diagnostics if "error" in d.severity.lower()]
            else:
                active_errors = [d for d in bld.diagnostics if "error" in d.severity.lower()]

            if not active_errors:
                # Succeeded or no actionable errors found
                return bld.success, repairs_applied, all_results

            logger.info("Found %d compilation error(s) to heal", len(active_errors))
            repaired_in_this_pass = False

            for diag in active_errors:
                target_file = Path(diag.file)
                if not target_file.is_absolute():
                    target_file = p_dir / target_file

                if not target_file.exists():
                    # Attempt matching relative filename in project
                    matched = list(p_dir.glob(f"**/{target_file.name}"))
                    if matched:
                        target_file = matched[0]
                    else:
                        continue

                file_content = target_file.read_text(encoding="utf-8", errors="replace")

                # Try rule-based fix first
                fixed, new_content, desc = self._apply_rule_based_fix(p_dir, diag, file_content)

                # Fallback to LLM repair callback if available
                if not fixed and llm_repair_callback:
                    llm_fixed_content = llm_repair_callback(
                        target_file, diag.line, diag.message, file_content
                    )
                    if llm_fixed_content and llm_fixed_content != file_content:
                        fixed = True
                        new_content = llm_fixed_content
                        desc = f"LLM patched error at line {diag.line}: {diag.message}"

                if fixed:
                    target_file.write_text(new_content, encoding="utf-8")
                    action_summary = f"[Iter {iteration}] {target_file.name}:{diag.line} -> {desc}"
                    repairs_applied.append(action_summary)
                    logger.info("Applied repair: %s", action_summary)
                    repaired_in_this_pass = True
                    break  # Recompile after applying repair

            if not repaired_in_this_pass:
                logger.warning("No automated repair rule or LLM patch could be applied. Stopping.")
                break

        final_success = all_results[-1].success if all_results else False
        return final_success, repairs_applied, all_results
