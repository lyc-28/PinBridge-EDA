"""Wrapper around the JLCEDA Pro / EasyEDA Pro desktop CLI (`lceda-pro` / `easyeda-pro`).

Supports:
- Cross-platform & WSL executable discovery (`lceda-pro`, `lceda-pro.exe`, `easyeda-pro`)
- Session lifecycle management (`open`, `session list`, `session close --destroy`)
  while strictly preserving `origin == "user"` GUI sessions
- Asynchronous Source API invocation (`invoke --code-file`) with proper
  `SCH_SourceDocument.waitForPersistReady` / `SCH_Document.waitForAllDocsConsistent`
  wait barriers
- PCB primitive selection (`PCB_SelectControl.doSelectPrimitives`) for Stage 3 linking
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterator


class LcedaCliError(RuntimeError):
    """Raised when an `lceda-pro` CLI command or invoked operation fails."""

    def __init__(self, message: str, code: str = "CLI_ERROR", raw: Any = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.raw = raw


@dataclass
class CliResult:
    ok: bool
    value: Any = None
    logs: list[Any] = field(default_factory=list)
    duration_ms: int = 0
    error_code: str = ""
    error_message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def require_ok(self, context: str = "") -> Any:
        if not self.ok:
            prefix = f"{context}: " if context else ""
            raise LcedaCliError(
                f"{prefix}{self.error_message or 'Unknown CLI failure'}",
                code=self.error_code or "CLI_ERROR",
                raw=self.raw,
            )
        return self.value


def _is_wsl() -> bool:
    if sys.platform != "linux":
        return False
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False


def find_lceda_executable(explicit_path: str | Path | None = None) -> Path:
    """Locate `lceda-pro` or `easyeda-pro` desktop executable."""
    candidates: list[Path] = []

    if explicit_path:
        candidates.append(Path(explicit_path))

    env_path = os.environ.get("PINBRIDGE_LCEDA_CLI") or os.environ.get("LCEDA_PRO_CLI")
    if env_path:
        candidates.append(Path(env_path))

    for cmd in ("lceda-pro", "lceda-pro.exe", "easyeda-pro", "easyeda-pro.exe"):
        found = shutil.which(cmd)
        if found:
            candidates.append(Path(found))

    if _is_wsl():
        candidates.extend(
            [
                Path("/mnt/d/Lceda-pro/lceda-pro/lceda-pro.exe"),
                Path("/mnt/d/lceda-pro/lceda-pro.exe"),
                Path("/mnt/c/Program Files/lceda-pro/lceda-pro.exe"),
                Path("/mnt/c/Program Files/easyeda-pro/easyeda-pro.exe"),
                Path("/mnt/d/Program Files/lceda-pro/lceda-pro.exe"),
            ]
        )
    elif sys.platform == "win32":
        candidates.extend(
            [
                Path("D:/Lceda-pro/lceda-pro/lceda-pro.exe"),
                Path("C:/Program Files/lceda-pro/lceda-pro.exe"),
                Path("C:/Program Files/easyeda-pro/easyeda-pro.exe"),
            ]
        )
    else:
        candidates.extend(
            [
                Path("/opt/lceda-pro/lceda-pro"),
                Path("/opt/easyeda-pro/easyeda-pro"),
                Path.home() / ".local/bin/lceda-pro",
            ]
        )

    for cand in candidates:
        if cand.is_file():
            return cand

    raise FileNotFoundError(
        "Cannot find lceda-pro / easyeda-pro CLI executable. "
        "Set PINBRIDGE_LCEDA_CLI or pass executable_path explicitly."
    )


def _to_cli_path(path: str | Path, is_windows_exe: bool) -> str:
    """Convert a local path into a path string understood by the CLI binary.

    Note: JLCEDA Pro V4.1.126 on Windows compares folder-project paths against
    `APP_PROJECT_DIR` entries using native Windows backslashes (`D:\\...`).
    """
    p = Path(path).resolve()
    if is_windows_exe and _is_wsl():
        res = subprocess.run(
            ["wslpath", "-w", str(p)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    if is_windows_exe and sys.platform == "win32":
        return str(p)
    return str(p).replace("\\", "/")


def _parse_json_envelope(stdout: str, stderr: str, returncode: int) -> CliResult:
    text = (stdout or "").strip()
    parsed: dict[str, Any] | None = None
    if text:
        # Take the last valid JSON object line in stdout
        for line in reversed(text.splitlines()):
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        parsed = obj
                        break
                except json.JSONDecodeError:
                    continue
        if parsed is None:
            try:
                obj = json.loads(text)
                if isinstance(obj, dict):
                    parsed = obj
            except json.JSONDecodeError:
                parsed = None

    if parsed is None:
        msg = (stderr or stdout or f"CLI exited with code {returncode}").strip()
        return CliResult(
            ok=False,
            error_code="INVALID_CLI_OUTPUT",
            error_message=msg,
            raw={"stdout": stdout, "stderr": stderr, "returncode": returncode},
        )

    ok = bool(parsed.get("ok", False))
    err = parsed.get("error") or {}
    return CliResult(
        ok=ok,
        value=parsed.get("value"),
        logs=list(parsed.get("logs") or []),
        duration_ms=int(parsed.get("durationMs") or 0),
        error_code=str(err.get("code") or ("" if ok else "CLI_ERROR")),
        error_message=str(err.get("message") or ""),
        raw=parsed,
    )


class LcedaCli:
    """High-level wrapper for JLCEDA Pro / EasyEDA Pro CLI commands."""

    def __init__(self, executable_path: str | Path | None = None, default_timeout_s: int = 90) -> None:
        self.executable = find_lceda_executable(executable_path)
        self.is_windows_exe = self.executable.suffix.lower() == ".exe"
        self.default_timeout_s = default_timeout_s

    def run_raw(
        self,
        args: list[str],
        *,
        stdin_text: str | None = None,
        timeout_s: int | None = None,
        expect_json: bool = True,
    ) -> CliResult:
        cmd = [str(self.executable), *args]
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s or self.default_timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return CliResult(
                ok=False,
                error_code="SUBPROCESS_TIMEOUT",
                error_message=f"Command timed out after {exc.timeout}s: {' '.join(args)}",
            )

        if not expect_json:
            return CliResult(
                ok=proc.returncode == 0,
                value=proc.stdout.strip(),
                error_code="" if proc.returncode == 0 else "NONZERO_EXIT",
                error_message=proc.stderr.strip(),
            )
        return _parse_json_envelope(proc.stdout, proc.stderr, proc.returncode)

    def to_cli_path(self, path: str | Path) -> str:
        return _to_cli_path(path, self.is_windows_exe)

    # ------------------------------------------------------------------ #
    # Environment & Session Management
    # ------------------------------------------------------------------ #

    def doctor(self) -> CliResult:
        return self.run_raw(["doctor"])

    def mode_query(self) -> CliResult:
        return self.run_raw(["mode", "query"])

    def session_list(self) -> list[dict[str, Any]]:
        res = self.run_raw(["session", "list"])
        val = res.require_ok("session list")
        return list(val) if isinstance(val, list) else []

    def _resolve_eprj3_file(self, eprj3_path: str | Path) -> Path:
        raw = str(eprj3_path)
        if _is_wsl():
            norm = raw.replace("\\", "/")
            if len(norm) >= 3 and norm[1] == ":" and norm[2] == "/" and norm[0].isalpha():
                raw = f"/mnt/{norm[0].lower()}/{norm[3:]}"
        target = Path(raw)
        if target.is_dir():
            direct = target / f"{target.name}.eprj3"
            if direct.is_file():
                return direct
            matches = sorted(target.glob("*.eprj3"))
            if matches:
                return matches[0]
        return target

    def find_alive_user_session(self, eprj3_path: str | Path) -> str | None:
        """Return sessionId if the project is already open in a visible user GUI session."""
        target = self._resolve_eprj3_file(eprj3_path)
        expected_names = {target.stem}
        if target.is_file():
            try:
                meta = json.loads(target.read_text(encoding="utf-8"))
                if meta.get("name"):
                    expected_names.add(str(meta["name"]))
            except Exception:
                pass
        expected_parent = self.to_cli_path(target.parent.parent).rstrip("\\/").lower()

        try:
            sessions = self.session_list()
        except Exception:
            return None

        for sess in sessions:
            if sess.get("status") != "alive" or sess.get("headless", False):
                continue
            sid = str(sess.get("sessionId") or "")
            if not sid:
                continue
            title = str(sess.get("title") or "")
            # Check live project info on this GUI session
            try:
                info = self.invoke(
                    sid,
                    code="return await eda.dmt_Project.getCurrentProjectInfo().catch(() => null);",
                    timeout_ms=10000,
                )
            except Exception:
                info = None
            if isinstance(info, dict):
                fname = str(info.get("friendlyName") or "")
                team = str(info.get("teamUuid") or "").rstrip("\\/").lower()
                if fname in expected_names and (not team or team == expected_parent):
                    return sid
            elif any(n and n in title for n in expected_names):
                return sid
        return None

    def open_project(self, eprj3_path: str | Path, *, headless: bool = True) -> dict[str, Any]:
        target = self._resolve_eprj3_file(eprj3_path)
        cli_path = self.to_cli_path(target)
        args = ["open", "--path", cli_path]
        if headless:
            args.extend(["--headless", "true"])
        res = self.run_raw(args, timeout_s=120)
        val = res.require_ok(f"open {cli_path}")
        if not isinstance(val, dict) or not val.get("sessionId"):
            raise LcedaCliError("open did not return a valid sessionId", raw=res.raw)
        return val

    def session_close(self, session_id: str, *, destroy: bool = True) -> CliResult:
        args = ["session", "close", "--session", session_id]
        if destroy:
            args.append("--destroy")
        return self.run_raw(args)

    @contextmanager
    def session(
        self,
        eprj3_path: str | Path,
        *,
        headless: bool = True,
        reuse_user_session: bool = True,
    ) -> Iterator[str]:
        """Attach to an active GUI session if open, or open a CLI session and destroy on exit."""
        if reuse_user_session:
            user_sid = self.find_alive_user_session(eprj3_path)
            if user_sid:
                yield user_sid
                return

        opened = self.open_project(eprj3_path, headless=headless)
        session_id = str(opened["sessionId"])
        try:
            yield session_id
        finally:
            try:
                self.session_close(session_id, destroy=True)
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    # Code Invocation & Doc / Format Validation
    # ------------------------------------------------------------------ #

    def invoke(
        self,
        session_id: str,
        *,
        code: str | None = None,
        code_file: str | Path | None = None,
        args: dict[str, Any] | None = None,
        timeout_ms: int = 60000,
    ) -> Any:
        if code is None and code_file is None:
            raise ValueError("Either `code` or `code_file` must be provided")

        cli_args = [
            "invoke",
            "--session",
            session_id,
            "--timeout",
            str(timeout_ms),
        ]
        if args is not None:
            cli_args.extend(["--args", json.dumps(args, ensure_ascii=False)])

        proc_timeout = max(self.default_timeout_s, int(timeout_ms / 1000) + 30)

        if code_file is not None:
            cli_args.extend(["--code-file", self.to_cli_path(code_file)])
            res = self.run_raw(cli_args, timeout_s=proc_timeout)
            return res.require_ok("invoke")

        # Write snippet to a temporary file when large or running from WSL->Windows
        assert code is not None
        if len(code) < 4000 and "\n" not in code:
            cli_args.extend(["--code", code])
            res = self.run_raw(cli_args, timeout_s=proc_timeout)
            return res.require_ok("invoke")

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as tf:
            tf.write(code)
            tmp_path = Path(tf.name)
        try:
            cli_args.extend(["--code-file", self.to_cli_path(tmp_path)])
            res = self.run_raw(cli_args, timeout_s=proc_timeout)
            return res.require_ok("invoke")
        finally:
            tmp_path.unlink(missing_ok=True)

    def doc_api(
        self,
        *,
        class_name: str | None = None,
        method_name: str | None = None,
        search: str | None = None,
    ) -> CliResult:
        args = ["doc", "api"]
        if search:
            args.extend(["--search", search])
        else:
            if class_name:
                args.extend(["--class-name", class_name])
            if method_name:
                args.extend(["--method-name", method_name])
        return self.run_raw(args)

    def doc_format(self, *, class_name: str | None = None, search: str | None = None) -> CliResult:
        args = ["doc", "format"]
        if search:
            args.extend(["--search", search])
        elif class_name:
            args.extend(["--class-name", class_name])
        return self.run_raw(args)

    def format_validate(self, file_path: str | Path, *, lenient: bool = False) -> CliResult:
        args = ["format", "validate", "--file", self.to_cli_path(file_path)]
        if lenient:
            args.append("--lenient")
        return self.run_raw(args)

    # ------------------------------------------------------------------ #
    # High-level Schematic Source & PCB Selection Operations
    # ------------------------------------------------------------------ #

    def get_project_schematics(self, session_id: str) -> dict[str, Any]:
        """Return `{ projectId, schematics: [{ uuid, name, pages: [{ uuid, name }] }] }`."""
        code = """
