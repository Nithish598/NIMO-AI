# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/agent_browser_client.py — Official Vercel Agent Browser CLI Wrapper,
Hybrid CDP / System-Chrome Session Manager, Shared Lock, Redacted Telemetry,
and 8 GB RAM-Aware Idle Lifecycle Manager for ULTRON.

Architecture guarantees:
  - Executes official `agent-browser` CLI directly (0 LLM tokens per browser step).
  - Prefers direct native `agent-browser-win32-x64.exe` binary on Windows to avoid
    shell/Node shim overhead and ensure clean UTF-8 argument passing.
  - Hybrid mode (per user design):
      1. If live Chrome CDP is active (`core.chrome_cdp_bridge`), attaches via
         `--cdp <port>` + `--pin-tab` without disturbing personal tabs.
      2. Otherwise launches system Google Chrome (`--executable-path`) with a
         dedicated persistent ULTRON profile (`--headed` for interactive tasks,
         headless for background read-only web research) — avoiding redundant
         ~200 MB Chromium downloads and never locking personal Chrome profiles.
  - Single shared `BROWSER_INTERACTION_LOCK` prevents Agent Browser and the
    existing Chrome Visual Fallback from ever fighting over browser control.
  - Smart 5-minute idle cleanup + low-RAM (<700 MB free) idle guard; NEVER
    auto-closes while waiting for user input/authorization or after ULTRON STOP.
  - Automatic secret/OTP/CVV/card redaction across all structured JSONL logs.
"""
from __future__ import annotations

import gc
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    import psutil
except Exception:
    psutil = None  # type: ignore

_ULTRON_ROOT = Path(__file__).resolve().parent.parent
_AUDIT_LOG = _ULTRON_ROOT / "memory" / "browser_agent_audit.jsonl"
_SCREENSHOT_DIR = _ULTRON_ROOT / "memory" / "browser_screenshots"
MAX_SCREENSHOTS = 12

# Commands that can mutate page/tab state (used for zero-stale observation caching)
_MUTATING_CLI_CMDS = frozenset({
    "open", "back", "forward", "reload", "click", "dblclick", "fill", "type",
    "keyboard", "press", "keydown", "keyup", "select", "check", "uncheck",
    "hover", "focus", "scroll", "scrollintoview", "drag", "mouse", "upload",
    "tab", "frame", "eval", "close", "find",
})

# Shared lock across Vercel Agent Browser AND Chrome Agent visual fallback
BROWSER_INTERACTION_LOCK = threading.RLock()

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# Redaction patterns — NEVER leak passwords, OTPs, CVVs, card numbers, cookies, or keys to logs
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(password|passwd|pwd|passcode|pin|cvv|cvc|otp|secret|token|api[_-]?key|cookie|authorization)\s*[:=]\s*['\"]?[^\s'\",;}]+"), r"\1=[REDACTED]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED_CARD]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{12,}\b"), "Bearer [REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_API_KEY]"),
)


def redact_sensitive_text(text: str) -> str:
    """Scrub passwords, OTPs, card numbers, CVVs, cookies, and API keys before logging."""
    s = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    return s


def redact_payload(obj: Any) -> Any:
    """Recursively redact sensitive keys/values from dicts/lists for safe JSONL logging."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(s in kl for s in ("password", "passwd", "pwd", "cvv", "cvc", "otp", "card_number", "secret", "cookie", "token", "api_key")):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_payload(v)
        return out
    if isinstance(obj, list):
        return [redact_payload(x) for x in obj]
    if isinstance(obj, str):
        return redact_sensitive_text(obj)
    return obj


def log_browser_event(event: str, **fields: Any) -> None:
    """Append a structured, secret-scrubbed JSONL entry to `memory/browser_agent_audit.jsonl`."""
    try:
        _AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        # Rotate cleanly if log exceeds 2 MB
        if _AUDIT_LOG.exists() and _AUDIT_LOG.stat().st_size > 2_097_152:
            tail = _AUDIT_LOG.read_text(encoding="utf-8", errors="ignore")[-524_288:]
            _AUDIT_LOG.write_text(tail, encoding="utf-8")
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            **redact_payload(fields),
        }
        with _AUDIT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def find_agent_browser_binary() -> Optional[str]:
    """Locate the native Vercel `agent-browser` binary on Windows/macOS/Linux."""
    env_bin = os.environ.get("ULTRON_AGENT_BROWSER_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        candidates = [
            Path(appdata) / "npm" / "node_modules" / "agent-browser" / "bin" / "agent-browser-win32-x64.exe",
            Path(appdata) / "npm" / "agent-browser.cmd",
            Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "agent-browser" / "bin" / "agent-browser-win32-x64.exe",
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)

    for name in ("agent-browser.exe", "agent-browser.cmd", "agent-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def find_system_chrome_executable() -> Optional[str]:
    """Reuse ULTRON's existing system Chrome discovery without downloading a second Chromium."""
    try:
        from core.chrome_browser_agent import find_chrome_executable
        exe = find_chrome_executable()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass

    if sys.platform == "win32":
        for p in (
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ):
            if p.is_file():
                return str(p)
    return shutil.which("google-chrome") or shutil.which("chromium")


@dataclass
class AgentBrowserResult:
    ok: bool
    command: str
    data: dict[str, Any] = field(default_factory=dict)
    raw_output: str = ""
    error: str = ""
    elapsed_ms: float = 0.0
    exit_code: int = 0
    session: str = ""
    boundary: Optional[dict[str, Any]] = None
    cancelled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "command": self.command,
            "data": self.data,
            "error": self.error,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "exit_code": self.exit_code,
            "session": self.session,
            "boundary": self.boundary,
            "cancelled": self.cancelled,
        }


