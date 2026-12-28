"""
core/window_manager_agent.py — PHASE 36: Reliable Windows 11 Window, Multitasking & Python App Manager.

Strictly distinguishes:
  - Minimize (SW_MINIMIZE -> IsIconic() == True; NEVER terminates process!)
  - Restore (SW_RESTORE + AttachThreadInput foreground -> IsIconic() == False)
  - Maximize (SW_MAXIMIZE -> IsZoomed() == True)
  - Close window (graceful WM_CLOSE -> IsWindow() == False; reports unsaved dialog honestly)
  - Exit / Terminate process (NEVER used when minimizing!)

Tracks previously minimized windows for `restore_all()` and identifies running Python
applications by script name, PID, and HWND without launching duplicate instances.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Optional

from core.app_readiness import focus_hwnd
from core.screen_intelligence_agent import (
    WindowIdentity,
    enumerate_visible_windows,
    get_screen_intelligence_agent,
    inspect_window_identity,
)

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010

_PROTECTED_PROCESSES = frozenset({
    "explorer.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
    "searchhost.exe", "textinputhost.exe", "lockapp.exe", "applicationframehost.exe",
})


class WindowManagerAgent:
    """Centralized, verified Windows 11 window & Python-app multitasking manager."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._minimized_batch: list[int] = []
        self.screen = get_screen_intelligence_agent()

    def list_windows(self, limit: int = 50) -> list[dict[str, Any]]:
        return [w.to_dict() for w in enumerate_visible_windows(limit=limit)]

    def list_python_apps(self, include_self: bool = False) -> list[dict[str, Any]]:
        """Discover running Python GUI/windowed applications with script name, PID, and HWND."""
        import psutil
        my_pid = os.getpid()
        wins = enumerate_visible_windows(limit=80)
        py_wins: list[dict[str, Any]] = []
        for w in wins:
            if w.process_name.lower() not in ("python.exe", "pythonw.exe"):
                continue
            if not include_self and w.pid == my_pid:
                continue
            cmdline: list[str] = []
            script_name = ""
            try:
                cmdline = psutil.Process(w.pid).cmdline()
                for arg in cmdline[1:]:
                    if arg.lower().endswith((".py", ".pyw")):
                        script_name = os.path.basename(arg)
                        break
            except Exception:
                pass
            py_wins.append({
                **w.to_dict(),
                "script_name": script_name,
                "cmdline": " ".join(cmdline[:4]),
            })
        return py_wins

    def _resolve_target(self, target: str | int, *, include_python_scripts: bool = True) -> Optional[WindowIdentity]:
        if isinstance(target, int):
            return inspect_window_identity(target)
        q = (target or "").strip().lower()
        if not q:
            return self.screen.get_active_window()
        wins = enumerate_visible_windows(limit=80)

        # Common friendly aliases
        alias_map = {
            "chrome": ("chrome.exe", "google chrome"),
            "edge": ("msedge.exe", "microsoft edge"),
            "notepad": ("notepad.exe", "notepad"),
            "paint": ("mspaint.exe", "paint"),
            "explorer": ("explorer.exe", "file explorer"),
            "file explorer": ("explorer.exe", "file explorer"),
            "settings": ("applicationframehost.exe", "settings"),
            "vscode": ("code.exe", "visual studio code"),
            "vs code": ("code.exe", "visual studio code"),
            "whatsapp": ("whatsapp.root.exe", "whatsapp"),
            "calculator": ("applicationframehost.exe", "calculator"),
        }
        proc_hint, title_hint = alias_map.get(q, ("", ""))

        # 1. Exact/alias process + title match
        for w in wins:
            pl = w.process_name.lower()
            tl = w.title.lower()
            if proc_hint and pl == proc_hint and (not title_hint or title_hint in tl or pl != "applicationframehost.exe"):
                return w
        # 2. Substring in title or process name
        for w in wins:
            if q in w.title.lower() or q in w.process_name.lower() or q == w.app_name.lower():
                return w
        # 3. Running Python app script name match
        if include_python_scripts:
            for pw in self.list_python_apps(include_self=False):
                if q in (pw.get("script_name") or "").lower() or q in (pw.get("cmdline") or "").lower() or q in ("python", "python app"):
                    return inspect_window_identity(int(pw["hwnd"]))
        return None

    def minimize(self, target: str | int) -> dict[str, Any]:
        """Minimize target window WITHOUT terminating its process, and verify IsIconic() == True."""
        t0 = time.perf_counter()
        win = self._resolve_target(target)
        if win is None:
            return {"ok": False, "verified": False, "operation": "minimize", "error": f"No visible window matching '{target}'."}
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.ShowWindow(wintypes.HWND(win.hwnd), SW_MINIMIZE)
        time.sleep(0.22)
        still_alive = bool(u32.IsWindow(wintypes.HWND(win.hwnd)))
        is_min = bool(u32.IsIconic(wintypes.HWND(win.hwnd))) if still_alive else False
        self.screen.invalidate_cache("window_minimize")
        verified = still_alive and is_min
        return {
            "ok": verified,
            "verified": verified,
            "operation": "minimize",
            "hwnd": win.hwnd,
            "pid": win.pid,
            "title": win.title,
            "process": win.process_name,
            "minimized": is_min,
            "process_alive": still_alive,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Minimized '{win.title}' (verified={verified}, process kept running).",
        }

    def restore(self, target: str | int, *, focus: bool = True) -> dict[str, Any]:
        """Restore a minimized/maximized window and optionally bring it to foreground; verify IsIconic() == False."""
        t0 = time.perf_counter()
        win = self._resolve_target(target)
        if win is None:
            return {"ok": False, "verified": False, "operation": "restore", "error": f"No window matching '{target}'."}
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.ShowWindow(wintypes.HWND(win.hwnd), SW_RESTORE)
        if focus:
            focus_hwnd(win.hwnd)
        time.sleep(0.22)
        still_alive = bool(u32.IsWindow(wintypes.HWND(win.hwnd)))
        is_min = bool(u32.IsIconic(wintypes.HWND(win.hwnd))) if still_alive else True
        is_fg = int(u32.GetForegroundWindow() or 0) == win.hwnd
        self.screen.invalidate_cache("window_restore")
        verified = still_alive and (not is_min)
        return {
            "ok": verified,
            "verified": verified,
            "operation": "restore",
            "hwnd": win.hwnd,
            "pid": win.pid,
            "title": win.title,
            "process": win.process_name,
            "minimized": is_min,
            "foreground": is_fg,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Restored '{win.title}' (minimized={is_min}, foreground={is_fg}).",
        }

    def maximize(self, target: str | int) -> dict[str, Any]:
        t0 = time.perf_counter()
        win = self._resolve_target(target)
        if win is None:
            return {"ok": False, "verified": False, "operation": "maximize", "error": f"No window matching '{target}'."}
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.ShowWindow(wintypes.HWND(win.hwnd), SW_MAXIMIZE)
        focus_hwnd(win.hwnd)
        time.sleep(0.22)
        is_max = bool(u32.IsZoomed(wintypes.HWND(win.hwnd)))
        self.screen.invalidate_cache("window_maximize")
        return {
            "ok": is_max,
            "verified": is_max,
            "operation": "maximize",
            "hwnd": win.hwnd,
            "title": win.title,
            "maximized": is_max,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Maximized '{win.title}' (verified={is_max}).",
        }

    def switch_to(self, target: str | int) -> dict[str, Any]:
        """Bring target window to the foreground (restoring if minimized) and verify foreground HWND."""
        res = self.restore(target, focus=True)
        res["operation"] = "switch"
        return res

    def close_window(self, target: str | int, *, wait_s: float = 1.5) -> dict[str, Any]:
        """Gracefully close a window via WM_CLOSE (never forcefully kills process) and verify it closed."""
        t0 = time.perf_counter()
        win = self._resolve_target(target)
        if win is None:
            return {"ok": False, "verified": False, "operation": "close", "error": f"No window matching '{target}'."}
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.PostMessageW(wintypes.HWND(win.hwnd), WM_CLOSE, 0, 0)
        deadline = time.monotonic() + max(0.3, float(wait_s))
        closed = False
        while time.monotonic() < deadline:
            if not u32.IsWindow(wintypes.HWND(win.hwnd)):
                closed = True
                break
            time.sleep(0.12)
        self.screen.invalidate_cache("window_close")
        return {
            "ok": closed,
            "verified": closed,
            "operation": "close",
            "hwnd": win.hwnd,
            "title": win.title,
            "process": win.process_name,
            "closed": closed,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": (
                f"Closed window '{win.title}' cleanly."
                if closed
                else f"Sent close request to '{win.title}', but window stayed open (likely prompting to save changes)."
            ),
        }

    def minimize_all(
        self,
        *,
        only_hwnds: Optional[list[int]] = None,
        exclude_hwnds: Optional[set[int]] = None,
        exclude_titles: tuple[str, ...] = ("ultron",),
    ) -> dict[str, Any]:
        """Minimize all eligible non-minimized user windows WITHOUT terminating any processes.
        Saves minimized HWNDs so `restore_all()` can restore them cleanly."""
        t0 = time.perf_counter()
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        excl_h = set(exclude_hwnds or ())
        excl_t = tuple(t.lower() for t in exclude_titles if t)
        my_pid = os.getpid()

        wins = enumerate_visible_windows(limit=80)
        targets: list[WindowIdentity] = []
        for w in wins:
            if only_hwnds is not None:
                if w.hwnd in only_hwnds and not w.minimized:
                    targets.append(w)
                continue
            if w.minimized or w.hwnd in excl_h or w.pid == my_pid:
                continue
            if w.process_name.lower() in _PROTECTED_PROCESSES and w.title.lower() in ("", "program manager"):
                continue
            if any(et in w.title.lower() for et in excl_t):
                continue
            targets.append(w)

        minimized_ok: list[dict[str, Any]] = []
        for w in targets:
            u32.ShowWindow(wintypes.HWND(w.hwnd), SW_MINIMIZE)
        time.sleep(0.28)
        for w in targets:
            alive = bool(u32.IsWindow(wintypes.HWND(w.hwnd)))
            is_min = bool(u32.IsIconic(wintypes.HWND(w.hwnd))) if alive else False
            if alive and is_min:
                minimized_ok.append({"hwnd": w.hwnd, "title": w.title, "process": w.process_name})

        with self._lock:
            self._minimized_batch = [m["hwnd"] for m in minimized_ok]
        self.screen.invalidate_cache("minimize_all")
        return {
            "ok": len(minimized_ok) == len(targets),
            "verified": len(minimized_ok) == len(targets),
            "operation": "minimize_all",
            "targeted_count": len(targets),
            "minimized_count": len(minimized_ok),
            "minimized_windows": minimized_ok,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Minimized {len(minimized_ok)}/{len(targets)} eligible window(s) without terminating any processes.",
        }

    def restore_all(self) -> dict[str, Any]:
        """Restore all windows minimized in the most recent `minimize_all()` call."""
        t0 = time.perf_counter()
        with self._lock:
            batch = list(self._minimized_batch)
        if not batch:
            return {"ok": False, "operation": "restore_all", "message": "No previously minimized window batch recorded."}
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        restored = 0
        for h in batch:
            if u32.IsWindow(wintypes.HWND(h)):
                u32.ShowWindow(wintypes.HWND(h), SW_RESTORE)
                restored += 1
        time.sleep(0.25)
        self.screen.invalidate_cache("restore_all")
        return {
            "ok": restored > 0,
            "verified": restored > 0,
            "operation": "restore_all",
            "restored_count": restored,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Restored {restored} window(s).",
        }

    def show_desktop(self) -> dict[str, Any]:
        from core.input_control_agent import get_input_control_agent
        res = get_input_control_agent().hotkey(["win", "d"])
        return {"ok": res.ok, "operation": "show_desktop", "message": "Toggled Windows Show Desktop (Win+D)."}


_win_mgr: Optional[WindowManagerAgent] = None


def get_window_manager_agent() -> WindowManagerAgent:
    global _win_mgr
    if _win_mgr is None:
        _win_mgr = WindowManagerAgent()
    return _win_mgr