const sleep = ms => new Promise(r => setTimeout(r, ms));
let proj = null;
for (let i = 0; i < 40; i++) {
  proj = await eda.dmt_Project.getCurrentProjectInfo().catch(() => null);
  if (proj && proj.uuid) break;
  await sleep(500);
}
if (!proj || !proj.uuid) throw new Error('NO_CURRENT_PROJECT');
await eda.dmt_Project.waitForReady(proj.uuid, 30000);
const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
return {
  projectId: proj.uuid,
  projectName: proj.name,
  schematics: (schematics || []).map(s => ({
    uuid: s.uuid,
    name: s.name,
    pages: (s.page || []).map(p => ({ uuid: p.uuid, name: p.name }))
  }))
};
"""
        return dict(self.invoke(session_id, code=code))

    def update_net_labels(
        self,
        session_id: str,
        updates: list[dict[str, Any]],
        *,
        wait_persist: bool = True,
        persist_timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        """Update schematic net labels in-situ via `SCH_SourcePrimitiveAttribute.updateNetLabel`.

        Each item in `updates` should provide:
          - `primitiveId`: str (the ATTR id in `.esch2`)
          - `net`: str (new net name)
          - optional `schematicName`, `pageName` (falls back to first schematic/page if omitted)
          - optional `x`, `y`, `rotation`
        """
        code = """