@dataclass
class SessionRuntime:
    name: str
    headed: bool
    profile_dir: Path
    cdp_port: Optional[int] = None
    active: bool = False
    last_used_mono: float = 0.0
    hold_open_reason: str = ""  # Non-empty -> NEVER auto-close (e.g. WAITING_FOR_USER_INPUT / STOPPED)
    last_url: str = ""
    last_title: str = ""


class AgentBrowserClient:
    """Thread-safe controller for Vercel Agent Browser CLI sessions on Windows 11."""

    SESSION_INTERACTIVE = "ultron_interactive"
    SESSION_RESEARCH = "ultron_research"

    def __init__(
        self,
        *,
        idle_timeout_s: float = 300.0,
        low_ram_mb: float = 700.0,
        default_timeout_s: float = 35.0,
    ) -> None:
        self._lock = BROWSER_INTERACTION_LOCK
        self.idle_timeout_s = float(idle_timeout_s)
        self.low_ram_mb = float(low_ram_mb)
        self.default_timeout_s = float(default_timeout_s)

        self._binary = find_agent_browser_binary()
        self._chrome_exe = find_system_chrome_executable()

        self._sessions: dict[str, SessionRuntime] = {
            self.SESSION_INTERACTIVE: SessionRuntime(
                name=self.SESSION_INTERACTIVE,
                headed=True,
                profile_dir=Path.home() / ".ultron_agent_browser_profile",
            ),
            self.SESSION_RESEARCH: SessionRuntime(
                name=self.SESSION_RESEARCH,
                headed=False,
                profile_dir=Path.home() / ".ultron_agent_browser_research",
            ),
        }

        # Telemetry strictly separating zero-token CLI commands from LLM calls
        self.cli_commands_count: int = 0
        self.cli_failures_count: int = 0
        self.cli_total_ms: float = 0.0
        self.daemon_restarts: int = 0
        self._mutation_seq: int = 0

        self._active_proc: Optional[subprocess.Popen[str]] = None
        self._proc_lock = threading.Lock()
        self._stop_watchdog = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None
        self._start_idle_watchdog()

    # ── Availability & Diagnostics ───────────────────────────────────────────

    @property
    def binary_path(self) -> Optional[str]:
        if not self._binary or not Path(self._binary).is_file():
            self._binary = find_agent_browser_binary()
        return self._binary

    @property
    def chrome_executable(self) -> Optional[str]:
        if not self._chrome_exe or not Path(self._chrome_exe).is_file():
            self._chrome_exe = find_system_chrome_executable()
        return self._chrome_exe

    def is_available(self) -> bool:
        return bool(self.binary_path)

    def get_version(self) -> str:
        bin_p = self.binary_path
        if not bin_p:
            return ""
        try:
            cp = subprocess.run(
                [bin_p, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            return (cp.stdout or cp.stderr or "").strip()
        except Exception:
            return ""

    def detect_live_cdp_port(self) -> Optional[int]:
        """Check whether user's local Chrome already exposes an active CDP port (fail-fast <20ms)."""
        try:
            from core.chrome_cdp_bridge import get_chrome_cdp_bridge
            info = get_chrome_cdp_bridge().probe(force=False)
            if info.get("connected") and info.get("port"):
                return int(info["port"])
        except Exception:
            pass
        return None

    def get_telemetry(self) -> dict[str, Any]:
        avail_mb = None
        ram_pct = None
        if psutil is not None:
            try:
                vm = psutil.virtual_memory()
                avail_mb = round(vm.available / (1024 * 1024), 1)
                ram_pct = round(float(vm.percent), 1)
            except Exception:
                pass
        return {
            "available": self.is_available(),
            "binary": self.binary_path or "",
            "chrome_executable": self.chrome_executable or "",
            "cli_commands_count": self.cli_commands_count,
            "cli_failures_count": self.cli_failures_count,
            "cli_total_ms": round(self.cli_total_ms, 1),
            "cli_llm_tokens": 0,  # CLI steps ALWAYS consume 0 LLM tokens
            "daemon_restarts": self.daemon_restarts,
            "ram_available_mb": avail_mb,
            "ram_used_pct": ram_pct,
            "sessions": {
                k: {
                    "active": s.active,
                    "headed": s.headed,
                    "cdp_port": s.cdp_port,
                    "hold_open_reason": s.hold_open_reason,
                    "last_url": s.last_url,
                    "idle_s": round(time.monotonic() - s.last_used_mono, 1) if s.last_used_mono > 0 else None,
                }
                for k, s in self._sessions.items()
            },
        }

    # ── Session Lifecycle & RAM Guard ────────────────────────────────────────

    def set_hold_open(self, session: str, reason: str = "") -> None:
        """Protect a visible session from idle auto-close (e.g., waiting for login/OTP/confirmation or stopped)."""
        with self._lock:
            rt = self._sessions.get(session)
            if rt is not None:
                rt.hold_open_reason = (reason or "").strip()
                if rt.hold_open_reason:
                    rt.last_used_mono = time.monotonic()

    def _get_session_rt(self, session: str, *, headed: Optional[bool] = None) -> SessionRuntime:
        if session not in self._sessions:
            is_h = True if headed is None else bool(headed)
            safe_dir = re.sub(r"[^a-zA-Z0-9_\-]", "_", session)[:32]
            self._sessions[session] = SessionRuntime(
                name=session,
                headed=is_h,
                profile_dir=Path.home() / f".ultron_ab_{safe_dir}",
            )
        rt = self._sessions[session]
        if headed is not None:
            rt.headed = bool(headed)
        return rt

    def _start_idle_watchdog(self) -> None:
        if self._watchdog_thread is not None and self._watchdog_thread.is_alive():
            return

        def _loop() -> None:
            while not self._stop_watchdog.wait(20.0):
                try:
                    self._check_idle_and_ram()
                except Exception:
                    pass

        th = threading.Thread(target=_loop, daemon=True, name="ultron-ab-idle-watchdog")
        self._watchdog_thread = th
        th.start()

    def cleanup_stale_screenshots(self, max_keep: int = MAX_SCREENSHOTS) -> int:
        """Keep `memory/browser_screenshots` strictly bounded (<= max_keep PNGs) to protect disk/RAM."""
        removed = 0
        try:
            if not _SCREENSHOT_DIR.exists():
                return 0
            files = sorted(_SCREENSHOT_DIR.glob("ab_*.png"), key=lambda p: p.stat().st_mtime)
            limit = max(0, int(max_keep))
            excess = files[:-limit] if limit > 0 else files
            for stale in excess:
                try:
                    stale.unlink(missing_ok=True)
                    removed += 1
                except Exception:
                    pass
        except Exception:
            pass
        return removed

    def get_resource_snapshot(self) -> dict[str, Any]:
        """Measure actual host RAM, CPU, Chrome processes, agent-browser sessions, screenshots, and CLI efficiency."""
        snap: dict[str, Any] = {
            "ram_total_gb": None,
            "ram_used_gb": None,
            "ram_available_gb": None,
            "ram_percent": None,
            "cpu_percent": None,
            "chrome_process_count": 0,
            "agent_browser_process_count": 0,
            "active_sessions": [k for k, s in self._sessions.items() if s.active],
            "screenshot_files_count": len(list(_SCREENSHOT_DIR.glob("ab_*.png"))) if _SCREENSHOT_DIR.exists() else 0,
            "cli_commands_count": self.cli_commands_count,
            "cli_failures_count": self.cli_failures_count,
            "avg_cli_ms": round(self.cli_total_ms / max(1, self.cli_commands_count), 1),
        }
        if psutil is not None:
            try:
                vm = psutil.virtual_memory()
                snap["ram_total_gb"] = round(vm.total / (1024 ** 3), 3)
                snap["ram_used_gb"] = round(vm.used / (1024 ** 3), 3)
                snap["ram_available_gb"] = round(vm.available / (1024 ** 3), 3)
                snap["ram_percent"] = round(float(vm.percent), 1)
                snap["cpu_percent"] = round(float(psutil.cpu_percent(interval=0.15)), 1)
                ch_cnt = 0
                ab_cnt = 0
                for p in psutil.process_iter(["name"]):
                    nm = (p.info.get("name") or "").lower()
                    if nm in ("chrome.exe", "chrome", "chromium.exe", "chromium"):
                        ch_cnt += 1
                    elif "agent-browser" in nm:
                        ab_cnt += 1
                snap["chrome_process_count"] = ch_cnt
                snap["agent_browser_process_count"] = ab_cnt
            except Exception:
                pass
        return snap

    def cleanup_resources(
        self,
        *,
        close_idle_research: bool = True,
        trim_tabs: bool = True,
        max_tabs: int = 3,
        max_screenshots: int = MAX_SCREENSHOTS,
    ) -> dict[str, Any]:
        """Reclaim browser memory safely on 8 GB RAM systems without disturbing user-held sessions."""
        closed_sessions: list[str] = []
        trimmed_tabs = 0
        if close_idle_research:
            rt_res = self._sessions.get(self.SESSION_RESEARCH)
            if rt_res is not None and rt_res.active and not rt_res.hold_open_reason:
                r_c = self.close(session=self.SESSION_RESEARCH)
                if r_c.ok:
                    closed_sessions.append(self.SESSION_RESEARCH)
        if trim_tabs:
            cap = max(1, int(max_tabs))
            for name, rt in list(self._sessions.items()):
                if not rt.active:
                    continue
                tl = self.tabs_list(session=name)
                tabs = (tl.data.get("tabs") or []) if (tl.ok and isinstance(tl.data, dict)) else []
                if len(tabs) > cap:
                    for extra in tabs[cap:]:
                        tid = extra.get("tabId") if isinstance(extra, dict) else None
                        if tid:
                            rc = self.tab_close(str(tid), session=name)
                            if rc.ok:
                                trimmed_tabs += 1
        pruned_shots = self.cleanup_stale_screenshots(max_keep=max_screenshots)
        gc.collect()
        res = {
            "closed_sessions": closed_sessions,
            "trimmed_tabs": trimmed_tabs,
            "pruned_screenshots": pruned_shots,
            "resources": self.get_resource_snapshot(),
        }
        log_browser_event("resource_cleanup", closed_sessions=closed_sessions, trimmed_tabs=trimmed_tabs, pruned_screenshots=pruned_shots)
        return res

    def close_all_sessions(self) -> None:
        """Close all active sessions, prune screenshots, and run GC without stopping the idle watchdog."""
        for name, rt in list(self._sessions.items()):
            if rt.active:
                rt.hold_open_reason = ""
                try:
                    self.close(session=name)
                except Exception:
                    pass
        self.cleanup_stale_screenshots(max_keep=MAX_SCREENSHOTS)
        gc.collect()

    def _check_idle_and_ram(self) -> None:
        now = time.monotonic()
        avail_mb = 9999.0
        if psutil is not None:
            try:
                avail_mb = psutil.virtual_memory().available / (1024 * 1024)
            except Exception:
                avail_mb = 9999.0

        to_close: list[tuple[str, str]] = []
        with self._lock:
            for name, rt in self._sessions.items():
                if not rt.active or rt.hold_open_reason:
                    continue
                idle_s = now - rt.last_used_mono if rt.last_used_mono > 0 else 0.0
                if (not rt.headed) and idle_s >= 45.0:
                    to_close.append((name, f"headless_idle_{int(idle_s)}s"))
                elif (not rt.headed) and avail_mb < max(self.low_ram_mb, 900.0) and idle_s >= 15.0:
                    to_close.append((name, f"low_ram_headless_{int(avail_mb)}mb"))
                elif idle_s >= self.idle_timeout_s:
                    to_close.append((name, f"idle_timeout_{int(idle_s)}s"))

        for sess_name, reason in to_close:
            log_browser_event("session_auto_close", session=sess_name, reason=reason, avail_mb=round(avail_mb, 1))
            self.close(session=sess_name)
        if to_close:
            self.cleanup_stale_screenshots()
            gc.collect()

    def terminate_active_command(self) -> bool:
        """Immediately terminate any in-flight CLI subprocess (used by ULTRON STOP)."""
        with self._proc_lock:
            proc = self._active_proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return True
                except Exception:
                    pass
        return False

    def shutdown_all(self) -> None:
        """Gracefully close all Agent Browser sessions and prune stale artifacts on ULTRON exit."""
        self._stop_watchdog.set()
        self.terminate_active_command()
        self.close_all_sessions()

    # ── Low-Level Command Executor ───────────────────────────────────────────

    def _is_emergency_stopped(self, cancel_event: Optional[threading.Event] = None) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return True
        try:
            from core.safety_gate import get_emergency_stop
            if get_emergency_stop().is_stopped():
                return True
        except Exception:
            pass
        return False

    def _build_global_flags(
        self,
        rt: SessionRuntime,
        *,
        use_content_boundaries: bool = False,
        max_output: Optional[int] = None,
        for_close: bool = False,
    ) -> list[str]:
        flags: list[str] = ["--session", rt.name, "--json"]
        if for_close:
            return flags

        if use_content_boundaries:
            flags.append("--content-boundaries")
        if max_output is not None and max_output > 0:
            flags.extend(["--max-output", str(int(max_output))])

        # Decide CDP attach vs dedicated system Chrome on first launch of this session
        if not rt.active:
            cdp_port = self.detect_live_cdp_port() if rt.headed else None
            rt.cdp_port = cdp_port
            if cdp_port:
                flags.extend(["--cdp", str(cdp_port), "--pin-tab"])
            else:
                chrome_exe = self.chrome_executable
                if chrome_exe:
                    flags.extend(["--executable-path", chrome_exe])
                rt.profile_dir.mkdir(parents=True, exist_ok=True)
                flags.extend(["--profile", str(rt.profile_dir)])
                if rt.headed:
                    flags.append("--headed")
        else:
            if rt.cdp_port:
                flags.extend(["--cdp", str(rt.cdp_port), "--pin-tab"])
            else:
                chrome_exe = self.chrome_executable
                if chrome_exe:
                    flags.extend(["--executable-path", chrome_exe])
                flags.extend(["--profile", str(rt.profile_dir)])
                if rt.headed:
                    flags.append("--headed")
        return flags

    @staticmethod
    def _parse_json_stdout(stdout: str, stderr: str) -> tuple[Optional[dict[str, Any]], str]:
        raw = (stdout or "").strip()
        if raw:
            # Prefer full JSON parse; fall back to last JSON object line
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed, ""
            except json.JSONDecodeError:
                for line in reversed(raw.splitlines()):
                    ls = line.strip()
                    if ls.startswith("{") and ls.endswith("}"):
                        try:
                            parsed = json.loads(ls)
                            if isinstance(parsed, dict):
                                return parsed, ""
                        except json.JSONDecodeError:
                            continue
        err = (stderr or stdout or "").strip()
        return None, err

    def run_cmd(
        self,
        cmd_args: list[str],
        *,
        session: str = SESSION_INTERACTIVE,
        headed: Optional[bool] = None,
        timeout_s: Optional[float] = None,
        use_content_boundaries: bool = False,
        max_output: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
        allow_retry_on_daemon_err: bool = True,
    ) -> AgentBrowserResult:
        """Execute a single official `agent-browser` CLI command with shared lock, timeout, and cancellation."""
        cmd_name = cmd_args[0] if cmd_args else ""
        is_close = cmd_name == "close"

        if not is_close and self._is_emergency_stopped(cancel_event):
            return AgentBrowserResult(
                ok=False,
                command=cmd_name,
                error="Cancelled by stop signal before browser command executed.",
                session=session,
                cancelled=True,
            )

        bin_p = self.binary_path
        if not bin_p:
            return AgentBrowserResult(
                ok=False,
                command=cmd_name,
                error="Vercel Agent Browser CLI is not installed or not found on PATH.",
                session=session,
            )

        t0 = time.perf_counter()
        eff_timeout = float(timeout_s or self.default_timeout_s)

        with self._lock:
            rt = self._get_session_rt(session, headed=headed)
            flags = self._build_global_flags(
                rt,
                use_content_boundaries=use_content_boundaries,
                max_output=max_output,
                for_close=is_close,
            )
            full_cmd = [bin_p, *flags, *cmd_args]

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"

            stdout = ""
            stderr = ""
            exit_code = -1
            cancelled = False

            try:
                proc = subprocess.Popen(
                    full_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    creationflags=_CREATE_NO_WINDOW,
                )
                with self._proc_lock:
                    self._active_proc = proc

                # Drain stdout and stderr concurrently in lightweight threads to prevent Windows
                # 4 KB OS pipe-buffer deadlock on large accessibility snapshots (>8 KB on real sites)!
                out_chunks: list[str] = []
                err_chunks: list[str] = []

                def _drain(stream: Any, sink: list[str]) -> None:
                    try:
                        if stream is not None:
                            data = stream.read()
                            if data:
                                sink.append(data)
                    except Exception:
                        pass

                t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
                t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
                t_out.start()
                t_err.start()

                deadline = time.monotonic() + eff_timeout
                while True:
                    if not is_close and self._is_emergency_stopped(cancel_event):
                        cancelled = True
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        break
                    if proc.poll() is not None:
                        break
                    if time.monotonic() >= deadline:
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        t_out.join(timeout=0.5)
                        t_err.join(timeout=0.5)
                        elapsed = (time.perf_counter() - t0) * 1000.0
                        self.cli_commands_count += 1
                        self.cli_failures_count += 1
                        self.cli_total_ms += elapsed
                        log_browser_event("cli_timeout", session=session, command=cmd_name, timeout_s=eff_timeout)
                        return AgentBrowserResult(
                            ok=False,
                            command=cmd_name,
                            error=f"Agent Browser command '{cmd_name}' timed out after {eff_timeout:.0f}s.",
                            elapsed_ms=elapsed,
                            exit_code=-1,
                            session=session,
                        )
                    time.sleep(0.04)

                t_out.join(timeout=2.0)
                t_err.join(timeout=2.0)
                stdout = "".join(out_chunks)
                stderr = "".join(err_chunks)
                exit_code = int(proc.returncode if proc.returncode is not None else -1)
            except Exception as exc:
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.cli_commands_count += 1
                self.cli_failures_count += 1
                self.cli_total_ms += elapsed
                return AgentBrowserResult(
                    ok=False,
                    command=cmd_name,
                    error=f"Failed to invoke agent-browser: {exc}",
                    elapsed_ms=elapsed,
                    exit_code=-1,
                    session=session,
                )
            finally:
                with self._proc_lock:
                    self._active_proc = None

            elapsed = (time.perf_counter() - t0) * 1000.0
            self.cli_commands_count += 1
            self.cli_total_ms += elapsed
            if cmd_name in _MUTATING_CLI_CMDS:
                self._mutation_seq += 1

            if cancelled:
                log_browser_event("cli_cancelled", session=session, command=cmd_name, elapsed_ms=round(elapsed, 1))
                return AgentBrowserResult(
                    ok=False,
                    command=cmd_name,
                    error="Browser command cancelled immediately by user stop request.",
                    elapsed_ms=elapsed,
                    exit_code=exit_code,
                    session=session,
                    cancelled=True,
                )

            parsed, parse_err = self._parse_json_stdout(stdout, stderr)
            if parsed is not None:
                ok = bool(parsed.get("success", exit_code == 0))
                data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {"value": parsed.get("data")}
                err = str(parsed.get("error") or "").strip()
                boundary = parsed.get("_boundary") if isinstance(parsed.get("_boundary"), dict) else None
            else:
                ok = (exit_code == 0) and not parse_err
                data = {"text": stdout.strip()} if stdout.strip() else {}
                err = parse_err or f"agent-browser exited with code {exit_code}"
                boundary = None

            # Daemon crash / dead pipe recovery (retry once cleanly for read/nav commands)
            if not ok and allow_retry_on_daemon_err and not is_close:
                err_low = err.lower()
                if any(k in err_low for k in ("daemon", "connection refused", "pipe", "browser has been closed", "target closed", "session closed")):
                    self.daemon_restarts += 1
                    rt.active = False
                    log_browser_event("daemon_recover_retry", session=session, command=cmd_name, error=err[:160])
                    return self.run_cmd(
                        cmd_args,
                        session=session,
                        headed=headed,
                        timeout_s=timeout_s,
                        use_content_boundaries=use_content_boundaries,
                        max_output=max_output,
                        cancel_event=cancel_event,
                        allow_retry_on_daemon_err=False,
                    )

            if is_close:
                rt.active = False
                rt.last_used_mono = 0.0
                rt.hold_open_reason = ""
            elif ok:
                rt.active = True
                rt.last_used_mono = time.monotonic()
                if isinstance(data, dict):
                    if data.get("url"):
                        rt.last_url = str(data["url"])
                    if data.get("title"):
                        rt.last_title = str(data["title"])
            else:
                self.cli_failures_count += 1

            log_browser_event(
                "cli_exec",
                session=session,
                command=cmd_name,
                ok=ok,
                elapsed_ms=round(elapsed, 1),
                url=rt.last_url[:160],
                error=err[:200] if not ok else "",
            )
            return AgentBrowserResult(
                ok=ok,
                command=cmd_name,
                data=data if isinstance(data, dict) else {},
                raw_output=stdout[:8000],
                error=err,
                elapsed_ms=elapsed,
                exit_code=exit_code,
                session=session,
                boundary=boundary,
            )

    # ── High-Level Deterministic Operations (0 LLM tokens!) ──────────────────

    def bring_window_to_front(self, *, session: str = SESSION_INTERACTIVE, title_hint: str = "") -> Optional[int]:
        """Bring the exact visible Agent Browser Chrome window to the desktop foreground (Windows).
        Returns the matched HWND (used by visual fallback to capture the exact Chrome window)."""
        rt = self._sessions.get(session)
        if rt is not None and not rt.headed:
            return None
        if os.name != "nt":
            return None
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hint = (title_hint or (rt.last_title if rt else "") or "").strip().lower()
            hint_short = hint[:32] if hint else ""
            matches: list[tuple[int, int, str]] = []  # (score, hwnd, title)
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _cb(hwnd, _lp):
                if not user32.IsWindowVisible(hwnd):
                    return True
                n = user32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value
                tl = t.lower()
                if "chrome" not in tl and (not hint_short or hint_short not in tl):
                    return True
                score = 1
                if hint_short and hint_short in tl:
                    score = 100
                elif hint and any(tok in tl for tok in hint.split()[:3] if len(tok) >= 4):
                    score = 50
                matches.append((score, int(hwnd), t))
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
            if not matches:
                return None
            matches.sort(key=lambda x: x[0], reverse=True)
            best_hwnd = matches[0][1]
            # Restore if minimized and bring visibly to front
            if user32.IsIconic(best_hwnd):
                user32.ShowWindow(best_hwnd, 9)  # SW_RESTORE
            else:
                user32.ShowWindow(best_hwnd, 5)  # SW_SHOW
            # Allow foreground switch cleanly without stealing unrelated apps violently
            user32.SetForegroundWindow(best_hwnd)
            return best_hwnd
        except Exception:
            return None

    def open(self, url: str, *, session: str = SESSION_INTERACTIVE, headed: Optional[bool] = None, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        u = (url or "").strip()
        if not u:
            return AgentBrowserResult(ok=False, command="open", error="URL cannot be empty.", session=session)
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+\-.]*://", u):
            u = f"https://{u}"
        res = self.run_cmd(["open", u], session=session, headed=headed, timeout_s=24.0, cancel_event=cancel_event)
        rt = self._sessions.get(session)
        if res.ok and (headed is True or (rt is not None and rt.headed)):
            self.bring_window_to_front(session=session, title_hint=str(res.data.get("title") or ""))
        return res

    def back(self, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["back"], session=session, cancel_event=cancel_event)

    def forward(self, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["forward"], session=session, cancel_event=cancel_event)

    def reload(self, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["reload"], session=session, cancel_event=cancel_event)

    def snapshot(
        self,
        *,
        session: str = SESSION_INTERACTIVE,
        interactive: bool = True,
        compact: bool = True,
        depth: Optional[int] = None,
        selector: Optional[str] = None,
        max_output: int = 12000,
        cancel_event: Optional[threading.Event] = None,
    ) -> AgentBrowserResult:
        args = ["snapshot"]
        if interactive:
            args.append("-i")
        if compact:
            args.append("-c")
        if depth is not None and int(depth) > 0:
            args.extend(["-d", str(int(depth))])
        if selector:
            args.extend(["-s", selector])
        return self.run_cmd(
            args,
            session=session,
            timeout_s=14.0,
            use_content_boundaries=True,
            max_output=max_output,
            cancel_event=cancel_event,
        )

    def read(self, url: Optional[str] = None, *, session: str = SESSION_RESEARCH, max_output: int = 14000, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        args = ["read"] + ([url] if url else [])
        return self.run_cmd(args, session=session, use_content_boundaries=True, max_output=max_output, cancel_event=cancel_event)

    def click(
        self,
        target: str,
        *,
        button: str = "left",
        modifiers: Optional[list[str]] = None,
        new_tab: bool = False,
        session: str = SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> AgentBrowserResult:
        args = ["click", target]
        btn = (button or "left").strip().lower()
        if new_tab:
            args.append("--new-tab")
        else:
            if btn in ("right", "middle", "back", "forward"):
                args.extend(["--button", btn])
            if modifiers:
                mods = ",".join(m.strip().lower() for m in modifiers if m and m.strip())
                if mods:
                    args.extend(["--modifiers", mods])
        return self.run_cmd(args, session=session, cancel_event=cancel_event)

    def right_click(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.click(target, button="right", session=session, cancel_event=cancel_event)

    def middle_click(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.click(target, button="middle", session=session, cancel_event=cancel_event)

    def dblclick(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["dblclick", target], session=session, cancel_event=cancel_event)

    def drag(self, source: str, destination: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["drag", source, destination], session=session, cancel_event=cancel_event)

    def mouse_move(
        self,
        x: float,
        y: float,
        *,
        duration_ms: Optional[int] = None,
        steps: Optional[int] = None,
        session: str = SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> AgentBrowserResult:
        args = ["mouse", "move", str(round(float(x), 1)), str(round(float(y), 1))]
        if duration_ms is not None and int(duration_ms) > 0:
            args.extend(["--duration", str(int(duration_ms))])
        if steps is not None and int(steps) > 0:
            args.extend(["--steps", str(int(steps))])
        return self.run_cmd(args, session=session, cancel_event=cancel_event)

    def mouse_down(self, button: str = "left", *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        btn = (button or "left").strip().lower()
        if btn not in ("left", "right", "middle"):
            btn = "left"
        return self.run_cmd(["mouse", "down", btn], session=session, cancel_event=cancel_event)

    def mouse_up(self, button: str = "left", *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        btn = (button or "left").strip().lower()
        if btn not in ("left", "right", "middle"):
            btn = "left"
        return self.run_cmd(["mouse", "up", btn], session=session, cancel_event=cancel_event)

    def mouse_wheel(
        self,
        dy: float = 400.0,
        dx: float = 0.0,
        *,
        session: str = SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> AgentBrowserResult:
        return self.run_cmd(["mouse", "wheel", str(round(float(dy), 1)), str(round(float(dx), 1))], session=session, cancel_event=cancel_event)

    def fill(self, target: str, text: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["fill", target, str(text)], session=session, cancel_event=cancel_event)

    def type_text(self, target: str, text: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["type", target, str(text)], session=session, cancel_event=cancel_event)

    def keyboard_type(self, text: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["keyboard", "type", "--", str(text)], session=session, cancel_event=cancel_event)

    def keyboard_insert_text(self, text: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["keyboard", "inserttext", "--", str(text)], session=session, cancel_event=cancel_event)

    def press(self, key: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["press", "--", str(key)], session=session, cancel_event=cancel_event)

    def keydown(self, key: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["keydown", "--", str(key)], session=session, cancel_event=cancel_event)

    def keyup(self, key: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["keyup", "--", str(key)], session=session, cancel_event=cancel_event)

    def frame(self, target: str = "main", *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        """Switch active browsing frame (`'main'` to return to top document, or iframe selector/@ref)."""
        return self.run_cmd(["frame", str(target or "main")], session=session, cancel_event=cancel_event)

    def select(self, target: str, value: str, *, by: str = "label", session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        args = ["select", target, value]
        if by in ("value", "label"):
            args.extend(["--by", by])
        return self.run_cmd(args, session=session, cancel_event=cancel_event)

    def check(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["check", target], session=session, cancel_event=cancel_event)

    def uncheck(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["uncheck", target], session=session, cancel_event=cancel_event)

    def hover(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["hover", target], session=session, cancel_event=cancel_event)

    def focus(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["focus", target], session=session, cancel_event=cancel_event)

    def scroll(
        self,
        direction: str = "down",
        px: int = 500,
        *,
        selector: Optional[str] = None,
        session: str = SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> AgentBrowserResult:
        d = (direction or "down").strip().lower()
        if d not in ("up", "down", "left", "right"):
            d = "down"
        args = ["scroll", d, str(max(20, int(px)))]
        if selector and str(selector).strip():
            args.extend(["--selector", str(selector).strip()])
        return self.run_cmd(args, session=session, cancel_event=cancel_event)

    def scroll_into_view(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["scrollintoview", target], session=session, cancel_event=cancel_event)

    def upload(self, target: str, file_paths: list[str], *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["upload", target, *file_paths], session=session, cancel_event=cancel_event)

    def wait(self, target_or_ms: Any = 1200, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["wait", str(target_or_ms)], session=session, cancel_event=cancel_event)

    def screenshot(self, path: Optional[str] = None, *, full: bool = False, annotate: bool = False, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        if not path:
            _SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
            # Keep screenshot directory strictly bounded (max 12 PNGs) to protect disk/RAM on 8 GB systems
            self.cleanup_stale_screenshots(max_keep=max(1, MAX_SCREENSHOTS - 1))
            path = str(_SCREENSHOT_DIR / f"ab_{int(time.time() * 1000)}.png")
        args = ["screenshot", path]
        if full:
            args.append("--full")
        if annotate:
            args.append("--annotate")
        res = self.run_cmd(args, session=session, cancel_event=cancel_event)
        if res.ok and "path" not in res.data:
            res.data["path"] = path
        return res

    def tabs_list(self, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["tab", "list"], session=session, cancel_event=cancel_event)

    def tab_new(self, url: Optional[str] = None, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        args = ["tab", "new"] + ([url] if url else [])
        res = self.run_cmd(args, session=session, timeout_s=24.0, cancel_event=cancel_event)
        rt = self._sessions.get(session)
        if res.ok and rt is not None and rt.headed:
            self.bring_window_to_front(session=session, title_hint=str(res.data.get("title") or ""))
        return res

    def tab_switch(self, tab_id_or_index: Any, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        """Switch tab by stable `tabId` (e.g. 't1'), label, or 1-based/0-based index."""
        raw = str(tab_id_or_index).strip()
        if raw.isdigit():
            idx = int(raw)
            tl = self.tabs_list(session=session, cancel_event=cancel_event)
            tabs = tl.data.get("tabs") if (tl.ok and isinstance(tl.data.get("tabs"), list)) else []
            if tabs:
                # Accept 1-based (user natural: 1..N) or 0 -> first tab
                pos = 0 if idx == 0 else max(0, min(len(tabs) - 1, idx - 1))
                raw = str(tabs[pos].get("tabId") or f"t{pos + 1}")
            else:
                raw = f"t{max(1, idx)}"
        return self.run_cmd(["tab", raw], session=session, cancel_event=cancel_event)

    def tab_close(self, tab_id_or_index: Any = None, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        if tab_id_or_index is None or str(tab_id_or_index).strip() == "":
            return self.run_cmd(["tab", "close"], session=session, cancel_event=cancel_event)
        raw = str(tab_id_or_index).strip()
        if raw.isdigit():
            idx = int(raw)
            tl = self.tabs_list(session=session, cancel_event=cancel_event)
            tabs = tl.data.get("tabs") if (tl.ok and isinstance(tl.data.get("tabs"), list)) else []
            if tabs:
                pos = 0 if idx == 0 else max(0, min(len(tabs) - 1, idx - 1))
                raw = str(tabs[pos].get("tabId") or f"t{pos + 1}")
            else:
                raw = f"t{max(1, idx)}"
        return self.run_cmd(["tab", "close", raw], session=session, cancel_event=cancel_event)

    def get_url(self, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["get", "url"], session=session, cancel_event=cancel_event)

    def get_title(self, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["get", "title"], session=session, cancel_event=cancel_event)

    def get_text(self, selector: str = "body", *, session: str = SESSION_INTERACTIVE, max_output: int = 12000, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["get", "text", selector], session=session, use_content_boundaries=True, max_output=max_output, cancel_event=cancel_event)

    def get_value(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["get", "value", target], session=session, cancel_event=cancel_event)

    def get_attr(self, target: str, attr: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["get", "attr", target, attr], session=session, cancel_event=cancel_event)

    def get_box(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["get", "box", target], session=session, cancel_event=cancel_event)

    def is_visible(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["is", "visible", target], session=session, cancel_event=cancel_event)

    def is_enabled(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["is", "enabled", target], session=session, cancel_event=cancel_event)

    def is_checked(self, target: str, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["is", "checked", target], session=session, cancel_event=cancel_event)

    def find_and_act(self, locator: str, value: str, action: str, text: Optional[str] = None, *, session: str = SESSION_INTERACTIVE, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        args = ["find", locator, value, action]
        if text is not None:
            args.append(str(text))
        return self.run_cmd(args, session=session, cancel_event=cancel_event)

    def eval_js(self, js_expr: str, *, session: str = SESSION_INTERACTIVE, max_output: int = 12000, cancel_event: Optional[threading.Event] = None) -> AgentBrowserResult:
        return self.run_cmd(["eval", js_expr], session=session, use_content_boundaries=True, max_output=max_output, cancel_event=cancel_event)

    def close(self, *, session: str = SESSION_INTERACTIVE) -> AgentBrowserResult:
        res = self.run_cmd(["close"], session=session, timeout_s=15.0, allow_retry_on_daemon_err=False)
        self.cleanup_stale_screenshots(max_keep=MAX_SCREENSHOTS)
        return res


_CLIENT_SINGLETON: Optional[AgentBrowserClient] = None
_CLIENT_LOCK = threading.Lock()


def get_agent_browser_client() -> AgentBrowserClient:
    global _CLIENT_SINGLETON
    if _CLIENT_SINGLETON is None:
        with _CLIENT_LOCK:
            if _CLIENT_SINGLETON is None:
                _CLIENT_SINGLETON = AgentBrowserClient()
    return _CLIENT_SINGLETON
