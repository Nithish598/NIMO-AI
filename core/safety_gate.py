"""
core/safety_gate.py — Multi-Layer Windows Safety Gate, Acting Lock & Emergency Stop.

Combines ULTRON's unforgeable HUD confirmation gate (`core/confirm.py`) with
Windows-hardened safety patterns adapted under the MIT License from Freefall:
  - `src/freefall/safety/gate.py` (4-layer deny/confirm/obfuscation/TypedLine checks)
  - `src/freefall/safety/acting.py` (OS-level `msvcrt.locking` single-active-agent lock)
  - `src/freefall/act/interrupt_win.py` (`WH_KEYBOARD_LL` + `WH_MOUSE_LL` monitor with `OUR_TAG`)

Copyright (c) 2026 Freefall contributors (MIT License — see THIRD_PARTY_LICENSES.md)
Adapted and extended for ULTRON Autonomous Desktop Agent on Windows 11.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

try:
    import msvcrt
except ImportError:
    msvcrt = None

try:
    import fcntl
except ImportError:
    fcntl = None

# Unique tag placed in SendInput dwExtraInfo so our WH_KEYBOARD_LL / WH_MOUSE_LL
# hook distinguishes ULTRON's own injected events from real human input.
OUR_TAG = 0x05C7D1FE

_ROOT = Path(__file__).resolve().parent.parent
_LOCK_PATH = _ROOT / "memory" / "acting.lock"
_AUDIT_LOG = _ROOT / "memory" / "safety_audit.jsonl"
_ESTOP_SIGNAL_PATH = _ROOT / "memory" / "emergency_stop.signal"

# ─────────────────────────────────────────────────────────────────────────────
# 1. Windows & Cross-Platform Hard-Deny Rules (adapted from Freefall gate.py)
# ─────────────────────────────────────────────────────────────────────────────

_INVISIBLE_MARKS = (
    r"\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    r"\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f"
)
_MARKS_RE = re.compile(f"[{_INVISIBLE_MARKS}]")
_CARET_RE = re.compile(r"(?<![\"'/])\^")
_CMD_QUOTE_CARET_RE = re.compile(r"(/[cCkK]\s*+\")\^")
_WIN_VARS = (r"%[A-Za-z_][\w#$@.{}()-]*+(?::[^%\r\n]*+)?%", r"![A-Za-z_][\w#$@.{}()-]*+(?::[^!\r\n]*+)?!")
_WIN_SPLIT_VAR_RE = re.compile("|".join(rf"(?<=[A-Za-z]){v}|{v}(?=[A-Za-z])" for v in _WIN_VARS))
_PS_STRING = r"""(?:'([\w./-]*+)'|"([\w./-]*+)")"""
_PS_BUILT_CALL_RE = re.compile(rf"""[&.]\s*+\(\s*+({_PS_STRING}(?:\s*+\+\s*+{_PS_STRING})++)\s*+\)""")

_PS_DASH = "[-/–—―]"
_PS_ENCODED = rf"""{_PS_DASH}['"]?e(?:c|n(?:c(?:o(?:d(?:ed?\w*+)?)?)?)?)?['"]?(?=[\s'",:])"""

_DEFENDER_OFF_RE = re.compile(
    r"\b(?:set|add)-mppreference\b[^;&|\r\n]*?\s[-–—―]"
    r"(?:exclusion\w*+|d(?!e[bf])\w*+(?!(?::|\s++)['\"]?(?:\$false|false|0)['\"]?(?=[\s;&|)]|$)))",
    re.I,
)

_WINDOWS_HARD_DENY_RE = re.compile(
    r"""(?:^|[;&|({'\r\n"]|\b(?:cmd|powershell|pwsh)(?:\.exe)?[\s,;=/"'-]*(?:/[a-z]\s+)*|\b(?:start-process|saps|start)\b[^;&|\r\n]{0,80}\s)
        \s*@?(?:(?:[a-z]:|\$env:\w++|\$\{env:\w++\})?[^\s;&|(){}<>'":]*[\\/])?
        (?:
            (?:del|erase|rd|rmdir|deltree|diskpart|bcdedit|cipher\s+/w|
               remove-item|ri|clear-disk|initialize-disk|format-volume|
               remove-partition|remove-volume|invoke-expression|iex)
               (?:\.exe)?(?=[\s/;"'(]|$)
          | \[scriptblock\]::create\s*\(
          | format(?:\.com|\.exe)?\s+(?:[a-z]:|/)
          | sc(?:\.exe)?\s+delete\b
          | reg(?:\.exe)?\s+(?:delete|import|restore)\b
          | vssadmin(?:\.exe)?\s+delete\b
          | wmic(?:\.exe)?\s+shadowcopy\b[^;&|\r\n]*?\bdelete\b
          | (?:powershell|pwsh)(?:\.exe)?["']?[\s'",@(]+(?:(?!"""
    + _PS_ENCODED
    + r""")[-/–—―][\w:]++(?:\s++[^\s;&|()<>]++)?[\s'",@(]++)*+"""
    + _PS_ENCODED
    + r"""
        )""",
    re.I | re.X,
)

_UNIX_AND_REMOTE_DENY_RE = re.compile(
    r"(?:"
    r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{"
    r"|\b(?:curl|wget)\b[^\r\n]*?\|\s*(?:ba|z|da|k|a)?sh\b"
    r"|\b(?:curl|wget|irm|iwr|invoke-webrequest|invoke-restmethod)\b[^\r\n]*?\|\s*(?:powershell|pwsh|iex|invoke-expression|python[0-9.]*)\b"
    r"|\b(?:iex|invoke-expression)\s*\(\s*(?:irm|iwr|invoke-webrequest|invoke-restmethod|\(new-object\s+net\.webclient\))"
    r")",
    re.I,
)

# Actions that require explicit user confirmation (never silently run).
_CONFIRM_COMMAND_RE = re.compile(
    r"(?:"
    r"\b(?:shutdown|stop-computer|restart-computer|logoff)\b"
    r"|\b(?:set|add)-mppreference\b|\breg(?:\.exe)?\s+add\b[^;&|\r\n]*windows\s*defender"
    r"|\b(?:stop|set|suspend)-service\b[^;&|\r\n]*\bwindefend\b"
    r"|\bnetsh\s+advfirewall\s+set\b[^;&|\r\n]*state\s+off"
    r"|\btaskkill(?:\.exe)?\b|\bstop-process\b"
    r"|\bgit\s+push\s+--force\b|\bgit\s+reset\s+--hard\b"
    r"|\bpip\s+uninstall\b|\bwinget\s+uninstall\b"
    r")",
    re.I,
)

# Hotkey combos that are always confirm-gated on Windows.
WINDOWS_CONFIRM_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"shift", "delete"}),
    frozenset({"shift", "forwarddelete"}),
    frozenset({"win", "r"}),
    frozenset({"cmd", "r"}),
    frozenset({"win", "l"}),
    frozenset({"cmd", "l"}),
    frozenset({"alt", "f4"}),
    frozenset({"option", "f4"}),
)

# High-risk UI element labels / actions (credentials, payments, emails, deletions, security).
_SENSITIVE_ELEMENT_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("permanent file or item deletion", re.compile(
        r"\b(permanently\s+delete|empty\s+recycle\s+bin|delete\s+forever|erase\s+disk|format\s+drive|wipe|destroy|delete\s+account)\b",
        re.I,
    )),
    ("payment, checkout, or financial purchase", re.compile(
        r"\b(pay\s+now|place\s+order|complete\s+purchase|confirm\s+payment|buy\s+now|checkout|wire\s+transfer|send\s+money|authorize\s+payment|credit\s+card|debit\s+card|cvv)\b",
        re.I,
    )),
    ("credential, password, or authentication submission", re.compile(
        r"\b(password|passcode|otp|two[- ]factor|2fa|sign\s*in|log\s*in|authenticate|secret\s+key|api\s+key|recovery\s+code|seed\s+phrase)\b",
        re.I,
    )),
    ("email sending", re.compile(
        r"\b(send\s+email|send\s+mail|compose\s+email.*\bsend\b)\b",
        re.I,
    )),
    ("security or system permission change", re.compile(
        r"\b(disable\s+firewall|turn\s+off\s+defender|disable\s+antivirus|disable\s+real[- ]time|allow\s+admin|user\s+account\s+control|registry\s+editor|grant\s+full\s+access)\b",
        re.I,
    )),
)


def _ps_built_name(match: re.Match[str]) -> str:
    return "& " + "".join(a or b for a, b in re.findall(_PS_STRING, match.group(1)))


def normalize_windows_for_deny(text: str, expand: bool = False) -> str:
    """De-obfuscate cmd caret (^), PowerShell backtick (`), quote-splitting,
    invisible marks, and optional %VAR% / &('Re'+'move-Item') splits."""
    out = _MARKS_RE.sub("", text or "")
    out = re.sub(r"\^\r?\n", "", out)
    out = re.sub(r"`\r?\n", " ", out)
    if expand:
        out = _PS_BUILT_CALL_RE.sub(_ps_built_name, out)
    out = re.sub(r"""(['"])([\w./-]*)\1""", r"\2", out)
    out = _CMD_QUOTE_CARET_RE.sub(r"\1", out)
    out = re.sub(r"(?<![\"'/])\^(?=[A-Za-z0-9_.-])|`(?=[A-Za-z0-9_.-])", "", out)
    if expand:
        out = _WIN_SPLIT_VAR_RE.sub("", out)
    return out


def windows_deny_texts(text: str) -> tuple[str, ...]:
    raw = text or ""
    norm = normalize_windows_for_deny(raw, expand=False)
    exp = normalize_windows_for_deny(raw, expand=True)
    caret = _CARET_RE.sub("", _CMD_QUOTE_CARET_RE.sub(r"\1", raw))
    return tuple(dict.fromkeys((raw, norm, exp, caret)))


def check_command_text_safety(text: str) -> tuple[str, str]:
    """Check shell command or typed text. Returns (decision, reason) where
    decision is 'allow' | 'confirm' | 'deny'."""
    if not text or not text.strip():
        return "allow", ""

    for variant in windows_deny_texts(text):
        if _DEFENDER_OFF_RE.search(variant):
            return "deny", "Blocked: attempts to disable Microsoft Defender or add exclusions."
        if _UNIX_AND_REMOTE_DENY_RE.search(variant):
            return "deny", "Blocked: destructive shell or remote-script execution pattern."
        if _WINDOWS_HARD_DENY_RE.search(variant):
            return "deny", "Blocked: destructive Windows shell command or obfuscated/encoded execution."

    for variant in windows_deny_texts(text):
        if _CONFIRM_COMMAND_RE.search(variant):
            return "confirm", "System power, process, firewall, or repository-mutating command requires confirmation."

    return "allow", ""


# ─────────────────────────────────────────────────────────────────────────────
# 2. Cross-Command TypedLine Buffer (catches split-typed destructive commands)
# ─────────────────────────────────────────────────────────────────────────────

class TypedLineBuffer:
    """Tracks characters typed across consecutive type calls so splitting
    'del ' + 'C:\\important' across two calls cannot bypass the safety gate."""

    def __init__(self, max_len: int = 2048):
        self._buf: str = ""
        self._max_len = max_len
        self._lock = threading.Lock()

    def preview_append(self, text: str) -> str:
        with self._lock:
            combined = (self._buf + (text or ""))[-self._max_len :]
            return combined

    def commit(self, text: str) -> None:
        with self._lock:
            combined = self._buf + (text or "")
            if "\n" in combined or "\r" in combined:
                # Keep only the trailing unfinished line after Enter
                parts = re.split(r"[\r\n]+", combined)
                self._buf = parts[-1][-self._max_len :]
            else:
                self._buf = combined[-self._max_len :]

    def reset(self) -> None:
        with self._lock:
            self._buf = ""

    def current(self) -> str:
        with self._lock:
            return self._buf


# ─────────────────────────────────────────────────────────────────────────────
# 3. Single-Active-Agent OS Lock (msvcrt.locking — adapted from Freefall)
# ─────────────────────────────────────────────────────────────────────────────

class AgentActingError(RuntimeError):
    """Raised when another autonomous controller already holds the desktop acting lock."""


@contextmanager
def acting_lock(lock_path: Path | None = None) -> Iterator[None]:
    """Exclusive OS-level lock so only one autonomous desktop agent acts at a time.
    Automatically released by Windows if the process crashes or closes."""
    path = lock_path or _LOCK_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise AgentActingError(f"Cannot create desktop acting lock at {path}: {exc}") from None

    locked = False
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                locked = False
        elif msvcrt is not None:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        else:
            locked = True

        if not locked:
            raise AgentActingError(
                "Another autonomous desktop agent is currently controlling mouse/keyboard. "
                "Stop it first (press Esc twice or click Interrupt) before starting a new action."
            )
        yield
    finally:
        if locked and fcntl is None and msvcrt is not None:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def is_acting_lock_held(lock_path: Path | None = None) -> bool:
    try:
        with acting_lock(lock_path):
            return False
    except AgentActingError:
        return True


# ─────────────────────────────────────────────────────────────────────────────
# 4. Global Emergency Stop & User-Takeover Monitor (WH_KEYBOARD_LL + MOUSE_LL)
# ─────────────────────────────────────────────────────────────────────────────

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
VK_ESCAPE = 0x1B

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


_HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class EmergencyStopController:
    """Global Esc×2 emergency stop + human takeover detector.

    - Double-press Escape within `double_esc_window_s` (1.0s) -> immediate hard stop.
    - Untagged human click/key during `agent_active=True` -> sets `user_takeover` flag.
    - Programmatic `trigger_stop()` -> usable by voice 'Stop' or ULTRON's Interrupt button.
    """

    def __init__(self, double_esc_window_s: float = 1.0):
        self._double_esc_window_s = double_esc_window_s
        self._last_esc_t: float = 0.0
        self._stop_event = threading.Event()
        self._takeover_event = threading.Event()
        self._stop_reason: str = ""
        self._agent_active: bool = False
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[str], None]] = []

        self._thread: Optional[threading.Thread] = None
        self._hook_thread_id: Optional[int] = None
        self._ready = threading.Event()
        self.hook_error: Optional[str] = None
        self._sig_mtime: float = -1.0
        self._sig_stopped: bool = False
        self._sig_reason: str = ""

    def _write_signal_file(self, stopped: bool, reason: str = "") -> None:
        try:
            _ESTOP_SIGNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
            payload = {"stopped": bool(stopped), "reason": reason, "ts": time.time(), "pid": os.getpid()}
            tmp = _ESTOP_SIGNAL_PATH.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(_ESTOP_SIGNAL_PATH))
            self._sig_mtime = float(_ESTOP_SIGNAL_PATH.stat().st_mtime)
            self._sig_stopped = bool(stopped)
            self._sig_reason = reason
        except Exception:
            pass

    def _poll_signal_file(self) -> tuple[bool, str]:
        try:
            st = _ESTOP_SIGNAL_PATH.stat()
            mt = float(st.st_mtime)
            if mt != self._sig_mtime:
                data = json.loads(_ESTOP_SIGNAL_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._sig_stopped = bool(data.get("stopped", False))
                    self._sig_reason = str(data.get("reason") or "")
                    self._sig_mtime = mt
            return self._sig_stopped, self._sig_reason
        except FileNotFoundError:
            self._sig_mtime = -1.0
            self._sig_stopped = False
            self._sig_reason = ""
            return False, ""
        except Exception:
            return self._sig_stopped, self._sig_reason

    def register_callback(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb not in self._callbacks:
                self._callbacks.append(cb)

    def set_agent_active(self, active: bool) -> None:
        with self._lock:
            self._agent_active = active
            if active:
                self._takeover_event.clear()

    def clear_stop(self) -> None:
        with self._lock:
            self._stop_event.clear()
            self._takeover_event.clear()
            self._stop_reason = ""
        self._write_signal_file(False, "")

    def trigger_stop(self, reason: str = "Emergency stop triggered") -> None:
        with self._lock:
            self._stop_reason = reason
            self._stop_event.set()
            cbs = list(self._callbacks)
        self._write_signal_file(True, reason)
        for cb in cbs:
            try:
                cb(reason)
            except Exception:
                pass

    def is_stopped(self) -> bool:
        if self._stop_event.is_set():
            return True
        sig_stopped, sig_reason = self._poll_signal_file()
        if sig_stopped:
            with self._lock:
                self._stop_reason = sig_reason or self._stop_reason
            return True
        return False

    def user_took_over(self) -> bool:
        return self._takeover_event.is_set()

    @property
    def stop_reason(self) -> str:
        with self._lock:
            return self._stop_reason

    def handle_input_event(self, kind: str, vk_code: Optional[int], tagged: bool) -> None:
        """Testable pure handler invoked by Win32 hooks or unit tests."""
        if tagged:
            return  # Our own SendInput event (OUR_TAG)
        now = time.monotonic()
        if kind == "key_down" and vk_code == VK_ESCAPE:
            if (now - self._last_esc_t) <= self._double_esc_window_s:
                self._last_esc_t = 0.0
                self.trigger_stop("Emergency stop: Escape pressed twice")
                return
            self._last_esc_t = now
        if self._agent_active and kind in ("key_down", "mouse_down"):
            self._takeover_event.set()

    def start_hooks(self) -> bool:
        """Start low-level Windows keyboard & mouse hooks on a background thread."""
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return self.hook_error is None
        self._ready.clear()
        self.hook_error = None
        self._thread = threading.Thread(
            target=self._run_hook_loop, daemon=True, name="ultron-emergency-stop"
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self.hook_error is None and self._hook_thread_id is not None

    def stop_hooks(self) -> None:
        if sys.platform != "win32" or not self._hook_thread_id:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostThreadMessageW.restype = wintypes.BOOL
            user32.PostThreadMessageW(int(self._hook_thread_id), WM_QUIT, 0, 0)
        except Exception:
            pass
        if self._thread is not None and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._hook_thread_id = None

    def _run_hook_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HANDLE

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def kb_cb(n_code, wparam, lparam):
            if n_code >= 0 and int(wparam) in (WM_KEYDOWN, WM_SYSKEYDOWN):
                try:
                    info = _KBDLLHOOKSTRUCT.from_address(int(lparam))
                    self.handle_input_event("key_down", int(info.vkCode), int(info.dwExtraInfo) == OUR_TAG)
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        def mouse_cb(n_code, wparam, lparam):
            if n_code >= 0 and int(wparam) in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
                try:
                    info = _MSLLHOOKSTRUCT.from_address(int(lparam))
                    self.handle_input_event("mouse_down", None, int(info.dwExtraInfo) == OUR_TAG)
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        kb_ref = _HOOKPROC(kb_cb)
        ms_ref = _HOOKPROC(mouse_cb)
        hmod = kernel32.GetModuleHandleW(None)
        h_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_ref, hmod, 0)
        if not h_kb:
            self.hook_error = f"SetWindowsHookExW(WH_KEYBOARD_LL) failed ({ctypes.get_last_error()})"
            self._ready.set()
            return
        h_ms = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_ref, hmod, 0)
        if not h_ms:
            err = ctypes.get_last_error()
            user32.UnhookWindowsHookEx(h_kb)
            self.hook_error = f"SetWindowsHookExW(WH_MOUSE_LL) failed ({err})"
            self._ready.set()
            return

        self._hook_thread_id = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
        finally:
            user32.UnhookWindowsHookEx(h_kb)
            user32.UnhookWindowsHookEx(h_ms)
            self._hook_thread_id = None


# ─────────────────────────────────────────────────────────────────────────────
# 5. Unified SafetyGate Evaluator + Audit Logger
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class SafetyVerdict:
    decision: str          # "allow" | "confirm" | "deny"
    reason: str = ""
    category: str = "general"
    risk_level: str = "low"  # "low" | "medium" | "high" | "critical"
    details: dict = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.decision == "allow"


class SafetyGate:
    """Centralized safety controller for Computer-Use, Terminal/Shell, and MCP tools."""

    def __init__(self, audit_log: Path | None = None):
        self.typed_line = TypedLineBuffer()
        self.audit_log = audit_log or _AUDIT_LOG
        self._lock = threading.Lock()

    def _audit(self, action_type: str, target: str, verdict: SafetyVerdict) -> None:
        try:
            self.audit_log.parent.mkdir(parents=True, exist_ok=True)
            # Redact anything that looks like a secret/token/password
            redacted = re.sub(
                r"(?i)(password|token|api[_-]?key|secret|bearer)\s*[:=]\s*\S+",
                r"\1=[REDACTED]",
                (target or "")[:300],
            )
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "action": action_type,
                "target": redacted,
                "decision": verdict.decision,
                "category": verdict.category,
                "risk": verdict.risk_level,
                "reason": verdict.reason,
            }
            with self._lock:
                with self.audit_log.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def evaluate_shell(self, command: str) -> SafetyVerdict:
        dec, reason = check_command_text_safety(command)
        if dec == "deny":
            v = SafetyVerdict("deny", reason, category="shell", risk_level="critical")
        elif dec == "confirm":
            v = SafetyVerdict("confirm", reason, category="shell", risk_level="high")
        else:
            v = SafetyVerdict("allow", "Command cleared safety checks.", category="shell", risk_level="low")
        self._audit("shell", command, v)
        return v

    def evaluate_type(
        self,
        text: str,
        *,
        window_title: str = "",
        control_name: str = "",
        is_password: bool = False,
        commit_on_allow: bool = True,
    ) -> SafetyVerdict:
        if is_password:
            v = SafetyVerdict(
                "confirm",
                "Target control is a password field; explicit user confirmation is required.",
                category="credential",
                risk_level="high",
            )
            self._audit("type_text", f"[{control_name or 'password'}]", v)
            return v

        # Check sensitive field labels (card, CVV, OTP, password, login)
        label_ctx = f"{window_title} {control_name}".strip()
        for cat_reason, rx in _SENSITIVE_ELEMENT_PATTERNS:
            if rx.search(label_ctx):
                if "credential" in cat_reason or "payment" in cat_reason:
                    v = SafetyVerdict(
                        "confirm",
                        f"Typing into sensitive field ({cat_reason}) requires confirmation.",
                        category="sensitive_field",
                        risk_level="high",
                    )
                    self._audit("type_text", label_ctx, v)
                    return v

        # Check both this text and the accumulated cross-command TypedLine buffer
        combined = self.typed_line.preview_append(text)
        for sample in (text, combined):
            dec, reason = check_command_text_safety(sample)
            if dec == "deny":
                v = SafetyVerdict("deny", reason, category="typed_command", risk_level="critical")
                self._audit("type_text", text, v)
                return v
            if dec == "confirm":
                v = SafetyVerdict("confirm", reason, category="typed_command", risk_level="high")
                self._audit("type_text", text, v)
                return v

        if commit_on_allow:
            self.typed_line.commit(text)
        v = SafetyVerdict("allow", "Text cleared safety checks.", category="type_text", risk_level="low")
        self._audit("type_text", f"len={len(text)} win={window_title[:40]}", v)
        return v

    def evaluate_hotkey(self, keys: list[str], window_title: str = "") -> SafetyVerdict:
        canon = frozenset(k.strip().lower().replace("ctrl", "control") for k in keys if k.strip())
        # Check cross-command typed line on Enter/Return
        if canon in (frozenset({"return"}), frozenset({"enter"})):
            pending = self.typed_line.current()
            if pending:
                dec, reason = check_command_text_safety(pending)
                if dec == "deny":
                    v = SafetyVerdict("deny", f"Return blocked: {reason}", category="typed_command", risk_level="critical")
                    self._audit("hotkey", "+".join(sorted(canon)), v)
                    return v
                if dec == "confirm":
                    v = SafetyVerdict("confirm", f"Return requires confirmation: {reason}", category="typed_command", risk_level="high")
                    self._audit("hotkey", "+".join(sorted(canon)), v)
                    return v
            self.typed_line.reset()

        for combo in WINDOWS_CONFIRM_COMBOS:
            if combo.issubset(canon):
                v = SafetyVerdict(
                    "confirm",
                    f"Shortcut {'+'.join(sorted(canon))} can permanently delete, close, lock, or launch Run; confirmation required.",
                    category="shortcut",
                    risk_level="high",
                )
                self._audit("hotkey", "+".join(sorted(canon)), v)
                return v

        v = SafetyVerdict("allow", "Shortcut cleared safety checks.", category="hotkey", risk_level="low")
        self._audit("hotkey", "+".join(sorted(canon)), v)
        return v

    def evaluate_ui_action(
        self,
        action_name: str,
        *,
        target_name: str = "",
        window_title: str = "",
        description: str = "",
    ) -> SafetyVerdict:
        combined = " ".join(p for p in (action_name, target_name, window_title, description) if p).strip()
        for cat_reason, rx in _SENSITIVE_ELEMENT_PATTERNS:
            if rx.search(combined):
                v = SafetyVerdict(
                    "confirm",
                    f"Action involves {cat_reason}; explicit confirmation required.",
                    category=cat_reason,
                    risk_level="high",
                )
                self._audit(action_name, combined, v)
                return v

        v = SafetyVerdict("allow", "UI action cleared safety checks.", category="ui_action", risk_level="low")
        self._audit(action_name, combined, v)
        return v

    def evaluate_filesystem(self, op: str, path: str) -> SafetyVerdict:
        op_low = (op or "").strip().lower()
        p_norm = os.path.normpath(os.path.abspath(path or ""))
        lower_p = p_norm.lower()

        protected_roots = (
            r"c:\windows",
            r"c:\program files",
            r"c:\program files (x86)",
            r"c:\programdata\microsoft\windows defender",
        )
        if op_low in ("delete", "remove", "unlink", "rmdir", "write", "overwrite", "move"):
            for root in protected_roots:
                if lower_p == root or lower_p.startswith(root + "\\"):
                    v = SafetyVerdict(
                        "deny",
                        f"Blocked: modifying protected Windows system path '{p_norm}' is forbidden.",
                        category="filesystem",
                        risk_level="critical",
                    )
                    self._audit(f"fs_{op_low}", p_norm, v)
                    return v
            if lower_p in (r"c:\\", r"c:", r"d:\\", r"d:", r"e:\\", r"e:"):
                v = SafetyVerdict(
                    "deny",
                    f"Blocked: cannot perform '{op_low}' on drive root '{p_norm}'.",
                    category="filesystem",
                    risk_level="critical",
                )
                self._audit(f"fs_{op_low}", p_norm, v)
                return v

        if op_low in ("delete", "remove", "unlink", "rmdir"):
            v = SafetyVerdict(
                "confirm",
                f"Permanent deletion of '{p_norm}' requires explicit user confirmation.",
                category="filesystem_delete",
                risk_level="high",
            )
            self._audit(f"fs_{op_low}", p_norm, v)
            return v

        v = SafetyVerdict("allow", "Filesystem operation cleared safety checks.", category="filesystem", risk_level="low")
        self._audit(f"fs_{op_low}", p_norm, v)
        return v

    def gate_with_hud(
        self,
        verdict: SafetyVerdict,
        key: str,
        title: str,
        detail: str,
        run_callable: Callable[[], str],
    ) -> tuple[bool, str]:
        """Apply a SafetyVerdict:
        - deny -> returns (False, refusal message)
        - confirm -> routes through core/confirm.py HUD gate and returns (False, confirmation prompt)
        - allow -> returns (True, "") so caller executes immediately.
        """
        if verdict.decision == "deny":
            return False, f"[SAFETY_DENIED] {verdict.reason}"
        if verdict.decision == "confirm":
            try:
                from core import confirm as hud_confirm
                msg = hud_confirm.request(
                    key=key,
                    title=title,
                    detail=detail,
                    run=run_callable,
                )
                return False, msg
            except Exception as exc:
                return False, f"[SAFETY_CONFIRM_REQUIRED] {verdict.reason} (HUD confirm unavailable: {exc})"
        return True, ""


# ─────────────────────────────────────────────────────────────────────────────
# 6. Process-Wide Singletons
# ─────────────────────────────────────────────────────────────────────────────

_safety_gate: Optional[SafetyGate] = None
_emergency_stop: Optional[EmergencyStopController] = None


def get_safety_gate() -> SafetyGate:
    global _safety_gate
    if _safety_gate is None:
        _safety_gate = SafetyGate()
    return _safety_gate


def get_emergency_stop(auto_start_hooks: bool = False) -> EmergencyStopController:
    global _emergency_stop
    if _emergency_stop is None:
        _emergency_stop = EmergencyStopController()
    if auto_start_hooks:
        _emergency_stop.start_hooks()
    return _emergency_stop