const { updates, waitPersist, persistTimeoutMs } = __CLI__.args;
const sleep = ms => new Promise(r => setTimeout(r, ms));
let proj = null;
for (let i = 0; i < 40; i++) {
  proj = await eda.dmt_Project.getCurrentProjectInfo().catch(() => null);
  if (proj && proj.uuid) break;
  await sleep(500);
}
if (!proj || !proj.uuid) throw new Error('NO_CURRENT_PROJECT');
await eda.dmt_Project.waitForReady(proj.uuid, 30000);
const projectId = proj.uuid;
const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
if (!schematics || schematics.length === 0) throw new Error('NO_SCHEMATICS');

const defaultSch = schematics[0].name;
const defaultPage = (schematics[0].page && schematics[0].page[0]) ? schematics[0].page[0].name : '';

const results = [];
for (const u of updates) {
  const opts = {
    projectId,
    schematicName: u.schematicName || defaultSch,
    pageName: u.pageName || defaultPage,
    primitiveId: String(u.primitiveId),
    net: String(u.net)
  };
  if (typeof u.x === 'number') opts.x = u.x;
  if (typeof u.y === 'number') opts.y = u.y;
  if (typeof u.rotation === 'number') opts.rotation = u.rotation;

  const res = await eda.sch_SourcePrimitiveAttribute.updateNetLabel(opts);
  if (!res || !res.ok) {
    const code = res && res.error ? res.error.code : 'UNKNOWN';
    const msg = res && res.error ? res.error.message : 'updateNetLabel failed';
    throw new Error(`${code}: ${msg} (primitiveId=${opts.primitiveId})`);
  }
  results.push(res.value);
}

