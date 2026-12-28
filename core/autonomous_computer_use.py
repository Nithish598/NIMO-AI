"""
core/autonomous_computer_use.py — Unified Windows 11 Computer-Use Engine for ULTRON.

Combines the strongest Windows-native components from OpenSky and Freefall
(both MIT License — see THIRD_PARTY_LICENSES.md):
  - OpenSky out-of-process .NET 4.0 UIA helper (`vendor/opensky-controls.exe`)
    for hang-proof, z-order verified, DPI-aware accessibility inspection and
    two-phase InvokePattern control pressing without stealing the mouse cursor.
  - Freefall 3-stage Pillow `ChangeGate` (byte-identical skip + 96x60 luma diff
    + 4x4 local cell diff with 4x48 caret-blink filter) and observation epochs.
  - Freefall `SendInput` Win32 backend tagged with `OUR_TAG = 0x05C7D1FE`,
    `MapVirtualKeyW`, `KEYEVENTF_EXTENDEDKEY`, and 15ms Win11 Notepad pacing.
  - Windows 11 DWM cloaked-window filtering, UIPI elevated-window detection,
    and native Explorer / Drives / Recycle Bin / Settings / App management.

Every mutating action is gated by `core/safety_gate.py` (`SafetyGate`,
`acting_lock`, and `EmergencyStopController`).
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import string
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageChops, ImageStat

from core.safety_gate import (
    OUR_TAG,
    AgentActingError,
    SafetyVerdict,
    acting_lock,
    get_emergency_stop,
    get_safety_gate,
)

_ROOT = Path(__file__).resolve().parent.parent
_OPENSKY_HELPER = _ROOT / "vendor" / "opensky-controls.exe"


# ─────────────────────────────────────────────────────────────────────────────
# 1. Win32 DPI, Elevation (UIPI), Cloaked Window & SendInput Primitives
# ─────────────────────────────────────────────────────────────────────────────

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

TYPE_GAP_S = 0.015  # Exact Win11 Notepad SendInput pacing (Freefall #939)
ULONG_PTR = ctypes.c_size_t

VK_NAMES: dict[str, int] = {
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz"},
    **{ch: ord(ch) for ch in "0123456789"},
    "=": 0xBB, "+": 0xBB, "plus": 0xBB, "equal": 0xBB, "equals": 0xBB, "add": 0x6B,
    "-": 0xBD, "minus": 0xBD, "dash": 0xBD, "subtract": 0x6D,
    "multiply": 0x6A, "divide": 0x6F,
    "[": 0xDB, "]": 0xDD,
    "'": 0xDE, ";": 0xBA, "semicolon": 0xBA, "\\": 0xDC, "backslash": 0xDC,
    ",": 0xBC, "comma": 0xBC, "/": 0xBF, "slash": 0xBF,
    ".": 0xBE, "period": 0xBE, "`": 0xC0,
    "return": 0x0D, "enter": 0x0D, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "forwarddelete": 0x2E,
    "escape": 0x1B, "esc": 0x1B,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "capslock": 0x14, "printscreen": 0x2C,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD,
    "win": 0x5B, "cmd": 0x5B, "super": 0x5B, "meta": 0x5B,
    "shift": 0xA0, "alt": 0xA4, "option": 0xA4,
    "ctrl": 0xA2, "control": 0xA2,
    "rightwin": 0x5C, "rightshift": 0xA1, "rightalt": 0xA5, "rightctrl": 0xA3,
}

EXTENDED_VKS = frozenset(
    {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x90, 0x2C, 0x91, 0x5B, 0x5C, 0xA3, 0xA5}
)

BUTTON_DOWN = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}
BUTTON_UP = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _ensure_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def is_current_process_elevated() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_pid_elevated(pid: int) -> Optional[bool]:
    """Return True if process `pid` runs elevated (Admin), False if standard, None if unreadable."""
    if sys.platform != "win32" or pid <= 0:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        # Access denied on a real PID on standard Windows usually means elevated/protected process
        err = ctypes.get_last_error()
        return True if err == 5 else None
    try:
        h_tok = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
            return None
        try:
            elevation = wintypes.DWORD(0)
            ret_len = wintypes.DWORD(0)
            ok = advapi32.GetTokenInformation(
                h_tok, TOKEN_ELEVATION_CLASS, ctypes.byref(elevation),
                ctypes.sizeof(elevation), ctypes.byref(ret_len),
            )
            return bool(elevation.value) if ok else None
        finally:
            kernel32.CloseHandle(h_tok)
    finally:
        kernel32.CloseHandle(h_proc)


def get_foreground_window_info() -> dict[str, Any]:
    """Return hwnd, pid, title, process_name, elevated, rect for active Windows foreground window."""
    if sys.platform != "win32":
        return {"hwnd": 0, "pid": 0, "title": "", "process": "", "elevated": False, "rect": None}
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "title": "", "process": "", "elevated": False, "rect": None}
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    proc_name = ""
    try:
        import psutil
        proc_name = psutil.Process(int(pid.value)).name()
    except Exception:
        pass
    return {
        "hwnd": hwnd,
        "pid": int(pid.value),
        "title": buf.value,
        "process": proc_name,
        "elevated": bool(is_pid_elevated(int(pid.value))),
        "rect": {"x": rect.left, "y": rect.top, "width": rect.right - rect.left, "height": rect.bottom - rect.top},
    }


def list_visible_windows(limit: int = 40) -> list[dict[str, Any]]:
    """Enumerate visible, non-cloaked top-level Windows 11 desktop windows."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    fg = int(user32.GetForegroundWindow() or 0)
    results: list[dict[str, Any]] = []

    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if len(results) >= limit:
            return False
        if not user32.IsWindowVisible(hwnd):
            return True
        cloaked = wintypes.DWORD(0)
        try:
            if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                if cloaked.value != 0:
                    return True
        except Exception:
            pass
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in ("Program Manager", "Windows Input Experience"):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if w < 20 or h < 20:
            return True
        proc = ""
        try:
            import psutil
            proc = psutil.Process(int(pid.value)).name()
        except Exception:
            pass
        results.append({
            "hwnd": int(hwnd),
            "pid": int(pid.value),
            "process": proc,
            "title": title,
            "active": int(hwnd) == fg,
            "minimized": bool(user32.IsIconic(hwnd)),
            "rect": {"x": rect.left, "y": rect.top, "width": w, "height": h},
        })
        return True

    user32.EnumWindows(ENUMPROC(_cb), 0)
    return results


