"""
core/input_control_agent.py — PRIORITY 2: Advanced Mouse and Keyboard Control Agent.

Centralized, single-owner Windows 11 input controller for ALL ULTRON agents.
Receives verified targets from `ScreenIntelligenceAgent`, enforces coordinate/DPI/focus
validation, tracks key-down & mouse-button states, supports task ownership & cancellation,
and guarantees `release_all_inputs()` on every exit or error path.

Integrates directly with:
  - `core/screen_intelligence_agent.py` (fresh target & post-action change detection)
  - `core/safety_gate.py` (`SafetyGate`, `acting_lock`, `EmergencyStopController`, `OUR_TAG`)
  - `core/autonomous_computer_use.py` (`Win32InputExecutor` low-level `SendInput` backend)
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
import unicodedata
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Optional

from core.app_readiness import focus_hwnd
from core.autonomous_computer_use import (
    BUTTON_DOWN,
    BUTTON_UP,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_RIGHTUP,
    VK_NAMES,
    Win32InputExecutor,
    _ensure_dpi_aware,
)
from core.safety_gate import (
    AgentActingError,
    SafetyVerdict,
    acting_lock,
    get_emergency_stop,
    get_safety_gate,
)
from core.screen_intelligence_agent import (
    DetectedControl,
    ScreenChangeReport,
    ScreenIntelligenceAgent,
    ScreenSnapshot,
    WindowIdentity,
    get_screen_intelligence_agent,
    inspect_window_identity,
)

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


@dataclass
class InputOperationResult:
    ok: bool
    operation: str
    message: str = ""
    coordinates: Optional[tuple[int, int]] = None
    target_control: Optional[dict[str, Any]] = None
    window_identity: Optional[dict[str, Any]] = None
    focus_verified: bool = False
    focus_lost: bool = False
    cancelled: bool = False
    safety_decision: str = "allow"
    typed_text: str = ""
    observed_text: str = ""
    unicode_intact: Optional[bool] = None
    duplicate_detected: bool = False
    screen_changed: Optional[bool] = None
    change_report: Optional[dict[str, Any]] = None
    before_snapshot: Optional[ScreenSnapshot] = field(default=None, repr=False)
    after_snapshot: Optional[ScreenSnapshot] = field(default=None, repr=False)
    recovery_hint: str = ""
    elapsed_ms: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "operation": self.operation,
            "message": self.message,
            "coordinates": list(self.coordinates) if self.coordinates else None,
            "target_control": self.target_control,
            "window_identity": self.window_identity,
            "focus_verified": self.focus_verified,
            "focus_lost": self.focus_lost,
            "cancelled": self.cancelled,
            "safety_decision": self.safety_decision,
            "typed_text": self.typed_text,
            "observed_text": self.observed_text,
            "unicode_intact": self.unicode_intact,
            "duplicate_detected": self.duplicate_detected,
            "screen_changed": self.screen_changed,
            "change_report": self.change_report,
            "recovery_hint": self.recovery_hint,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "extra": self.extra,
        }


def _get_cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _clipboard_read() -> Optional[str]:
    try:
        import pyperclip
        return pyperclip.paste()
    except Exception:
        return None


def _clipboard_write(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        return False


def _detect_duplicate_typing(expected: str, observed: str) -> bool:
    """Detect accidental double-paste or repeated character injection."""
    exp = (expected or "").strip()
    obs = (observed or "").strip()
    if not exp or not obs:
        return False
    if len(exp) >= 3 and obs == (exp + exp):
        return True
    if len(exp) >= 4 and obs.count(exp) >= 2 and len(obs) >= len(exp) * 2:
        return True
    # Check doubled-every-char artifact (e.g. "HHeelllloo")
    doubled = "".join(ch * 2 for ch in exp)
    if len(exp) >= 3 and doubled in obs:
        return True
    return False


class MouseKeyboardControlAgent:
    """PRIORITY 2: Centralized Mouse & Keyboard Control Agent with ownership, DPI/coord intelligence,
    focus verification, Unicode integrity checks, cancellation, and safe state release."""

    def __init__(
        self,
        *,
        screen_agent: Optional[ScreenIntelligenceAgent] = None,
        executor: Optional[Win32InputExecutor] = None,
    ) -> None:
        _ensure_dpi_aware()
        self.screen = screen_agent or get_screen_intelligence_agent()
        self.executor = executor or Win32InputExecutor()
        self.safety = get_safety_gate()
        self.estop = get_emergency_stop()

        self._op_lock = threading.RLock()
        self._owner_task_id: Optional[str] = None
        self._cancelled_tasks: set[str] = set()
        self._held_keys: set[int] = set()
        self._held_buttons: set[str] = set()
        self._state_lock = threading.Lock()
        self._action_seq: int = 0
        self._completed_actions: dict[str, tuple[float, dict[str, Any]]] = {}

    def _next_action_id(self, task_id: Optional[str] = None, action_id: Optional[str] = None) -> str:
        with self._state_lock:
            self._action_seq += 1
            if action_id:
                return str(action_id)
            prefix = f"{task_id}:" if task_id else "act_"
            return f"{prefix}{self._action_seq}"

    def _check_duplicate_action(self, dedup_key: str) -> Optional[dict[str, Any]]:
        if not dedup_key:
            return None
        now = time.monotonic()
        with self._state_lock:
            # Prune entries older than 12s
            stale = [k for k, (ts, _) in self._completed_actions.items() if (now - ts) > 12.0]
            for k in stale:
                self._completed_actions.pop(k, None)
            hit = self._completed_actions.get(dedup_key)
            return dict(hit[1]) if hit is not None else None

    def _record_completed_action(self, dedup_key: str, meta: dict[str, Any]) -> None:
        if not dedup_key:
            return
        with self._state_lock:
            if len(self._completed_actions) >= 64:
                self._completed_actions.clear()
            self._completed_actions[dedup_key] = (time.monotonic(), dict(meta))

    # ── Ownership, Cancellation & Safe Input State Tracking (Section F/G) ────

    def acquire_ownership(self, task_id: str) -> None:
        with self._state_lock:
            self._owner_task_id = task_id
            self._cancelled_tasks.discard(task_id)

    def release_ownership(self, task_id: Optional[str] = None) -> None:
        with self._state_lock:
            if task_id is None or self._owner_task_id == task_id:
                self._owner_task_id = None

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        with self._state_lock:
            self._cancelled_tasks.add(task_id)
        rel = self.release_all_inputs()
        return {"ok": True, "cancelled_task": task_id, "released": rel}

    def is_cancelled(self, task_id: Optional[str] = None) -> bool:
        if self.estop.is_stopped():
            return True
        if task_id:
            with self._state_lock:
                if task_id in self._cancelled_tasks:
                    return True
        return False

    def get_held_input_states(self) -> dict[str, Any]:
        """Inspect both tracked and live Win32 AsyncKeyState for held modifiers/mouse buttons."""
        with self._state_lock:
            tracked_keys = sorted(self._held_keys)
            tracked_btns = sorted(self._held_buttons)
        live_mods: list[int] = []
        live_btns: list[str] = []
        if sys.platform == "win32":
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            for vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                if u32.GetAsyncKeyState(vk) & 0x8000:
                    live_mods.append(vk)
            for vk_m, name in ((0x01, "left"), (0x02, "right"), (0x04, "middle")):
                if u32.GetAsyncKeyState(vk_m) & 0x8000:
                    live_btns.append(name)
        return {
            "tracked_keys": tracked_keys,
            "tracked_buttons": tracked_btns,
            "live_modifiers": live_mods,
            "live_buttons": live_btns,
            "all_clear": not (tracked_keys or tracked_btns or live_mods or live_btns),
        }

    def release_all_inputs(self) -> dict[str, Any]:
        """Safely release every tracked AND live Win32 held key or mouse button."""
        released_keys: list[int] = []
        released_buttons: list[str] = []
        with self._state_lock:
            to_rel_keys = list(self._held_keys)
            to_rel_btns = list(self._held_buttons)
            self._held_keys.clear()
            self._held_buttons.clear()

        for vk in to_rel_keys:
            try:
                self.executor._dispatch([self.executor._vk(vk, up=True)])
                released_keys.append(vk)
            except Exception:
                pass
        for btn in to_rel_btns:
            try:
                if btn in BUTTON_UP:
                    self.executor._dispatch([self.executor._mouse(BUTTON_UP[btn])])
                    released_buttons.append(btn)
            except Exception:
                pass

        # Also run Win32 GetAsyncKeyState sweep for any externally stuck modifiers/buttons
        self.executor.release_all_inputs()
        post = self.get_held_input_states()
        return {
            "ok": True,
            "released_keys": released_keys,
            "released_buttons": released_buttons,
            "all_clear": post["all_clear"],
            "post_state": post,
        }

    # ── A. Coordinate Intelligence ───────────────────────────────────────────

    def virtual_desktop_bounds(self) -> dict[str, int]:
        if sys.platform != "win32":
            return {"left": 0, "top": 0, "width": 1920, "height": 1080, "right": 1920, "bottom": 1080}
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        l = int(u32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
        t = int(u32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
        w = int(u32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
        h = int(u32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
        return {"left": l, "top": t, "width": w, "height": h, "right": l + w, "bottom": t + h}

    def clamp_to_virtual_desktop(self, x: float, y: float) -> tuple[int, int, bool]:
        """Single unified virtual-desktop clamping (supports negative secondary-monitor coordinates)."""
        vd = self.virtual_desktop_bounds()
        rx, ry = int(round(x)), int(round(y))
        cx = max(vd["left"], min(vd["right"] - 1, rx))
        cy = max(vd["top"], min(vd["bottom"] - 1, ry))
        return cx, cy, (cx != rx or cy != ry)

    def physical_to_virtual_normalized(self, x: float, y: float) -> tuple[int, int]:
        """Single coordinate conversion layer: physical desktop (incl. negative multi-monitor coords) -> SendInput [0..65535]."""
        vd = self.virtual_desktop_bounds()
        cx, cy, _ = self.clamp_to_virtual_desktop(x, y)
        nx = max(0, min(65535, int(round((cx - vd["left"]) * 65535.0 / max(1, vd["width"] - 1)))))
        ny = max(0, min(65535, int(round((cy - vd["top"]) * 65535.0 / max(1, vd["height"] - 1)))))
        return nx, ny

    def screenshot_to_physical(
        self,
        img_x: float,
        img_y: float,
        img_width: int,
        img_height: int,
        *,
        capture_bounds: Optional[dict[str, int]] = None,
    ) -> tuple[int, int]:
        """Single unified mapping from screenshot pixel coordinates to physical Windows desktop coordinates."""
        b = capture_bounds or self.virtual_desktop_bounds()
        sw = max(1, int(img_width))
        sh = max(1, int(img_height))
        bw = max(1, int(b.get("width", b.get("right", 0) - b.get("left", 0))))
        bh = max(1, int(b.get("height", b.get("bottom", 0) - b.get("top", 0))))
        px = b.get("left", 0) + (float(img_x) / sw) * bw
        py = b.get("top", 0) + (float(img_y) / sh) * bh
        cx, cy, _ = self.clamp_to_virtual_desktop(px, py)
        return cx, cy

    def viewport_to_physical(
        self,
        css_x: float,
        css_y: float,
        *,
        window_rect: dict[str, int],
        top_chrome_px: float = 0.0,
        border_x_px: float = 0.0,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
    ) -> tuple[int, int]:
        """Transform browser viewport CSS coordinates into clamped physical desktop pixels
        accounting for window offset, top Chrome UI height, Windows DPI, and browser zoom."""
        px = float(window_rect.get("left", 0)) + float(border_x_px) + float(css_x) * float(scale_x)
        py = float(window_rect.get("top", 0)) + float(top_chrome_px) + float(css_y) * float(scale_y)
        cx, cy, _ = self.clamp_to_virtual_desktop(px, py)
        return cx, cy

    def get_active_monitor(self, prefer_foreground: bool = True) -> dict[str, Any]:
        """Identify the ACTUAL active monitor dynamically (foreground non-ULTRON window -> cursor monitor -> primary).
        Returns exact live bounds, DPI, display scale, and center_x=(left+right)//2, center_y=(top+bottom)//2."""
        geom = self.get_desktop_geometry()
        monitors = geom.get("monitors") or []
        chosen = geom["primary_monitor"]
        source = "primary_fallback"
        if sys.platform == "win32" and monitors:
            try:
                import os as _os
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                MONITOR_DEFAULTTONEAREST = 2
                hmon = 0
                if prefer_foreground:
                    fg_hwnd = int(u32.GetForegroundWindow() or 0)
                    if fg_hwnd:
                        pid = wintypes.DWORD(0)
                        u32.GetWindowThreadProcessId(wintypes.HWND(fg_hwnd), ctypes.byref(pid))
                        if int(pid.value) != _os.getpid():
                            hmon = int(u32.MonitorFromWindow(wintypes.HWND(fg_hwnd), MONITOR_DEFAULTTONEAREST) or 0)
                            if hmon:
                                source = "foreground_window"
                if not hmon:
                    cx_cur, cy_cur = _get_cursor_pos()
                    pt = wintypes.POINT(cx_cur, cy_cur)
                    u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
                    u32.MonitorFromPoint.restype = wintypes.HMONITOR
                    hmon = int(u32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST) or 0)
                    if hmon:
                        source = "cursor_position"
                if hmon:
                    class _MI(ctypes.Structure):
                        _fields_ = [
                            ("cbSize", wintypes.DWORD),
                            ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT),
                            ("dwFlags", wintypes.DWORD),
                        ]
                    mi = _MI()
                    mi.cbSize = ctypes.sizeof(_MI)
                    if u32.GetMonitorInfoW(wintypes.HMONITOR(hmon), ctypes.byref(mi)):
                        for m in monitors:
                            if m["left"] == int(mi.rcMonitor.left) and m["top"] == int(mi.rcMonitor.top):
                                chosen = dict(m)
                                break
            except Exception:
                pass
        out = dict(chosen)
        out["center_x"] = (int(out["left"]) + int(out["right"])) // 2
        out["center_y"] = (int(out["top"]) + int(out["bottom"])) // 2
        out["active_source"] = source
        return out

    def get_active_window_center(self, skip_self: bool = True) -> Optional[tuple[int, int, dict[str, Any]]]:
        """Compute the exact center of the currently active (or top visible non-ULTRON) window."""
        import os as _os
        my_pid = _os.getpid()
        win = self.screen.get_active_window()
        if win is not None and skip_self and win.pid == my_pid:
            win = None
        if win is None or win.minimized:
            try:
                from core.autonomous_computer_use import list_visible_windows
                for w in list_visible_windows(limit=12):
                    if skip_self and int(w.get("pid") or 0) == my_pid:
                        continue
                    if w.get("minimized"):
                        continue
                    wr = w.get("rect") or {}
                    ww, wh = int(wr.get("width", 0)), int(wr.get("height", 0))
                    if ww >= 80 and wh >= 60:
                        left, top = int(wr["x"]), int(wr["y"])
                        right, bottom = left + ww, top + wh
                        cx, cy, _ = self.clamp_to_virtual_desktop((left + right) / 2.0, (top + bottom) / 2.0)
                        return cx, cy, {
                            "hwnd": int(w["hwnd"]),
                            "title": str(w.get("title") or ""),
                            "process": str(w.get("process") or ""),
                            "rect": {"left": left, "top": top, "right": right, "bottom": bottom, "width": ww, "height": wh},
                        }
            except Exception:
                pass
            return None
        r = win.rect
        cx, cy, _ = self.clamp_to_virtual_desktop((r["left"] + r["right"]) / 2.0, (r["top"] + r["bottom"]) / 2.0)
        return cx, cy, win.to_dict()

    def window_to_screen(self, window: WindowIdentity, rel_x: float, rel_y: float) -> tuple[int, int]:
        return int(round(window.rect["left"] + rel_x)), int(round(window.rect["top"] + rel_y))

    def screen_to_window(self, window: WindowIdentity, screen_x: float, screen_y: float) -> tuple[int, int]:
        return int(round(screen_x - window.rect["left"])), int(round(screen_y - window.rect["top"]))

    def logical_to_physical(self, x: float, y: float, dpi: int = 96) -> tuple[int, int]:
        scale = max(72, int(dpi)) / 96.0
        return int(round(x * scale)), int(round(y * scale))

    def physical_to_logical(self, x: float, y: float, dpi: int = 96) -> tuple[int, int]:
        scale = max(72, int(dpi)) / 96.0
        return int(round(x / scale)), int(round(y / scale))

    def validate_coordinates(
        self,
        x: float,
        y: float,
        *,
        window: Optional[WindowIdentity] = None,
        target_rect: Optional[dict[str, int]] = None,
    ) -> tuple[bool, str]:
        vd = self.virtual_desktop_bounds()
        ix, iy = int(round(x)), int(round(y))
        if ix < vd["left"] or ix >= vd["right"] or iy < vd["top"] or iy >= vd["bottom"]:
            return False, f"Coordinates ({ix},{iy}) are outside virtual desktop bounds {vd}."
        if target_rect is not None:
            if not (target_rect["left"] - 2 <= ix <= target_rect["right"] + 2 and target_rect["top"] - 2 <= iy <= target_rect["bottom"] + 2):
                return False, f"Coordinates ({ix},{iy}) fall outside target boundary {target_rect}."
        if window is not None and not window.minimized:
            wr = window.rect
            if not (wr["left"] - 8 <= ix <= wr["right"] + 8 and wr["top"] - 8 <= iy <= wr["bottom"] + 8):
                return False, f"Coordinates ({ix},{iy}) fall outside window '{window.title}' rect {wr}."
        return True, "Coordinates valid."

    def check_layout_drift(self, control: DetectedControl, live_window: Optional[WindowIdentity] = None) -> tuple[bool, str]:
        """Detect whether the window moved, resized, or DPI-changed since `control` was detected."""
        old_win = control.window_identity or {}
        old_hwnd = int(old_win.get("hwnd") or 0)
        if not old_hwnd:
            return False, ""
        cur = live_window or inspect_window_identity(old_hwnd)
        if cur is None:
            return True, f"Target window hwnd={old_hwnd} no longer exists."
        if cur.minimized:
            return True, f"Target window '{cur.title}' is minimized."
        old_r = old_win.get("rect") or {}
        if old_r:
            dx = abs(int(cur.rect["left"]) - int(old_r.get("left", 0)))
            dy = abs(int(cur.rect["top"]) - int(old_r.get("top", 0)))
            dw = abs(int(cur.rect["width"]) - int(old_r.get("width", 0)))
            dh = abs(int(cur.rect["height"]) - int(old_r.get("height", 0)))
            if dx > 6 or dy > 6 or dw > 8 or dh > 8:
                return True, f"Window '{cur.title}' moved/resized since screenshot (dx={dx}, dy={dy}, dw={dw}, dh={dh})."
        old_dpi = int(old_win.get("dpi") or 0)
        if old_dpi and cur.dpi and old_dpi != cur.dpi:
            return True, f"Window DPI changed from {old_dpi} to {cur.dpi}."
        return False, ""

    # ── B. Low-Level Synchronized Mouse Operations (all 17 ops) ──────────────

    def _preflight(self, task_id: Optional[str] = None) -> Optional[str]:
        if self.is_cancelled(task_id):
            return "Operation cancelled or halted by Emergency Stop."
        return None

    def move_immediate(
        self,
        x: float,
        y: float,
        *,
        clamp: bool = True,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """PHASE 4 Direct Fast Windows Cursor Positioning:
        ZERO LLM, ZERO OCR, ZERO screenshot overhead (< 20ms).
        Supports negative secondary-monitor coords, clamps safely to virtual desktop,
        sends tagged Win32 SendInput, verifies exact arrival via GetCursorPos(),
        and applies a 1px SetCursorPos micro-snap if 65535-space rounding deviates > 1px."""
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="move_immediate", message=err, cancelled=True)
        if clamp:
            ix, iy, was_clamped = self.clamp_to_virtual_desktop(x, y)
        else:
            valid, vmsg = self.validate_coordinates(x, y)
            if not valid:
                return InputOperationResult(ok=False, operation="move_immediate", message=vmsg)
            ix, iy, was_clamped = int(round(x)), int(round(y)), False

        with self._op_lock:
            self.executor.move(ix, iy)
            time.sleep(0.004)
            pos = _get_cursor_pos()
            if sys.platform == "win32" and (abs(pos[0] - ix) > 1 or abs(pos[1] - iy) > 1):
                try:
                    ctypes.windll.user32.SetCursorPos(int(ix), int(iy))
                    time.sleep(0.002)
                    pos = _get_cursor_pos()
                except Exception:
                    pass

        err_px = max(abs(pos[0] - ix), abs(pos[1] - iy))
        arrived = err_px <= 2
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return InputOperationResult(
            ok=arrived,
            operation="move_immediate",
            coordinates=pos,
            message=f"Moved cursor to {pos} (target=({ix},{iy}), err={err_px}px, {elapsed_ms:.1f}ms).",
            elapsed_ms=elapsed_ms,
            extra={
                "intended": [ix, iy],
                "actual": list(pos),
                "error_px": err_px,
                "clamped": was_clamped,
                "direct_fast_path": True,
            },
        )

    def move(self, x: float, y: float, *, task_id: Optional[str] = None) -> InputOperationResult:
        res = self.move_immediate(x, y, clamp=False, task_id=task_id)
        res.operation = "move"
        return res

    # ── Continuous Camera-Tracking Fast Path (Hand / Face / Eye Modes) ───────

    def move_tracking_cursor(
        self,
        x: float,
        y: float,
        *,
        task_id: Optional[str] = None,
    ) -> tuple[bool, tuple[int, int]]:
        """Ultra-low-latency (<0.3 ms) physical cursor update for 30-60 FPS camera tracking.

        Uses the single centralized Win32 SendInput executor with DPI-aware virtual
        desktop clamping, OUR_TAG tagging, and Emergency Stop gating — zero sleep stalls.
        """
        if self.is_cancelled(task_id):
            return False, _get_cursor_pos()
        ix, iy, _ = self.clamp_to_virtual_desktop(x, y)
        try:
            with self._op_lock:
                self.executor.move(ix, iy)
            return True, (ix, iy)
        except Exception:
            if sys.platform == "win32":
                try:
                    ctypes.windll.user32.SetCursorPos(int(ix), int(iy))
                    return True, (ix, iy)
                except Exception:
                    pass
            return False, _get_cursor_pos()

    def tracking_click(
        self,
        button: str = "left",
        *,
        double: bool = False,
        x: Optional[float] = None,
        y: Optional[float] = None,
        task_id: Optional[str] = None,
    ) -> bool:
        """Execute a verified single or double click through the centralized Win32 executor.

        Tracks held button state and guarantees button release even on interruption.
        """
        if self.is_cancelled(task_id):
            return False
        btn = str(button or "left").strip().lower()
        if btn not in BUTTON_DOWN or btn not in BUTTON_UP:
            btn = "left"
        clicks = 2 if double else 1
        with self._op_lock:
            if x is not None and y is not None:
                ix, iy, _ = self.clamp_to_virtual_desktop(x, y)
                try:
                    self.executor.move(ix, iy)
                except Exception:
                    pass
            for idx in range(clicks):
                if self.is_cancelled(task_id):
                    self.release_all_inputs()
                    return False
                if idx > 0:
                    time.sleep(0.045)
                with self._state_lock:
                    self._held_buttons.add(btn)
                try:
                    self.executor._dispatch([
                        self.executor._mouse(BUTTON_DOWN[btn]),
                        self.executor._mouse(BUTTON_UP[btn]),
                    ])
                except Exception:
                    try:
                        self.executor._dispatch([self.executor._mouse(BUTTON_UP[btn])])
                    except Exception:
                        pass
                    return False
                finally:
                    with self._state_lock:
                        self._held_buttons.discard(btn)
        return True

    def tracking_scroll(
        self,
        delta_steps: int,
        *,
        task_id: Optional[str] = None,
    ) -> bool:
        """Smooth vertical wheel scroll for camera-tracking gestures via centralized executor."""
        if delta_steps == 0 or self.is_cancelled(task_id):
            return False
        try:
            with self._op_lock:
                self.executor._dispatch([
                    self.executor._mouse(0x0800, 0, 0, int(delta_steps) * 40)
                ])
            return True
        except Exception:
            return False

    def smooth_move(self, x: float, y: float, *, duration_s: float = 0.026, steps: int = 4, task_id: Optional[str] = None) -> InputOperationResult:
        """Ultra-responsive, silky-smooth visible physical cursor glide (~22-35ms) with exact 1px landing verification."""
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="smooth_move", message=err, cancelled=True)
        tx, ty, _ = self.clamp_to_virtual_desktop(x, y)
        sx, sy = _get_cursor_pos()
        dist = ((tx - sx) ** 2 + (ty - sy) ** 2) ** 0.5
        if dist <= 2:
            return InputOperationResult(
                ok=True,
                operation="smooth_move",
                coordinates=(sx, sy),
                message=f"Cursor already at target ({tx},{ty}).",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                extra={"intended": [tx, ty], "actual": [sx, sy], "error_px": int(round(dist))},
            )
        n = 2 if dist < 24 else max(3, min(10, int(steps)))
        gap = max(0.003, min(0.014, float(duration_s) / n))
        with self._op_lock:
            for i in range(1, n + 1):
                if self.is_cancelled(task_id):
                    return InputOperationResult(ok=False, operation="smooth_move", cancelled=True, message="Smooth move cancelled.")
                # Smooth ease-out curve so cursor glides cleanly without overshoot
                t_norm = i / n
                eased = 1.0 - (1.0 - t_norm) * (1.0 - t_norm)
                self.executor.move(sx + (tx - sx) * eased, sy + (ty - sy) * eased)
                time.sleep(gap)
            pos = _get_cursor_pos()
            if sys.platform == "win32" and (abs(pos[0] - tx) > 1 or abs(pos[1] - ty) > 1):
                try:
                    ctypes.windll.user32.SetCursorPos(int(tx), int(ty))
                    time.sleep(0.001)
                    pos = _get_cursor_pos()
                except Exception:
                    pass
        err_px = max(abs(pos[0] - tx), abs(pos[1] - ty))
        arrived = err_px <= 2
        return InputOperationResult(
            ok=arrived,
            operation="smooth_move",
            coordinates=pos,
            message=f"Moved cursor from ({sx},{sy}) to {pos} (target=({tx},{ty}), err={err_px}px).",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            extra={"intended": [tx, ty], "actual": list(pos), "error_px": err_px},
        )

    def move_between_elements(
        self,
        targets: list[Any],
        *,
        dwell_s: float = 0.12,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Move the real visible cursor cleanly across a sequence of detected controls or (x, y) targets."""
        t0 = time.perf_counter()
        visited: list[dict[str, Any]] = []
        for idx, item in enumerate(targets or []):
            if self.is_cancelled(task_id):
                return InputOperationResult(ok=False, operation="move_between_elements", cancelled=True, message=f"Cancelled after {idx} stops.", extra={"visited": visited})
            if isinstance(item, (tuple, list)) and len(item) == 2:
                r = self.smooth_move(float(item[0]), float(item[1]), duration_s=0.09, steps=7, task_id=task_id)
                visited.append({"target": list(item), "actual": list(r.coordinates or (0, 0)), "ok": r.ok})
            elif isinstance(item, DetectedControl):
                r = self.smooth_move(item.bounding_rect["cx"], item.bounding_rect["cy"], duration_s=0.09, steps=7, task_id=task_id)
                visited.append({"target": item.visible_text or item.accessibility_name, "actual": list(r.coordinates or (0, 0)), "ok": r.ok})
            elif isinstance(item, str):
                r = self.move_to_named_or_xy(item, duration_s=0.09, immediate=False, task_id=task_id)
                visited.append({"target": item, "actual": list(r.coordinates or (0, 0)), "ok": r.ok})
            if dwell_s > 0:
                time.sleep(min(0.8, float(dwell_s)))
        ok_all = bool(visited) and all(v.get("ok") for v in visited)
        return InputOperationResult(
            ok=ok_all,
            operation="move_between_elements",
            coordinates=_get_cursor_pos(),
            message=f"Moved cursor across {len(visited)} element(s) (all_ok={ok_all}).",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            extra={"visited": visited},
        )

    def continuous_scroll(
        self,
        direction: str = "down",
        *,
        total_notches: int = 12,
        step_notches: int = 3,
        pause_s: float = 0.1,
        x: Optional[float] = None,
        y: Optional[float] = None,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Perform smooth continuous scrolling in increments with cancellation support."""
        t0 = time.perf_counter()
        sign = 1 if direction.strip().lower() == "up" else -1
        rem = max(1, abs(int(total_notches)))
        step = max(1, abs(int(step_notches)))
        scrolled = 0
        while rem > 0:
            if self.is_cancelled(task_id):
                return InputOperationResult(ok=False, operation="continuous_scroll", cancelled=True, message=f"Stopped scrolling after {scrolled} notches.")
            chunk = min(step, rem)
            self.scroll_vertical(sign * chunk, x=x, y=y, task_id=task_id)
            scrolled += chunk
            rem -= chunk
            if rem > 0:
                time.sleep(max(0.03, float(pause_s)))
        return InputOperationResult(
            ok=True,
            operation="continuous_scroll",
            coordinates=(int(x), int(y)) if (x is not None and y is not None) else _get_cursor_pos(),
            message=f"Continuously scrolled {direction} by {scrolled} notches.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def multi_select_items(self, points: list[tuple[float, float]], *, mode: str = "ctrl", task_id: Optional[str] = None) -> InputOperationResult:
        """Select multiple items using Ctrl+Click or Shift+Click with guaranteed modifier release."""
        t0 = time.perf_counter()
        if not points:
            return InputOperationResult(ok=False, operation="multi_select_items", message="No item points provided.")
        mod_key = "shift" if mode.strip().lower() == "shift" else "ctrl"
        mod_vk = VK_NAMES[mod_key]
        clicked = 0
        with self._op_lock:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        # Click first item normally, then hold modifier for remaining items
                        x0, y0 = points[0]
                        self.executor.click(x0, y0)
                        clicked += 1
                        time.sleep(0.06)
                        if len(points) > 1:
                            self.executor._dispatch([self.executor._vk(mod_vk, up=False)])
                            with self._state_lock:
                                self._held_keys.add(mod_vk)
                            time.sleep(0.04)
                            for px, py in points[1:]:
                                if self.is_cancelled(task_id):
                                    break
                                self.executor.click(px, py)
                                clicked += 1
                                time.sleep(0.06)
                    finally:
                        try:
                            self.executor._dispatch([self.executor._vk(mod_vk, up=True)])
                        finally:
                            with self._state_lock:
                                self._held_keys.discard(mod_vk)
                        self.estop.set_agent_active(False)
            except Exception as exc:
                self.release_all_inputs()
                return InputOperationResult(ok=False, operation="multi_select_items", message=f"Multi-select failed: {exc}")
        self.screen.invalidate_cache("multi_select")
        return InputOperationResult(
            ok=clicked == len(points),
            operation="multi_select_items",
            message=f"Multi-selected {clicked}/{len(points)} items using {mod_key}+click.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def drag_slider(
        self,
        slider_query_or_control: DetectedControl | str,
        *,
        target_percent: Optional[float] = None,
        direction: Optional[str] = None,  # "increase" | "decrease"
        step_percent: float = 20.0,
        hwnd: Optional[int] = None,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Phase 31 real manual cursor slider adjustment:
          1. Locate slider via ScreenIntelligenceAgent.
          2. Read current value & [min, max].
          3. Move real visible cursor to current slider thumb position.
          4. Drag smoothly along track to target position.
          5. Capture fresh UIA snapshot and verify slider value actually updated!"""
        t0 = time.perf_counter()
        if isinstance(slider_query_or_control, str):
            snap = self.screen.capture(mode="app_window" if hwnd else "active_window", hwnd=hwnd, include_uia=True, include_ocr=False)
            match = self.screen.find_target(slider_query_or_control, control_type="slider", snapshot=snap)
            if not match.found or match.target is None:
                return InputOperationResult(ok=False, operation="drag_slider", message=match.reason)
            ctrl = match.target
            target_hwnd = hwnd or (snap.target_window.hwnd if snap.target_window else None)
        else:
            ctrl = slider_query_or_control
            target_hwnd = hwnd or int((ctrl.window_identity or {}).get("hwnd") or 0) or None

        br = ctrl.bounding_rect
        vmin = float(ctrl.current_state.get("min") if ctrl.current_state.get("min") is not None else 0.0)
        vmax = float(ctrl.current_state.get("max") if ctrl.current_state.get("max") is not None else 100.0)
        vcur = float(ctrl.current_state.get("current") if ctrl.current_state.get("current") is not None else (vmin + vmax) / 2.0)
        span = max(1e-6, vmax - vmin)

        if target_percent is not None:
            pct = max(0.0, min(100.0, float(target_percent)))
            target_val = vmin + (pct / 100.0) * span
        elif direction and direction.lower() in ("decrease", "down", "left", "reduce"):
            target_val = max(vmin, vcur - (float(step_percent) / 100.0) * span)
        else:
            target_val = min(vmax, vcur + (float(step_percent) / 100.0) * span)

        pad = max(8, min(16, int(br["width"] * 0.04)))
        track_w = max(10, br["width"] - 2 * pad)
        cur_frac = max(0.0, min(1.0, (vcur - vmin) / span))
        tgt_frac = max(0.0, min(1.0, (target_val - vmin) / span))
        sx = br["left"] + pad + cur_frac * track_w
        tx = br["left"] + pad + tgt_frac * track_w
        cy = br["cy"]

        if target_hwnd:
            focus_hwnd(target_hwnd)
            time.sleep(0.1)

        self.smooth_move(sx, cy, duration_s=0.12, steps=8, task_id=task_id)
        drag_res = self.drag(sx, cy, tx, cy, steps=14, task_id=task_id)
        if not drag_res.ok:
            drag_res.operation = "drag_slider"
            return drag_res

        time.sleep(0.25)
        after_snap = self.screen.capture(mode="app_window" if target_hwnd else "active_window", hwnd=target_hwnd, include_uia=True, include_ocr=False)
        q_name = ctrl.accessibility_name or ctrl.visible_text or ""
        after_m = self.screen.find_target(q_name, control_type="slider", snapshot=after_snap)
        after_val = None
        if after_m.found and after_m.target and after_m.target.current_state.get("current") is not None:
            after_val = float(after_m.target.current_state["current"])
        changed_ok = (after_val is not None and abs(after_val - vcur) >= max(1.0, span * 0.02))
        if target_percent is not None and after_val is not None:
            changed_ok = abs(after_val - target_val) <= max(6.0, span * 0.10) or abs(after_val - vcur) >= max(1.0, span * 0.02)

        return InputOperationResult(
            ok=changed_ok,
            operation="drag_slider",
            coordinates=(int(round(tx)), int(round(cy))),
            target_control=ctrl.to_dict(),
            message=f"Dragged slider '{q_name or 'slider'}' visually from {vcur:.1f} -> {after_val if after_val is not None else 'unknown'} (target={target_val:.1f}).",
            extra={"before": vcur, "target": target_val, "after": after_val, "min": vmin, "max": vmax},
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def append_text(
        self,
        addition: str,
        *,
        expected_hwnd: Optional[int] = None,
        add_space: bool = True,
        press_enter: bool = False,
        verify_via_clipboard: bool = True,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Append text to the currently focused input field WITHOUT clearing existing content!"""
        t0 = time.perf_counter()
        if not addition:
            return InputOperationResult(ok=False, operation="append_text", message="Addition text cannot be empty.")
        if expected_hwnd:
            ok_fg, fg, msg = self.screen.verify_foreground_window(expected_hwnd=expected_hwnd)
            if not ok_fg:
                return InputOperationResult(ok=False, operation="append_text", focus_verified=False, message=f"Incorrect focus: {msg}")

        # Read existing text first without altering it
        prev_clip = _clipboard_read()
        _clipboard_write("__ULTRON_APPEND_CHECK__")
        time.sleep(0.04)
        self.select_all(task_id=task_id)
        time.sleep(0.05)
        self.copy(task_id=task_id)
        time.sleep(0.07)
        existing = _clipboard_read() or ""
        if existing == "__ULTRON_APPEND_CHECK__":
            existing = ""
        if isinstance(prev_clip, str):
            _clipboard_write(prev_clip)

        # Deselect & move caret to the very end so existing text stays untouched!
        self.press_key("end", task_id=task_id)
        time.sleep(0.05)

        prefix = " " if (add_space and existing and not existing.endswith((" ", "\n", "\t")) and not addition.startswith((" ", ",", ".", "!", "?"))) else ""
        to_type = prefix + addition
        res = self.type_text(
            to_type,
            expected_hwnd=expected_hwnd,
            press_enter=press_enter,
            clear_first=False,
            verify_via_clipboard=verify_via_clipboard,
            task_id=task_id,
        )
        res.operation = "append_text"
        expected_full = (existing + to_type).replace("\r\n", "\n")
        if verify_via_clipboard and res.observed_text:
            exp_nfc = unicodedata.normalize("NFC", expected_full.strip())
            obs_nfc = unicodedata.normalize("NFC", res.observed_text.strip())
            res.ok = (exp_nfc in obs_nfc) and (not existing.strip() or existing.strip() in obs_nfc)
            res.extra["before_text"] = existing
            res.extra["expected_full"] = expected_full
        res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return res

    def correct_text(
        self,
        old_phrase: str,
        new_phrase: str,
        *,
        expected_hwnd: Optional[int] = None,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Replace a specific previous phrase inside the active field while preserving all other text."""
        t0 = time.perf_counter()
        prev_clip = _clipboard_read()
        _clipboard_write("__ULTRON_CORRECT_CHECK__")
        self.select_all(task_id=task_id)
        time.sleep(0.05)
        self.copy(task_id=task_id)
        time.sleep(0.07)
        existing = _clipboard_read() or ""
        if isinstance(prev_clip, str):
            _clipboard_write(prev_clip)
        if existing == "__ULTRON_CORRECT_CHECK__" or old_phrase not in existing:
            self.press_key("end", task_id=task_id)
            return InputOperationResult(
                ok=False, operation="correct_text", observed_text=existing,
                message=f"Could not find phrase '{old_phrase}' in current text '{existing[:80]}'.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        updated = existing.replace(old_phrase, new_phrase, 1)
        res = self.type_text(updated, expected_hwnd=expected_hwnd, clear_first=True, verify_via_clipboard=True, task_id=task_id)
        res.operation = "correct_text"
        res.extra["before_text"] = existing
        res.extra["after_text"] = updated
        return res

    def hover(self, x: float, y: float, *, dwell_s: float = 0.1, task_id: Optional[str] = None) -> InputOperationResult:
        res = self.move(x, y, task_id=task_id)
        res.operation = "hover"
        if res.ok and dwell_s > 0:
            time.sleep(min(1.5, float(dwell_s)))
        return res

    def mouse_down(self, button: str = "left", x: Optional[float] = None, y: Optional[float] = None, *, task_id: Optional[str] = None) -> InputOperationResult:
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="mouse_down", message=err, cancelled=True)
        btn = button.lower()
        if x is not None and y is not None:
            valid, vmsg = self.validate_coordinates(x, y)
            if not valid:
                return InputOperationResult(ok=False, operation="mouse_down", message=vmsg)
        with self._op_lock:
            self.executor.mouse_down(btn, x, y)
            with self._state_lock:
                self._held_buttons.add(btn)
        return InputOperationResult(
            ok=True,
            operation="mouse_down",
            coordinates=_get_cursor_pos(),
            message=f"Mouse {btn} down.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def mouse_up(self, button: str = "left", x: Optional[float] = None, y: Optional[float] = None) -> InputOperationResult:
        t0 = time.perf_counter()
        btn = button.lower()
        with self._op_lock:
            self.executor.mouse_up(btn, x, y)
            with self._state_lock:
                self._held_buttons.discard(btn)
        return InputOperationResult(
            ok=True,
            operation="mouse_up",
            coordinates=_get_cursor_pos(),
            message=f"Mouse {btn} up.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def _raw_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        clicks: int = 1,
        description: str = "",
        task_id: Optional[str] = None,
        op_name: str = "click",
    ) -> InputOperationResult:
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation=op_name, message=err, cancelled=True)
        valid, vmsg = self.validate_coordinates(x, y)
        if not valid:
            return InputOperationResult(ok=False, operation=op_name, message=vmsg)

        verdict = self.safety.evaluate_ui_action(op_name, target_name=description or f"({int(x)},{int(y)})")
        if verdict.decision == "deny":
            return InputOperationResult(ok=False, operation=op_name, message=verdict.reason, safety_decision="deny")
        if verdict.decision == "confirm":
            return InputOperationResult(ok=False, operation=op_name, message=verdict.reason, safety_decision="confirm")

        ix, iy = int(round(x)), int(round(y))
        t_move = time.perf_counter()
        move_res = self.smooth_move(ix, iy, duration_s=0.012, steps=2, task_id=task_id)
        move_ms = round((time.perf_counter() - t_move) * 1000.0, 2)
        if not move_res.ok:
            return InputOperationResult(
                ok=False,
                operation=op_name,
                coordinates=move_res.coordinates,
                cancelled=move_res.cancelled,
                message=f"Refused {op_name}: cursor did not land on ({ix},{iy}) (actual={move_res.coordinates}).",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        t_click = time.perf_counter()
        with self._op_lock:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        # Button click at verified physical landing position
                        btn_l = button.lower()
                        if btn_l not in BUTTON_DOWN:
                            raise ValueError(f"Unsupported mouse button: {button}")
                        for i in range(max(1, clicks)):
                            if i:
                                time.sleep(0.025)
                            self.executor._dispatch([
                                self.executor._mouse(BUTTON_DOWN[btn_l]),
                                self.executor._mouse(BUTTON_UP[btn_l]),
                            ])
                    finally:
                        self.estop.set_agent_active(False)
            except AgentActingError as exc:
                return InputOperationResult(ok=False, operation=op_name, message=str(exc))
            except Exception as exc:
                self.release_all_inputs()
                return InputOperationResult(ok=False, operation=op_name, message=f"{op_name} failed: {exc}")
        click_ms = round((time.perf_counter() - t_click) * 1000.0, 2)

        self.screen.invalidate_cache(op_name)
        return InputOperationResult(
            ok=True,
            operation=op_name,
            coordinates=move_res.coordinates or (ix, iy),
            message=f"{op_name} ({button} x{clicks}) at ({ix},{iy}).",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            extra={"movement_ms": move_ms, "click_ms": click_ms, "landing_error_px": (move_res.extra or {}).get("error_px", 0)},
        )

    def click(self, x: float, y: float, *, button: str = "left", description: str = "", task_id: Optional[str] = None) -> InputOperationResult:
        return self._raw_click(x, y, button=button, clicks=1, description=description, task_id=task_id, op_name="click")

    def double_click(self, x: float, y: float, *, button: str = "left", description: str = "", task_id: Optional[str] = None) -> InputOperationResult:
        return self._raw_click(x, y, button=button, clicks=2, description=description, task_id=task_id, op_name="double_click")

    def right_click(self, x: float, y: float, *, description: str = "", task_id: Optional[str] = None) -> InputOperationResult:
        return self._raw_click(x, y, button="right", clicks=1, description=description, task_id=task_id, op_name="right_click")

    def middle_click(self, x: float, y: float, *, description: str = "", task_id: Optional[str] = None) -> InputOperationResult:
        return self._raw_click(x, y, button="middle", clicks=1, description=description, task_id=task_id, op_name="middle_click")

    def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        button: str = "left",
        steps: int = 14,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="drag", message=err, cancelled=True)
        for px, py in ((x1, y1), (x2, y2)):
            valid, vmsg = self.validate_coordinates(px, py)
            if not valid:
                return InputOperationResult(ok=False, operation="drag", message=vmsg)

        btn = button.lower()
        cancelled_mid = False
        with self._op_lock:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        self.executor.move(x1, y1)
                        time.sleep(0.02)
                        self.executor.mouse_down(btn)
                        with self._state_lock:
                            self._held_buttons.add(btn)
                        n_steps = max(2, int(steps))
                        for i in range(1, n_steps + 1):
                            if self.is_cancelled(task_id):
                                cancelled_mid = True
                                break
                            frac = i / n_steps
                            self.executor.move(x1 + (x2 - x1) * frac, y1 + (y2 - y1) * frac)
                            time.sleep(0.01)
                    finally:
                        try:
                            self.executor.mouse_up(btn)
                        finally:
                            with self._state_lock:
                                self._held_buttons.discard(btn)
                        self.estop.set_agent_active(False)
            except Exception as exc:
                self.release_all_inputs()
                return InputOperationResult(ok=False, operation="drag", message=f"Drag failed: {exc}")

        self.screen.invalidate_cache("drag")
        if cancelled_mid:
            self.release_all_inputs()
            return InputOperationResult(
                ok=False,
                operation="drag",
                cancelled=True,
                message="Drag interrupted and all mouse buttons safely released.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        return InputOperationResult(
            ok=True,
            operation="drag",
            coordinates=(int(round(x2)), int(round(y2))),
            message=f"Dragged ({int(x1)},{int(y1)}) -> ({int(x2)},{int(y2)}).",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def drop(self, x: float, y: float, *, button: str = "left", task_id: Optional[str] = None) -> InputOperationResult:
        m = self.move(x, y, task_id=task_id)
        u = self.mouse_up(button=button, x=x, y=y)
        self.screen.invalidate_cache("drop")
        return InputOperationResult(
            ok=m.ok and u.ok,
            operation="drop",
            coordinates=u.coordinates,
            message=f"Dropped at {u.coordinates}.",
        )

    def scroll_vertical(
        self,
        clicks: int,
        *,
        x: Optional[float] = None,
        y: Optional[float] = None,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="scroll_vertical", message=err, cancelled=True)
        if x is not None and y is not None:
            valid, vmsg = self.validate_coordinates(x, y)
            if not valid:
                return InputOperationResult(ok=False, operation="scroll_vertical", message=vmsg)
        with self._op_lock:
            self.executor.scroll(dy=int(clicks), dx=0, x=x, y=y)
        self.screen.invalidate_cache("scroll_vertical")
        return InputOperationResult(
            ok=True,
            operation="scroll_vertical",
            coordinates=(int(x), int(y)) if (x is not None and y is not None) else _get_cursor_pos(),
            message=f"Scrolled vertically by {clicks} notches.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def scroll_horizontal(
        self,
        clicks: int,
        *,
        x: Optional[float] = None,
        y: Optional[float] = None,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="scroll_horizontal", message=err, cancelled=True)
        with self._op_lock:
            self.executor.scroll(dy=0, dx=int(clicks), x=x, y=y)
        self.screen.invalidate_cache("scroll_horizontal")
        return InputOperationResult(
            ok=True,
            operation="scroll_horizontal",
            coordinates=(int(x), int(y)) if (x is not None and y is not None) else _get_cursor_pos(),
            message=f"Scrolled horizontally by {clicks} notches.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def select_text(self, x1: float, y1: float, x2: float, y2: float, *, task_id: Optional[str] = None) -> InputOperationResult:
        res = self.drag(x1, y1, x2, y2, button="left", steps=10, task_id=task_id)
        res.operation = "select_text"
        return res

    def drag_select(self, x1: float, y1: float, x2: float, y2: float, *, task_id: Optional[str] = None) -> InputOperationResult:
        res = self.drag(x1, y1, x2, y2, button="left", steps=10, task_id=task_id)
        res.operation = "drag_select"
        return res

    def scroll_smart(
        self,
        *,
        direction: str = "down",
        amount: int = 5,
        container: str = "",
        x: Optional[float] = None,
        y: Optional[float] = None,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Phase 8 Centralized Container-Aware Scrolling (vertical, horizontal, top, bottom).
        Moves real Windows cursor into the intended scroll container (left pane/sidebar vs main content)
        without clicking links, dispatches scroll through centralized InputControlAgent, and invalidates cache."""
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="scroll_smart", message=err, cancelled=True)

        d = (direction or "down").strip().lower()
        n = max(1, min(30, abs(int(amount or 5))))
        if d in ("little", "a little", "slightly"):
            d, n = "down", 3
        elif d in ("more", "lot", "further"):
            d, n = "down", 9

        # Resolve target scroll container coordinates dynamically if (x, y) not provided
        container_used = "cursor"
        if x is None or y is None:
            fg = self.screen.get_active_window()
            if fg is not None and not fg.minimized:
                try:
                    from core.universal_screen_grounder import get_universal_screen_grounder
                    gx, gy, clbl = get_universal_screen_grounder().resolve_scroll_container_point(
                        int(fg.hwnd), fg.to_dict(), container_hint=container
                    )
                    x, y = float(gx), float(gy)
                    container_used = clbl
                except Exception:
                    r = fg.rect
                    x, y = float((r["left"] + r["right"]) // 2), float((r["top"] + r["bottom"]) // 2)
                    container_used = "active_window"

        if d in ("top", "home", "start"):
            res = self.hotkey(["ctrl", "home"], task_id=task_id)
            res.operation = "scroll_smart"
            res.message = f"Scrolled to top ({container_used})."
            res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return res
        if d in ("bottom", "end"):
            res = self.hotkey(["ctrl", "end"], task_id=task_id)
            res.operation = "scroll_smart"
            res.message = f"Scrolled to bottom ({container_used})."
            res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return res

        if d in ("left", "right"):
            dx = -n if d == "left" else n
            res = self.scroll_horizontal(dx, x=x, y=y, task_id=task_id)
            res.operation = "scroll_smart"
            res.extra["container"] = container_used
            res.message = f"Scrolled {d} by {n} notches in {container_used}."
            return res

        dy = n if d == "up" else -n
        res = self.scroll_vertical(dy, x=x, y=y, task_id=task_id)
        res.operation = "scroll_smart"
        res.extra["container"] = container_used
        res.message = f"Scrolled {d} by {n} notches in {container_used}."
        return res

    def scroll_until_visible(
        self,
        query: str,
        *,
        direction: str = "down",
        max_scrolls: int = 6,
        notches_per_step: int = 5,
        container: str = "",
        click_when_found: bool = False,
        control_type: str = "",
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Phase 8 Smart Scroll-Until-Visible:
        1. Checks if target is ALREADY visible FIRST (NEVER scrolls if already visible!).
        2. Scrolls ONLY the intended container in bounded steps.
        3. Detects end-of-page via screenshot hash so it never scrolls endlessly.
        4. Stops immediately when the requested heading/link/video becomes visible (and clicks if requested)."""
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="scroll_until_visible", message=err, cancelled=True)
        q = (query or "").strip()
        if not q:
            return InputOperationResult(ok=False, operation="scroll_until_visible", message="Target query is required.")

        prev_hash = ""
        stagnant_steps = 0
        for step in range(max(0, int(max_scrolls)) + 1):
            if self.is_cancelled(task_id):
                return InputOperationResult(ok=False, operation="scroll_until_visible", cancelled=True, message="Cancelled during scroll_until_visible.")

            # Fast fresh check: UniversalScreenGrounder (local UIA/OpenCV) + Tier-0 C++ UIA + WinRT OCR
            # (NEVER scrolls if already visible!)
            import os as _os
            import re as _re
            fg = self.screen.get_active_window()
            fg_is_self = bool(fg and fg.pid == _os.getpid())
            hit_ctrl: Optional[DetectedControl] = None
            hit_clicks = 1
            cur_snap = None

            # 1. Local UniversalScreenGrounder check (handles Google Search results, Google Images/Videos, File Explorer!)
            if fg is not None and not fg_is_self and fg.hwnd:
                try:
                    from core.universal_screen_grounder import get_universal_screen_grounder
                    usg = get_universal_screen_grounder()
                    tw_dict = fg.to_dict()
                    _needs_img = bool(_re.search(
                        r"\b(?:image|thumbnail|picture|photo|logo|banner|poster|artwork|background)\b",
                        q.lower(),
                    ))
                    _bgr_s = None
                    _ori_s = (int(fg.rect["left"]), int(fg.rect["top"]))
                    if _needs_img:
                        cur_snap = self.screen.capture(
                            mode="app_window", hwnd=int(fg.hwnd),
                            include_uia=False, include_ocr=False, include_cv=False, use_cache=False,
                        )
                        if cur_snap.capture_ok and cur_snap.image_bgr is not None:
                            _bgr_s = cur_snap.image_bgr
                            _ori_s = cur_snap.origin
                    gt_s = usg.resolve_target(
                        q, hwnd=int(fg.hwnd), win_dict=tw_dict,
                        bgr=_bgr_s, origin=_ori_s, allow_som_vlm=False,
                    )
                    if gt_s is not None and gt_s.found and not gt_s.ambiguous and gt_s.rect:
                        hit_clicks = max(1, int(gt_s.recommended_clicks or 1))
                        hit_ctrl = DetectedControl(
                            element_id="el_usg_scroll_1",
                            app_identity=str(tw_dict.get("process_name") or "desktop"),
                            window_identity=tw_dict,
                            control_type=gt_s.control_type,
                            visible_text=gt_s.label[:120],
                            accessibility_name=gt_s.label[:120],
                            automation_id="",
                            bounding_rect=dict(gt_s.rect),
                            current_state={"timings_ms": gt_s.timings_ms, **gt_s.extra},
                            enabled=True,
                            visible=True,
                            confidence=gt_s.confidence,
                            screenshot_timestamp=time.time(),
                            identification_method=gt_s.method,
                            locator=f"usg:{gt_s.method}:{gt_s.label[:50]}",
                        )
                except Exception:
                    pass

            # 2. Fast C++ UIA check
            if hit_ctrl is None:
                hit_ctrl = self._fast_cpp_uia_find_target(q, fg_win=fg, fg_is_self=fg_is_self, control_type=control_type)

            # 3. Fresh UIA + WinRT OCR check
            if hit_ctrl is None:
                cur_snap = self.screen.capture(
                    mode="fullscreen" if fg_is_self else "active_window",
                    include_uia=True,
                    include_ocr=True,
                    include_cv=False,
                    use_cache=False,
                )
                m = self.screen.find_target(q, control_type=control_type, snapshot=cur_snap)
                if m.found and m.target is not None and not m.ambiguous:
                    hit_ctrl = m.target

            if hit_ctrl is not None:
                br = hit_ctrl.bounding_rect
                cx, cy = int(br["cx"]), int(br["cy"])
                if click_when_found:
                    # Direct verified click on the ALREADY-RESOLVED target (zero redundant double-scan!)
                    valid_c, vmsg_c = self.validate_coordinates(cx, cy, target_rect=br)
                    if not valid_c:
                        return InputOperationResult(ok=False, operation="scroll_until_visible", target_control=hit_ctrl.to_dict(), message=vmsg_c)
                    tgt_h = int((hit_ctrl.window_identity or {}).get("hwnd") or 0)
                    if tgt_h and sys.platform == "win32":
                        try:
                            from core.universal_screen_grounder import check_point_occlusion
                            unocc, _, top_t = check_point_occlusion(cx, cy, tgt_h)
                            if not unocc:
                                focus_hwnd(tgt_h)
                                time.sleep(0.04)
                                unocc, _, top_t = check_point_occlusion(cx, cy, tgt_h)
                                if not unocc:
                                    return InputOperationResult(
                                        ok=False, operation="scroll_until_visible", target_control=hit_ctrl.to_dict(),
                                        message=f"Target '{q}' became visible after {step} scroll(s) but is covered by '{top_t or 'another window'}'.",
                                        extra={"scroll_steps": step, "covered": True, "covering_window": top_t},
                                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                                    )
                        except Exception:
                            pass
                    op_n = "double_click" if hit_clicks == 2 else "click"
                    raw_c = self._raw_click(cx, cy, button="left", clicks=hit_clicks, description=hit_ctrl.visible_text or q, task_id=task_id, op_name=op_n)
                    raw_c.target_control = hit_ctrl.to_dict()
                    raw_c.window_identity = hit_ctrl.window_identity
                    raw_c.extra["scroll_steps"] = step
                    raw_c.extra["already_visible"] = (step == 0)
                    raw_c.elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    return raw_c
                return InputOperationResult(
                    ok=True,
                    operation="scroll_until_visible",
                    target_control=hit_ctrl.to_dict(),
                    coordinates=(cx, cy),
                    message=(
                        f"Target '{q}' is already visible (0 scrolls needed)."
                        if step == 0
                        else f"Found '{q}' after {step} scroll step(s) ({direction})."
                    ),
                    extra={"scroll_steps": step, "already_visible": step == 0},
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )

            if step >= max_scrolls:
                break

            # Detect end-of-scroll via compact frame hash
            if cur_snap is None:
                cur_snap = self.screen.capture(mode="active_window", include_uia=False, include_ocr=False, include_cv=False, use_cache=False)
            cur_hash = cur_snap.image_hash if (cur_snap and cur_snap.capture_ok) else ""
            if prev_hash and cur_hash and cur_hash == prev_hash:
                stagnant_steps += 1
                if stagnant_steps >= 2:
                    return InputOperationResult(
                        ok=False,
                        operation="scroll_until_visible",
                        message=f"Reached end of scrollable area after {step} step(s); '{q}' was not found.",
                        extra={"scroll_steps": step, "reached_boundary": True},
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    )
            else:
                stagnant_steps = 0
            prev_hash = cur_hash

            sres = self.scroll_smart(direction=direction, amount=notches_per_step, container=container, task_id=task_id)
            if not sres.ok:
                return sres
            time.sleep(0.16)

        return InputOperationResult(
            ok=False,
            operation="scroll_until_visible",
            message=f"Target '{q}' was not found after {max_scrolls} scroll step(s) ({direction}).",
            extra={"scroll_steps": max_scrolls},
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def scroll_to_target(
        self,
        query: str,
        *,
        control_type: str = "",
        direction: str = "down",
        max_scrolls: int = 8,
        notches_per_step: int = 3,
        scroll_at: Optional[tuple[float, float]] = None,
        allow_self_uia: bool = False,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Scroll incrementally until `ScreenIntelligenceAgent` locates the target."""
        t0 = time.perf_counter()
        dy = -abs(notches_per_step) if direction.lower() == "down" else abs(notches_per_step)
        for attempt in range(max_scrolls + 1):
            if self.is_cancelled(task_id):
                return InputOperationResult(ok=False, operation="scroll_to_target", cancelled=True, message="Cancelled during scroll_to_target.")
            m = self.screen.find_target(query, control_type=control_type, allow_self_uia=allow_self_uia)
            if m.found and m.target is not None:
                return InputOperationResult(
                    ok=True,
                    operation="scroll_to_target",
                    target_control=m.target.to_dict(),
                    coordinates=(m.target.bounding_rect["cx"], m.target.bounding_rect["cy"]),
                    message=f"Found target '{query}' after {attempt} scroll step(s).",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            if attempt < max_scrolls:
                sx, sy = scroll_at if scroll_at else (None, None)
                self.scroll_vertical(dy, x=sx, y=sy, task_id=task_id)
                time.sleep(0.22)
        return InputOperationResult(
            ok=False,
            operation="scroll_to_target",
            message=f"Target '{query}' not found after {max_scrolls} scroll steps ({direction}).",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def move_window(self, target_or_hwnd: Any, x: int, y: int) -> InputOperationResult:
        t0 = time.perf_counter()
        win = self.screen.find_window(hwnd=int(target_or_hwnd)) if isinstance(target_or_hwnd, int) else self.screen.find_window(app_or_title=str(target_or_hwnd))
        if win is None:
            return InputOperationResult(ok=False, operation="move_window", message=f"Window '{target_or_hwnd}' not found.")
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.ShowWindow(wintypes.HWND(win.hwnd), 9)
        u32.MoveWindow(wintypes.HWND(win.hwnd), int(x), int(y), max(200, win.rect["width"]), max(160, win.rect["height"]), True)
        time.sleep(0.12)
        self.screen.invalidate_cache("move_window")
        after = inspect_window_identity(win.hwnd)
        ok = bool(after and abs(after.rect["left"] - int(x)) <= 12 and abs(after.rect["top"] - int(y)) <= 12)
        return InputOperationResult(
            ok=ok,
            operation="move_window",
            window_identity=after.to_dict() if after else win.to_dict(),
            message=f"Moved '{win.title}' to ({x},{y}): verified={ok}.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def resize_window(self, target_or_hwnd: Any, width: int, height: int, *, x: Optional[int] = None, y: Optional[int] = None) -> InputOperationResult:
        t0 = time.perf_counter()
        win = self.screen.find_window(hwnd=int(target_or_hwnd)) if isinstance(target_or_hwnd, int) else self.screen.find_window(app_or_title=str(target_or_hwnd))
        if win is None:
            return InputOperationResult(ok=False, operation="resize_window", message=f"Window '{target_or_hwnd}' not found.")
        nx = win.rect["left"] if x is None else int(x)
        ny = win.rect["top"] if y is None else int(y)
        nw, nh = max(200, int(width)), max(160, int(height))
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.ShowWindow(wintypes.HWND(win.hwnd), 9)
        u32.MoveWindow(wintypes.HWND(win.hwnd), nx, ny, nw, nh, True)
        time.sleep(0.12)
        self.screen.invalidate_cache("resize_window")
        after = inspect_window_identity(win.hwnd)
        ok = bool(after and abs(after.rect["width"] - nw) <= 20 and abs(after.rect["height"] - nh) <= 20)
        return InputOperationResult(
            ok=ok,
            operation="resize_window",
            window_identity=after.to_dict() if after else win.to_dict(),
            message=f"Resized '{win.title}' to {nw}x{nh}: verified={ok}.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    # ── C. Verified Target Clicking Protocol (Pre-check + Post-check) ────────

    def click_target(
        self,
        target: DetectedControl | str,
        *,
        control_type: str = "",
        button: str = "left",
        clicks: int = 1,
        max_age_s: float = 2.5,
        auto_focus: bool = True,
        verify_change: bool = True,
        post_wait_s: float = 0.22,
        allow_self_uia: bool = False,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Execute Priority 2 Section C verified click protocol:
          1. Resolve DetectedControl from ScreenIntelligenceAgent (refuse ambiguous!).
          2. Check screenshot timestamp freshness (refresh if stale).
          3. Check target visibility.
          4. Check target enabled state.
          5. Verify intended app/window is foreground.
          6. Validate target coordinates & layout drift.
          7. Move cursor & execute click.
          8. Capture fresh post-click snapshot & inspect resulting interface change.
        """
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="click_target", message=err, cancelled=True)

        # 1. Resolve target from ScreenIntelligence if string query given
        ctrl: Optional[DetectedControl] = None
        before_snap: Optional[ScreenSnapshot] = None
        if isinstance(target, str):
            before_snap = self.screen.capture(mode="active_window", include_uia=True, include_ocr=True, allow_self_uia=allow_self_uia)
            match = self.screen.find_target(target, control_type=control_type, snapshot=before_snap, allow_self_uia=allow_self_uia)
            if not match.found or match.target is None:
                return InputOperationResult(
                    ok=False,
                    operation="click_target",
                    message=match.reason,
                    before_snapshot=before_snap,
                    recovery_hint="Reinspect screen or verify the intended window is visible.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            if match.ambiguous:
                return InputOperationResult(
                    ok=False,
                    operation="click_target",
                    message=match.clarification_prompt,
                    before_snapshot=before_snap,
                    recovery_hint="Ask user to disambiguate between multiple matching controls.",
                    extra={"ambiguous": True, "candidates": [c.to_dict() for c in match.candidates[:5]]},
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            ctrl = match.target
        else:
            ctrl = target
            # 2. Check screenshot timestamp freshness!
            age = max(0.0, time.time() - float(ctrl.screenshot_timestamp or 0.0))
            if age > max_age_s:
                return InputOperationResult(
                    ok=False,
                    operation="click_target",
                    target_control=ctrl.to_dict(),
                    message=f"Refused click: target screenshot timestamp is stale (age={age:.2f}s > {max_age_s:.2f}s). Request a fresh capture first.",
                    recovery_hint="Recapture fresh screenshot via ScreenIntelligenceAgent before clicking.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )

        # 3 & 4. Check visibility & enabled status
        if not ctrl.visible:
            return InputOperationResult(
                ok=False, operation="click_target", target_control=ctrl.to_dict(),
                message=f"Refused click: control '{ctrl.visible_text or ctrl.accessibility_name}' is not visible.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if not ctrl.enabled:
            return InputOperationResult(
                ok=False, operation="click_target", target_control=ctrl.to_dict(),
                message=f"Refused click: control '{ctrl.visible_text or ctrl.accessibility_name}' is disabled.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # 5. Verify intended application/window is active
        intended_hwnd = int((ctrl.window_identity or {}).get("hwnd") or 0)
        if intended_hwnd:
            ok_fg, cur_fg, fg_msg = self.screen.verify_foreground_window(expected_hwnd=intended_hwnd)
            if not ok_fg:
                if auto_focus:
                    focus_hwnd(intended_hwnd)
                    time.sleep(0.12)
                    ok_fg, cur_fg, fg_msg = self.screen.verify_foreground_window(expected_hwnd=intended_hwnd)
                if not ok_fg:
                    return InputOperationResult(
                        ok=False, operation="click_target", target_control=ctrl.to_dict(),
                        message=f"Refused click: intended window is not active ({fg_msg}).",
                        recovery_hint="Bring target window to foreground and recapture.",
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    )

        # 6. Pre-click live target re-verification (freshness, window/tab identity, layout drift & bounds)
        rev_ok, rev_msg = self.screen.reverify_target(ctrl, max_age_s=2.5)
        if not rev_ok:
            return InputOperationResult(
                ok=False, operation="click_target", target_control=ctrl.to_dict(),
                message=f"Refused click (pre-click re-check failed): {rev_msg}",
                recovery_hint="Recapture fresh screen state and re-identify target before retrying.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        drifted, drift_msg = self.check_layout_drift(ctrl)
        if drifted:
            return InputOperationResult(
                ok=False, operation="click_target", target_control=ctrl.to_dict(),
                message=f"Refused click: {drift_msg}",
                recovery_hint="Window layout changed; recapture fresh controls before retrying.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        br = ctrl.bounding_rect
        cx, cy = int(br["cx"]), int(br["cy"])
        valid, vmsg = self.validate_coordinates(cx, cy, target_rect=br)
        if not valid:
            return InputOperationResult(
                ok=False, operation="click_target", target_control=ctrl.to_dict(),
                message=vmsg, elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Capture pre-click snapshot if caller passed DetectedControl directly
        if verify_change and before_snap is None:
            before_snap = self.screen.capture(
                mode="app_window" if intended_hwnd else "active_window",
                hwnd=intended_hwnd or None,
                include_uia=True,
                include_ocr=True,
                allow_self_uia=allow_self_uia,
            )

        # 7. Move cursor & execute click
        label = ctrl.visible_text or ctrl.accessibility_name or ctrl.control_type
        raw = self._raw_click(
            cx, cy, button=button, clicks=clicks, description=label, task_id=task_id,
            op_name="double_click" if clicks == 2 else ("right_click" if button == "right" else "click_target"),
        )
        if not raw.ok:
            raw.target_control = ctrl.to_dict()
            raw.before_snapshot = before_snap
            return raw

        # 8. Post-click fresh screenshot & change inspection
        after_snap: Optional[ScreenSnapshot] = None
        change: Optional[ScreenChangeReport] = None
        if verify_change and before_snap is not None:
            time.sleep(max(0.05, float(post_wait_s)))
            after_snap = self.screen.capture(
                mode="fullscreen" if before_snap.capture_mode == "fullscreen" else "active_window",
                include_uia=True,
                include_ocr=True,
                allow_self_uia=allow_self_uia,
            )
            change = self.screen.detect_screen_change(before_snap, after_snap)

        return InputOperationResult(
            ok=True,
            operation=raw.operation,
            coordinates=(cx, cy),
            target_control=ctrl.to_dict(),
            window_identity=ctrl.window_identity,
            focus_verified=True,
            screen_changed=change.changed if change else None,
            change_report=change.to_dict() if change else None,
            before_snapshot=before_snap,
            after_snapshot=after_snap,
            message=f"Clicked '{label}' at ({cx},{cy}). " + (change.summary if change else ""),
            recovery_hint="" if (change is None or change.changed) else "No screen change detected after click; reinspect controls before retrying safely.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    # ── D. Keyboard Operations & Shortcuts ───────────────────────────────────

    def hotkey(self, keys: list[str], *, task_id: Optional[str] = None) -> InputOperationResult:
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="hotkey", message=err, cancelled=True)

        norm_keys = [k.strip().lower() for k in keys if k and k.strip()]
        verdict = self.safety.evaluate_hotkey(norm_keys)
        if verdict.decision == "deny":
            return InputOperationResult(ok=False, operation="hotkey", message=verdict.reason, safety_decision="deny")
        if verdict.decision == "confirm":
            return InputOperationResult(ok=False, operation="hotkey", message=verdict.reason, safety_decision="confirm")

        vks: list[int] = []
        for k in norm_keys:
            vk = VK_NAMES.get(k)
            if vk is None:
                return InputOperationResult(ok=False, operation="hotkey", message=f"Unknown key: {k!r}")
            vks.append(vk)

        with self._op_lock:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        for vk in vks:
                            if self.is_cancelled(task_id):
                                raise InterruptedError("Cancelled during hotkey press")
                            self.executor._dispatch([self.executor._vk(vk, up=False)])
                            with self._state_lock:
                                self._held_keys.add(vk)
                            time.sleep(0.01)
                        for vk in reversed(vks):
                            self.executor._dispatch([self.executor._vk(vk, up=True)])
                            with self._state_lock:
                                self._held_keys.discard(vk)
                            time.sleep(0.01)
                    finally:
                        self.estop.set_agent_active(False)
            except InterruptedError:
                self.release_all_inputs()
                return InputOperationResult(ok=False, operation="hotkey", cancelled=True, message="Hotkey cancelled; all keys released.")
            except Exception as exc:
                self.release_all_inputs()
                return InputOperationResult(ok=False, operation="hotkey", message=f"Hotkey {'+'.join(norm_keys)} failed: {exc}")

        self.screen.invalidate_cache("hotkey")
        return InputOperationResult(
            ok=True,
            operation="hotkey",
            message=f"Executed shortcut {'+'.join(norm_keys)}.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def press_key(self, key: str, *, task_id: Optional[str] = None) -> InputOperationResult:
        res = self.hotkey([key], task_id=task_id)
        res.operation = "press_key"
        return res

    # Named standard shortcuts (Section D)
    def copy(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "c"], task_id=task_id)

    def paste(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "v"], task_id=task_id)

    def cut(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "x"], task_id=task_id)

    def undo(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "z"], task_id=task_id)

    def redo(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "y"], task_id=task_id)

    def select_all(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "a"], task_id=task_id)

    def find(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "f"], task_id=task_id)

    def replace(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "h"], task_id=task_id)

    def save(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "s"], task_id=task_id)

    def save_as(self, *, task_id: Optional[str] = None) -> InputOperationResult:
        return self.hotkey(["ctrl", "shift", "s"], task_id=task_id)

    def app_shortcut(self, app: str, action: str, *, task_id: Optional[str] = None) -> InputOperationResult:
        table: dict[tuple[str, str], list[str]] = {
            ("chrome", "new_tab"): ["ctrl", "t"],
            ("chrome", "close_tab"): ["ctrl", "w"],
            ("chrome", "address_bar"): ["ctrl", "l"],
            ("chrome", "refresh"): ["f5"],
            ("explorer", "address_bar"): ["alt", "d"],
            ("explorer", "new_folder"): ["ctrl", "shift", "n"],
            ("explorer", "rename"): ["f2"],
            ("vscode", "command_palette"): ["ctrl", "shift", "p"],
            ("vscode", "terminal"): ["ctrl", "`"],
            ("notepad", "new"): ["ctrl", "n"],
            ("paint", "new"): ["ctrl", "n"],
            ("paint", "save"): ["ctrl", "s"],
        }
        keys = table.get((app.strip().lower(), action.strip().lower()))
        if not keys:
            return InputOperationResult(ok=False, operation="app_shortcut", message=f"No registered shortcut for ({app}, {action}).")
        return self.hotkey(keys, task_id=task_id)

    # ── E & F. Focus-Verified Multilingual Typing + Unicode Integrity ────────

    def type_text(
        self,
        text: str,
        *,
        expected_hwnd: Optional[int] = None,
        expected_app: str = "",
        expected_title: str = "",
        press_enter: bool = False,
        use_clipboard_for_unicode: bool = True,
        verify_via_clipboard: bool = False,
        clear_first: bool = False,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Type English, Tamil, Tanglish, or arbitrary Unicode text with focus-loss detection,
        safety-gate inspection, cancellation handling, and optional readback verification."""
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="type_text", message=err, cancelled=True)

        clean = (text or "").replace("\r\n", "\n")
        if not clean:
            return InputOperationResult(ok=False, operation="type_text", message="Text cannot be empty.")

        # Verify focus before typing whenever expected target is specified
        fg_win = self.screen.get_active_window()
        if expected_hwnd or expected_app or expected_title:
            ok_fg, fg_win, fg_msg = self.screen.verify_foreground_window(
                expected_hwnd=expected_hwnd,
                expected_app=expected_app,
                expected_title=expected_title,
            )
            if not ok_fg:
                return InputOperationResult(
                    ok=False,
                    operation="type_text",
                    focus_verified=False,
                    window_identity=fg_win.to_dict() if fg_win else None,
                    message=f"Refused to type: incorrect focus ({fg_msg}).",
                    recovery_hint="Focus the intended application window and field before typing.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )

        target_hwnd_check = int(expected_hwnd or (fg_win.hwnd if fg_win else 0))

        # Safety gate check (blocks destructive/obfuscated shell commands)
        verdict = self.safety.evaluate_type(clean + ("\n" if press_enter else ""), window_title=(fg_win.title if fg_win else ""))
        if verdict.decision == "deny":
            return InputOperationResult(ok=False, operation="type_text", message=verdict.reason, safety_decision="deny")
        if verdict.decision == "confirm":
            return InputOperationResult(ok=False, operation="type_text", message=verdict.reason, safety_decision="confirm")

        has_non_ascii = any(ord(ch) > 127 for ch in clean)
        prefer_clip = bool((use_clipboard_for_unicode and has_non_ascii) or len(clean) > 80)

        focus_lost = False
        cancelled_mid = False

        with self._op_lock:
            try:
                with acting_lock():
                    self.estop.set_agent_active(True)
                    try:
                        if clear_first:
                            self.executor.hotkey(["ctrl", "a"])
                            time.sleep(0.03)
                            self.executor.hotkey(["backspace"])
                            time.sleep(0.03)

                        if prefer_clip:
                            # Check focus right before paste
                            if target_hwnd_check:
                                cur = self.screen.get_active_window()
                                if cur is None or cur.hwnd != target_hwnd_check:
                                    focus_lost = True
                            if not focus_lost:
                                prev_clip = _clipboard_read()
                                if _clipboard_write(clean):
                                    time.sleep(0.04)
                                    self.executor.hotkey(["ctrl", "v"])
                                    time.sleep(0.08)
                                    if isinstance(prev_clip, str):
                                        _clipboard_write(prev_clip)
                                else:
                                    prefer_clip = False

                        if not prefer_clip and not focus_lost:
                            # Chunked Win32 SendInput with focus-loss & cancellation polling
                            for idx, ch in enumerate(clean):
                                if self.is_cancelled(task_id):
                                    cancelled_mid = True
                                    break
                                if idx % 10 == 0 and target_hwnd_check:
                                    cur = self.screen.get_active_window()
                                    if cur is None or cur.hwnd != target_hwnd_check:
                                        focus_lost = True
                                        break
                                self.executor.type_text(ch, prefer_clipboard=False)

                        if press_enter and not focus_lost and not cancelled_mid:
                            time.sleep(0.03)
                            self.executor.hotkey(["return"])
                    finally:
                        self.estop.set_agent_active(False)
            except AgentActingError as exc:
                return InputOperationResult(ok=False, operation="type_text", message=str(exc))
            except Exception as exc:
                self.release_all_inputs()
                return InputOperationResult(ok=False, operation="type_text", message=f"Typing failed: {exc}")

        self.screen.invalidate_cache("type_text")

        if cancelled_mid:
            self.release_all_inputs()
            return InputOperationResult(
                ok=False, operation="type_text", cancelled=True, typed_text=clean,
                message="Typing was interrupted mid-operation; all keys released safely.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if focus_lost:
            self.release_all_inputs()
            return InputOperationResult(
                ok=False, operation="type_text", focus_verified=False, focus_lost=True, typed_text=clean,
                message="Aborted typing: target window lost focus during text entry.",
                recovery_hint="Refocus the intended window/input field before retrying.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        observed = ""
        unicode_ok: Optional[bool] = None
        dup = False
        if verify_via_clipboard:
            prev_clip = _clipboard_read()
            _clipboard_write("__ULTRON_READBACK_SENTINEL__")
            time.sleep(0.05)
            self.select_all()
            time.sleep(0.05)
            self.copy()
            time.sleep(0.08)
            got = _clipboard_read()
            if isinstance(prev_clip, str):
                _clipboard_write(prev_clip)
            if got is not None and got != "__ULTRON_READBACK_SENTINEL__":
                observed = got.replace("\r\n", "\n")
                exp_nfc = unicodedata.normalize("NFC", clean)
                obs_nfc = unicodedata.normalize("NFC", observed)
                unicode_ok = (exp_nfc in obs_nfc)
                dup = _detect_duplicate_typing(exp_nfc, obs_nfc)
            else:
                unicode_ok = False

        ok_final = (unicode_ok is not False) and (not dup)
        return InputOperationResult(
            ok=ok_final,
            operation="type_text",
            window_identity=fg_win.to_dict() if fg_win else None,
            focus_verified=True,
            typed_text=clean,
            observed_text=observed,
            unicode_intact=unicode_ok,
            duplicate_detected=dup,
            message=(
                f"Typed {len(clean)} chars"
                + (f" (unicode_intact={unicode_ok}, duplicate={dup})" if verify_via_clipboard else "")
                + "."
            ),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def focus_and_type(
        self,
        text: str,
        *,
        expected_hwnd: Optional[int] = None,
        expected_app: str = "",
        expected_title: str = "",
        field_query: str = "",
        field_control: Optional[DetectedControl] = None,
        clear_first: bool = False,
        press_enter: bool = False,
        verify_readback: bool = True,
        allow_self_uia: bool = False,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """Complete Priority 2 Section E focus-managed typing workflow:
          1. Locate & focus intended window.
          2. Locate & verify intended input field (visible + enabled).
          3. Click/focus the field & verify focus.
          4. Type requested content (English / Tamil / multilingual).
          5. Inspect resulting text via UIA or clipboard readback & verify Unicode integrity."""
        t0 = time.perf_counter()
        win = self.screen.find_window(app_or_title=expected_app or expected_title, hwnd=expected_hwnd)
        if win is None:
            return InputOperationResult(
                ok=False, operation="focus_and_type", focus_verified=False,
                message=f"Intended application window ('{expected_app or expected_title or expected_hwnd}') not found.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        focus_hwnd(win.hwnd)
        time.sleep(0.14)
        ok_fg, active_win, fg_msg = self.screen.verify_foreground_window(expected_hwnd=win.hwnd)
        if not ok_fg:
            return InputOperationResult(
                ok=False, operation="focus_and_type", focus_verified=False,
                window_identity=active_win.to_dict() if active_win else None,
                message=f"Could not focus target window '{win.title}': {fg_msg}",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        ctrl = field_control
        if ctrl is None and field_query:
            snap = self.screen.capture(mode="app_window", hwnd=win.hwnd, include_uia=True, include_ocr=True, allow_self_uia=allow_self_uia)
            m = self.screen.find_target(field_query, control_type="text_field", snapshot=snap, allow_self_uia=allow_self_uia)
            if not m.found:
                m = self.screen.find_target(field_query, snapshot=snap, allow_self_uia=allow_self_uia)
            if not m.found or m.target is None:
                return InputOperationResult(
                    ok=False, operation="focus_and_type", focus_verified=False,
                    window_identity=win.to_dict(),
                    message=f"Target input field '{field_query}' not found in '{win.title}'. Refusing to type blindly.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            ctrl = m.target
        elif ctrl is None:
            # Find the primary visible, enabled text_field in the window
            snap = self.screen.capture(mode="app_window", hwnd=win.hwnd, include_uia=True, include_ocr=False, allow_self_uia=allow_self_uia)
            edits = [c for c in snap.controls if c.control_type == "text_field" and c.visible and c.enabled]
            if edits:
                # Choose largest text_field (e.g. Notepad document area)
                edits.sort(key=lambda c: c.bounding_rect["width"] * c.bounding_rect["height"], reverse=True)
                ctrl = edits[0]

        if ctrl is not None:
            if not ctrl.visible or not ctrl.enabled:
                return InputOperationResult(
                    ok=False, operation="focus_and_type", focus_verified=False,
                    target_control=ctrl.to_dict(), window_identity=win.to_dict(),
                    message=f"Target input field '{ctrl.accessibility_name or ctrl.automation_id}' is not visible/enabled.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            click_res = self.click(ctrl.bounding_rect["cx"], ctrl.bounding_rect["cy"], description=f"focus field {ctrl.accessibility_name}", task_id=task_id)
            if not click_res.ok:
                return click_res
            time.sleep(0.08)

        # Verify window is STILL foreground after clicking the field
        ok_fg2, active_win2, fg_msg2 = self.screen.verify_foreground_window(expected_hwnd=win.hwnd)
        if not ok_fg2:
            return InputOperationResult(
                ok=False, operation="focus_and_type", focus_verified=False, focus_lost=True,
                window_identity=active_win2.to_dict() if active_win2 else None,
                message=f"Focus verification failed before typing: {fg_msg2}",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        res = self.type_text(
            text,
            expected_hwnd=win.hwnd,
            press_enter=press_enter,
            clear_first=clear_first,
            verify_via_clipboard=verify_readback,
            task_id=task_id,
        )
        res.operation = "focus_and_type"
        if ctrl is not None:
            res.target_control = ctrl.to_dict()
        return res

    # ── G. PHASE 5: Dynamic Multi-Monitor Geometry & Full-Desktop Fast Cursor Control ──

    def get_desktop_geometry(self) -> dict[str, Any]:
        """Dynamically query live Windows monitors, work areas, taskbar bounds, DPI, and virtual desktop.
        NEVER hardcodes 1280x720 or 1920x1080."""
        vd = self.virtual_desktop_bounds()
        monitors: list[dict[str, Any]] = []
        primary: dict[str, Any] = {
            "left": 0, "top": 0, "right": vd["width"], "bottom": vd["height"],
            "width": vd["width"], "height": vd["height"],
            "work_left": 0, "work_top": 0, "work_right": vd["width"], "work_bottom": vd["height"],
            "dpi": 96, "scale_percent": 100, "primary": True,
        }
        if sys.platform == "win32":
            try:
                class _MONITORINFO(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD),
                    ]

                u32 = ctypes.WinDLL("user32", use_last_error=True)
                try:
                    shcore = ctypes.WinDLL("shcore", use_last_error=True)
                except Exception:
                    shcore = None

                MON_CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

                def _cb(hmon, _hdc, _lprect, _lparam):
                    mi = _MONITORINFO()
                    mi.cbSize = ctypes.sizeof(_MONITORINFO)
                    if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        dpi_x = ctypes.c_uint(96)
                        dpi_y = ctypes.c_uint(96)
                        if shcore is not None:
                            try:
                                shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
                            except Exception:
                                pass
                        m_info = {
                            "left": int(mi.rcMonitor.left),
                            "top": int(mi.rcMonitor.top),
                            "right": int(mi.rcMonitor.right),
                            "bottom": int(mi.rcMonitor.bottom),
                            "width": int(mi.rcMonitor.right - mi.rcMonitor.left),
                            "height": int(mi.rcMonitor.bottom - mi.rcMonitor.top),
                            "work_left": int(mi.rcWork.left),
                            "work_top": int(mi.rcWork.top),
                            "work_right": int(mi.rcWork.right),
                            "work_bottom": int(mi.rcWork.bottom),
                            "dpi": int(dpi_x.value or 96),
                            "scale_percent": int(round((int(dpi_x.value or 96) / 96.0) * 100.0)),
                            "primary": bool(mi.dwFlags & 1),
                        }
                        monitors.append(m_info)
                        if m_info["primary"]:
                            nonlocal primary
                            primary = m_info
                    return True

                u32.EnumDisplayMonitors(0, 0, MON_CB(_cb), 0)
            except Exception:
                pass
        if not monitors:
            monitors.append(primary)
        taskbar_rect = {
            "left": primary["left"],
            "top": primary["work_bottom"] if primary["work_bottom"] < primary["bottom"] else max(primary["top"], primary["bottom"] - 48),
            "right": primary["right"],
            "bottom": primary["bottom"],
        }
        return {
            "virtual_desktop": vd,
            "primary_monitor": primary,
            "monitors": monitors,
            "monitor_count": len(monitors),
            "taskbar_rect": taskbar_rect,
            "cursor_pos": list(_get_cursor_pos()),
        }

    def resolve_named_position(self, position_name: str) -> Optional[tuple[int, int, str]]:
        """PHASE 4 Dynamic Position Resolver using ACTUAL active-monitor bounds & active-window rect.
        Supports: screen center (center_x=(left+right)//2, center_y=(top+bottom)//2),
        all 4 exact clamped corners, active window center, multi-monitor centers,
        exact signed coordinates (including negative secondary-monitor coords), and Chrome address bar."""
        import re as _re
        q = _re.sub(r"\s+", " ", (position_name or "").strip().lower()).strip(" .!?")
        if not q:
            return None

        # 0. Exact signed coordinates inside target string e.g. "640, 360" or "-500, 400"
        m_xy = _re.match(r"^(?:position|coordinates?|coords?|point)?\s*\(?(-?\d{1,5})\s*[,\s]\s*(-?\d{1,5})\)?$", q)
        if m_xy:
            cx, cy, clamped = self.clamp_to_virtual_desktop(int(m_xy.group(1)), int(m_xy.group(2)))
            tag = " (clamped to desktop)" if clamped else ""
            return cx, cy, f"exact coordinates ({cx}, {cy}){tag}"

        # 1. Center of the active window
        if _re.search(r"\b(?:center|centre|middle)\s+(?:of\s+)?(?:the\s+)?(?:active\s+|current\s+|focused\s+)?window\b|\b(?:active\s+|current\s+)?window\s+(?:center|centre|middle)\b", q):
            wc = self.get_active_window_center(skip_self=True)
            if wc is not None:
                wx, wy, winfo = wc
                wtitle = str(winfo.get("title") or "active window")[:48]
                return wx, wy, f"active window center ('{wtitle}')"

        # 2. Chrome address bar
        if _re.search(r"\b(?:chrome\s+)?address\s*bar\b|\bomnibox\b|\burl\s*bar\b", q):
            cwin = self.screen.find_window(app_or_title="chrome.exe") or self.screen.find_window(app_or_title="Google Chrome")
            if cwin is not None:
                if cwin.minimized:
                    focus_hwnd(cwin.hwnd)
                    time.sleep(0.15)
                    cwin = inspect_window_identity(cwin.hwnd) or cwin
                else:
                    focus_hwnd(cwin.hwnd)
                    time.sleep(0.08)
                snap = self.screen.capture(mode="app_window", hwnd=cwin.hwnd, include_uia=True, include_ocr=False)
                m = self.screen.find_target("Address and search bar", control_type="text_field", snapshot=snap)
                if m.found and m.target is not None:
                    return int(m.target.bounding_rect["cx"]), int(m.target.bounding_rect["cy"]), "Chrome Address and search bar (UIA)"
                wr = cwin.rect
                scale = max(1.0, (cwin.dpi or 96) / 96.0)
                return int(wr["left"] + wr["width"] * 0.42), int(wr["top"] + int(56 * scale)), "Chrome address bar (window geometry)"

        geom = self.get_desktop_geometry()
        monitors = geom.get("monitors") or [geom["primary_monitor"]]

        # 3. Specific monitor selection ("monitor 2 center", "secondary monitor top-left", etc.)
        mon = self.get_active_monitor(prefer_foreground=True)
        mon_label = "active monitor"
        m_mon = _re.search(r"\b(?:monitor|display|screen)\s*(\d+)\b", q)
        if m_mon:
            idx = max(1, int(m_mon.group(1))) - 1
            if idx < len(monitors):
                mon = dict(monitors[idx])
                mon_label = f"monitor {idx + 1}"
        elif _re.search(r"\b(?:second|secondary|other|external)\s+(?:monitor|display|screen)\b", q) and len(monitors) > 1:
            non_prim = [m for m in monitors if not m.get("primary")]
            mon = dict(non_prim[0] if non_prim else monitors[1])
            mon_label = "secondary monitor"
        elif _re.search(r"\b(?:primary|main)\s+(?:monitor|display|screen)\b", q):
            mon = dict(geom["primary_monitor"])
            mon_label = "primary monitor"

        l, t, r, b = int(mon["left"]), int(mon["top"]), int(mon["right"]), int(mon["bottom"])
        # Exact Phase 4D formula: center_x = (left + right) / 2, center_y = (top + bottom) / 2
        cx, cy = (l + r) // 2, (t + b) // 2
        # Tight corner margin (4px inside actual display bounds, clamped cleanly)
        pad = 4

        if _re.search(r"\b(?:top[\s\-]*right|upper[\s\-]*right)\b", q):
            return r - 1 - pad, t + pad, f"top-right corner ({mon_label})"
        if _re.search(r"\b(?:top[\s\-]*left|upper[\s\-]*left)\b", q):
            return l + pad, t + pad, f"top-left corner ({mon_label})"
        if _re.search(r"\b(?:bottom[\s\-]*right|lower[\s\-]*right)\b", q):
            return r - 1 - pad, b - 1 - pad, f"bottom-right corner ({mon_label})"
        if _re.search(r"\b(?:bottom[\s\-]*left|lower[\s\-]*left)\b", q):
            return l + pad, b - 1 - pad, f"bottom-left corner ({mon_label})"
        if _re.search(r"\b(?:center|centre|middle)\b", q) and not any(w in q for w in ("button", "icon", "menu", "tab", "window")):
            return cx, cy, f"screen center ({mon_label} {r - l}x{b - t})"
        if q in ("top", "top center", "top middle", "top edge"):
            return cx, t + pad, f"top center ({mon_label})"
        if q in ("bottom", "bottom center", "bottom middle", "bottom edge", "taskbar"):
            tb = geom["taskbar_rect"]
            return (tb["left"] + tb["right"]) // 2, (tb["top"] + tb["bottom"]) // 2, "taskbar center"
        if q in ("left", "left edge", "left side", "middle left"):
            return l + pad, cy, f"left edge ({mon_label})"
        if q in ("right", "right edge", "right side", "middle right"):
            return r - 1 - pad, cy, f"right edge ({mon_label})"
        return None

    def move_to_named_or_xy(
        self,
        target: str = "",
        *,
        x: Optional[float] = None,
        y: Optional[float] = None,
        duration_s: float = 0.0,
        immediate: bool = True,
        task_id: Optional[str] = None,
    ) -> InputOperationResult:
        """PHASE 4 Fast Direct Cursor Positioning:
        For exact (x, y) or named screen/monitor/window positions, executes immediately via Win32 SendInput
        (< 20ms, zero LLM/OCR/screenshot) and verifies physical GetCursorPos() readback."""
        if x is not None and y is not None:
            if immediate or duration_s <= 0.01:
                return self.move_immediate(float(x), float(y), clamp=True, task_id=task_id)
            return self.smooth_move(float(x), float(y), duration_s=duration_s, steps=6, task_id=task_id)
        if target:
            pos = self.resolve_named_position(target)
            if pos is not None:
                px, py, label = pos
                res = self.move_immediate(px, py, clamp=True, task_id=task_id) if (immediate or duration_s <= 0.01) else self.smooth_move(px, py, duration_s=duration_s, steps=6, task_id=task_id)
                res.message = f"Moved cursor to {label} at {res.coordinates} (target=({px},{py}), {res.elapsed_ms:.1f}ms)."
                res.extra["resolved_label"] = label
                return res
            return self.find_and_interact_anywhere(target, move_only=True, verify_change=False, task_id=task_id)
        return InputOperationResult(ok=False, operation="move", message="Provide (x, y) coordinates or a target location/element.")

    def _search_taskbar_and_visible_windows_uia(self, query: str, control_type: str = "") -> Optional[DetectedControl]:
        """Search Windows Taskbar (Shell_TrayWnd) and top visible non-ULTRON windows via UIA
        so clicks succeed even when ULTRON HUD is foreground or the button is on the taskbar/Settings/Explorer!"""
        import os as _os
        my_pid = _os.getpid()
        q_low = (query or "").strip().lower()
        if not q_low:
            return None

        # 1. Inspect top visible non-ULTRON windows (Settings, Chrome, Paint, Explorer, Notepad, WhatsApp)
        candidate_hwnds: list[int] = []
        try:
            from core.autonomous_computer_use import list_visible_windows
            for w in list_visible_windows(limit=10):
                if int(w.get("pid") or 0) == my_pid:
                    continue
                if w.get("minimized"):
                    continue
                candidate_hwnds.append(int(w["hwnd"]))
        except Exception:
            pass

        # 2. Also include Windows Taskbar (Shell_TrayWnd) for Start / Taskbar icons / System tray
        if sys.platform == "win32":
            try:
                tb_hwnd = int(ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None) or 0)
                if tb_hwnd:
                    candidate_hwnds.append(tb_hwnd)
            except Exception:
                pass

        for hwnd in candidate_hwnds[:4]:
            try:
                snap = self.screen.capture(mode="app_window", hwnd=hwnd, include_uia=True, include_ocr=False)
                m = self.screen.find_target(query, control_type=control_type, snapshot=snap)
                if m.found and m.target is not None and not m.ambiguous and m.target.visible and m.target.enabled:
                    return m.target
            except Exception:
                continue
        return None

    def _fast_cpp_uia_find_target(
        self,
        query: str,
        *,
        fg_win: Optional[WindowIdentity] = None,
        fg_is_self: bool = False,
        control_type: str = "",
        region: str = "",
    ) -> Optional[DetectedControl]:
        """Tier-0 Millisecond Native C++ IUIAutomation Interactive Target Locator (~50-160ms!).
        Finds visible websites/search results (Chrome Hyperlinks + href URLs), tabs, buttons,
        menus, links, files/folders, and inputs across Chrome, YouTube, Explorer, Settings,
        WhatsApp, VS Code, and any Windows app WITHOUT slow pywinauto, full-screen OCR, or Vision.
        Returns None cleanly for purely visual/color/relative queries so OCR/CV/Vision handles them."""
        import os as _os
        import re as _re
        import urllib.parse as _up
        import win32gui

        q = (query or "").strip()
        if not q:
            return None
        ql = q.lower()

        # Purely visual / color / relative-spatial queries belong to CV/OCR/Vision (never guess!)
        if _re.search(
            r"\b(?:red|green|blue|yellow|orange|purple|white|black)\s+(?:button|icon|box|circle)\b|"
            r"\b(?:next\s+to|beside|below|under|above|left\s+of|right\s+of)\b|"
            r"\b(?:thumbnail\s+(?:with|showing|of)|image\s+(?:with|showing|of)|picture\s+(?:with|showing|of)|photo\s+(?:with|showing|of))\b",
            ql,
        ):
            return None

        # Choose target visible non-ULTRON window (if ULTRON HUD is foreground, pick top app window behind it)
        tgt_hwnd = 0
        win_dict: dict[str, Any] = {}
        win_rect = {"left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080}
        if fg_win is not None and not fg_is_self and fg_win.hwnd:
            tgt_hwnd = int(fg_win.hwnd)
            win_dict = fg_win.to_dict()
            win_rect = dict(fg_win.rect or win_rect)
        else:
            try:
                from core.autonomous_computer_use import list_visible_windows
                my_pid = _os.getpid()
                for w in list_visible_windows(limit=8):
                    if int(w.get("pid") or 0) == my_pid or w.get("minimized"):
                        continue
                    tgt_hwnd = int(w["hwnd"])
                    info = inspect_window_identity(tgt_hwnd)
                    if info is not None:
                        win_dict = info.to_dict()
                        win_rect = dict(info.rect or win_rect)
                    break
            except Exception:
                return None

        if not tgt_hwnd or not win32gui.IsWindow(tgt_hwnd):
            return None

        wl = int(win_rect.get("left", 0))
        wt = int(win_rect.get("top", 0))
        wr = int(win_rect.get("right", 1920))
        wb = int(win_rect.get("bottom", 1080))
        ww = max(1, wr - wl)
        wh = max(1, wb - wt)

        scale = 1.0
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(int(tgt_hwnd))
            if dpi >= 72:
                scale = dpi / 96.0
        except Exception:
            pass

        # Optional directional region filter (e.g., "top-right", "on the right", "in the middle")
        reg_name, reg_box = self.screen.parse_directional_region(region or q, (wl, wt), (ww, wh))

        def _in_bounds(l: int, t: int, r: int, b: int) -> bool:
            cx, cy = (l + r) // 2, (t + b) // 2
            if (r - l) < 10 or (b - t) < 10:
                return False
            if cx < wl - 2 or cx > wr + 2 or cy < wt - 2 or cy > wb + 2:
                return False
            if reg_box is not None:
                if not (reg_box[0] <= cx <= reg_box[2] and reg_box[1] <= cy <= reg_box[3]):
                    return False
            return True

        # Extract ordinal if specified
        ord_map = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "last": -1}
        want_ord: Optional[int] = None
        for ok_w, ov in ord_map.items():
            if _re.search(rf"\b{ok_w}\b", ql):
                want_ord = ov
                break

        # Detect Mode A: Website / Search Result / Link request (fast Hyperlink-only C++ UIA pass!)
        is_chrome = ("chrome" in str(win_dict.get("process_name") or "").lower()) or ("chrome" in str(win_dict.get("title") or "").lower())
        is_website_req = bool(
            _re.search(r"\b(?:website|web\s*site|webpage|web\s*page|site|search\s+result|result\s+link|website\s+result)\b", ql)
            or (_re.search(r"\b(?:first|second|third|fourth|fifth|1st|2nd|3rd)\s+(?:result|link)\b", ql))
        ) and not _re.search(r"\b(?:button|tab|menu|checkbox|search\s+bar|address\s+bar|slider)\b", ql)

        try:
            from pywinauto.uia_defines import IUIA
            iuia = IUIA().iuia
            root_el = iuia.ElementFromHandle(int(tgt_hwnd))
        except Exception:
            return None

        c_vis = iuia.CreatePropertyCondition(30022, False)  # IsOffscreen == False
        now_ts = time.time()
        app_id = str(win_dict.get("process_name") or "desktop")

        if is_website_req:
            # ── Mode A: Fast C++ UIA Hyperlink scanner (~35-85ms!) ───────────
            try:
                c_hl = iuia.CreatePropertyCondition(30003, 50005)  # Hyperlink
                arr = root_el.FindAll(4, iuia.CreateAndCondition(c_vis, c_hl))
            except Exception:
                arr = None
            if arr is None or arr.Length == 0:
                return None

            # Extract any site-name keywords (e.g. "openai" in "click OpenAI website")
            strip_w = {
                "click", "open", "go", "to", "tap", "press", "select", "the", "that", "this", "a", "an",
                "first", "second", "third", "fourth", "fifth", "1st", "2nd", "3rd", "4th", "5th", "last",
                "visible", "website", "web", "site", "webpage", "search", "result", "results", "link",
                "page", "on", "screen", "in", "chrome", "browser", "official", "homepage", "home",
                "please", "and", "andha", "indha", "pannu", "panni", "middle", "center", "left", "right",
                "top", "bottom", "side", "section",
            }
            site_tokens = [tok for tok in _re.findall(r"[a-z0-9]+", ql) if tok not in strip_w and len(tok) >= 2]

            _NAV_EXACT = {
                "skip to main content", "accessibility help", "accessibility feedback", "skip to settings",
                "google search", "ai mode", "all", "news", "images", "videos", "shopping", "forums",
                "short videos", "web", "books", "flights", "finance", "more", "tools", "sign in",
                "settings", "privacy", "terms", "about", "feedback", "help", "send feedback",
                "learn more", "ad", "sponsored", "next", "previous",
            }
            _GOOGLE_NAV_URLS = (
                "google.com/search", "google.com/webhp", "support.google.com", "accounts.google.com",
                "policies.google.com", "maps.google.com", "google.com/preferences", "google.com/intl/",
                "google.com/services", "googleadservices.com", "google.com/aclk",
            )
            min_y = wt + (int(165 * scale) if is_chrome else 40)
            is_google_page = "google search" in str(win_dict.get("title") or "").lower()

            cands: list[tuple[float, int, int, str, str, dict[str, int]]] = []
            seen_pos: list[tuple[int, int]] = []
            for idx in range(arr.Length):
                try:
                    el = arr.GetElement(idx)
                    r = el.CurrentBoundingRectangle
                    l, t, ri, b = int(r.left), int(r.top), int(r.right), int(r.bottom)
                    if t < min_y or (ri - l) < 55 or (b - t) < 14:
                        continue
                    if not _in_bounds(l, t, ri, b):
                        continue
                    nm = str(el.CurrentName or "").strip()
                    nml = nm.lower()
                    if not nm or nml in _NAV_EXACT:
                        continue
                    href = ""
                    try:
                        href = str(el.GetCurrentPropertyValue(30045) or "").strip()
                    except Exception:
                        pass
                    href_l = href.lower()
                    if is_google_page:
                        if any(bad in href_l for bad in _GOOGLE_NAV_URLS):
                            continue
                        if not href_l or href_l.endswith("#"):
                            if not site_tokens:
                                continue
                        if nml.startswith("sponsored"):
                            continue

                    cx, cy = (l + ri) // 2, (t + b) // 2
                    # Multi-line search result cards (e.g. Google Search: favicon+URL on top, blue <h3> heading below)
                    # have an empty dead-space gap at geometric (cx, cy) next to the '⋮' menu! Aim dead-center on the
                    # clickable lower heading line (x = left + 1/3 width, y = bottom - 1/4 height).
                    if (b - t) >= int(52 * scale) and (ri - l) >= int(160 * scale):
                        cx = l + min((ri - l) // 3, int(145 * scale))
                        cy = b - max(int(14 * scale), (b - t) // 4)
                    # Deduplicate overlapping child/icon links belonging to the same result row
                    if any(abs(cy - py) < 26 and abs(cx - px) < 220 for px, py in seen_pos):
                        continue
                    seen_pos.append((cx, cy))

                    # Parse domain host for clean website matching (e.g. "openai.com" -> "openai")
                    host = ""
                    try:
                        host = (_up.urlparse(href_l).netloc or "").replace("www.", "")
                    except Exception:
                        pass
                    host_root = host.split(".")[0] if host else ""

                    score = 0.0
                    if site_tokens:
                        joined_q = "".join(site_tokens)
                        if host_root and (joined_q == host_root or any(tok == host_root for tok in site_tokens)):
                            score = 1.00
                        elif host and all(tok in host for tok in site_tokens):
                            score = 0.96
                        elif all(tok in nml for tok in site_tokens):
                            score = 0.92 if nml.startswith(site_tokens[0]) else 0.88
                        elif host and any(tok in host for tok in site_tokens):
                            score = 0.84
                        elif sum(1 for tok in site_tokens if tok in nml or tok in href_l) >= max(1, len(site_tokens) - 1):
                            score = 0.78
                        else:
                            continue
                        # Slight boost for cleaner homepage URLs (shorter path) & wider main result headings
                        path_len = len(_up.urlparse(href_l).path.strip("/")) if href_l else 20
                        score += max(0.0, (20 - min(20, path_len)) * 0.0015)
                        if (ri - l) >= 180:
                            score += 0.015
                    else:
                        # Generic "first/that website" -> rank purely top-to-bottom (organic results first)
                        score = 0.90

                    cands.append((
                        score, t, l, nm, href,
                        {"left": l, "top": t, "right": ri, "bottom": b, "width": ri - l, "height": b - t, "cx": cx, "cy": cy},
                    ))
                except Exception:
                    continue

            if cands:
                if site_tokens:
                    cands.sort(key=lambda x: (-x[0], x[1], x[2]))
                    chosen = cands[0]
                else:
                    cands.sort(key=lambda x: (x[1], x[2]))
                    pick_idx = (len(cands) - 1) if want_ord == -1 else max(0, min(len(cands) - 1, (want_ord or 1) - 1))
                    chosen = cands[pick_idx]
                sc_val, _, _, c_nm, c_href, c_rect = chosen
                return DetectedControl(
                    element_id="el_cpp_link_1",
                    app_identity=app_id,
                    window_identity=win_dict,
                    control_type="link",
                    visible_text=c_nm[:120],
                    accessibility_name=c_nm[:120],
                    automation_id="",
                    bounding_rect=c_rect,
                    current_state={"href": c_href[:200], "region": reg_name or "page"},
                    enabled=True,
                    visible=True,
                    confidence=min(1.0, sc_val),
                    screenshot_timestamp=now_ts,
                    identification_method="cpp_uia_fast_link",
                    locator=f"cpp_uia:link:{c_href[:80] or c_nm[:60]}",
                )
            return None

        # ── Mode B: Universal Named Interactive Control Single-Call CacheRequest Scan (~40-90ms!) ──
        from core.universal_screen_grounder import fuzzy_score as _usg_fuzzy, scan_window_uia_cached as _usg_scan_cached

        hint_type = (control_type or "").strip().lower()
        if not hint_type:
            if _re.search(r"\btab\b", ql):
                hint_type = "tab"
            elif _re.search(r"\b(?:button|btn|icon)\b", ql):
                hint_type = "button"
            elif _re.search(r"\blink\b", ql):
                hint_type = "link"
            elif _re.search(r"\b(?:menu|menuitem)\b", ql):
                hint_type = "menu"
            elif _re.search(r"\b(?:checkbox|toggle|switch)\b", ql):
                hint_type = "checkbox"
            elif _re.search(r"\b(?:search\s*bar|input|text\s*field|box)\b", ql):
                hint_type = "text_field"
            elif _re.search(r"\b(?:heading|text)\b", ql):
                hint_type = "text"

        # Build clean core query tokens (preserving meaningful words, removing filler)
        core_q = ql
        for pat in (
            r"\b(?:top|middle|bottom|upper|lower|center)[\s\-]*(?:left|right|center|middle|section|half|bar)?\b",
            r"\b(?:left|right)[\s\-]*(?:hand|side|column|panel|section)?\b",
            r"\b(?:on|in|at)\s+the\s+(?:left|right|top|bottom|middle|center)\b",
            r"\b(?:first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|last)\b",
            r"\b(?:click|open|press|tap|select|hit|please|visible|on\s+screen|andha|indha|pannu|that\s+says)\b",
        ):
            core_q = _re.sub(pat, " ", core_q)
        core_q = _re.sub(r"\s+", " ", core_q).strip(" .!?")
        stripped_noun = _re.sub(r"\b(?:the|that|this|website|web\s*site|webpage|site|button|btn|link|links|icon|tab|menu|option|section|item|checkbox|heading|text|texts|presented|displayed|shown|in\s+chrome|chrome)\b", " ", core_q)
        stripped_noun = _re.sub(r"\s+", " ", stripped_noun).strip()
        if stripped_noun:
            core_q = stripped_noun
        core_tokens = [tok for tok in _re.findall(r"[a-z0-9]+", core_q) if len(tok) >= 2 or tok.isdigit()]

        # If no text tokens AND no directional/ordinal type selector, let OCR/Vision handle it
        if not core_tokens and not (reg_box is not None and (hint_type or want_ord is not None)):
            return None

        include_txt_nodes = (hint_type == "text") or bool(_re.search(r"\b(?:heading|text|says)\b", ql))
        cached_els, _scan_ms = _usg_scan_cached(
            tgt_hwnd,
            include_images=False,
            include_text=include_txt_nodes,
            window_rect=win_rect,
        )
        if not cached_els:
            return None

        scored: list[tuple[float, int, int, str, str, dict[str, int]]] = []
        for ce in cached_els:
            r = ce.rect
            l, t, ri, b = r["left"], r["top"], r["right"], r["bottom"]
            if not _in_bounds(l, t, ri, b):
                continue
            ct_id = ce.control_type_id
            ctype = ce.control_type
            nm = ce.name
            nml = nm.lower()

            if not core_tokens:
                if hint_type and ctype != hint_type:
                    continue
                scored.append((0.85, t, l, nm or ctype, ctype, dict(r)))
                continue

            if not nm:
                continue

            sc = 0.0
            if nml == core_q or nml == ql:
                sc = 1.00
            elif nml.startswith(core_q + " ") or nml.startswith(core_q + "(") or nml.startswith(core_q + " -"):
                sc = 0.94
            elif _re.search(rf"(?<!\w){_re.escape(core_q)}(?!\w)", nml):
                sc = 0.91
            elif core_q in nml and len(core_q) >= 4:
                sc = 0.87
            elif core_tokens:
                hits = sum(1 for tok in core_tokens if tok in nml)
                ratio = hits / float(len(core_tokens))
                if hits == len(core_tokens):
                    sc = 0.86
                elif ratio >= 0.75 and len(core_tokens) >= 2:
                    sc = 0.80
                elif len(core_q) >= 4:
                    fsc = _usg_fuzzy(core_q, nml)
                    if fsc >= 0.88:
                        sc = round(fsc * 0.90, 3)

            if sc < 0.80 and ct_id == 50005 and core_tokens and (ri - l) >= 50 and ce.value:
                try:
                    href = ce.value.lower()
                    host = (_up.urlparse(href).netloc or "").replace("www.", "")
                    if host and all(tok in host for tok in core_tokens):
                        sc = 0.90
                except Exception:
                    pass

            if sc < 0.80:
                continue

            if hint_type and ctype == hint_type:
                sc += 0.04
            if len(nm) <= len(core_q) + 18:
                sc += 0.02
            cx_b, cy_b = r["cx"], r["cy"]
            if ct_id == 50005 and (b - t) >= int(52 * scale) and (ri - l) >= int(160 * scale):
                cx_b = l + min((ri - l) // 3, int(145 * scale))
                cy_b = b - max(int(14 * scale), (b - t) // 4)
            scored.append((
                sc, t, l, nm, ctype,
                {"left": l, "top": t, "right": ri, "bottom": b, "width": ri - l, "height": b - t, "cx": cx_b, "cy": cy_b},
            ))

        if not scored:
            return None

        if not core_tokens and want_ord is not None:
            scored.sort(key=lambda x: (x[1], x[2]))
            pick_idx = (len(scored) - 1) if want_ord == -1 else max(0, min(len(scored) - 1, want_ord - 1))
            chosen_b = scored[pick_idx]
        else:
            scored.sort(key=lambda x: (-x[0], x[1], x[2]))
            chosen_b = scored[0]

        sc_b, _, _, nm_b, ct_b, rect_b = chosen_b
        return DetectedControl(
            element_id="el_cpp_fast_1",
            app_identity=app_id,
            window_identity=win_dict,
            control_type=ct_b,
            visible_text=nm_b[:120],
            accessibility_name=nm_b[:120],
            automation_id="",
            bounding_rect=rect_b,
            current_state={"region": reg_name or "window"},
            enabled=True,
            visible=True,
            confidence=min(1.0, sc_b),
            screenshot_timestamp=now_ts,
            identification_method="cpp_uia_fast",
            locator=f"cpp_uia:{ct_b}:{nm_b[:60]}",
        )

    def find_and_interact_anywhere(
        self,
        target: str,
        *,
        button: str = "left",
        clicks: int = 1,
        move_only: bool = False,
        control_type: str = "",
        region: str = "",
        verify_change: bool = True,
        post_wait_s: float = 0.05,
        task_id: Optional[str] = None,
        action_id: Optional[str] = None,
    ) -> InputOperationResult:
        """PHASE 2/3/5 Multi-tier millisecond full-desktop cursor locator & real-time clicker (STRICT NEVER-SCROLL):
          0. Tier-0 UniversalScreenGrounder (4-tier UIA/OpenCV/Cropped-SoM) + Native C++ IUIAutomation (~40-180ms!).
          1. Named desktop regions ('top-right corner', 'center', 'chrome address bar', 'taskbar').
          2. Directional / visual / relative queries -> region-first UIA/CDP/OCR + cropped Gemini Vision.
          3. Active non-ULTRON foreground window UIA / WinRT OCR.
          4. Full-screen fresh capture + WinRT OCR across ENTIRE desktop.
          5. Taskbar & top visible non-ULTRON window UIA + general natural-language/vision fallback.
          Enforces single authoritative action_id (zero duplicate clicks) and NEVER scrolls while locating visible targets."""
        import os as _os
        import re as _re
        t0 = time.perf_counter()
        err = self._preflight(task_id)
        if err:
            return InputOperationResult(ok=False, operation="find_and_interact", message=err, cancelled=True)

        q = (target or "").strip()
        if not q:
            return InputOperationResult(ok=False, operation="find_and_interact", message="Target name is required.")

        # Authoritative single-execution guard when caller supplies an explicit action_id (prevents duplicate clicks!)
        eff_action_id = self._next_action_id(task_id=task_id, action_id=action_id)
        dedup_key = f"{task_id or ''}::{action_id}" if action_id else ""
        if dedup_key:
            prior = self._check_duplicate_action(dedup_key)
            if prior is not None:
                return InputOperationResult(
                    ok=True,
                    operation=str(prior.get("operation") or "click"),
                    coordinates=tuple(prior.get("coordinates") or (0, 0)),
                    message=f"Duplicate execution prevented for action_id={eff_action_id} ('{q}' already completed).",
                    extra={"action_id": eff_action_id, "task_id": task_id, "duplicate_prevented": True},
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )

        # Tier 1: Named screen position / active window center / exact coordinates / Chrome address bar
        named_pos = self.resolve_named_position(q)
        if named_pos is not None and not region:
            px, py, label = named_pos
            mres = self.move_immediate(px, py, clamp=True, task_id=task_id)
            if move_only or not mres.ok:
                mres.message = f"Moved cursor to {label} at {mres.coordinates} (target=({px},{py}), {mres.elapsed_ms:.1f}ms)."
                mres.extra["resolved_label"] = label
                return mres
            cres = self._raw_click(px, py, button=button, clicks=clicks, description=label, task_id=task_id, op_name="double_click" if clicks == 2 else ("right_click" if button == "right" else "click"))
            cres.elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return cres

        # Fresh foreground identity check (< 0.5ms)
        fg = self.screen.get_active_window()
        fg_is_self = bool(fg and fg.pid == _os.getpid())
        ctrl: Optional[DetectedControl] = None
        before_snap: Optional[ScreenSnapshot] = None
        auto_clicks = clicks

        # Tier 0-WA (MILLISECOND WHATSAPP CHAT CLICKER: ~100-180ms vs 9,000-22,000ms WebView2 UIA stall!)
        # Captures ONLY the left 42% chat-list strip first (~30ms capture + ~55ms WinRT OCR), falling back to
        # full WhatsApp window OCR if target is in the conversation pane. Preserves all WhatsApp send/call flows 100%!
        is_whatsapp_target_win = False
        try:
            _wa_win = fg if (fg is not None and not fg_is_self) else None
            if _wa_win is None:
                from core.autonomous_computer_use import list_visible_windows
                my_pid = _os.getpid()
                for w_it in list_visible_windows(limit=6):
                    if int(w_it.get("pid") or 0) != my_pid and not w_it.get("minimized"):
                        _wa_win = inspect_window_identity(int(w_it["hwnd"]))
                        break
            if _wa_win is not None and _wa_win.hwnd and "whatsapp" in (_wa_win.process_name or "").lower():
                is_whatsapp_target_win = True
                import cv2 as _cv2
                import mss
                import numpy as _np
                from core.universal_screen_grounder import match_whatsapp_ocr_target, run_fast_winrt_ocr
                wr_wa = _wa_win.rect
                wl_w = max(0, int(wr_wa["left"]))
                wt_w = max(0, int(wr_wa["top"]))
                ww_w = max(200, min(int(wr_wa["right"]) - wl_w, 1920 - wl_w))
                wh_w = max(200, min(int(wr_wa["bottom"]) - wt_w, 1080 - wt_w))
                _, _rbox_wa = self.screen.parse_directional_region(region or q, (wl_w, wt_w), (ww_w, wh_w))
                want_right_pane = bool(_rbox_wa is not None and _rbox_wa[0] >= wl_w + int(ww_w * 0.40))

                wa_hit = None
                if not want_right_pane:
                    # Fast pass 1: Left 42% Chats sidebar ONLY (~85-120ms total!)
                    left_w = max(240, int(ww_w * 0.42))
                    with mss.mss() as sct:
                        sh_l = sct.grab({"left": wl_w, "top": wt_w, "width": left_w, "height": wh_w})
                        arr_l = _np.frombuffer(sh_l.bgra, dtype=_np.uint8).reshape((sh_l.height, sh_l.width, 4))
                        bgr_l = _cv2.cvtColor(arr_l, _cv2.COLOR_BGRA2BGR)
                    lines_l = run_fast_winrt_ocr(bgr_l, origin=(wl_w, wt_w), use_cache=False) or []
                    wa_hit = match_whatsapp_ocr_target(q, lines_l, reg_box=_rbox_wa)

                if wa_hit is None:
                    # Fast pass 2: Full WhatsApp window OCR (~220ms total, still 40x faster than 4.4s WebView2 UIA!)
                    before_snap = self.screen.capture(
                        mode="app_window", hwnd=int(_wa_win.hwnd),
                        include_uia=False, include_ocr=True, include_cv=False, use_cache=False,
                    )
                    if before_snap.capture_ok and before_snap.ocr_lines:
                        wa_hit = match_whatsapp_ocr_target(q, before_snap.ocr_lines, reg_box=_rbox_wa)

                if wa_hit is not None:
                    wsc, wtxt, wrect = wa_hit
                    ctrl = DetectedControl(
                        element_id="el_wa_fast_1",
                        app_identity=_wa_win.process_name or "WhatsApp.Root.exe",
                        window_identity=_wa_win.to_dict(),
                        control_type="list_item",
                        visible_text=wtxt[:120],
                        accessibility_name=wtxt[:120],
                        automation_id="",
                        bounding_rect=wrect,
                        current_state={"whatsapp_fast_ocr": True},
                        enabled=True,
                        visible=True,
                        confidence=min(0.98, wsc),
                        screenshot_timestamp=time.time(),
                        identification_method="whatsapp_fast_ocr",
                        locator=f"wa_ocr:{wtxt[:50]}",
                    )
        except Exception:
            pass

        # Tier 0A: UniversalScreenGrounder (File Explorer TreeItem vs ListItem, Google Search nav tabs & organic
        #          results, Google Images / Visual Thumbnail Grid + Set-of-Marks VLM — ZERO hardcoded coords!)
        if ctrl is None:
          try:
            from core.universal_screen_grounder import get_universal_screen_grounder
            usg = get_universal_screen_grounder()
            target_win_obj = fg if (fg is not None and not fg_is_self) else None
            if target_win_obj is None:
                from core.autonomous_computer_use import list_visible_windows
                my_pid = _os.getpid()
                for w_it in list_visible_windows(limit=6):
                    if int(w_it.get("pid") or 0) != my_pid and not w_it.get("minimized"):
                        target_win_obj = inspect_window_identity(int(w_it["hwnd"]))
                        break
            if target_win_obj is not None and target_win_obj.hwnd:
                tw_dict = target_win_obj.to_dict()
                tw_r = target_win_obj.rect
                _rname_u, _rbox_u = self.screen.parse_directional_region(
                    region or q,
                    (int(tw_r["left"]), int(tw_r["top"])),
                    (max(1, int(tw_r["width"])), max(1, int(tw_r["height"]))),
                )
                # Only capture screenshot upfront if query mentions an image/logo/thumbnail/visual appearance!
                _needs_img_bgr = bool(_re.search(
                    r"\b(?:image|thumbnail|picture|photo|logo|banner|poster|artwork|background|showing|wearing|holding)\b",
                    q.lower(),
                ))
                _bgr_u = None
                _ori_u = (int(tw_r["left"]), int(tw_r["top"]))
                if _needs_img_bgr:
                    before_snap = self.screen.capture(
                        mode="app_window", hwnd=int(target_win_obj.hwnd),
                        include_uia=False, include_ocr=False, include_cv=False, use_cache=False,
                    )
                    if before_snap.capture_ok and before_snap.image_bgr is not None:
                        _bgr_u = before_snap.image_bgr
                        _ori_u = before_snap.origin
                gt = usg.resolve_target(
                    q,
                    hwnd=int(target_win_obj.hwnd),
                    win_dict=tw_dict,
                    bgr=_bgr_u,
                    origin=_ori_u,
                    reg_box=_rbox_u,
                    allow_som_vlm=True,
                )
                if gt is not None:
                    if gt.ambiguous:
                        return InputOperationResult(
                            ok=False,
                            operation="find_and_interact",
                            message=gt.clarification_prompt,
                            extra={
                                "ambiguous": True,
                                "clarification_needed": True,
                                "verification_status": "WAITING_FOR_CLARIFICATION",
                                "candidates": gt.candidates[:5],
                                "timings_ms": gt.timings_ms,
                            },
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    if gt.found and gt.rect:
                        if clicks == 1 and button == "left" and gt.recommended_clicks == 2:
                            auto_clicks = 2
                        ctrl = DetectedControl(
                            element_id="el_usg_1",
                            app_identity=str(tw_dict.get("process_name") or "desktop"),
                            window_identity=tw_dict,
                            control_type=gt.control_type,
                            visible_text=gt.label[:120],
                            accessibility_name=gt.label[:120],
                            automation_id="",
                            bounding_rect=dict(gt.rect),
                            current_state={"timings_ms": gt.timings_ms, **gt.extra},
                            enabled=True,
                            visible=True,
                            confidence=gt.confidence,
                            screenshot_timestamp=time.time(),
                            identification_method=gt.method,
                            locator=f"usg:{gt.method}:{gt.label[:50]}",
                        )
                    elif (not gt.found) and (_needs_img_bgr or gt.method in ("google_search_organic_ordinal_guard", "explorer_uia_guard")):
                        # Strictly refuse blind fallback when a specialized grounder verified the target isn't in view!
                        return InputOperationResult(
                            ok=False,
                            operation="find_and_interact",
                            message=gt.reason or f"Target '{q}' is not currently visible in the requested region.",
                            extra={"visible_on_screen": False, "method": gt.method, "timings_ms": gt.timings_ms},
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
          except Exception:
            pass

        # Tier 0B: Millisecond Native C++ UIA Fast Locator (~40-90ms CacheRequest, skips OCR & Vision!)
        # Skip 4.4s WebView2 UIA walk on WhatsApp (already handled in ~130ms by Tier 0-WA OCR!)
        if ctrl is None and not is_whatsapp_target_win:
            ctrl = self._fast_cpp_uia_find_target(
                q,
                fg_win=fg,
                fg_is_self=fg_is_self,
                control_type=control_type,
                region=region,
            )
            # If Chrome named link missed solely due to a slightly off guessed region (e.g. 'upper-section' / 'lower-section'),
            # retry full browser viewport before failing!
            if ctrl is None and region and region.strip().lower() not in ("", "all"):
                _chk_proc = (fg.process_name if (fg and not fg_is_self) else "").lower()
                if any(b in _chk_proc for b in ("chrome", "edge", "brave", "firefox")):
                    ctrl = self._fast_cpp_uia_find_target(
                        q,
                        fg_win=fg,
                        fg_is_self=fg_is_self,
                        control_type=control_type,
                        region="",
                    )

        # Tier 0C (CHROME / BROWSER ONLY — WhatsApp & other desktop apps untouched!):
        # Fast active-browser WinRT OCR link/card/text matcher (~180-250ms) so Google right-hand AI cards
        # (hidden from Chrome UIA), scrolled links, and visible webpage links open reliably without failing!
        if ctrl is None:
            try:
                _br_win = fg if (fg is not None and not fg_is_self) else None
                if _br_win is None:
                    from core.autonomous_computer_use import list_visible_windows
                    my_pid = _os.getpid()
                    for w_it in list_visible_windows(limit=6):
                        if int(w_it.get("pid") or 0) != my_pid and not w_it.get("minimized"):
                            _br_win = inspect_window_identity(int(w_it["hwnd"]))
                            break
                _is_browser_win = bool(
                    _br_win is not None
                    and _br_win.hwnd
                    and any(b in (_br_win.process_name or "").lower() for b in ("chrome", "edge", "brave", "firefox"))
                )
                _is_rel_or_color = bool(_re.search(
                    r"\b(?:red|green|blue|yellow|orange)\s+(?:button|icon|box)\b|\b(?:next\s+to|beside|below|above|left\s+of|right\s+of)\b",
                    q.lower(),
                ))
                if _is_browser_win and not _is_rel_or_color:
                    from core.universal_screen_grounder import match_browser_ocr_link_rect
                    if before_snap is None or not before_snap.ocr_lines:
                        br_snap = self.screen.capture(
                            mode="app_window", hwnd=int(_br_win.hwnd),
                            include_uia=False, include_ocr=True, include_cv=False, use_cache=False,
                        )
                        if br_snap.capture_ok:
                            before_snap = br_snap
                    if before_snap is not None and before_snap.ocr_lines:
                        br_r = _br_win.rect
                        _, _rbox_br = self.screen.parse_directional_region(
                            region or q,
                            (int(br_r["left"]), int(br_r["top"])),
                            (max(1, int(br_r["width"])), max(1, int(br_r["height"]))),
                        )
                        pref_y = int(br_r["top"]) + int(220 * max(1.0, (_br_win.scale_percent or 100) / 100.0))
                        ohit = match_browser_ocr_link_rect(q, before_snap.ocr_lines, reg_box=_rbox_br, prefer_below_y=pref_y)
                        if ohit is not None:
                            osc, otxt, orect = ohit
                            ctrl = DetectedControl(
                                element_id="el_chrome_ocr_1",
                                app_identity=_br_win.process_name or "chrome.exe",
                                window_identity=_br_win.to_dict(),
                                control_type="link",
                                visible_text=otxt[:120],
                                accessibility_name=otxt[:120],
                                automation_id="",
                                bounding_rect=orect,
                                current_state={"region": region or "browser_viewport", "browser_ocr_link": True},
                                enabled=True,
                                visible=True,
                                confidence=min(0.98, osc),
                                screenshot_timestamp=time.time(),
                                identification_method="chrome_winrt_ocr_link",
                                locator=f"chrome_ocr:{otxt[:50]}",
                            )
            except Exception:
                pass

        q_low = q.lower()
        is_directional_or_visual = bool(
            region
            or _re.search(
                r"\b(?:top[\s\-]*right|top[\s\-]*left|top[\s\-]*center|bottom[\s\-]*right|bottom[\s\-]*left|bottom[\s\-]*center|"
                r"middle[\s\-]*right|middle[\s\-]*left|right\s+side|left\s+side|on\s+the\s+right|on\s+the\s+left|"
                r"upper\s+section|lower\s+section|in\s+the\s+middle|next\s+to|beside|below|above|left\s+of|right\s+of|"
                r"thumbnail|image|picture|photo|first\s+(?:website|result|image|thumbnail|link|button|video)|"
                r"second\s+(?:website|result|image|thumbnail|link|button|video)|third\s+(?:website|result|image|thumbnail|link|button|video)|"
                r"red\s+button|green\s+button|blue\s+button)\b",
                q_low,
            )
        )

        # Tier 2A: Region-first directional / visual / relative resolver (ONLY if Tier-0 C++ UIA didn't match!)
        if ctrl is None and is_directional_or_visual:
            _need_cv = bool(_re.search(r"\b(?:red|green|blue|yellow|orange)\b", q_low))
            before_snap = self.screen.capture(
                mode="fullscreen" if fg_is_self else "active_window",
                include_uia=True,
                include_ocr=True,
                include_cv=_need_cv,
            )
            m_nat = self.screen.resolve_natural_target(q, snapshot=before_snap, region=region, allow_vision_fallback=True)
            if m_nat.found and m_nat.target is not None:
                if m_nat.ambiguous:
                    return InputOperationResult(
                        ok=False, operation="find_and_interact", message=m_nat.clarification_prompt,
                        extra={"ambiguous": True, "clarification_needed": True, "verification_status": "WAITING_FOR_CLARIFICATION", "candidates": [c.to_dict() for c in m_nat.candidates[:5]]},
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                ctrl = m_nat.target
            elif region:
                # If user explicitly restricted to a region and nothing matched there, do NOT jump to another side of the screen!
                return InputOperationResult(
                    ok=False,
                    operation="find_and_interact",
                    message=m_nat.reason or f"Target '{q}' is not visible in region '{region}'.",
                    extra={"visible_on_screen": False, "region": region},
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )

        # Tier 2B: Active non-ULTRON foreground window UIA (fast path: ~50-100ms!; skip 4.4s WhatsApp WebView2 UIA!)
        if ctrl is None and not fg_is_self and not is_whatsapp_target_win:
            before_snap = before_snap or self.screen.capture(mode="active_window", include_uia=True, include_ocr=False)
            m_fg = self.screen.find_target(q, control_type=control_type, snapshot=before_snap)
            if m_fg.found and m_fg.target is not None:
                if m_fg.ambiguous:
                    return InputOperationResult(
                        ok=False, operation="find_and_interact", message=m_fg.clarification_prompt,
                        extra={"ambiguous": True, "clarification_needed": True, "verification_status": "WAITING_FOR_CLARIFICATION", "candidates": [c.to_dict() for c in m_fg.candidates[:5]]},
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                ctrl = m_fg.target

        # Tier 2C: Fast ACTIVE-WINDOW WinRT OCR (~120-220ms — avoids full multi-monitor OCR & stays scoped to active app!)
        if ctrl is None and not fg_is_self and not (before_snap and before_snap.ocr_lines):
            aw_ocr_snap = self.screen.capture(mode="active_window", include_uia=False, include_ocr=True)
            if aw_ocr_snap.capture_ok:
                before_snap = aw_ocr_snap
                m_aw_ocr = self.screen.find_target(q, control_type="", snapshot=aw_ocr_snap)
                if m_aw_ocr.found and m_aw_ocr.target is not None and not m_aw_ocr.ambiguous:
                    ctrl = m_aw_ocr.target

        # Tier 3: Fresh FULL-SCREEN WinRT OCR (finds ANY visible text/button/tab/icon across desktop/taskbar!)
        if ctrl is None:
            full_snap = self.screen.capture(mode="fullscreen", include_uia=False, include_ocr=True)
            before_snap = full_snap
            m_ocr = self.screen.find_target(q, control_type="", snapshot=full_snap)
            if m_ocr.found and m_ocr.target is not None and not m_ocr.ambiguous:
                ctrl = m_ocr.target

        # Tier 4: Top visible non-ULTRON windows + Windows Taskbar UIA (icon-only buttons like Start/New folder/Settings)
        if ctrl is None:
            ctrl = self._search_taskbar_and_visible_windows_uia(q, control_type=control_type)
            if ctrl is not None and before_snap is None:
                before_snap = self.screen.capture(mode="fullscreen", include_uia=False, include_ocr=False)

        # Tier 5: Universal natural-language spatial/color/ordinal/normalized-Gemini-Vision resolver (Phase 4 & 7)
        if ctrl is None and not is_directional_or_visual:
            m_nat = self.screen.resolve_natural_target(q, snapshot=before_snap, region=region, allow_vision_fallback=True)
            if m_nat.found and m_nat.target is not None:
                if m_nat.ambiguous:
                    return InputOperationResult(
                        ok=False, operation="find_and_interact", message=m_nat.clarification_prompt,
                        extra={"ambiguous": True, "clarification_needed": True, "verification_status": "WAITING_FOR_CLARIFICATION", "candidates": [c.to_dict() for c in m_nat.candidates[:5]]},
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                ctrl = m_nat.target

        if ctrl is None:
            return InputOperationResult(
                ok=False,
                operation="find_and_interact",
                message=f"Target '{q}' is not currently visible on screen (checked UIA, OCR, visible windows, and visual grounding). Refusing blind click or unwanted scroll.",
                recovery_hint="Make sure the target is visible on screen or ask to scroll if it is below the fold.",
                extra={"visible_on_screen": False},
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if not ctrl.visible or not ctrl.enabled:
            return InputOperationResult(
                ok=False,
                operation="find_and_interact",
                target_control=ctrl.to_dict(),
                message=f"Refused interaction: target '{ctrl.visible_text or ctrl.accessibility_name}' is not visible or is disabled.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        br = ctrl.bounding_rect
        cx, cy = int(br["cx"]), int(br["cy"])
        valid, vmsg = self.validate_coordinates(cx, cy, target_rect=br)
        if not valid:
            return InputOperationResult(ok=False, operation="find_and_interact", target_control=ctrl.to_dict(), message=vmsg)

        # Bring target window to front ONLY if it is a normal non-taskbar window behind another window
        tgt_hwnd = int((ctrl.window_identity or {}).get("hwnd") or 0)
        if tgt_hwnd and fg_is_self:
            focus_hwnd(tgt_hwnd)
            time.sleep(0.025)

        # Phase 11 Pre-Click Occlusion Guard: verify another window is NOT covering (cx, cy)!
        if tgt_hwnd and not move_only and sys.platform == "win32":
            try:
                from core.universal_screen_grounder import check_point_occlusion
                unocc, _top_h, top_title = check_point_occlusion(cx, cy, tgt_hwnd)
                if not unocc:
                    # Attempt ONE clean foreground bring-to-front and re-check
                    focus_hwnd(tgt_hwnd)
                    time.sleep(0.04)
                    unocc, _top_h, top_title = check_point_occlusion(cx, cy, tgt_hwnd)
                    if not unocc:
                        return InputOperationResult(
                            ok=False,
                            operation="find_and_interact",
                            target_control=ctrl.to_dict(),
                            message=f"Refused click: target '{ctrl.visible_text or ctrl.accessibility_name or q}' at ({cx},{cy}) is covered by window '{top_title or 'another window'}'.",
                            extra={"covered": True, "covering_window": top_title},
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
            except Exception:
                pass

        if move_only:
            move_res = self.smooth_move(cx, cy, duration_s=0.026, steps=4, task_id=task_id)
            move_res.target_control = ctrl.to_dict()
            move_res.message = f"Moved cursor to '{ctrl.visible_text or ctrl.accessibility_name or q}' at {move_res.coordinates}."
            move_res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return move_res

        eff_clicks = auto_clicks
        label = ctrl.visible_text or ctrl.accessibility_name or q
        op_name = "double_click" if eff_clicks == 2 else ("right_click" if button == "right" else ("middle_click" if button == "middle" else "click"))

        # Record lightweight pre-click window title for millisecond Tier-0 verification (0.2ms, zero OpenCV!)
        before_title = ""
        if tgt_hwnd and sys.platform == "win32":
            try:
                import win32gui
                before_title = str(win32gui.GetWindowText(tgt_hwnd) or "")
            except Exception:
                pass

        # Single smooth glide + verified click (no redundant double smooth_move!)
        raw = self._raw_click(cx, cy, button=button, clicks=eff_clicks, description=label, task_id=task_id, op_name=op_name)
        if not raw.ok:
            raw.target_control = ctrl.to_dict()
            return raw

        after_snap: Optional[ScreenSnapshot] = None
        change: Optional[ScreenChangeReport] = None
        screen_changed_val: Optional[bool] = None
        if verify_change:
            if before_snap is not None:
                time.sleep(max(0.05, float(post_wait_s)))
                after_snap = self.screen.capture(mode=before_snap.capture_mode, hwnd=tgt_hwnd if before_snap.capture_mode == "app_window" else None, include_uia=False, include_ocr=False, include_cv=False, use_cache=False)
                change = self.screen.detect_screen_change(before_snap, after_snap)
                screen_changed_val = change.changed
            elif tgt_hwnd and sys.platform == "win32":
                # Fast millisecond title/foreground transition check (~40ms, zero full-screen screenshot!)
                time.sleep(max(0.03, min(0.08, float(post_wait_s))))
                try:
                    import win32gui
                    after_fg = int(win32gui.GetForegroundWindow() or 0)
                    after_title = str(win32gui.GetWindowText(after_fg or tgt_hwnd) or "")
                    screen_changed_val = (after_title != before_title) or (after_fg != tgt_hwnd)
                except Exception:
                    screen_changed_val = None

        if dedup_key:
            self._record_completed_action(dedup_key, {"operation": op_name, "coordinates": [cx, cy], "label": label})

        ctrl_timings = (ctrl.current_state or {}).get("timings_ms") if isinstance(ctrl.current_state, dict) else None
        extra_meta: dict[str, Any] = {
            "action_id": eff_action_id,
            "task_id": task_id,
            "method": ctrl.identification_method,
        }
        if isinstance(ctrl_timings, dict):
            extra_meta["timings_ms"] = ctrl_timings
        if isinstance(ctrl.current_state, dict) and "tier" in ctrl.current_state:
            extra_meta["tier"] = ctrl.current_state["tier"]

        return InputOperationResult(
            ok=True,
            operation=op_name,
            coordinates=(cx, cy),
            target_control=ctrl.to_dict(),
            window_identity=ctrl.window_identity,
            focus_verified=True,
            screen_changed=screen_changed_val,
            change_report=change.to_dict() if change else None,
            before_snapshot=before_snap,
            after_snapshot=after_snap,
            extra=extra_meta,
            message=f"{op_name.replace('_', ' ').title()}ed '{label}' at ({cx},{cy}) via {ctrl.identification_method}." + (f" {change.summary}" if change else ""),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )


_input_agent: Optional[MouseKeyboardControlAgent] = None


def get_input_control_agent() -> MouseKeyboardControlAgent:
    global _input_agent
    if _input_agent is None:
        _input_agent = MouseKeyboardControlAgent()
    return _input_agent