let persistResult = null;
if (waitPersist) {
  const pr = await eda.sch_SourceDocument.waitForPersistReady({
    projectId,
    timeoutMs: persistTimeoutMs || 30000
  });
  if (!pr || !pr.ok) {
    const code = pr && pr.error ? pr.error.code : 'PERSIST_ERROR';
    const msg = pr && pr.error ? pr.error.message : 'waitForPersistReady failed';
    throw new Error(`${code}: ${msg}`);
  }
  persistResult = pr.value;
}

return { projectId, updatedCount: results.length, results, persist: persistResult };
"""
        return dict(
            self.invoke(
                session_id,
                code=code,
                args={
                    "updates": updates,
                    "waitPersist": wait_persist,
                    "persistTimeoutMs": persist_timeout_ms,
                },
                timeout_ms=max(60000, persist_timeout_ms + 15000),
            )
        )

    def pcb_select_primitives(
        self,
        session_id: str,
        primitive_ids: list[str],
        *,
        pcb_uuid: str | None = None,
    ) -> dict[str, Any]:
        """Open the target PCB document and select/highlight primitives by ID."""
        code = """
const { primitiveIds, pcbUuid } = __CLI__.args;
const sleep = ms => new Promise(r => setTimeout(r, ms));
let proj = null;
for (let i = 0; i < 40; i++) {
  proj = await eda.dmt_Project.getCurrentProjectInfo().catch(() => null);
  if (proj && proj.uuid) break;
  await sleep(500);
}
if (!proj || !proj.uuid) throw new Error('NO_CURRENT_PROJECT');
await eda.dmt_Project.waitForReady(proj.uuid, 30000);