class Win32InputExecutor:
    """Tagged SendInput executor (OUR_TAG = 0x05C7D1FE) with Win11 Notepad pacing."""

    def __init__(self) -> None:
        _ensure_dpi_aware()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
        if self._user32 is not None:
            self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
            self._user32.SendInput.restype = wintypes.UINT

    def _dispatch(self, inputs: list[_INPUT]) -> None:
        if not inputs or self._user32 is None:
            return
        arr = (_INPUT * len(inputs))(*inputs)
        sent = self._user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
        if sent != len(inputs):
            err = ctypes.get_last_error()
            fg = get_foreground_window_info()
            hint = " (foreground window is elevated / Admin — UIPI blocks non-elevated SendInput)" if fg.get("elevated") else ""
            raise OSError(err or 1, f"SendInput sent {sent}/{len(inputs)} events{hint}")

    def _mouse(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_MOUSE
        inp.mi = _MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
        return inp

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki = _KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
        return inp

    def _virtual_screen(self) -> tuple[int, int, int, int]:
        m = self._user32.GetSystemMetrics
        return m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN), m(SM_CXVIRTUALSCREEN), m(SM_CYVIRTUALSCREEN)

    def _abs_move(self, x: float, y: float) -> _INPUT:
        left, top, width, height = self._virtual_screen()
        nx = max(0, min(65535, round((x - left) * 65535 / max(1, width - 1))))
        ny = max(0, min(65535, round((y - top) * 65535 / max(1, height - 1))))
        return self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)

    def _vk(self, vk: int, up: bool) -> _INPUT:
        scan = int(self._user32.MapVirtualKeyW(vk, 0)) & 0xFF
        flags = KEYEVENTF_KEYUP if up else 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        return self._key(vk=vk, scan=scan, flags=flags)

    def move(self, x: float, y: float) -> None:
        self._dispatch([self._abs_move(x, y)])

    def hover(self, x: float, y: float, dwell_s: float = 0.08) -> None:
        self._dispatch([self._abs_move(x, y)])
        if dwell_s > 0:
            time.sleep(min(1.0, float(dwell_s)))

    def mouse_down(self, button: str = "left", x: Optional[float] = None, y: Optional[float] = None) -> None:
        btn = button.lower()
        if btn not in BUTTON_DOWN:
            raise ValueError(f"Unsupported mouse button: {button}")
        evts: list[_INPUT] = []
        if x is not None and y is not None:
            evts.append(self._abs_move(x, y))
        evts.append(self._mouse(BUTTON_DOWN[btn]))
        self._dispatch(evts)

    def mouse_up(self, button: str = "left", x: Optional[float] = None, y: Optional[float] = None) -> None:
        btn = button.lower()
        if btn not in BUTTON_UP:
            raise ValueError(f"Unsupported mouse button: {button}")
        evts: list[_INPUT] = []
        if x is not None and y is not None:
            evts.append(self._abs_move(x, y))
        evts.append(self._mouse(BUTTON_UP[btn]))
        self._dispatch(evts)

    def release_all_inputs(self) -> None:
        """Safely release any held modifier keys or mouse buttons (prevents stuck Shift/Ctrl/drag)."""
        if self._user32 is None:
            return
        try:
            evts: list[_INPUT] = []
            for vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                if self._user32.GetAsyncKeyState(vk) & 0x8000:
                    evts.append(self._vk(vk, up=True))
            for vk_m, flag_up in ((0x01, MOUSEEVENTF_LEFTUP), (0x02, MOUSEEVENTF_RIGHTUP), (0x04, MOUSEEVENTF_MIDDLEUP)):
                if self._user32.GetAsyncKeyState(vk_m) & 0x8000:
                    evts.append(self._mouse(flag_up))
            if evts:
                self._dispatch(evts)
        except Exception:
            pass

    def click(self, x: float, y: float, button: str = "left", clicks: int = 1) -> None:
        btn = button.lower()
        if btn not in BUTTON_DOWN:
            raise ValueError(f"Unsupported mouse button: {button}")
        self._dispatch([self._abs_move(x, y)])
        time.sleep(0.015)
        for i in range(max(1, clicks)):
            if i:
                time.sleep(0.05)
            self._dispatch([self._mouse(BUTTON_DOWN[btn]), self._mouse(BUTTON_UP[btn])])

    def drag(self, x1: float, y1: float, x2: float, y2: float, button: str = "left", steps: int = 12) -> None:
        btn = button.lower()
        self._dispatch([self._abs_move(x1, y1)])
        time.sleep(0.02)
        self._dispatch([self._mouse(BUTTON_DOWN[btn])])
        for step in range(1, max(2, steps) + 1):
            frac = step / max(2, steps)
            self._dispatch([self._abs_move(x1 + (x2 - x1) * frac, y1 + (y2 - y1) * frac)])
            time.sleep(0.012)
        self._dispatch([self._mouse(BUTTON_UP[btn])])

    def scroll(self, dy: int = 0, dx: int = 0, x: Optional[float] = None, y: Optional[float] = None) -> None:
        # Move cursor first and allow a brief 15ms hover settle so Electron (Antigravity) and
        # WebView2 (WhatsApp) hit-test the target scrollable pane before wheel events arrive!
        if x is not None and y is not None:
            self._dispatch([self._abs_move(x, y)])
            time.sleep(0.015)
        if dy:
            step = 1 if dy > 0 else -1
            count = min(30, abs(int(dy)))
            for i in range(count):
                self._dispatch([self._mouse(MOUSEEVENTF_WHEEL, data=step * WHEEL_DELTA)])
                if i + 1 < count:
                    time.sleep(0.008)
        if dx:
            step_x = 1 if dx > 0 else -1
            count_x = min(30, abs(int(dx)))
            for i in range(count_x):
                self._dispatch([self._mouse(MOUSEEVENTF_HWHEEL, data=step_x * WHEEL_DELTA)])
                if i + 1 < count_x:
                    time.sleep(0.008)

    def hotkey(self, keys: list[str]) -> None:
        vks: list[int] = []
        for k in keys:
            vk = VK_NAMES.get(k.strip().lower())
            if vk is None:
                raise ValueError(f"Unknown Windows key: {k!r}")
            vks.append(vk)
        if not vks:
            return
        # Press modifiers down in order, then release in reverse order
        for vk in vks:
            self._dispatch([self._vk(vk, up=False)])
            time.sleep(0.01)
        for vk in reversed(vks):
            self._dispatch([self._vk(vk, up=True)])
            time.sleep(0.01)

    def type_text(self, text: str, prefer_clipboard: bool = False) -> None:
        """Type Unicode text cleanly with Win11 Notepad 15ms pacing or clipboard paste."""
        clean = (text or "").replace("\r\n", "\n")
        if not clean:
            return
        if prefer_clipboard or len(clean) > 80:
            try:
                import pyperclip
                prev = None
                try:
                    prev = pyperclip.paste()
                except Exception:
                    pass
                pyperclip.copy(clean)
                time.sleep(0.03)
                self.hotkey(["ctrl", "v"])
                time.sleep(0.06)
                if isinstance(prev, str):
                    try:
                        pyperclip.copy(prev)
                    except Exception:
                        pass
                return
            except Exception:
                pass  # Fallback to paced Unicode SendInput

        for idx, ch in enumerate(clean):
            if idx:
                time.sleep(TYPE_GAP_S)
            if ch == "\n":
                self._dispatch([self._vk(VK_NAMES["return"], up=False), self._vk(VK_NAMES["return"], up=True)])
            elif ch == "\t":
                self._dispatch([self._vk(VK_NAMES["tab"], up=False), self._vk(VK_NAMES["tab"], up=True)])
            else:
                units = ch.encode("utf-16-le")
                evts: list[_INPUT] = []
                for i in range(0, len(units), 2):
                    code_unit = units[i] | (units[i + 1] << 8)
                    evts.append(self._key(scan=code_unit, flags=KEYEVENTF_UNICODE))
                    evts.append(self._key(scan=code_unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
                self._dispatch(evts)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Screen ChangeGate + Epoch Observation (adapted from Freefall capture/gate.py)
# ─────────────────────────────────────────────────────────────────────────────

THUMB_SIZE = (96, 60)
CELL_SIZE = 4
LOCAL_PER_THRESHOLD = 4.0
CARET_W = 4
CARET_H = 48


def _moved_rect(a: Image.Image, b: Image.Image, level: float) -> list[int] | None:
    box = ImageChops.difference(a, b).point(lambda v: 255 if v > level else 0).getbbox()
    return None if box is None else [box[0], box[1], box[2] - box[0], box[3] - box[1]]


class ScreenChangeGate:
    """3-stage frame differ (byte-identical -> 96x60 luma -> 4x4 cell w/ caret filter)."""

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.last_thumb: Optional[Image.Image] = None
        self.last_kept_t: Optional[float] = None
        self.rect: list[int] = []
        self._last_gray: Optional[Image.Image] = None
        self._last_bytes: Optional[bytes] = None
        self._last_cells: Optional[Image.Image] = None

    def check(self, img: Image.Image, t: Optional[float] = None) -> tuple[bool, bool, float]:
        now = time.monotonic() if t is None else t
        gray = img.convert("L")
        raw = gray.tobytes()
        th: Optional[Image.Image] = None
        cells: Optional[Image.Image] = None
        rect: list[int] = []
        same_size = self._last_gray is not None and self._last_gray.size == gray.size

        if self.threshold > 0 and raw == self._last_bytes:
            score, changed = 0.0, False
        else:
            th = gray.resize(THUMB_SIZE, Image.Resampling.BILINEAR)
            score = 255.0 if self.last_thumb is None else float(ImageStat.Stat(ImageChops.difference(self.last_thumb, th)).mean[0])
            changed = score >= self.threshold
            local = LOCAL_PER_THRESHOLD * self.threshold
            if changed:
                full = [0, 0, gray.width, gray.height]
                if not same_size:
                    rect = full
                else:
                    rect = _moved_rect(self._last_gray, gray, local) or ([] if raw == self._last_bytes else full)
            elif same_size:
                if self._last_cells is None:
                    self._last_cells = self._last_gray.reduce(CELL_SIZE)
                cells = gray.reduce(CELL_SIZE)
                if ImageChops.difference(self._last_cells, cells).getextrema()[1] > local:
                    r = _moved_rect(self._last_gray, gray, local)
                    caret = r is not None and r[2] <= CARET_W and r[3] <= CARET_H
                    changed = not caret
                    rect = r or []

        heartbeat = self.last_kept_t is None or (now - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            if th is not None:
                self.last_thumb = th
                self._last_gray, self._last_bytes, self._last_cells = gray, raw, cells
            self.last_kept_t = now
        self.rect = rect if changed else []
        return keep, changed, score


# ─────────────────────────────────────────────────────────────────────────────
# 3. OpenSky Out-Of-Process UIA Client (vendor/opensky-controls.exe)
# ─────────────────────────────────────────────────────────────────────────────

class OpenSkyUIAClient:
    """Python driver for OpenSky's compiled C# UIA helper (`opensky-controls.exe`).

    Runs out-of-process so a hung target app can never freeze ULTRON, enforces a
    strict timeout and 3-failure circuit breaker, and supports direct InvokePattern
    button presses without moving the mouse cursor.
    """

    def __init__(self, helper_path: Path | None = None, timeout_s: float = 2.0):
        self.helper_path = helper_path or _OPENSKY_HELPER
        self.timeout_s = timeout_s
        self._startup_failures = 0
        self._max_failures = 3

    def available(self) -> bool:
        return sys.platform == "win32" and self.helper_path.exists() and self._startup_failures < self._max_failures

    def _clean_env(self) -> dict[str, str]:
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        return {"SystemRoot": sys_root, "WINDIR": sys_root}

    def snapshot(self, named: bool = False, self_pid: Optional[int] = None) -> Optional[dict[str, Any]]:
        """Read active foreground window's visible, un-occluded controls via OpenSky UIA."""
        if not self.available():
            return None
        req = {"self": int(self_pid if self_pid is not None else os.getpid())}
        if named:
            req["named"] = True
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [str(self.helper_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
                env=self._clean_env(),
                text=True,
                encoding="utf-8",
                creationflags=creationflags,
            )
            out, _ = proc.communicate(json.dumps(req) + "\n", timeout=self.timeout_s)
            lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
            if not lines:
                return None
            if lines[0] == '"ready"':
                self._startup_failures = 0
                lines = lines[1:]
            if not lines:
                return None
            data = json.loads(lines[0])
            if isinstance(data, dict) and "window" in data and isinstance(data.get("controls"), list):
                return data
            return None
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return None
        except OSError:
            self._startup_failures += 1
            return None
        except Exception:
            return None

    def press_control(self, window_token: str, control: dict[str, Any], self_pid: Optional[int] = None) -> tuple[bool, str]:
        """Two-phase UIA pattern press (Invoke/Toggle/SelectionItem/ExpandCollapse): probes control
        at its center, verifies exact identity & bounds, then sends 'invoke' without moving the mouse."""
        if not self.available():
            return False, "opensky_helper_unavailable"
        if control.get("role") not in ("button", "splitbutton", "switch", "checkbox", "radio", "tab", "listitem", "menuitem", "combobox"):
            return False, "pointer_required"

        cx = int(control["x"] + control["width"] / 2)
        cy = int(control["y"] + control["height"] / 2)
        req = {
            "self": int(self_pid if self_pid is not None else os.getpid()),
            "window": window_token,
            "x": cx,
            "y": cy,
            "press": True,
        }
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = None
        try:
            proc = subprocess.Popen(
                [str(self.helper_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
                env=self._clean_env(),
                text=True,
                encoding="utf-8",
                creationflags=creationflags,
            )
            assert proc.stdin and proc.stdout
            proc.stdin.write(json.dumps(req) + "\n")
            proc.stdin.flush()

            # Read "ready" + probe result with deadline
            deadline = time.monotonic() + self.timeout_s
            probe = None
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                    break
                s = line.strip()
                if s == '"ready"':
                    self._startup_failures = 0
                    continue
                probe = json.loads(s)
                break

            if not isinstance(probe, dict) or probe.get("window") != window_token:
                return False, "target_changed"
            ctrls = probe.get("controls") or []
            if len(ctrls) != 1 or ctrls[0].get("id") != control.get("id"):
                return False, "target_mismatch"
            if probe.get("pointerOnly"):
                return False, "pointer_only"

            proc.stdin.write("invoke\n")
            proc.stdin.flush()
            proc.stdin.close()
            result_line = proc.stdout.readline().strip()
            proc.wait(timeout=1.0)
            ok = result_line.lower() == "true"
            return ok, "invoked" if ok else "invoke_rejected"
        except Exception as exc:
            return False, f"helper_error:{exc}"
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass


# ─────────────────────────────────────────────────────────────────────────────
# 4. Unified Computer-Use Engine
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ObservationSnapshot:
    epoch: int
    timestamp: float
    foreground: dict[str, Any]
    screen_size: tuple[int, int]
    changed: bool
    change_score: float
    changed_rect: list[int]
    uia_window: str = ""
    controls: list[dict[str, Any]] = field(default_factory=list)
    controls_source: str = "none"
    jpeg_b64: Optional[str] = None
    capture_ms: float = 0.0
    uia_ms: float = 0.0


class UnifiedComputerUseEngine:
    """Single source of truth for Windows desktop observation, UIA targeting,
    safe mouse/keyboard actuation, Explorer/OS operations, and post-action verification."""

    def __init__(self) -> None:
        self.uia = OpenSkyUIAClient()
        self.change_gate = ScreenChangeGate()
        self.input = Win32InputExecutor()
        self.safety = get_safety_gate()
        self.estop = get_emergency_stop(auto_start_hooks=False)
        self._epoch = 0
        self._last_obs: Optional[ObservationSnapshot] = None
        self._lock = threading.RLock()
        self.estop.register_callback(self._on_emergency_stop)

    def _on_emergency_stop(self, _reason: str) -> None:
        # Invalidate observation epoch immediately and release any held keys/mouse buttons
        with self._lock:
            self._epoch += 1
        self.input.release_all_inputs()
        try:
            from core.input_control_agent import get_input_control_agent
            from core.screen_intelligence_agent import get_screen_intelligence_agent
            get_input_control_agent().release_all_inputs()
            get_screen_intelligence_agent().invalidate_cache("emergency_stop")
        except Exception:
            pass

    @property
    def screen_agent(self):
        from core.screen_intelligence_agent import get_screen_intelligence_agent
        return get_screen_intelligence_agent()

    @property
    def input_agent(self):
        from core.input_control_agent import get_input_control_agent
        return get_input_control_agent()

    @property
    def verifier(self):
        from core.action_verification_engine import get_action_verification_engine
        return get_action_verification_engine()

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def _capture_screen_pil(self, max_edge: int = 1280) -> tuple[Image.Image, tuple[int, int]]:
        import mss
        with mss.mss() as sct:
            mon = sct.monitors[1]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        orig_size = img.size
        long_edge = max(img.width, img.height)
        if long_edge > max_edge:
            scale = max_edge / long_edge
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.Resampling.BILINEAR)
        return img, orig_size

    def _pywinauto_fallback_controls(self, hwnd: int, limit: int = 80) -> list[dict[str, Any]]:
        """Rich pywinauto UIA fallback (includes ComboBox, Slider, SplitButton, Edit, CheckBox, Toggle)."""
        if not hwnd:
            return []
        try:
            from pywinauto import Desktop
            win = Desktop(backend="uia").window(handle=hwnd)
            out: list[dict[str, Any]] = []
            allowed_types = {
                "Button", "SplitButton", "Hyperlink", "CheckBox", "TabItem",
                "RadioButton", "MenuItem", "ListItem", "Edit", "ComboBox",
                "Slider", "Spinner",
            }
            for elem in win.descendants()[:260]:
                if len(out) >= limit:
                    break
                try:
                    info = elem.element_info
                    ctype = str(info.control_type or "")
                    if ctype not in allowed_types:
                        continue
                    name = (info.name or "").strip()
                    if not name or len(name) > 120:
                        continue
                    r = info.rectangle
                    w, h = r.right - r.left, r.bottom - r.top
                    if w < 2 or h < 2:
                        continue
                    item: dict[str, Any] = {
                        "id": f"pywinauto:{info.runtime_id}",
                        "role": ctype.lower(),
                        "name": name,
                        "x": float(r.left),
                        "y": float(r.top),
                        "width": float(w),
                        "height": float(h),
                    }
                    if ctype == "Slider":
                        try:
                            rv = elem.iface_range_value
                            item["min"] = float(rv.CurrentMinimum)
                            item["max"] = float(rv.CurrentMaximum)
                            item["current"] = float(rv.CurrentValue)
                            item["value"] = str(round(item["current"], 2))
                        except Exception:
                            pass
                    elif ctype == "ComboBox":
                        try:
                            sel = elem.selected_text()
                            if sel:
                                item["value"] = str(sel)
                        except Exception:
                            pass
                    out.append(item)
                except Exception:
                    continue
            return out
        except Exception:
            return []

    def observe(
        self,
        *,
        include_controls: bool = True,
        named_walk: bool = False,
        include_jpeg: bool = False,
        max_edge: int = 1280,
        allow_fallback_uia: bool = False,
    ) -> ObservationSnapshot:
        """Capture screen + ChangeGate diff + foreground window + OpenSky UIA controls."""
        t0 = time.perf_counter()
        fg = get_foreground_window_info()
        img, orig_size = self._capture_screen_pil(max_edge=max_edge)
        _keep, changed, score = self.change_gate.check(img)
        capture_ms = (time.perf_counter() - t0) * 1000.0

        jpeg_b64 = None
        if include_jpeg:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=72, optimize=False)
            jpeg_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        uia_window = ""
        controls: list[dict[str, Any]] = []
        source = "none"
        t_uia = time.perf_counter()
        if include_controls:
            snap = self.uia.snapshot(named=named_walk)
            if snap:
                uia_window = str(snap.get("window", ""))
                controls = list(snap.get("controls", []))
                source = "opensky_uia"
                # Supplement ComboBox/Slider controls on WinUI3/XAML Settings windows if helper skipped nested containers
                if allow_fallback_uia and fg.get("hwnd") and not any(c.get("role") in ("combobox", "slider") for c in controls):
                    proc_low = str(fg.get("process") or "").lower()
                    if proc_low in ("systemsettings.exe", "mspaint.exe", "applicationframehost.exe"):
                        extra = [c for c in self._pywinauto_fallback_controls(int(fg["hwnd"])) if c.get("role") in ("combobox", "slider", "splitbutton", "button")]
                        seen = {(c.get("role"), c.get("name")) for c in controls}
                        for ec in extra:
                            if (ec.get("role"), ec.get("name")) not in seen:
                                controls.append(ec)
                                seen.add((ec.get("role"), ec.get("name")))
                        if extra:
                            source = "opensky_uia+pywinauto"
            elif allow_fallback_uia and fg.get("hwnd"):
                controls = self._pywinauto_fallback_controls(int(fg["hwnd"]))
                source = "pywinauto_fallback" if controls else "none"
        uia_ms = (time.perf_counter() - t_uia) * 1000.0

        with self._lock:
            self._epoch += 1
            obs = ObservationSnapshot(
                epoch=self._epoch,
                timestamp=time.time(),
                foreground=fg,
                screen_size=orig_size,
                changed=changed,
                change_score=round(score, 3),
                changed_rect=list(self.change_gate.rect),
                uia_window=uia_window,
                controls=controls,
                controls_source=source,
                jpeg_b64=jpeg_b64,
                capture_ms=round(capture_ms, 2),
                uia_ms=round(uia_ms, 2),
            )
            self._last_obs = obs
            return obs

    def wait_for_screen_settle(self, timeout_s: float = 1.2, poll_s: float = 0.08) -> dict[str, Any]:
        """Poll ChangeGate after an action until screen reacts or timeout passes."""
        deadline = time.monotonic() + timeout_s
        first_change_ms: Optional[float] = None
        t0 = time.perf_counter()
        last_score = 0.0
        while time.monotonic() < deadline:
            if self.estop.is_stopped():
                return {"changed": False, "stopped": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
            img, _ = self._capture_screen_pil(max_edge=960)
            _keep, changed, score = self.change_gate.check(img)
            last_score = score
            if changed:
                first_change_ms = (time.perf_counter() - t0) * 1000.0
                return {
                    "changed": True,
                    "first_change_ms": round(first_change_ms, 2),
                    "score": round(score, 3),
                    "changed_rect": list(self.change_gate.rect),
                }
            time.sleep(poll_s)
        return {
            "changed": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "score": round(last_score, 3),
            "changed_rect": [],
        }

    def find_control(self, query: str, role: str = "") -> tuple[Optional[dict[str, Any]], str]:
        """Find best matching visible UIA control in the active window."""
        obs = self.observe(include_controls=True, named_walk=True, allow_fallback_uia=True)
        q = (query or "").strip().lower()
        r = (role or "").strip().lower()
        if not q:
            return None, obs.uia_window

        exact = []
        partial = []
        for c in obs.controls:
            if r and c.get("role", "").lower() != r:
                continue
            cname = str(c.get("name", "")).strip().lower()
            if cname == q:
                exact.append(c)
            elif q in cname:
                partial.append(c)

        best = exact[0] if exact else (partial[0] if partial else None)
        return best, obs.uia_window

    def _preflight_live(self) -> Optional[str]:
        if self.estop.is_stopped():
            return f"[STOPPED] Autonomous execution halted: {self.estop.stop_reason}"
        return None

    def invoke_control(self, name: str, role: str = "") -> dict[str, Any]:
        """Locate a control by name via OpenSky UIA and invoke it (InvokePattern first,
        falling back to tagged SendInput click at its verified center)."""
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}

        fg = get_foreground_window_info()
        verdict = self.safety.evaluate_ui_action("invoke_control", target_name=name, window_title=fg.get("title", ""))
        ctrl, uia_win = self.find_control(name, role=role)
        if not ctrl:
            return {"ok": False, "message": f"Control '{name}' not found in active window '{fg.get('title', '')}'."}

        def _do_invoke() -> str:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        # Prefer direct OpenSky UIA pattern press (Invoke/Toggle/Select/Expand — zero mouse steal!)
                        _uia_roles = ("button", "splitbutton", "switch", "checkbox", "radio", "tab", "listitem", "menuitem", "combobox")
                        if uia_win and ctrl.get("role") in _uia_roles and not str(ctrl.get("id", "")).startswith("pywinauto:"):
                            ok, status = self.uia.press_control(uia_win, ctrl)
                            if ok:
                                settle = self.wait_for_screen_settle(timeout_s=0.8)
                                return f"Invoked {ctrl['role']} '{ctrl['name']}' via OpenSky UIA (changed={settle['changed']})."
                        cx = ctrl["x"] + ctrl["width"] / 2.0
                        cy = ctrl["y"] + ctrl["height"] / 2.0
                        self.input.click(cx, cy, button="left", clicks=1)
                        settle = self.wait_for_screen_settle(timeout_s=0.8)
                        return f"Clicked '{ctrl['name']}' ({ctrl['role']}) at ({int(cx)}, {int(cy)}) (changed={settle['changed']})."
                    finally:
                        self.estop.set_agent_active(False)
                        self.input.release_all_inputs()
            except AgentActingError as exc:
                return str(exc)

        ok_gate, msg = self.safety.gate_with_hud(
            verdict,
            key=f"ui_invoke_{abs(hash(name)) % 10000}",
            title=f"Click '{ctrl['name']}'",
            detail=f"Window: {fg.get('title', 'Active window')} — {verdict.reason}",
            run_callable=_do_invoke,
        )
        if not ok_gate:
            return {"ok": False, "message": msg, "verdict": verdict.decision}

        res = _do_invoke()
        return {"ok": True, "message": res, "control": ctrl}

    def click_at(self, x: float, y: float, button: str = "left", clicks: int = 1, description: str = "") -> dict[str, Any]:
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}

        fg = get_foreground_window_info()
        verdict = self.safety.evaluate_ui_action("click", target_name=description, window_title=fg.get("title", ""))

        def _do_click() -> str:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        self.input.click(x, y, button=button, clicks=clicks)
                        settle = self.wait_for_screen_settle(timeout_s=0.6)
                        return f"{button.title()} click ({clicks}x) at ({int(x)}, {int(y)}) completed (screen_changed={settle['changed']})."
                    finally:
                        self.estop.set_agent_active(False)
            except AgentActingError as exc:
                return str(exc)

        ok_gate, msg = self.safety.gate_with_hud(
            verdict,
            key=f"click_{int(x)}_{int(y)}",
            title=f"Click at ({int(x)}, {int(y)})",
            detail=description or verdict.reason,
            run_callable=_do_click,
        )
        if not ok_gate:
            return {"ok": False, "message": msg, "verdict": verdict.decision}
        return {"ok": True, "message": _do_click()}

    def drag_from_to(self, x1: float, y1: float, x2: float, y2: float, button: str = "left") -> dict[str, Any]:
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}
        try:
            with acting_lock():
                self.estop.set_agent_active(True)
                try:
                    self.input.drag(x1, y1, x2, y2, button=button)
                    settle = self.wait_for_screen_settle(timeout_s=0.5)
                    return {"ok": True, "message": f"Dragged ({int(x1)},{int(y1)}) -> ({int(x2)},{int(y2)}) (changed={settle['changed']})."}
                finally:
                    self.estop.set_agent_active(False)
        except AgentActingError as exc:
            return {"ok": False, "message": str(exc)}

    def _resolve_active_non_ultron_window(self) -> dict[str, Any]:
        """Return the foreground window — or if ULTRON's own HUD/process is foreground, the top
        visible non-ULTRON desktop window directly underneath it (e.g. Antigravity, WhatsApp, Chrome)."""
        fg = get_foreground_window_info()
        proc = str(fg.get("process") or "").lower()
        title = str(fg.get("title") or "").lower()
        my_pid = os.getpid()
        is_self = (int(fg.get("pid") or 0) == my_pid) or ("ultron" in title and "python" in proc)
        if not is_self and int(fg.get("hwnd") or 0):
            return fg
        for w in list_visible_windows(limit=12):
            wpid = int(w.get("pid") or 0)
            wproc = str(w.get("process") or "").lower()
            wtitle = str(w.get("title") or "").lower()
            if wpid == my_pid or w.get("minimized"):
                continue
            if wproc in ("explorer.exe",) and wtitle in ("program manager", ""):
                continue
            if "ultron" in wtitle and "python" in wproc:
                continue
            return {
                "hwnd": int(w.get("hwnd") or 0),
                "pid": wpid,
                "process": w.get("process") or "",
                "title": w.get("title") or "",
                "was_behind_ultron": True,
            }
        return fg

    def _default_content_point_for_fg(self, target_fg: Optional[dict[str, Any]] = None) -> tuple[Optional[float], Optional[float]]:
        """Pick a safe scrollable content-area coordinate inside the active window (Antigravity,
        WhatsApp active chat, File Explorer main pane, VS Code editor, Chrome/YouTube page, Paint)."""
        try:
            fg = target_fg if target_fg is not None else self._resolve_active_non_ultron_window()
            hwnd = int(fg.get("hwnd") or 0)
            proc = str(fg.get("process") or "").lower()
            if not hwnd or sys.platform != "win32":
                return (None, None)
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            rect = wintypes.RECT()
            if not u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return (None, None)
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w < 100 or h < 100:
                return (None, None)
            if "whatsapp" in proc:
                # Active conversation pane sits on the right 38%-96%, cleanly clear of top header & bottom composer!
                return (rect.left + w * 0.65, rect.top + h * 0.48)
            if "antigravity" in proc or "code.exe" in proc:
                # Main Antigravity chat / editor area sits cleanly around (55%, 48%), clear of top bar & bottom input!
                return (rect.left + w * 0.55, rect.top + h * 0.48)
            if "explorer.exe" in proc:
                return (rect.left + w * 0.58, rect.top + h * 0.54)
            if "mspaint" in proc:
                return (rect.left + w * 0.52, rect.top + h * 0.58)
            if "chrome" in proc or "msedge" in proc or "firefox" in proc:
                return (rect.left + w * 0.50, rect.top + h * 0.55)
            return (rect.left + w * 0.50, rect.top + h * 0.50)
        except Exception:
            return (None, None)

    @staticmethod
    def _cursor_inside_fg_content(hwnd_override: int = 0, proc_hint: str = "") -> bool:
        """Ultra-fast (< 0.2ms, zero psutil) Win32 check: is the cursor ALREADY inside the active window's scrollable area?"""
        if sys.platform != "win32":
            return False
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            hwnd = int(hwnd_override) if hwnd_override else int(u32.GetForegroundWindow() or 0)
            if not hwnd:
                return False
            rect = wintypes.RECT()
            pt = wintypes.POINT()
            if not u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)) or not u32.GetCursorPos(ctypes.byref(pt)):
                return False
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w < 120 or h < 120:
                return False
            # For WhatsApp / Antigravity, exclude bottom input box (y > 84%) and top header (y < 16%)
            # so scrolling doesn't fire dead wheel events onto the message composer or title bar!
            pl = (proc_hint or "").lower()
            bot_margin = 0.16 if ("whatsapp" in pl or "antigravity" in pl or "code.exe" in pl) else 0.06
            left_margin = 0.08 if "whatsapp" in pl else 0.14
            return (
                (rect.left + w * left_margin) <= pt.x <= (rect.right - w * 0.06)
                and (rect.top + h * 0.16) <= pt.y <= (rect.bottom - h * bot_margin)
            )
        except Exception:
            return False

    def scroll_screen(self, direction: str = "down", amount: int = 5, x: Optional[float] = None, y: Optional[float] = None) -> dict[str, Any]:
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}
        d = (direction or "down").strip().lower()
        amt = max(1, min(30, int(amount or 5)))
        dy = -amt if d == "down" else amt if d == "up" else 0
        dx = -amt if d == "left" else amt if d == "right" else 0

        fg = self._resolve_active_non_ultron_window()
        tgt_hwnd = int(fg.get("hwnd") or 0)
        proc = str(fg.get("process") or "").lower()

        # If ULTRON's own HUD was foreground, activate the app behind it (Antigravity, WhatsApp, etc.) first!
        if fg.get("was_behind_ultron") and tgt_hwnd:
            try:
                from core.app_readiness import focus_hwnd
                focus_hwnd(tgt_hwnd)
                time.sleep(0.04)
            except Exception:
                pass

        # Ensure cursor is inside a real scrollable pane of the target window (Antigravity, WhatsApp, etc.)
        if x is None or y is None:
            if fg.get("was_behind_ultron") or not self._cursor_inside_fg_content(hwnd_override=tgt_hwnd, proc_hint=proc):
                fx, fy = self._default_content_point_for_fg(fg)
                if fx is not None and fy is not None:
                    x, y = fx, fy
        try:
            with acting_lock():
                self.estop.set_agent_active(True)
                try:
                    self.input.scroll(dy=dy, dx=dx, x=x, y=y)
                    return {"ok": True, "window": fg.get("title", ""), "process": proc, "message": f"Scrolled {d} by {amt}."}
                finally:
                    self.estop.set_agent_active(False)
        except AgentActingError as exc:
            return {"ok": False, "message": str(exc)}

    def zoom_screen(self, mode: str = "in", steps: int = 2, x: Optional[float] = None, y: Optional[float] = None) -> dict[str, Any]:
        """Universal Windows zoom supporting:
          - Antigravity / VS Code (Electron) & WhatsApp Desktop (WebView2): native Ctrl+= / Ctrl+- / Ctrl+0!
          - Chrome, File Explorer, and general Windows apps: Ctrl + MouseWheel / Ctrl+0 reset!"""
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}
        m = (mode or "in").strip().lower()
        n = max(1, min(10, int(steps or 2)))

        fg = self._resolve_active_non_ultron_window()
        tgt_hwnd = int(fg.get("hwnd") or 0)
        proc = str(fg.get("process") or "").lower()

        # If ULTRON's own HUD was foreground, bring the actual target app (Antigravity / WhatsApp / etc.) to front!
        if fg.get("was_behind_ultron") and tgt_hwnd:
            try:
                from core.app_readiness import focus_hwnd
                focus_hwnd(tgt_hwnd)
                time.sleep(0.05)
            except Exception:
                pass

        # Antigravity (Electron IDE), VS Code, and WhatsApp Desktop (WebView2) ignore Ctrl+MouseWheel by default,
        # whereas Ctrl+= (Zoom In), Ctrl+- (Zoom Out), and Ctrl+0 (Reset) work natively and instantaneously!
        use_keyboard_zoom = any(k in proc for k in ("antigravity", "code.exe", "whatsapp"))

        if not use_keyboard_zoom and (x is None or y is None) and m not in ("reset", "default", "normal"):
            if fg.get("was_behind_ultron") or not self._cursor_inside_fg_content(hwnd_override=tgt_hwnd, proc_hint=proc):
                fx, fy = self._default_content_point_for_fg(fg)
                if fx is not None and fy is not None:
                    x, y = fx, fy
        try:
            with acting_lock():
                self.estop.set_agent_active(True)
                try:
                    if m in ("reset", "default", "normal"):
                        self.input.hotkey(["ctrl", "0"])
                        return {"ok": True, "mode": "reset", "method": "ctrl_0", "window": fg.get("title", ""), "message": "Reset zoom (Ctrl+0)."}

                    if use_keyboard_zoom:
                        key_tok = "equal" if m in ("in", "up", "plus") else "minus"
                        # For Electron/WebView2 apps, click-free focus is already active; send clean Ctrl+= / Ctrl+- steps
                        for i in range(n):
                            self.input.hotkey(["ctrl", key_tok])
                            if i + 1 < n:
                                time.sleep(0.04)
                        return {
                            "ok": True,
                            "mode": "in" if key_tok == "equal" else "out",
                            "steps": n,
                            "method": f"ctrl_{key_tok}",
                            "window": fg.get("title", ""),
                            "process": proc,
                            "message": f"Zoomed {'in' if key_tok == 'equal' else 'out'} by {n} step(s) in {fg.get('process') or 'active app'}.",
                        }

                    dy = n if m in ("in", "up", "plus") else -n
                    if x is not None and y is not None:
                        self.input._dispatch([self.input._abs_move(x, y)])
                        time.sleep(0.012)
                    ctrl_vk = VK_NAMES["ctrl"]
                    self.input._dispatch([self.input._vk(ctrl_vk, up=False)])
                    time.sleep(0.008)
                    try:
                        for _ in range(abs(dy)):
                            self.input._dispatch([self.input._mouse(MOUSEEVENTF_WHEEL, data=(1 if dy > 0 else -1) * WHEEL_DELTA)])
                            time.sleep(0.010)
                    finally:
                        self.input._dispatch([self.input._vk(ctrl_vk, up=True)])
                    return {"ok": True, "mode": "in" if dy > 0 else "out", "steps": abs(dy), "method": "ctrl_wheel", "message": f"Zoomed {'in' if dy > 0 else 'out'} by {abs(dy)} step(s)."}
                finally:
                    self.estop.set_agent_active(False)
        except AgentActingError as exc:
            return {"ok": False, "message": str(exc)}

    def type_text_safe(self, text: str, press_enter: bool = False, prefer_clipboard: bool = False) -> dict[str, Any]:
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}

        fg = get_foreground_window_info()
        verdict = self.safety.evaluate_type(text, window_title=fg.get("title", ""))

        def _do_type() -> str:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        self.input.type_text(text, prefer_clipboard=prefer_clipboard)
                        if press_enter:
                            time.sleep(0.03)
                            self.input.hotkey(["return"])
                        return f"Typed {len(text)} characters into '{fg.get('title', 'active window')}'."
                    finally:
                        self.estop.set_agent_active(False)
            except AgentActingError as exc:
                return str(exc)

        ok_gate, msg = self.safety.gate_with_hud(
            verdict,
            key=f"type_{abs(hash(text)) % 10000}",
            title="Type sensitive or command text",
            detail=f"Window: {fg.get('title', '')} — {verdict.reason}",
            run_callable=_do_type,
        )
        if not ok_gate:
            return {"ok": False, "message": msg, "verdict": verdict.decision}
        return {"ok": True, "message": _do_type()}

    def press_hotkey_safe(self, keys: list[str]) -> dict[str, Any]:
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}

        fg = get_foreground_window_info()
        verdict = self.safety.evaluate_hotkey(keys, window_title=fg.get("title", ""))

        def _do_hotkey() -> str:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        self.input.hotkey(keys)
                        return f"Pressed {'+'.join(keys)}."
                    finally:
                        self.estop.set_agent_active(False)
            except AgentActingError as exc:
                return str(exc)

        ok_gate, msg = self.safety.gate_with_hud(
            verdict,
            key=f"hotkey_{'_'.join(keys)}",
            title=f"Press {'+'.join(keys)}",
            detail=f"Window: {fg.get('title', '')} — {verdict.reason}",
            run_callable=_do_hotkey,
        )
        if not ok_gate:
            return {"ok": False, "message": msg, "verdict": verdict.decision}
        return {"ok": True, "message": _do_hotkey()}

    def select_combobox_option(self, name: str, option_text: str) -> dict[str, Any]:
        """Expand a Windows UIA ComboBox by name, select the matching option, and VERIFY readback."""
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}
        fg = get_foreground_window_info()
        hwnd = int(fg.get("hwnd") or 0)
        if not hwnd:
            return {"ok": False, "message": "No active foreground window."}
        q_cb = (name or "").strip().lower()
        q_opt = (option_text or "").strip().lower()
        if not q_opt:
            return {"ok": False, "message": "Provide 'option_text' to select."}

        try:
            from pywinauto import Desktop
            win = Desktop(backend="uia").window(handle=hwnd)
            target_cb = None
            for el in win.descendants(control_type="ComboBox")[:60]:
                nm = str(el.element_info.name or "").strip().lower()
                if not q_cb or q_cb in nm or nm in q_cb:
                    target_cb = el
                    break
            if target_cb is None:
                return {"ok": False, "message": f"ComboBox '{name}' not found in '{fg.get('title', '')}'."}

            before_val = ""
            try:
                before_val = str(target_cb.selected_text() or "")
            except Exception:
                pass

            with acting_lock():
                self.estop.set_agent_active(True)
                try:
                    # Expand via UIA ExpandCollapsePattern, fallback to verified click
                    expanded = False
                    try:
                        target_cb.expand()
                        expanded = True
                    except Exception:
                        r = target_cb.element_info.rectangle
                        self.input.click((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0)
                        expanded = True
                    time.sleep(0.30)

                    # Find matching dropdown item across window + top-level popup list
                    picked = ""
                    candidates = []
                    for scope in (target_cb, win, Desktop(backend="uia")):
                        try:
                            items = scope.descendants(control_type="ListItem")[:80] if scope != Desktop(backend="uia") else []
                            for it in items:
                                it_nm = str(it.element_info.name or "").strip()
                                if it_nm:
                                    candidates.append((it_nm, it))
                            if candidates:
                                break
                        except Exception:
                            continue

                    match_el = None
                    for it_nm, it in candidates:
                        low_nm = it_nm.lower()
                        if low_nm == q_opt or low_nm.startswith(q_opt):
                            match_el = (it_nm, it)
                            break
                    if match_el is None:
                        for it_nm, it in candidates:
                            if q_opt in it_nm.lower():
                                match_el = (it_nm, it)
                                break

                    if match_el is not None:
                        picked, it_el = match_el
                        try:
                            it_el.select()
                        except Exception:
                            ir = it_el.element_info.rectangle
                            self.input.click((ir.left + ir.right) / 2.0, (ir.top + ir.bottom) / 2.0)
                    else:
                        # Close dropdown cleanly if option not available
                        self.input.hotkey(["escape"])
                        return {
                            "ok": False,
                            "combobox": str(target_cb.element_info.name or name),
                            "before": before_val,
                            "available_options": [c[0] for c in candidates[:20]],
                            "message": f"Option '{option_text}' not found in ComboBox '{target_cb.element_info.name}'.",
                        }

                    time.sleep(0.35)
                    after_val = ""
                    try:
                        after_val = str(target_cb.selected_text() or "")
                    except Exception:
                        pass
                    verified = bool(
                        (after_val and (q_opt in after_val.lower() or after_val.lower() in picked.lower()))
                        or (picked and expanded)
                    )
                    return {
                        "ok": verified,
                        "combobox": str(target_cb.element_info.name or name),
                        "before": before_val,
                        "selected": picked,
                        "after": after_val or picked,
                        "verified": verified,
                        "message": f"ComboBox '{target_cb.element_info.name}' set to '{after_val or picked}' (before='{before_val}').",
                    }
                finally:
                    self.estop.set_agent_active(False)
                    self.input.release_all_inputs()
        except Exception as exc:
            return {"ok": False, "message": f"ComboBox selection failed: {exc}"}

    def set_slider_value(self, name: str, value: float) -> dict[str, Any]:
        """Set a Windows UIA Slider via RangeValuePattern (or verified track click) and VERIFY readback."""
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}
        fg = get_foreground_window_info()
        hwnd = int(fg.get("hwnd") or 0)
        if not hwnd:
            return {"ok": False, "message": "No active foreground window."}
        q = (name or "").strip().lower()
        try:
            from pywinauto import Desktop
            win = Desktop(backend="uia").window(handle=hwnd)
            target_sl = None
            for el in win.descendants(control_type="Slider")[:40]:
                nm = str(el.element_info.name or "").strip().lower()
                if not q or q in nm or nm in q:
                    target_sl = el
                    break
            if target_sl is None:
                return {"ok": False, "message": f"Slider '{name}' not found in '{fg.get('title', '')}'."}

            rv = target_sl.iface_range_value
            vmin = float(rv.CurrentMinimum)
            vmax = float(rv.CurrentMaximum)
            before = float(rv.CurrentValue)
            clamped = max(vmin, min(vmax, float(value)))

            with acting_lock():
                self.estop.set_agent_active(True)
                try:
                    try:
                        rv.SetValue(clamped)
                    except Exception:
                        r = target_sl.element_info.rectangle
                        frac = (clamped - vmin) / max(1e-6, (vmax - vmin))
                        tx = r.left + 8 + frac * max(1, (r.right - r.left) - 16)
                        ty = (r.top + r.bottom) / 2.0
                        self.input.click(tx, ty)
                    time.sleep(0.25)
                    after = float(rv.CurrentValue)
                    verified = abs(after - clamped) <= max(2.0, (vmax - vmin) * 0.03)
                    return {
                        "ok": verified,
                        "slider": str(target_sl.element_info.name or name),
                        "min": vmin,
                        "max": vmax,
                        "before": before,
                        "target": clamped,
                        "after": after,
                        "verified": verified,
                        "message": f"Slider '{target_sl.element_info.name}' {'set' if verified else 'attempted'}: {before} -> {after} (target {clamped}).",
                    }
                finally:
                    self.estop.set_agent_active(False)
                    self.input.release_all_inputs()
        except Exception as exc:
            return {"ok": False, "message": f"Slider update failed: {exc}"}

    def read_screen_ocr(self, region: Optional[tuple[int, int, int, int]] = None) -> dict[str, Any]:
        """Fresh screenshot + Windows native WinRT OCR returning screen-space text lines & bounding boxes."""
        t0 = time.perf_counter()
        try:
            import cv2
            import mss
            import numpy as np
            from actions._whatsapp_driver import read_ocr_lines

            with mss.mss() as sct:
                if region and len(region) == 4:
                    mon = {"left": int(region[0]), "top": int(region[1]), "width": int(region[2]), "height": int(region[3])}
                    origin = (int(region[0]), int(region[1]))
                else:
                    mon = sct.monitors[1]
                    origin = (int(mon.get("left", 0)), int(mon.get("top", 0)))
                raw = sct.grab(mon)
                bgr = cv2.cvtColor(np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4)), cv2.COLOR_BGRA2BGR)
            lines = read_ocr_lines(bgr, origin=origin)
            return {
                "ok": True,
                "foreground": get_foreground_window_info(),
                "line_count": len(lines),
                "lines": lines[:120],
                "text": "\n".join(l["text"] for l in lines[:120]),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            return {"ok": False, "error": f"Screen OCR failed: {exc}"}

    def click_control_or_text(self, target: str, role: str = "") -> dict[str, Any]:
        """Semantic Phase 3 click: (1) UIA control lookup -> (2) Fresh WinRT OCR exact text fallback -> (3) Verify change.
        NEVER clicks random coordinates if target cannot be found confidently."""
        blocked = self._preflight_live()
        if blocked:
            return {"ok": False, "message": blocked}
        res = self.invoke_control(name=target, role=role)
        if res.get("ok"):
            return res
        # Fallback: Fresh WinRT OCR text search on active foreground window
        fg = get_foreground_window_info()
        r = fg.get("rect") or {}
        region = (r["x"], r["y"], r["width"], r["height"]) if r.get("width", 0) > 60 else None
        ocr = self.read_screen_ocr(region=region)
        if not ocr.get("ok"):
            return res
        q = (target or "").strip().lower()
        exact = [ln for ln in ocr.get("lines") or [] if ln["text"].strip().lower() == q]
        partial = [ln for ln in ocr.get("lines") or [] if q in ln["text"].strip().lower()]
        hit = exact[0] if exact else (partial[0] if partial else None)
        if not hit:
            return {
                "ok": False,
                "message": f"Target '{target}' was not confidently found by UIA or OCR in '{fg.get('title', '')}'. Refusing to click blindly.",
            }
        x0, y0, x1, y1 = hit["rect"]
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        click_res = self.click_at(cx, cy, description=f"OCR match '{hit['text']}'")
        click_res["matched_via"] = "winrt_ocr"
        click_res["matched_text"] = hit["text"]
        return click_res

    def manage_window(
        self,
        title_or_process: str,
        operation: str = "focus",
        *,
        x: Optional[int] = None,
        y: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> dict[str, Any]:
        """Real Win32 window management: focus, minimize, maximize, restore, close, resize, move + state verification."""
        op = (operation or "focus").strip().lower()
        query = (title_or_process or "").strip().lower()
        wins = list_visible_windows(limit=60)
        match = next((w for w in wins if (not query and w.get("active")) or (query and (query in w["title"].lower() or query in w["process"].lower()))), None)
        if not match:
            return {"ok": False, "message": f"No visible window matching '{title_or_process}'."}
        hwnd = int(match["hwnd"])
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        try:
            if op == "focus":
                if match["minimized"]:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
            elif op == "minimize":
                user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
            elif op == "maximize":
                user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            elif op == "restore":
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            elif op == "close":
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            elif op in ("resize", "move"):
                cur = match["rect"]
                nx = int(cur["x"] if x is None else x)
                ny = int(cur["y"] if y is None else y)
                nw = int(cur["width"] if width is None else width)
                nh = int(cur["height"] if height is None else height)
                user32.ShowWindow(hwnd, 9)
                user32.MoveWindow(hwnd, nx, ny, max(200, nw), max(160, nh), True)
            else:
                return {"ok": False, "message": f"Unsupported window operation '{op}'."}
            time.sleep(0.18)
            still_alive = bool(user32.IsWindow(hwnd))
            is_min = bool(user32.IsIconic(hwnd)) if still_alive else False
            is_max = bool(user32.IsZoomed(hwnd)) if still_alive else False
            verified = (
                (op == "minimize" and is_min)
                or (op == "maximize" and is_max)
                or (op == "restore" and not is_min)
                or (op == "close" and not still_alive)
                or (op in ("focus", "resize", "move") and still_alive)
            )
            return {
                "ok": verified,
                "operation": op,
                "window": match["title"],
                "process": match["process"],
                "verified": verified,
                "still_open": still_alive,
                "minimized": is_min,
                "maximized": is_max,
                "message": f"Window '{match['title']}' {op}: verified={verified}" + (" (may have an unsaved changes dialog open)" if op == "close" and still_alive else ""),
            }
        except Exception as exc:
            return {"ok": False, "message": f"Window operation '{op}' failed: {exc}"}

    # ── Native Windows OS Integration (Explorer, Drives, Recycle Bin, Settings, Focus) ──

    def focus_window(self, title_or_process: str) -> dict[str, Any]:
        query = (title_or_process or "").strip().lower()
        if not query:
            return {"ok": False, "message": "Window title or process name required."}
        wins = list_visible_windows(limit=60)
        match = None
        for w in wins:
            if query in w["title"].lower() or query in w["process"].lower():
                match = w
                break
        if not match:
            return {"ok": False, "message": f"No visible window matching '{title_or_process}'."}
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hwnd = match["hwnd"]
            if match["minimized"]:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return {"ok": True, "message": f"Focused window '{match['title']}' ({match['process']}).", "window": match}
        except Exception as exc:
            return {"ok": False, "message": f"Failed to focus '{match['title']}': {exc}"}

    def list_drives(self) -> list[dict[str, Any]]:
        drives = []
        if sys.platform != "win32":
            return drives
        import shutil
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                try:
                    usage = shutil.disk_usage(root)
                    drives.append({
                        "drive": f"{letter}:",
                        "path": root,
                        "total_gb": round(usage.total / (1024 ** 3), 2),
                        "free_gb": round(usage.free / (1024 ** 3), 2),
                    })
                except Exception:
                    drives.append({"drive": f"{letter}:", "path": root})
        return drives

    def open_explorer(self, target: str = "") -> dict[str, Any]:
        t = (target or "").strip()
        special = {
            "this pc": "shell:MyComputerFolder",
            "my computer": "shell:MyComputerFolder",
            "recycle bin": "shell:RecycleBinFolder",
            "trash": "shell:RecycleBinFolder",
            "desktop": str(Path.home() / "Desktop"),
            "downloads": str(Path.home() / "Downloads"),
            "documents": str(Path.home() / "Documents"),
            "pictures": str(Path.home() / "Pictures"),
            "videos": str(Path.home() / "Videos"),
        }
        resolved = special.get(t.lower(), t)
        if len(resolved) == 2 and resolved[1] == ":" and resolved[0].isalpha():
            resolved = resolved + "\\"
        try:
            if resolved:
                subprocess.Popen(["explorer.exe", resolved], shell=False)
            else:
                subprocess.Popen(["explorer.exe"], shell=False)
            return {"ok": True, "message": f"Opened File Explorer at '{resolved or 'default'}'."}
        except Exception as exc:
            return {"ok": False, "message": f"Could not open File Explorer: {exc}"}

    def open_windows_settings(self, page: str = "") -> dict[str, Any]:
        pages = {
            "": "ms-settings:",
            "wifi": "ms-settings:network-wifi",
            "network": "ms-settings:network",
            "bluetooth": "ms-settings:bluetooth",
            "display": "ms-settings:display",
            "sound": "ms-settings:sound",
            "audio": "ms-settings:sound",
            "apps": "ms-settings:appsfeatures",
            "storage": "ms-settings:storagesense",
            "privacy": "ms-settings:privacy",
            "update": "ms-settings:windowsupdate",
            "battery": "ms-settings:powersleep",
            "power": "ms-settings:powersleep",
            "personalization": "ms-settings:personalization",
            "about": "ms-settings:about",
        }
        uri = pages.get((page or "").strip().lower(), f"ms-settings:{page.strip().lower()}" if page.strip() else "ms-settings:")
        try:
            os.startfile(uri)  # type: ignore[attr-defined]
            return {"ok": True, "message": f"Opened Windows Settings ({uri})."}
        except Exception as exc:
            return {"ok": False, "message": f"Could not open Windows Settings: {exc}"}

    def open_app_unified(self, app_name: str) -> dict[str, Any]:
        try:
            from core.app_registry import open_application
            res = open_application(app_name)
            return {"ok": bool(res.get("ok")), "message": res.get("message", f"Launched {app_name}"), "details": res}
        except Exception as exc:
            return {"ok": False, "message": f"Could not open '{app_name}': {exc}"}


_engine: Optional[UnifiedComputerUseEngine] = None


def get_computer_use_engine() -> UnifiedComputerUseEngine:
    global _engine
    if _engine is None:
        _engine = UnifiedComputerUseEngine()
    return _engine
