"""
core/app_readiness.py — Event-Driven Windows 11 Application Readiness Manager (Phase 4).

Eliminates premature clicks/keystrokes while heavy apps (WhatsApp Desktop, Chrome,
VS Code, Microsoft Store, Photoshop, File Explorer) are still loading.

Behavior:
  - Already open & responsive -> returns IMMEDIATELY (~1-5 ms, zero fixed sleep!).
  - Launching / loading       -> monitors real Win32 windows, checks OS responsiveness
    via SendMessageTimeoutW(WM_NULL, SMTO_ABORTIFHUNG), filters tiny splash windows,
    and optionally verifies live UIA controls via OpenSky helper before proceeding.
  - Genuine failure           -> reports exact timeout/process/window error honestly.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Optional

SMTO_ABORTIFHUNG = 0x0002
WM_NULL = 0x0000
DWMWA_CLOAKED = 14


@dataclass
class ReadinessReport:
    ready: bool
    app_name: str
    already_running: bool = False
    hwnd: int = 0
    pid: int = 0
    title: str = ""
    process_name: str = ""
    responding: bool = False
    active: bool = False
    wait_ms: float = 0.0
    uia_controls: int = 0
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "app_name": self.app_name,
            "already_running": self.already_running,
            "hwnd": self.hwnd,
            "pid": self.pid,
            "title": self.title,
            "process_name": self.process_name,
            "responding": self.responding,
            "active": self.active,
            "wait_ms": round(self.wait_ms, 2),
            "uia_controls": self.uia_controls,
            "rect": list(self.rect),
            "error": self.error,
        }


def is_window_responding(hwnd: int, timeout_ms: int = 250) -> bool:
    """True if the window's message loop replies to WM_NULL within timeout_ms."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        res = ctypes.c_ulong(0)
        ok = user32.SendMessageTimeoutW(
            wintypes.HWND(hwnd),
            WM_NULL,
            0,
            0,
            SMTO_ABORTIFHUNG,
            int(timeout_ms),
            ctypes.byref(res),
        )
        return bool(ok)
    except Exception:
        return False