const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || pcbs.length === 0) throw new Error('NO_PCBS');
const targetPcb = pcbUuid ? pcbs.find(p => p.uuid === pcbUuid) : pcbs[0];
if (!targetPcb || !targetPcb.uuid) throw new Error('PCB_NOT_FOUND');

let curDoc = await eda.dmt_SelectControl.getCurrentDocumentInfo().catch(() => null);
let tabId = (curDoc && curDoc.uuid === targetPcb.uuid) ? curDoc.tabId : null;
if (!tabId) {
  tabId = await eda.dmt_EditorControl.openDocument(targetPcb.uuid);
  if (!tabId) throw new Error('OPEN_PCB_DOCUMENT_FAILED');
  const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000);
  if (!ready) throw new Error('PCB_DOCUMENT_NOT_READY');
}

await eda.pcb_SelectControl.clearSelected();
const uniqIds = Array.from(new Set((primitiveIds || []).map(String).filter(Boolean)));
if (uniqIds.length === 0) {
  return { pcbUuid: targetPcb.uuid, tabId, requested: 0, ok: true, selectedIds: [] };
}
const ok = await eda.pcb_SelectControl.doSelectPrimitives(uniqIds);
await eda.dmt_EditorControl.zoomToSelectedPrimitives().catch(() => null);
const selectedIds = await eda.pcb_SelectControl.getAllSelectedPrimitives_PrimitiveId().catch(() => []);
return {
  pcbUuid: targetPcb.uuid,
  pcbName: targetPcb.name,
  tabId,
  requested: uniqIds.length,
  ok: Boolean(ok),
  selectedIds: Array.isArray(selectedIds) ? selectedIds : []
};
"""
        return dict(
            self.invoke(
                session_id,
                code=code,
                args={"primitiveIds": primitive_ids, "pcbUuid": pcb_uuid},
                timeout_ms=60000,
            )
        )