def _find_matching_windows(
    process_names: tuple[str, ...] = (),
    title_patterns: tuple[str, ...] = (),
    min_width: int = 260,
    min_height: int = 180,
) -> list[dict[str, Any]]:
    """Enumerate visible, non-cloaked, non-splash top-level Windows matching process or title."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    fg = int(user32.GetForegroundWindow() or 0)
    procs_low = {p.lower() for p in process_names if p}
    pats_low = tuple(p.lower() for p in title_patterns if p)
    hits: list[dict[str, Any]] = []

    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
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
        if not title:
            return True

        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w, h = rect.right - rect.left, rect.bottom - rect.top
        minimized = bool(user32.IsIconic(hwnd))
        if not minimized and (w < min_width or h < min_height):
            return True  # Skip tiny splash/helper overlays

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pname = ""
        try:
            import psutil
            pname = psutil.Process(int(pid.value)).name().lower()
        except Exception:
            pass

        title_l = title.lower()
        proc_match = bool(procs_low and pname in procs_low)
        # When process_names is provided, only fall back to title_patterns for UWP host processes
        # (never match IDEs, browsers, or terminals whose window title happens to mention the app name!).
        allow_title_fallback = (not procs_low) or (pname in ("applicationframehost.exe", "wwahost.exe", ""))
        title_match = bool(allow_title_fallback and pats_low and any(pat in title_l for pat in pats_low))
        if proc_match or title_match:
            hits.append({
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "process_name": pname,
                "title": title,
                "foreground": int(hwnd) == fg,
                "minimized": minimized,
                "rect": (rect.left, rect.top, w, h),
                "score": (3 if proc_match else 0) + (2 if title_match else 0) + (1 if int(hwnd) == fg else 0),
            })
        return True

    user32.EnumWindows(ENUMPROC(_cb), 0)
    hits.sort(key=lambda d: d["score"], reverse=True)
    return hits


def focus_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = wintypes.HWND(int(hwnd))
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)  # SW_RESTORE
            time.sleep(0.08)
        fg = user32.GetForegroundWindow()
        if int(fg or 0) == int(hwnd):
            return True
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        tgt_tid = user32.GetWindowThreadProcessId(h, None)
        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
                attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
            user32.BringWindowToTop(h)
            user32.ShowWindow(h, 5)  # SW_SHOW
            user32.SetForegroundWindow(h)
            if int(user32.GetForegroundWindow() or 0) != int(hwnd):
                # Win32 foreground lock fallback: momentary ALT tap + TOPMOST toggle
                user32.keybd_event(0x12, 0, 0, 0)
                user32.keybd_event(0x12, 0, 2, 0)
                user32.SetWindowPos(h, wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_TOPMOST
                user32.SetWindowPos(h, wintypes.HWND(-2), 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_NOTOPMOST
                user32.SetForegroundWindow(h)
                time.sleep(0.05)
        finally:
            if attached_tgt:
                user32.AttachThreadInput(cur_tid, tgt_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return int(user32.GetForegroundWindow() or 0) == int(hwnd)
    except Exception:
        return False


def wait_for_window_ready(
    app_name: str,
    *,
    process_names: tuple[str, ...] = (),
    title_patterns: tuple[str, ...] = (),
    timeout_s: float = 15.0,
    poll_s: float = 0.15,
    focus: bool = True,
    verify_uia: bool = False,
    min_width: int = 260,
    min_height: int = 180,
) -> ReadinessReport:
    """Wait dynamically until the target application's real window is visible,
    OS-responsive, focused (if requested), and optionally UIA-populated.
    Returns immediately with ~1-5 ms latency if already open & ready."""
    t0 = time.perf_counter()
    pats = title_patterns or (app_name.lower(),)
    deadline = time.monotonic() + max(0.5, timeout_s)
    already_checked = False
    first_poll_found = False

    while True:
        matches = _find_matching_windows(
            process_names=process_names,
            title_patterns=pats,
            min_width=min_width,
            min_height=min_height,
        )
        if not already_checked:
            already_checked = True
            first_poll_found = bool(matches)

        if matches:
            best = matches[0]
            hwnd = best["hwnd"]
            if focus and (best["minimized"] or not best["foreground"]):
                focus_hwnd(hwnd)
            resp_ok = is_window_responding(hwnd, timeout_ms=250)
            if resp_ok:
                uia_count = 0
                uia_ready = True
                if verify_uia:
                    try:
                        from core.autonomous_computer_use import OpenSkyUIAClient
                        snap = OpenSkyUIAClient(timeout_s=1.2).snapshot(named=False)
                        if snap and isinstance(snap.get("controls"), list):
                            uia_count = len(snap["controls"])
                        else:
                            # If time remains, allow one more brief settle pass for splash->UI transition
                            uia_ready = (time.monotonic() + 0.5) >= deadline
                    except Exception:
                        uia_ready = True
                if uia_ready:
                    user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
                    is_fg = bool(user32 and int(user32.GetForegroundWindow() or 0) == hwnd)
                    return ReadinessReport(
                        ready=True,
                        app_name=app_name,
                        already_running=first_poll_found,
                        hwnd=hwnd,
                        pid=best["pid"],
                        title=best["title"],
                        process_name=best["process_name"],
                        responding=True,
                        active=is_fg,
                        wait_ms=(time.perf_counter() - t0) * 1000.0,
                        uia_controls=uia_count,
                        rect=best["rect"],
                    )

        if time.monotonic() >= deadline:
            break
        time.sleep(poll_s)

    return ReadinessReport(
        ready=False,
        app_name=app_name,
        already_running=first_poll_found,
        wait_ms=(time.perf_counter() - t0) * 1000.0,
        error=f"'{app_name}' did not present a responsive window within {timeout_s:.1f}s.",
    )
