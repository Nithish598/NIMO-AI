"""
core/screen_intelligence_agent.py — PRIORITY 1: Advanced Screen Intelligence Agent.

Dedicated, reusable visual & accessibility perception engine for ULTRON on Windows 11.
Forms the perception layer of the foundational 3-agent architecture:
    ScreenIntelligenceAgent  <->  MouseKeyboardControlAgent  <->  ActionVerificationEngine

Capabilities:
  A. Multi-mode Screen Capture Engine (full-screen, active window, app-specific window,
     multi-monitor, per-monitor High-DPI & scaling detection, resolution tracking,
     freshness tracking + invalidation epoch, timestamps, foreground verification,
     capture failure detection).
  B. Combined Visual Understanding Engine (Win32 metadata + OpenSky out-of-process UIA
     full tree + WinRT OCR + OpenCV CV canvas/loading/dialog/template inspection +
     optional Browser DOM hook) recognizing all 22+ desktop control types.
  C. Structured Control Identification (`DetectedControl` with all 13 required fields,
     honest inaccessible/unsupported control reporting — never invents controls).
  D. Semantic Target Matching (`find_target`) with window/dialog scoping, visibility &
     enabled verification, and explicit multi-match ambiguity reporting.
  E. Dual-Mode Screen Change Detection (`detect_screen_change`) combining pixel diff
     and control-state diff (window/page/menu/dialog/button/loading/error/text/scroll).
  F. Strictly Read-Only Screen Reading (`read_screen`) with zero side effects.
  G. Event-Driven Application Readiness Detection (`wait_for_app_ready`).
  H. Bounded Performance & Freshness-Validated Caching with live resource metrics.
"""
from __future__ import annotations

import ctypes
import hashlib
import math
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np
from PIL import Image

from core.app_readiness import is_window_responding
from core.autonomous_computer_use import (
    DWMWA_CLOAKED,
    OpenSkyUIAClient,
    _ensure_dpi_aware,
    is_pid_elevated,
)

# ─────────────────────────────────────────────────────────────────────────────
# Canonical Control Type Vocabulary (22+ Types)
# ─────────────────────────────────────────────────────────────────────────────

_ROLE_NORMALIZATION: dict[str, str] = {
    "button": "button",
    "splitbutton": "button",
    "switch": "checkbox",
    "checkbox": "checkbox",
    "radio": "radio_button",
    "radiobutton": "radio_button",
    "edit": "text_field",
    "document": "text_field",
    "combobox": "combo_box",
    "dropdown": "dropdown",
    "slider": "slider",
    "scrollbar": "scrollbar",
    "tab": "tab",
    "tabitem": "tab",
    "tabstrip": "tab",
    "menu": "menu",
    "menubar": "menu",
    "menuitem": "submenu",
    "list": "list",
    "listitem": "file_entry",
    "table": "table",
    "datagrid": "table",
    "tree": "list",
    "toolbar": "toolbar",
    "statusbar": "status_bar",
    "label": "label",
    "progressbar": "loading_indicator",
    "dialog": "dialog",
    "window": "dialog",
    "popup": "popup",
    "link": "link",
    "spinner": "spinner",
    "icon": "icon",
    "canvas": "canvas",
    "timeline": "timeline",
}

_LOADING_TEXT_PATTERNS = (
    "loading...",
    "loading data",
    "loading page",
    "please wait",
    "initializing",
    "starting...",
    "connecting...",
    "buffering",
    "processing...",
    "working on it",
    "updating...",
    "downloading...",
    "fetching...",
)

_ERROR_TEXT_PATTERNS = (
    "not responding",
    "error",
    "failed",
    "cannot find",
    "access denied",
    "exception",
    "crash",
    "something went wrong",
    "unable to",
    "invalid",
    "permission denied",
)

_DIALOG_CLASS_NAMES = frozenset({"#32770", "ContentDialog", "Popup", "Xaml_WindowedPopupClass", "OperationStatusWindow"})

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79
_MDT_EFFECTIVE_DPI = 0
_MONITOR_DEFAULTTONEAREST = 2


# ─────────────────────────────────────────────────────────────────────────────
# Data Models
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class MonitorInfo:
    index: int
    left: int
    top: int
    width: int
    height: int
    dpi: int = 96
    scale_percent: int = 100
    is_primary: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "dpi": self.dpi,
            "scale_percent": self.scale_percent,
            "is_primary": self.is_primary,
        }


@dataclass
class WindowIdentity:
    hwnd: int
    pid: int
    process_name: str
    app_name: str
    title: str
    class_name: str
    rect: dict[str, int]  # left, top, right, bottom, width, height
    dpi: int = 96
    scale_percent: int = 100
    minimized: bool = False
    maximized: bool = False
    responding: bool = True
    elevated: bool = False
    is_foreground: bool = False
    is_dialog: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "process_name": self.process_name,
            "app_name": self.app_name,
            "title": self.title,
            "class_name": self.class_name,
            "rect": dict(self.rect),
            "dpi": self.dpi,
            "scale_percent": self.scale_percent,
            "minimized": self.minimized,
            "maximized": self.maximized,
            "responding": self.responding,
            "elevated": self.elevated,
            "is_foreground": self.is_foreground,
            "is_dialog": self.is_dialog,
        }


@dataclass
class DetectedControl:
    """Structured representation of a detected UI control (Priority 1 Section C)."""
    app_identity: str
    window_identity: dict[str, Any]
    control_type: str
    visible_text: str
    accessibility_name: str
    automation_id: str
    bounding_rect: dict[str, int]  # left, top, right, bottom, width, height, cx, cy
    current_state: dict[str, Any]
    enabled: bool
    visible: bool
    confidence: float
    screenshot_timestamp: float
    identification_method: str  # uia | ocr | cv | dom | uia+ocr | none
    uia_id: str = ""
    raw_role: str = ""
    class_name: str = ""
    accessible: bool = True
    inaccessible_reason: str = ""
    element_id: str = ""
    parent_container: str = ""
    locator: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "element_id": self.element_id,
            "app_identity": self.app_identity,
            "window_identity": self.window_identity,
            "control_type": self.control_type,
            "visible_text": self.visible_text,
            "accessibility_name": self.accessibility_name,
            "automation_id": self.automation_id,
            "bounding_rect": self.bounding_rect,
            "center": [self.bounding_rect.get("cx", 0), self.bounding_rect.get("cy", 0)],
            "parent_container": self.parent_container,
            "locator": self.locator,
            "current_state": self.current_state,
            "enabled": self.enabled,
            "visible": self.visible,
            "confidence": round(self.confidence, 3),
            "screenshot_timestamp": self.screenshot_timestamp,
            "identification_method": self.identification_method,
            "uia_id": self.uia_id,
            "raw_role": self.raw_role,
            "class_name": self.class_name,
            "accessible": self.accessible,
            "inaccessible_reason": self.inaccessible_reason,
        }


@dataclass
class ScreenSnapshot:
    """Fresh captured screen state with image, window metadata, controls, OCR, and freshness tracking."""
    snapshot_id: str
    capture_mode: str  # fullscreen | active_window | app_window | monitor | all_monitors
    captured_at: float  # time.time() wall clock timestamp
    captured_at_iso: str
    captured_monotonic: float
    generation: int
    capture_ok: bool
    capture_error: str = ""
    origin: tuple[int, int] = (0, 0)
    resolution: tuple[int, int] = (0, 0)
    dpi: int = 96
    scale_percent: int = 100
    monitors: list[MonitorInfo] = field(default_factory=list)
    active_window: Optional[WindowIdentity] = None
    target_window: Optional[WindowIdentity] = None
    visible_windows: list[WindowIdentity] = field(default_factory=list)
    controls: list[DetectedControl] = field(default_factory=list)
    ocr_lines: list[dict[str, Any]] = field(default_factory=list)
    dialogs_detected: list[dict[str, Any]] = field(default_factory=list)
    loading_indicators: list[dict[str, Any]] = field(default_factory=list)
    error_messages: list[str] = field(default_factory=list)
    canvas_rect: Optional[dict[str, int]] = None
    uia_window_token: str = ""
    image_hash: str = ""
    image_bgr: Optional[np.ndarray] = field(default=None, repr=False)
    timings_ms: dict[str, float] = field(default_factory=dict)
    uia_accessible: bool = True
    uia_note: str = ""
    max_age_s: float = 2.0

    def age_s(self) -> float:
        return max(0.0, time.monotonic() - self.captured_monotonic)

    def is_stale(self, max_age_s: Optional[float] = None, current_generation: Optional[int] = None) -> bool:
        limit = self.max_age_s if max_age_s is None else float(max_age_s)
        if not self.capture_ok:
            return True
        if current_generation is not None and self.generation != current_generation:
            return True
        return self.age_s() > limit

    def visible_text_joined(self, limit: int = 120) -> str:
        lines = [str(l.get("text") or "").strip() for l in self.ocr_lines[:limit] if str(l.get("text") or "").strip()]
        if lines:
            return "\n".join(lines)
        ctrl_texts = [c.visible_text or c.accessibility_name for c in self.controls[:limit] if (c.visible_text or c.accessibility_name)]
        return "\n".join(dict.fromkeys(ctrl_texts))

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "capture_mode": self.capture_mode,
            "captured_at": self.captured_at,
            "captured_at_iso": self.captured_at_iso,
            "age_s": round(self.age_s(), 3),
            "generation": self.generation,
            "capture_ok": self.capture_ok,
            "capture_error": self.capture_error,
            "origin": list(self.origin),
            "resolution": list(self.resolution),
            "dpi": self.dpi,
            "scale_percent": self.scale_percent,
            "monitors": [m.to_dict() for m in self.monitors],
            "active_window": self.active_window.to_dict() if self.active_window else None,
            "target_window": self.target_window.to_dict() if self.target_window else None,
            "controls_count": len(self.controls),
            "ocr_line_count": len(self.ocr_lines),
            "dialogs_detected": self.dialogs_detected,
            "loading_indicators": self.loading_indicators,
            "error_messages": self.error_messages,
            "canvas_rect": self.canvas_rect,
            "uia_accessible": self.uia_accessible,
            "uia_note": self.uia_note,
            "image_hash": self.image_hash,
            "timings_ms": self.timings_ms,
        }


@dataclass
class TargetMatchResult:
    found: bool
    query: str
    target: Optional[DetectedControl] = None
    candidates: list[DetectedControl] = field(default_factory=list)
    ambiguous: bool = False
    needs_clarification: bool = False
    clarification_prompt: str = ""
    accessible: bool = True
    enabled: bool = True
    visible: bool = True
    reason: str = ""
    snapshot_timestamp: float = 0.0
    window_identity: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "found": self.found,
            "query": self.query,
            "target": self.target.to_dict() if self.target else None,
            "candidates_count": len(self.candidates),
            "candidates": [c.to_dict() for c in self.candidates[:8]],
            "ambiguous": self.ambiguous,
            "needs_clarification": self.needs_clarification,
            "clarification_prompt": self.clarification_prompt,
            "accessible": self.accessible,
            "enabled": self.enabled,
            "visible": self.visible,
            "reason": self.reason,
            "snapshot_timestamp": self.snapshot_timestamp,
            "window_identity": self.window_identity,
        }


@dataclass
class ScreenChangeReport:
    changed: bool
    visual_diff_percent: float
    visual_mean_delta: float
    changed_boxes: list[dict[str, int]] = field(default_factory=list)
    window_changed: bool = False
    page_changed: bool = False
    menu_opened: bool = False
    menu_closed: bool = False
    dialog_opened: bool = False
    dialog_closed: bool = False
    button_state_changed: list[dict[str, Any]] = field(default_factory=list)
    text_changed: bool = False
    scroll_position_changed: bool = False
    loading_detected: bool = False
    loading_finished: bool = False
    error_messages_detected: list[str] = field(default_factory=list)
    controls_added: list[str] = field(default_factory=list)
    controls_removed: list[str] = field(default_factory=list)
    app_ready: bool = True
    completion_indicators: list[str] = field(default_factory=list)
    before_timestamp: float = 0.0
    after_timestamp: float = 0.0
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "changed": self.changed,
            "visual_diff_percent": round(self.visual_diff_percent, 4),
            "visual_mean_delta": round(self.visual_mean_delta, 3),
            "changed_boxes": self.changed_boxes[:12],
            "window_changed": self.window_changed,
            "page_changed": self.page_changed,
            "menu_opened": self.menu_opened,
            "menu_closed": self.menu_closed,
            "dialog_opened": self.dialog_opened,
            "dialog_closed": self.dialog_closed,
            "button_state_changed": self.button_state_changed[:12],
            "text_changed": self.text_changed,
            "scroll_position_changed": self.scroll_position_changed,
            "loading_detected": self.loading_detected,
            "loading_finished": self.loading_finished,
            "error_messages_detected": self.error_messages_detected,
            "controls_added": self.controls_added[:16],
            "controls_removed": self.controls_removed[:16],
            "app_ready": self.app_ready,
            "completion_indicators": self.completion_indicators,
            "before_timestamp": self.before_timestamp,
            "after_timestamp": self.after_timestamp,
            "summary": self.summary,
        }


# ─────────────────────────────────────────────────────────────────────────────
# Win32 Helpers (DPI, Multi-Monitor, Window Metadata, Class Name)
# ─────────────────────────────────────────────────────────────────────────────

def get_window_dpi_and_scale(hwnd: int = 0) -> tuple[int, int]:
    """Return (dpi, scale_percent) for `hwnd` or primary monitor using Win32 Per-Monitor DPI APIs."""
    if sys.platform != "win32":
        return 96, 100
    _ensure_dpi_aware()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if hwnd:
            dpi = int(user32.GetDpiForWindow(wintypes.HWND(hwnd)) or 0)
            if dpi >= 72:
                return dpi, int(round(dpi * 100.0 / 96.0))
        dpi = int(user32.GetDpiForSystem() or 96)
        return dpi, int(round(dpi * 100.0 / 96.0))
    except Exception:
        return 96, 100


def get_monitor_dpi(left: int, top: int, width: int, height: int) -> tuple[int, int]:
    if sys.platform != "win32":
        return 96, 100
    _ensure_dpi_aware()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        pt = wintypes.POINT(int(left + width // 2), int(top + height // 2))
        hmon = user32.MonitorFromPoint(pt, _MONITOR_DEFAULTTONEAREST)
        if hmon:
            dx = wintypes.UINT(96)
            dy = wintypes.UINT(96)
            if shcore.GetDpiForMonitor(hmon, _MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                dpi = int(dx.value or 96)
                return dpi, int(round(dpi * 100.0 / 96.0))
    except Exception:
        pass
    return get_window_dpi_and_scale(0)


def inspect_window_identity(hwnd: int, fg_hwnd: Optional[int] = None) -> Optional[WindowIdentity]:
    if sys.platform != "win32" or not hwnd:
        return None
    _ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        return None
    if fg_hwnd is None:
        fg_hwnd = int(user32.GetForegroundWindow() or 0)

    length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    tbuf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(wintypes.HWND(hwnd), tbuf, length + 1)
    title = tbuf.value.strip()

    cbuf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(wintypes.HWND(hwnd), cbuf, 256)
    cls = cbuf.value.strip()

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    proc_name = ""
    try:
        import psutil
        proc_name = psutil.Process(int(pid.value)).name()
    except Exception:
        pass

    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    w = max(0, rect.right - rect.left)
    h = max(0, rect.bottom - rect.top)
    dpi, scale = get_window_dpi_and_scale(hwnd)
    app_name = Path(proc_name).stem if proc_name else (title.split(" - ")[-1] if title else "unknown")

    # Detect dialog via class name, modal WS_EX_DLGMODALFRAME (0x0001), or owner window
    GWL_EXSTYLE = -20
    WS_EX_DLGMODALFRAME = 0x00000001
    GW_OWNER = 4
    try:
        ex_style = int(user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE) or 0)
        owner = int(user32.GetWindow(wintypes.HWND(hwnd), GW_OWNER) or 0)
    except Exception:
        ex_style, owner = 0, 0
    is_dlg = bool(cls in _DIALOG_CLASS_NAMES or (ex_style & WS_EX_DLGMODALFRAME) or (owner != 0 and w < 900 and h < 700))

    return WindowIdentity(
        hwnd=int(hwnd),
        pid=int(pid.value),
        process_name=proc_name,
        app_name=app_name,
        title=title,
        class_name=cls,
        rect={"left": int(rect.left), "top": int(rect.top), "right": int(rect.right), "bottom": int(rect.bottom), "width": int(w), "height": int(h)},
        dpi=dpi,
        scale_percent=scale,
        minimized=bool(user32.IsIconic(wintypes.HWND(hwnd))),
        maximized=bool(user32.IsZoomed(wintypes.HWND(hwnd))),
        responding=is_window_responding(hwnd, timeout_ms=200),
        elevated=bool(is_pid_elevated(int(pid.value))),
        is_foreground=(int(hwnd) == int(fg_hwnd)),
        is_dialog=is_dlg,
    )


def enumerate_monitors() -> list[MonitorInfo]:
    _ensure_dpi_aware()
    monitors: list[MonitorInfo] = []
    try:
        import mss
        with mss.mss() as sct:
            for idx, m in enumerate(sct.monitors[1:], start=1):
                l, t, w, h = int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"])
                dpi, scale = get_monitor_dpi(l, t, w, h)
                monitors.append(MonitorInfo(
                    index=idx,
                    left=l,
                    top=t,
                    width=w,
                    height=h,
                    dpi=dpi,
                    scale_percent=scale,
                    is_primary=(l == 0 and t == 0),
                ))
    except Exception:
        if sys.platform == "win32":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            w = int(user32.GetSystemMetrics(0) or 1920)
            h = int(user32.GetSystemMetrics(1) or 1080)
            dpi, scale = get_window_dpi_and_scale(0)
            monitors.append(MonitorInfo(index=1, left=0, top=0, width=w, height=h, dpi=dpi, scale_percent=scale, is_primary=True))
    return monitors


def enumerate_visible_windows(limit: int = 50) -> list[WindowIdentity]:
    if sys.platform != "win32":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    fg = int(user32.GetForegroundWindow() or 0)
    results: list[WindowIdentity] = []
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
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
        wid = inspect_window_identity(int(hwnd), fg_hwnd=fg)
        if wid and wid.title and wid.title not in ("Program Manager", "Windows Input Experience"):
            if wid.minimized or (wid.rect["width"] >= 20 and wid.rect["height"] >= 20):
                results.append(wid)
        return True

    user32.EnumWindows(ENUMPROC(_cb), 0)
    return results


# ─────────────────────────────────────────────────────────────────────────────
# Screen Intelligence Agent
# ─────────────────────────────────────────────────────────────────────────────

class ScreenIntelligenceAgent:
    """PRIORITY 1 + PHASE 2: Continuous Event-Driven Screen Intelligence Engine for ULTRON."""

    def __init__(self, *, default_max_age_s: float = 5.0, uia_timeout_s: float = 4.0) -> None:
        _ensure_dpi_aware()
        self._lock = threading.RLock()
        self._uia = OpenSkyUIAClient(timeout_s=uia_timeout_s)
        self._default_max_age_s = float(default_max_age_s)
        self._generation: int = 1
        self._last_snapshot: Optional[ScreenSnapshot] = None
        # Event-driven continuous observer state (lightweight Win32 watcher, ~0% idle CPU)
        self._observer_thread: Optional[threading.Thread] = None
        self._observer_stop = threading.Event()
        self._observer_running: bool = False
        self._observer_last_state: tuple[int, str, tuple[int, int, int, int], int] = (0, "", (0, 0, 0, 0), 96)
        self._observer_events: list[dict[str, Any]] = []
        self._last_activity_mono: float = time.monotonic()
        self._stats: dict[str, Any] = {
            "captures": 0,
            "capture_failures": 0,
            "cache_hits": 0,
            "cache_invalidations": 0,
            "observer_events": 0,
            "dom_fusions": 0,
            "vision_fallbacks": 0,
            "last_capture_ms": 0.0,
            "last_uia_ms": 0.0,
            "last_ocr_ms": 0.0,
            "last_cv_ms": 0.0,
            "last_dom_ms": 0.0,
            "last_total_ms": 0.0,
        }

    # ── Continuous Event-Driven Screen Observer (Phase 2) ────────────────────

    def start_continuous_observer(self, *, poll_active_s: float = 0.18, poll_idle_s: float = 0.65) -> bool:
        """Start lightweight Win32 window/title/rect/DPI change observer (~0% idle CPU).
        Immediately invalidates cached element maps when foreground window, Chrome tab title,
        window position/size, or display DPI changes."""
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._observer_running and self._observer_thread and self._observer_thread.is_alive():
                return True
            self._observer_stop.clear()
            self._observer_running = True

        def _watch_loop() -> None:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            while not self._observer_stop.is_set():
                try:
                    fg = int(u32.GetForegroundWindow() or 0)
                    title = ""
                    rect_t = (0, 0, 0, 0)
                    dpi = 96
                    if fg:
                        ln = int(u32.GetWindowTextLengthW(wintypes.HWND(fg)) or 0)
                        if ln > 0:
                            buf = ctypes.create_unicode_buffer(min(256, ln + 1))
                            u32.GetWindowTextW(wintypes.HWND(fg), buf, len(buf))
                            title = buf.value.strip()
                        r = wintypes.RECT()
                        if u32.GetWindowRect(wintypes.HWND(fg), ctypes.byref(r)):
                            rect_t = (int(r.left), int(r.top), int(r.right), int(r.bottom))
                        try:
                            dpi = int(u32.GetDpiForWindow(wintypes.HWND(fg)) or 96)
                        except Exception:
                            dpi = 96

                    cur = (fg, title, rect_t, dpi)
                    with self._lock:
                        prev = self._observer_last_state
                        if prev[0] != 0 and cur != prev:
                            reasons: list[str] = []
                            if cur[0] != prev[0]:
                                reasons.append("window_changed")
                            if cur[1] != prev[1]:
                                reasons.append("title_or_tab_changed")
                            if cur[2] != prev[2]:
                                reasons.append("layout_moved_or_resized")
                            if cur[3] != prev[3]:
                                reasons.append("dpi_changed")
                            reason_s = "+".join(reasons) or "desktop_changed"
                            self._observer_last_state = cur
                            self._generation += 1
                            self._stats["cache_invalidations"] += 1
                            self._stats["observer_events"] += 1
                            self._last_activity_mono = time.monotonic()
                            self._observer_events.append({
                                "ts": time.time(),
                                "reason": reason_s,
                                "hwnd": fg,
                                "title": title[:120],
                                "rect": list(rect_t),
                                "dpi": dpi,
                                "generation": self._generation,
                            })
                            if len(self._observer_events) > 40:
                                self._observer_events = self._observer_events[-40:]
                        elif prev[0] == 0 and fg != 0:
                            self._observer_last_state = cur
                        idle_s = time.monotonic() - self._last_activity_mono
                except Exception:
                    idle_s = 10.0

                sleep_for = poll_active_s if idle_s < 12.0 else poll_idle_s
                self._observer_stop.wait(sleep_for)

            with self._lock:
                self._observer_running = False

        th = threading.Thread(target=_watch_loop, name="ultron-screen-observer", daemon=True)
        with self._lock:
            self._observer_thread = th
        th.start()
        return True

    def stop_continuous_observer(self) -> None:
        self._observer_stop.set()
        with self._lock:
            self._observer_running = False

    def get_observer_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._observer_running,
                "generation": self._generation,
                "events_recorded": self._stats.get("observer_events", 0),
                "recent_events": list(self._observer_events[-8:]),
                "last_window_hwnd": self._observer_last_state[0],
                "last_window_title": self._observer_last_state[1],
            }

    # ── H. Cache / Freshness / Performance Management ────────────────────────

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def invalidate_cache(self, reason: str = "state_changed") -> int:
        """Invalidate any cached snapshot immediately after any click/key/window change."""
        try:
            from core.universal_screen_grounder import invalidate_fast_ocr_cache
            invalidate_fast_ocr_cache()
        except Exception:
            pass
        with self._lock:
            self._generation += 1
            self._stats["cache_invalidations"] += 1
            return self._generation

    def is_snapshot_stale(self, snapshot: Optional[ScreenSnapshot], max_age_s: Optional[float] = None) -> bool:
        if snapshot is None:
            return True
        return snapshot.is_stale(max_age_s=max_age_s, current_generation=self.generation)

    def get_performance_stats(self) -> dict[str, Any]:
        rss_mb = 0.0
        try:
            import psutil
            rss_mb = round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
        except Exception:
            pass
        with self._lock:
            return {**self._stats, "generation": self._generation, "process_rss_mb": rss_mb}

    # ── A. Screen Capture Engine ─────────────────────────────────────────────

    def list_monitors(self) -> list[MonitorInfo]:
        return enumerate_monitors()

    def get_active_window(self) -> Optional[WindowIdentity]:
        if sys.platform != "win32":
            return None
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        fg = int(user32.GetForegroundWindow() or 0)
        return inspect_window_identity(fg, fg_hwnd=fg) if fg else None

    def verify_foreground_window(
        self,
        *,
        expected_hwnd: Optional[int] = None,
        expected_app: str = "",
        expected_title: str = "",
    ) -> tuple[bool, Optional[WindowIdentity], str]:
        active = self.get_active_window()
        if active is None:
            return False, None, "No foreground window detected."
        if expected_hwnd is not None and active.hwnd != int(expected_hwnd):
            return False, active, f"Foreground hwnd={active.hwnd} ('{active.title}') does not match expected hwnd={expected_hwnd}."
        if expected_app:
            q = expected_app.strip().lower()
            if q not in active.process_name.lower() and q not in active.app_name.lower() and q not in active.title.lower():
                return False, active, f"Foreground app '{active.process_name}' ('{active.title}') does not match expected '{expected_app}'."
        if expected_title:
            qt = expected_title.strip().lower()
            if qt not in active.title.lower():
                return False, active, f"Foreground title '{active.title}' does not contain expected '{expected_title}'."
        return True, active, f"Foreground verified: '{active.title}' ({active.process_name})."

    def find_window(self, app_or_title: str = "", hwnd: Optional[int] = None) -> Optional[WindowIdentity]:
        if hwnd:
            return inspect_window_identity(int(hwnd))
        q = (app_or_title or "").strip().lower()
        if not q:
            return self.get_active_window()
        wins = enumerate_visible_windows(limit=60)
        # Exact process or app name first, then substring in title
        for w in wins:
            if q == w.process_name.lower() or q == w.app_name.lower() or f"{q}.exe" == w.process_name.lower():
                return w
        for w in wins:
            if q in w.title.lower() or q in w.process_name.lower():
                return w
        return None

    def _grab_region_bgr(self, region: dict[str, int]) -> tuple[Optional[np.ndarray], str]:
        """Capture a screen region via mss with capture failure detection."""
        if region.get("width", 0) <= 0 or region.get("height", 0) <= 0:
            return None, f"Invalid capture dimensions: {region}"
        try:
            import mss
            with mss.mss() as sct:
                # Clamp region within virtual desktop bounds to prevent mss errors
                vd = sct.monitors[0]
                vx0, vy0 = int(vd["left"]), int(vd["top"])
                vx1, vy1 = vx0 + int(vd["width"]), vy0 + int(vd["height"])
                l = max(vx0, min(vx1 - 1, int(region["left"])))
                t = max(vy0, min(vy1 - 1, int(region["top"])))
                r = max(l + 1, min(vx1, int(region["left"]) + int(region["width"])))
                b = max(t + 1, min(vy1, int(region["top"]) + int(region["height"])))
                # Keep region dict aligned with actual clamped physical origin grabbed by mss
                # (prevents 8-11px coordinate shift on maximized Windows 11 windows with negative margins!)
                region["left"] = l
                region["top"] = t
                region["width"] = r - l
                region["height"] = b - t
                shot = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
                arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape((shot.height, shot.width, 4))
                bgr = cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
                if bgr.size == 0 or bgr.shape[0] < 2 or bgr.shape[1] < 2:
                    return None, "Captured image was empty."
                # Detect completely black / locked desktop frame (all zeros)
                if int(bgr.max()) == 0:
                    return bgr, "Captured frame is completely black (possible locked desktop or protected DRM/UAC surface)."
                return bgr, ""
        except Exception as exc:
            return None, f"Screen capture failed: {type(exc).__name__}: {exc}"

    def _query_uia_full(
        self,
        *,
        hwnd: Optional[int] = None,
        allow_self: bool = False,
        named: bool = True,
    ) -> tuple[Optional[dict[str, Any]], bool, str]:
        """Run OpenSky out-of-process UIA helper in full mode (returns all 22 control types + disabled + automationId)."""
        if not self._uia.available():
            return None, False, "opensky-controls.exe UIA helper unavailable"
        req: dict[str, Any] = {
            "self": int(os.getpid()),
            "full": True,
            "named": bool(named),
        }
        if hwnd:
            req["hwnd"] = int(hwnd)
        if allow_self:
            req["allowSelf"] = True

        import json
        import subprocess
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [str(self._uia.helper_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
                env=self._uia._clean_env(),
                text=True,
                encoding="utf-8",
                creationflags=creationflags,
            )
            out, _ = proc.communicate(json.dumps(req) + "\n", timeout=self._uia.timeout_s)
            lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
            if not lines:
                return None, False, "UIA helper returned empty output (window may be elevated/UIPI-protected or inaccessible)."
            if lines[0] == '"ready"':
                lines = lines[1:]
            if not lines:
                return None, False, "UIA helper could not access target window (elevated, offscreen, or non-UIA surface)."
            data = json.loads(lines[0])
            if isinstance(data, dict) and isinstance(data.get("controls"), list):
                return data, True, ""
            return None, False, "Unexpected UIA response format."
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return None, False, "UIA tree walk timed out (target application may be unresponsive)."
        except Exception as exc:
            return None, False, f"UIA inspection failed: {exc}"

    def _run_ocr(self, bgr: np.ndarray, origin: tuple[int, int]) -> list[dict[str, Any]]:
        """Native in-process Windows 11 WinRT OCR (~40-110ms, word+line boxes); PowerShell fallback only if unavailable."""
        try:
            from core.universal_screen_grounder import run_fast_winrt_ocr
            fast_lines = run_fast_winrt_ocr(bgr, origin=origin, use_cache=True)
            if fast_lines is not None:
                return fast_lines
        except Exception:
            pass
        try:
            from actions._whatsapp_driver import read_ocr_lines
            return read_ocr_lines(bgr, origin=origin) or []
        except Exception:
            return []

    def _detect_canvas_cv(self, bgr: np.ndarray, origin: tuple[int, int], target_win: Optional[WindowIdentity]) -> Optional[dict[str, Any]]:
        """Theme-independent Paint / drawing canvas detection (UIA canvas anchor + OpenCV backdrop/edge fallback).
        Supports white, dark, colored, and already-drawn canvases across light/dark themes and DPI scales."""
        if target_win is None and (bgr is None or bgr.size == 0):
            return None
        app_l = (target_win.process_name if target_win else "").lower() + " " + (target_win.title if target_win else "").lower()
        is_art_app = any(k in app_l for k in ("mspaint", "paint", "photoshop", "gimp", "krita", "canvas", "draw", "whiteboard"))
        if target_win is not None and not is_art_app:
            return None
        try:
            from core.universal_screen_grounder import detect_paint_canvas
            dpi_scale = (float(target_win.scale_percent) / 100.0) if (target_win and target_win.scale_percent) else 1.0
            return detect_paint_canvas(
                hwnd=int(target_win.hwnd) if target_win else 0,
                bgr=bgr,
                origin=origin,
                window_rect=target_win.rect if target_win else None,
                dpi_scale=dpi_scale,
            )
        except Exception:
            return None

    def _detect_loading_and_errors(
        self,
        controls: list[DetectedControl],
        ocr_lines: list[dict[str, Any]],
        active_win: Optional[WindowIdentity],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        loading: list[dict[str, Any]] = []
        errors: list[str] = []

        if active_win and not active_win.responding:
            loading.append({"source": "win32", "reason": "window_not_responding", "text": f"{active_win.title} is not responding"})
            errors.append(f"Window '{active_win.title}' is not responding")

        _INTERACTIVE_NON_LOADING = frozenset({"button", "checkbox", "radio_button", "menu", "submenu", "tab", "combo_box", "dropdown", "link", "text_field"})
        for c in controls:
            if c.control_type == "loading_indicator":
                val = c.current_state.get("current")
                max_v = c.current_state.get("max")
                # Progress bar still in progress (indeterminate or < 100%)
                if val is None or max_v is None or (float(max_v) > 0 and float(val) < float(max_v)):
                    loading.append({
                        "source": "uia_progressbar",
                        "name": c.accessibility_name or c.automation_id or "ProgressBar",
                        "value": val,
                        "max": max_v,
                        "rect": c.bounding_rect,
                    })
            elif c.control_type not in _INTERACTIVE_NON_LOADING:
                txt_l = f"{c.visible_text} {c.accessibility_name}".lower()
                if any(p in txt_l for p in _LOADING_TEXT_PATTERNS):
                    loading.append({"source": "uia_text", "text": c.visible_text or c.accessibility_name, "rect": c.bounding_rect})

        for ln in ocr_lines:
            txt = str(ln.get("text") or "").strip()
            low = txt.lower()
            if any(p in low for p in _LOADING_TEXT_PATTERNS):
                loading.append({"source": "ocr", "text": txt, "rect": ln.get("rect")})
            if any(p in low for p in _ERROR_TEXT_PATTERNS):
                if txt not in errors:
                    errors.append(txt)

        return loading, errors[:20]

    def _detect_dialogs(
        self,
        controls: list[DetectedControl],
        visible_windows: list[WindowIdentity],
        active_win: Optional[WindowIdentity],
    ) -> list[dict[str, Any]]:
        dialogs: list[dict[str, Any]] = []
        if active_win and active_win.is_dialog:
            dialogs.append({
                "source": "win32_window",
                "hwnd": active_win.hwnd,
                "title": active_win.title,
                "class_name": active_win.class_name,
                "rect": active_win.rect,
            })
        for w in visible_windows:
            if w.is_dialog and (not active_win or w.hwnd != active_win.hwnd):
                if active_win and w.pid == active_win.pid:
                    dialogs.append({
                        "source": "win32_owned_dialog",
                        "hwnd": w.hwnd,
                        "title": w.title,
                        "class_name": w.class_name,
                        "rect": w.rect,
                    })
        for c in controls:
            if c.control_type in ("dialog", "popup"):
                dialogs.append({
                    "source": "uia",
                    "name": c.accessibility_name or c.visible_text or c.class_name,
                    "automation_id": c.automation_id,
                    "rect": c.bounding_rect,
                })
        return dialogs

    def capture(
        self,
        *,
        mode: str = "fullscreen",
        app_or_title: str = "",
        hwnd: Optional[int] = None,
        monitor_index: int = 1,
        include_uia: bool = True,
        include_ocr: bool = True,
        include_cv: bool = True,
        allow_self_uia: bool = False,
        max_age_s: Optional[float] = None,
        use_cache: bool = False,
    ) -> ScreenSnapshot:
        """Capture a fresh (or explicitly freshness-validated cached) ScreenSnapshot."""
        t0 = time.perf_counter()
        if not self._observer_running and sys.platform == "win32":
            self.start_continuous_observer()
        self._last_activity_mono = time.monotonic()
        eff_max_age = self._default_max_age_s if max_age_s is None else float(max_age_s)

        if use_cache:
            with self._lock:
                cached = self._last_snapshot
                if (
                    cached is not None
                    and cached.capture_mode == mode
                    and not cached.is_stale(max_age_s=eff_max_age, current_generation=self._generation)
                    and (not include_ocr or bool(cached.ocr_lines))
                    and (not include_uia or bool(cached.controls))
                ):
                    self._stats["cache_hits"] += 1
                    return cached

        gen = self.generation
        now_wall = time.time()
        now_iso = datetime.fromtimestamp(now_wall, tz=timezone.utc).isoformat()
        now_mono = time.monotonic()
        snap_id = f"snap_{int(now_wall * 1000)}_{gen}"

        monitors = enumerate_monitors()
        active_win = self.get_active_window()
        vis_wins = enumerate_visible_windows(limit=40)
        target_win = active_win

        # Resolve capture region according to capture mode
        region: dict[str, int]
        dpi, scale = get_window_dpi_and_scale(active_win.hwnd if active_win else 0)

        if mode == "active_window":
            if active_win is None or active_win.minimized:
                with self._lock:
                    self._stats["capture_failures"] += 1
                return ScreenSnapshot(
                    snapshot_id=snap_id, capture_mode=mode, captured_at=now_wall, captured_at_iso=now_iso,
                    captured_monotonic=now_mono, generation=gen, capture_ok=False,
                    capture_error="No visible non-minimized active window to capture.",
                    monitors=monitors, active_window=active_win, visible_windows=vis_wins, max_age_s=eff_max_age,
                )
            r = active_win.rect
            region = {"left": r["left"], "top": r["top"], "width": r["width"], "height": r["height"]}
            dpi, scale = active_win.dpi, active_win.scale_percent
        elif mode == "app_window":
            target_win = self.find_window(app_or_title=app_or_title, hwnd=hwnd)
            if target_win is None or target_win.minimized:
                with self._lock:
                    self._stats["capture_failures"] += 1
                return ScreenSnapshot(
                    snapshot_id=snap_id, capture_mode=mode, captured_at=now_wall, captured_at_iso=now_iso,
                    captured_monotonic=now_mono, generation=gen, capture_ok=False,
                    capture_error=f"Application window '{app_or_title or hwnd}' not found or minimized.",
                    monitors=monitors, active_window=active_win, visible_windows=vis_wins, max_age_s=eff_max_age,
                )
            r = target_win.rect
            region = {"left": r["left"], "top": r["top"], "width": r["width"], "height": r["height"]}
            dpi, scale = target_win.dpi, target_win.scale_percent
        elif mode == "all_monitors":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            region = {
                "left": int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)),
                "top": int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)),
                "width": int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)),
                "height": int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)),
            }
        elif mode == "monitor":
            idx = max(1, min(len(monitors), int(monitor_index))) if monitors else 1
            m = monitors[idx - 1] if monitors else MonitorInfo(1, 0, 0, 1920, 1080)
            region = {"left": m.left, "top": m.top, "width": m.width, "height": m.height}
            dpi, scale = m.dpi, m.scale_percent
        else:  # fullscreen (primary monitor)
            m = next((x for x in monitors if x.is_primary), monitors[0] if monitors else MonitorInfo(1, 0, 0, 1920, 1080))
            region = {"left": m.left, "top": m.top, "width": m.width, "height": m.height}
            dpi, scale = m.dpi, m.scale_percent

        t_cap = time.perf_counter()
        bgr, cap_err = self._grab_region_bgr(region)
        cap_ms = round((time.perf_counter() - t_cap) * 1000.0, 2)

        if bgr is None:
            with self._lock:
                self._stats["capture_failures"] += 1
            return ScreenSnapshot(
                snapshot_id=snap_id, capture_mode=mode, captured_at=now_wall, captured_at_iso=now_iso,
                captured_monotonic=now_mono, generation=gen, capture_ok=False, capture_error=cap_err,
                monitors=monitors, active_window=active_win, target_window=target_win, visible_windows=vis_wins,
                max_age_s=eff_max_age, timings_ms={"capture_ms": cap_ms},
            )

        origin = (int(region["left"]), int(region["top"]))
        resolution = (int(bgr.shape[1]), int(bgr.shape[0]))
        img_hash = hashlib.blake2b(cv2.resize(bgr, (96, 54)).tobytes(), digest_size=12).hexdigest()

        # B & C. Visual Understanding: UIA + OCR + CV
        controls: list[DetectedControl] = []
        uia_token = ""
        uia_ok = True
        uia_note = ""
        t_uia = time.perf_counter()
        if include_uia and target_win is not None:
            # Fast Tier-1 in-process C++ COM IUIAutomation CacheRequest (~35-85ms vs 395ms subprocess!)
            cached_hit = False
            try:
                from core.universal_screen_grounder import scan_window_uia_cached
                cached_els, _c_ms = scan_window_uia_cached(
                    int(target_win.hwnd),
                    include_images=True,
                    include_text=False,
                    window_rect=target_win.rect,
                )
                if cached_els:
                    cached_hit = True
                    uia_ok = True
                    win_dict = target_win.to_dict()
                    for ce in cached_els:
                        ctype = _ROLE_NORMALIZATION.get(ce.control_type, ce.control_type)
                        state_obj: dict[str, Any] = {}
                        if ce.value:
                            state_obj["value"] = ce.value[:200]
                        vis_txt = ce.name or (ce.value[:120] if ctype == "text_field" else "")
                        controls.append(DetectedControl(
                            app_identity=target_win.process_name or target_win.app_name,
                            window_identity=win_dict,
                            control_type=ctype,
                            visible_text=vis_txt,
                            accessibility_name=ce.name,
                            automation_id=ce.automation_id,
                            bounding_rect=dict(ce.rect),
                            current_state=state_obj,
                            enabled=ce.enabled,
                            visible=ce.visible,
                            confidence=0.96 if ce.name else 0.86,
                            screenshot_timestamp=now_wall,
                            identification_method="uia",
                            raw_role=ce.control_type,
                            class_name=ce.class_name,
                            accessible=True,
                        ))
            except Exception:
                cached_hit = False

            if not cached_hit:
                uia_hwnd = target_win.hwnd if (mode == "app_window" or hwnd) else None
                uia_data, uia_ok, uia_note = self._query_uia_full(
                    hwnd=uia_hwnd,
                    allow_self=allow_self_uia or (target_win.pid == os.getpid()),
                    named=True,
                )
                if uia_data:
                    uia_token = str(uia_data.get("window") or "")
                    win_dict = target_win.to_dict()
                    for raw in uia_data.get("controls") or []:
                        raw_role = str(raw.get("role") or "").lower()
                        ctype = _ROLE_NORMALIZATION.get(raw_role, "app_control")
                        x = int(round(float(raw.get("x") or 0)))
                        y = int(round(float(raw.get("y") or 0)))
                        w = int(round(float(raw.get("width") or 0)))
                        h = int(round(float(raw.get("height") or 0)))
                        if w <= 0 or h <= 0:
                            continue
                        cls_name = str(raw.get("className") or "")
                        if raw_role == "menuitem" and ("menu" in cls_name.lower() or y < (target_win.rect["top"] + 80)):
                            ctype = "menu"
                        elif raw_role == "combobox":
                            ctype = "dropdown" if "dropdown" in str(raw.get("name") or "").lower() else "combo_box"

                        state_obj = {}
                        if raw.get("value") is not None:
                            state_obj["value"] = raw.get("value")
                        if raw.get("state") is not None:
                            if ctype in ("checkbox", "switch"):
                                state_obj["checked"] = bool(raw.get("state"))
                            elif ctype in ("radio_button", "tab", "file_entry"):
                                state_obj["selected"] = bool(raw.get("state"))
                            elif ctype in ("combo_box", "dropdown", "menu", "submenu"):
                                state_obj["expanded"] = bool(raw.get("state"))
                            else:
                                state_obj["state"] = raw.get("state")
                        if raw.get("min") is not None:
                            state_obj["min"] = raw.get("min")
                        if raw.get("max") is not None:
                            state_obj["max"] = raw.get("max")
                        if raw.get("current") is not None:
                            state_obj["current"] = raw.get("current")

                        name_s = str(raw.get("name") or "").strip()
                        val_s = str(raw.get("value") or "").strip()
                        vis_txt = name_s or (val_s[:120] if ctype == "text_field" else "")

                        controls.append(DetectedControl(
                            app_identity=target_win.process_name or target_win.app_name,
                            window_identity=win_dict,
                            control_type=ctype,
                            visible_text=vis_txt,
                            accessibility_name=name_s,
                            automation_id=str(raw.get("automationId") or ""),
                            bounding_rect={
                                "left": x, "top": y, "right": x + w, "bottom": y + h,
                                "width": w, "height": h, "cx": x + w // 2, "cy": y + h // 2,
                            },
                            current_state=state_obj,
                            enabled=bool(raw.get("enabled", True)),
                            visible=bool(raw.get("visible", True)),
                            confidence=0.96 if name_s else 0.85,
                            screenshot_timestamp=now_wall,
                            identification_method="uia",
                            uia_id=str(raw.get("id") or ""),
                            raw_role=raw_role,
                            class_name=cls_name,
                            accessible=True,
                        ))
        uia_ms = round((time.perf_counter() - t_uia) * 1000.0, 2)

        t_ocr = time.perf_counter()
        ocr_lines = self._run_ocr(bgr, origin) if include_ocr else []
        ocr_ms = round((time.perf_counter() - t_ocr) * 1000.0, 2)

        # Fuse OCR into UIA controls (upgrades visible_text & marks method='uia+ocr') and add OCR-only hits
        if ocr_lines and target_win is not None:
            win_dict = target_win.to_dict()
            for ln in ocr_lines:
                txt = str(ln.get("text") or "").strip()
                r = ln.get("rect") or [0, 0, 0, 0]
                if not txt or len(r) != 4:
                    continue
                x0, y0, x1, y1 = int(r[0]), int(r[1]), int(r[2]), int(r[3])
                cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
                matched_uia = False
                for c in controls:
                    br = c.bounding_rect
                    if br["left"] - 4 <= cx <= br["right"] + 4 and br["top"] - 4 <= cy <= br["bottom"] + 4:
                        if not c.visible_text:
                            c.visible_text = txt
                        c.identification_method = "uia+ocr"
                        c.confidence = min(0.99, c.confidence + 0.02)
                        matched_uia = True
                        break
                if not matched_uia:
                    controls.append(DetectedControl(
                        app_identity=target_win.process_name or target_win.app_name,
                        window_identity=win_dict,
                        control_type="app_control",
                        visible_text=txt,
                        accessibility_name="",
                        automation_id="",
                        bounding_rect={
                            "left": x0, "top": y0, "right": x1, "bottom": y1,
                            "width": max(1, x1 - x0), "height": max(1, y1 - y0),
                            "cx": cx, "cy": cy,
                        },
                        current_state={},
                        enabled=True,
                        visible=True,
                        confidence=0.78,
                        screenshot_timestamp=now_wall,
                        identification_method="ocr",
                    ))

        t_cv = time.perf_counter()
        # Optional Chrome CDP DOM fusion when target window is Google Chrome and CDP is active (<15ms fail-fast when off)
        t_dom = time.perf_counter()
        if target_win is not None and "chrome" in (target_win.process_name or "").lower():
            try:
                from core.chrome_cdp_bridge import get_chrome_cdp_bridge
                cdp = get_chrome_cdp_bridge()
                if cdp.is_connected():
                    dom_res = cdp.inspect_active_dom_elements(
                        win_rect=target_win.rect,
                        title_hint=target_win.title.replace(" - Google Chrome", "").strip()[:36],
                        max_elements=100,
                    )
                    if dom_res.get("ok") and dom_res.get("elements"):
                        win_dict = target_win.to_dict()
                        for de in dom_res["elements"]:
                            drole = _ROLE_NORMALIZATION.get(str(de.get("role") or "").lower(), str(de.get("role") or "app_control").lower())
                            if de.get("tag") == "a":
                                drole = "link"
                            elif de.get("tag") == "img":
                                drole = "icon"
                            elif de.get("tag") in ("input", "textarea"):
                                drole = "text_field"
                            controls.append(DetectedControl(
                                app_identity=target_win.process_name or "chrome.exe",
                                window_identity=win_dict,
                                control_type=drole,
                                visible_text=str(de.get("text") or ""),
                                accessibility_name=str(de.get("aria") or de.get("text") or ""),
                                automation_id=str(de.get("id") or ""),
                                bounding_rect=dict(de["rect"]),
                                current_state={"href": de.get("href", ""), "tag": de.get("tag", "")},
                                enabled=bool(de.get("enabled", True)),
                                visible=True,
                                confidence=0.98,
                                screenshot_timestamp=now_wall,
                                identification_method="dom",
                                raw_role=str(de.get("role") or de.get("tag") or ""),
                                parent_container=str(de.get("parent") or "document"),
                                locator=f"dom:#{de['id']}" if de.get("id") else f"dom:{de.get('tag','el')}[{de.get('dom_index',0)}]",
                                accessible=True,
                            ))
                        with self._lock:
                            self._stats["dom_fusions"] += 1
            except Exception:
                pass
        dom_ms = round((time.perf_counter() - t_dom) * 1000.0, 2)

        canvas_rect = self._detect_canvas_cv(bgr, origin, target_win) if include_cv else None
        if canvas_rect and target_win is not None:
            c_method = str(canvas_rect.get("method") or "theme_independent_canvas")
            c_tone = str(canvas_rect.get("canvas_tone") or "unknown")
            c_bounds = {
                k: int(canvas_rect[k])
                for k in ("left", "top", "right", "bottom", "width", "height", "cx", "cy")
                if k in canvas_rect
            }
            controls.append(DetectedControl(
                app_identity=target_win.process_name or target_win.app_name,
                window_identity=target_win.to_dict(),
                control_type="canvas",
                visible_text="Drawing Canvas",
                accessibility_name="Canvas",
                automation_id="image" if c_method == "uia_paint_canvas" else "",
                bounding_rect=c_bounds,
                current_state={
                    "detected_by": c_method,
                    "canvas_tone": c_tone,
                    "theme_independent": True,
                    "verified": bool(canvas_rect.get("verified", True)),
                },
                enabled=True,
                visible=True,
                confidence=0.98 if c_method == "uia_paint_canvas" else 0.93,
                screenshot_timestamp=now_wall,
                identification_method="uia+cv" if c_method == "uia_paint_canvas" else "cv",
                parent_container="canvas_area",
                locator="uia:aid=image" if c_method == "uia_paint_canvas" else f"cv:{c_method}",
            ))
        loading_indicators, error_messages = self._detect_loading_and_errors(controls, ocr_lines, target_win)
        dialogs_detected = self._detect_dialogs(controls, vis_wins, target_win)
        cv_ms = round((time.perf_counter() - t_cv) * 1000.0, 2)
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        done_wall = time.time()
        done_mono = time.monotonic()
        win_lbl = (target_win.title[:48] if target_win else "desktop")
        for idx_c, c in enumerate(controls, 1):
            c.screenshot_timestamp = done_wall
            if not c.element_id:
                c.element_id = f"el_{idx_c}"
            if not c.parent_container:
                c.parent_container = win_lbl
            if not c.locator:
                if c.automation_id:
                    c.locator = f"uia:aid={c.automation_id}"
                elif c.uia_id:
                    c.locator = f"uia:id={c.uia_id}"
                elif c.identification_method == "ocr":
                    c.locator = f"ocr:{c.visible_text[:40]}"
                else:
                    c.locator = f"{c.identification_method}:{c.control_type}@{c.bounding_rect.get('cx',0)},{c.bounding_rect.get('cy',0)}"

        snap = ScreenSnapshot(
            snapshot_id=snap_id,
            capture_mode=mode,
            captured_at=done_wall,
            captured_at_iso=datetime.fromtimestamp(done_wall, tz=timezone.utc).isoformat(),
            captured_monotonic=done_mono,
            generation=gen,
            capture_ok=True,
            capture_error=cap_err,
            origin=origin,
            resolution=resolution,
            dpi=dpi,
            scale_percent=scale,
            monitors=monitors,
            active_window=active_win,
            target_window=target_win,
            visible_windows=vis_wins,
            controls=controls,
            ocr_lines=ocr_lines,
            dialogs_detected=dialogs_detected,
            loading_indicators=loading_indicators,
            error_messages=error_messages,
            canvas_rect=canvas_rect,
            uia_window_token=uia_token,
            image_hash=img_hash,
            image_bgr=bgr,
            timings_ms={"capture_ms": cap_ms, "uia_ms": uia_ms, "ocr_ms": ocr_ms, "dom_ms": dom_ms, "cv_ms": cv_ms, "total_ms": total_ms},
            uia_accessible=uia_ok,
            uia_note=uia_note,
            max_age_s=eff_max_age,
        )

        with self._lock:
            self._last_snapshot = snap
            self._stats["captures"] += 1
            self._stats["last_capture_ms"] = cap_ms
            self._stats["last_uia_ms"] = uia_ms
            self._stats["last_ocr_ms"] = ocr_ms
            self._stats["last_dom_ms"] = dom_ms
            self._stats["last_cv_ms"] = cv_ms
            self._stats["last_total_ms"] = total_ms

        return snap

    # ── Phase 2/4/7 Pre-Click Re-Verification & Tiered Visual Grounding ──────

    def reverify_target(self, control: DetectedControl, *, max_age_s: float = 2.5) -> tuple[bool, str]:
        """Fast pre-click check verifying target freshness, window existence, visibility, and layout stability."""
        if control is None:
            return False, "No control to verify."
        if not control.visible or not control.enabled:
            return False, f"Control '{control.visible_text or control.accessibility_name}' is not visible or disabled."
        age = max(0.0, time.time() - float(control.screenshot_timestamp or 0.0))
        if age > max_age_s:
            return False, f"Target observation is stale ({age:.2f}s old > {max_age_s:.1f}s)."
        win_id = control.window_identity or {}
        hwnd = int(win_id.get("hwnd") or 0)
        if hwnd:
            live_w = inspect_window_identity(hwnd)
            if live_w is None or live_w.minimized:
                return False, f"Target window hwnd={hwnd} is closed or minimized."
            old_r = win_id.get("rect") or {}
            if old_r:
                if (
                    abs(live_w.rect["left"] - int(old_r.get("left", 0))) > 6
                    or abs(live_w.rect["top"] - int(old_r.get("top", 0))) > 6
                    or abs(live_w.rect["width"] - int(old_r.get("width", 0))) > 8
                    or abs(live_w.rect["height"] - int(old_r.get("height", 0))) > 8
                ):
                    return False, f"Window '{live_w.title}' moved or resized since detection."
            old_t = str(win_id.get("title") or "")
            if old_t and live_w.title and old_t != live_w.title and "chrome" in (live_w.process_name or "").lower():
                return False, f"Chrome tab changed from '{old_t[:45]}' to '{live_w.title[:45]}' before click."
        return True, "Target verified fresh and stable."

    def _detect_colored_button_cv(self, bgr: np.ndarray, origin: tuple[int, int], color_name: str, win_dict: dict[str, Any]) -> list[DetectedControl]:
        """Offline OpenCV color-region button detector (<25ms, 0 MB extra RAM) for 'red button', 'blue button', 'green button'."""
        if bgr is None or bgr.size == 0:
            return []
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        c = color_name.lower()
        if c == "red":
            m1 = cv2.inRange(hsv, np.array([0, 115, 95]), np.array([10, 255, 255]))
            m2 = cv2.inRange(hsv, np.array([168, 115, 95]), np.array([180, 255, 255]))
            mask = cv2.bitwise_or(m1, m2)
        elif c == "green":
            mask = cv2.inRange(hsv, np.array([38, 95, 80]), np.array([86, 255, 255]))
        elif c == "blue":
            mask = cv2.inRange(hsv, np.array([96, 100, 90]), np.array([132, 255, 255]))
        elif c == "yellow":
            mask = cv2.inRange(hsv, np.array([18, 120, 120]), np.array([35, 255, 255]))
        elif c == "orange":
            mask = cv2.inRange(hsv, np.array([10, 125, 110]), np.array([22, 255, 255]))
        else:
            return []

        kernel = np.ones((5, 5), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        hits: list[DetectedControl] = []
        now = time.time()
        ox, oy = origin
        for cnt in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
            x, y, w, h = cv2.boundingRect(cnt)
            area = cv2.contourArea(cnt)
            if w < 22 or h < 16 or w > 420 or h > 140:
                continue
            if area / max(1, w * h) < 0.45:
                continue
            l, t = ox + x, oy + y
            hits.append(DetectedControl(
                app_identity=str(win_dict.get("process_name") or "desktop"),
                window_identity=win_dict,
                control_type="button",
                visible_text=f"{color_name} button",
                accessibility_name=f"{color_name} button",
                automation_id="",
                bounding_rect={"left": l, "top": t, "right": l + w, "bottom": t + h, "width": w, "height": h, "cx": l + w // 2, "cy": t + h // 2},
                current_state={"color": color_name},
                enabled=True,
                visible=True,
                confidence=0.80,
                screenshot_timestamp=now,
                identification_method="cv",
                locator=f"cv:color={color_name}@{l + w // 2},{t + h // 2}",
            ))
        return hits

    # ── Directional Region Helpers (Phase 2 Universal Spatial Understanding) ─

    @staticmethod
    def parse_directional_region(
        text: str,
        origin: tuple[int, int],
        resolution: tuple[int, int],
    ) -> tuple[str, Optional[tuple[int, int, int, int]]]:
        """Extract directional screen region from natural language and return
        (region_name, (left, top, right, bottom)) in physical coordinates."""
        low = (text or "").strip().lower()
        if not low:
            return "", None
        ox, oy = int(origin[0]), int(origin[1])
        rw, rh = max(1, int(resolution[0])), max(1, int(resolution[1]))

        specs: list[tuple[str, str, tuple[float, float, float, float]]] = [
            ("top-left", r"\b(?:top[\s\-]*left|upper[\s\-]*left)\b", (0.0, 0.0, 0.42, 0.32)),
            ("top-center", r"\b(?:top[\s\-]*center|top[\s\-]*middle|upper[\s\-]*center|upper[\s\-]*middle)\b", (0.28, 0.0, 0.72, 0.32)),
            ("top-right", r"\b(?:top[\s\-]*right|upper[\s\-]*right)\b", (0.58, 0.0, 1.0, 0.32)),
            ("middle-left", r"\b(?:middle[\s\-]*left|center[\s\-]*left)\b", (0.0, 0.28, 0.42, 0.72)),
            ("middle-right", r"\b(?:middle[\s\-]*right|center[\s\-]*right)\b", (0.58, 0.28, 1.0, 0.72)),
            ("bottom-left", r"\b(?:bottom[\s\-]*left|lower[\s\-]*left)\b", (0.0, 0.66, 0.42, 1.0)),
            ("bottom-center", r"\b(?:bottom[\s\-]*center|bottom[\s\-]*middle|lower[\s\-]*center)\b", (0.28, 0.66, 0.72, 1.0)),
            ("bottom-right", r"\b(?:bottom[\s\-]*right|lower[\s\-]*right)\b", (0.58, 0.66, 1.0, 1.0)),
            ("right-side", r"\b(?:right[\s\-]*hand|right\s+side|on\s+the\s+right|in\s+the\s+right|right\s+column|right\s+panel|right\s+section)\b|^right$", (0.55, 0.0, 1.0, 1.0)),
            ("left-side", r"\b(?:left[\s\-]*hand|left\s+side|on\s+the\s+left|in\s+the\s+left|left\s+column|left\s+panel|left\s+section)\b|^left$", (0.0, 0.0, 0.45, 1.0)),
            ("upper-section", r"\b(?:upper\s+section|upper\s+half|at\s+the\s+top|top\s+section|top\s+bar)\b|^top$", (0.0, 0.0, 1.0, 0.38)),
            ("lower-section", r"\b(?:lower\s+section|lower\s+half|at\s+the\s+bottom|bottom\s+section|bottom\s+bar)\b|^bottom$", (0.0, 0.62, 1.0, 1.0)),
            ("center", r"\b(?:in\s+the\s+middle|in\s+the\s+center|visible\s+in\s+the\s+middle|center\s+section|middle\s+section)\b|^center$|^middle$", (0.20, 0.20, 0.80, 0.80)),
        ]
        for rname, pat, (fx0, fy0, fx1, fy1) in specs:
            if re.search(pat, low):
                return rname, (
                    ox + int(round(rw * fx0)),
                    oy + int(round(rh * fy0)),
                    ox + int(round(rw * fx1)),
                    oy + int(round(rh * fy1)),
                )
        return "", None

    @staticmethod
    def tag_control_region(cx: int, cy: int, origin: tuple[int, int], resolution: tuple[int, int]) -> str:
        ox, oy = int(origin[0]), int(origin[1])
        rw, rh = max(1, int(resolution[0])), max(1, int(resolution[1]))
        fx = (cx - ox) / float(rw)
        fy = (cy - oy) / float(rh)
        v = "top" if fy < 0.30 else ("bottom" if fy > 0.70 else "middle")
        h = "left" if fx < 0.35 else ("right" if fx > 0.62 else "center")
        return "center" if (v == "middle" and h == "center") else f"{v}-{h}"

    def ground_visual_target(
        self,
        description: str,
        *,
        snapshot: Optional[ScreenSnapshot] = None,
        region: str = "",
        crop_rect: Optional[tuple[int, int, int, int]] = None,
    ) -> TargetMatchResult:
        """Tier-3 Normalized-Coordinate Gemini Vision Grounding (region-first crop + 0..1000 coords).
        NEVER scrolls the page. If a directional region or crop_rect is given, crops the visible
        screen to that region for ~2.5x higher detail and guarantees clicks stay inside the requested area."""
        t0 = time.perf_counter()
        if snapshot is None or snapshot.image_bgr is None:
            snapshot = self.capture(mode="active_window", include_uia=False, include_ocr=False, include_cv=False)
            if not snapshot.capture_ok or snapshot.image_bgr is None:
                snapshot = self.capture(mode="fullscreen", include_uia=False, include_ocr=False, include_cv=False)
        if snapshot is None or snapshot.image_bgr is None:
            return TargetMatchResult(found=False, query=description, reason="No screenshot available for visual grounding.")

        win_id = snapshot.target_window.to_dict() if snapshot.target_window else {}
        try:
            from core import gemini
            from google.genai import types as gtypes
            import json as _json

            full_bgr = snapshot.image_bgr
            full_h, full_w = full_bgr.shape[:2]
            ox, oy = snapshot.origin

            # Determine optional region crop (physical coords -> image-local pixel bounds)
            reg_name = ""
            if crop_rect is None:
                reg_name, crop_rect = self.parse_directional_region(region or description, (ox, oy), (full_w, full_h))
            else:
                reg_name = region or "custom-region"

            crop_x0, crop_y0, crop_x1, crop_y1 = 0, 0, full_w, full_h
            if crop_rect is not None:
                pad_x = int(round(full_w * 0.03))
                pad_y = int(round(full_h * 0.03))
                crop_x0 = max(0, min(full_w - 20, crop_rect[0] - ox - pad_x))
                crop_y0 = max(0, min(full_h - 20, crop_rect[1] - oy - pad_y))
                crop_x1 = max(crop_x0 + 20, min(full_w, crop_rect[2] - ox + pad_x))
                crop_y1 = max(crop_y0 + 20, min(full_h, crop_rect[3] - oy + pad_y))

            bgr = full_bgr[crop_y0:crop_y1, crop_x0:crop_x1]
            orig_h, orig_w = bgr.shape[:2]
            if orig_w > 1280:
                scale_r = 1280.0 / orig_w
                send_bgr = cv2.resize(bgr, (1280, max(1, int(round(orig_h * scale_r)))), interpolation=cv2.INTER_AREA)
            else:
                send_bgr = bgr
            ok_enc, buf = cv2.imencode(".jpg", send_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok_enc:
                return TargetMatchResult(found=False, query=description, reason="Failed encoding screenshot for vision grounding.")

            region_note = f"This image is already cropped to the '{reg_name}' region of the screen.\n" if reg_name else ""
            prompt = (
                "Locate the exact clickable UI element, thumbnail, image, button, icon, or link currently visible in this screenshot.\n"
                f"{region_note}"
                f"USER TARGET: {description}\n"
                "Rules:\n"
                "1. Match ONLY what is genuinely visible right now. Never invent or approximate an off-screen element.\n"
                "2. For thumbnails/videos/cards, return the bounding box of the clickable thumbnail or card itself.\n"
                "3. If 2+ distinct elements equally match the user's description (genuinely ambiguous), set ambiguous=true and list their short labels in 'candidates'.\n"
                "Return ONLY valid JSON with no markdown:\n"
                '{"found": true/false, "box_2d": [ymin, xmin, ymax, xmax], "label": "short visible name", "confidence": 0.0-1.0, "ambiguous": false, "candidates": []}\n'
                "Coordinates MUST be integers normalized to 0..1000 relative to THIS image (0=top/left, 1000=bottom/right).\n"
                "If NOT clearly visible, return {\"found\": false}."
            )
            resp = gemini.call(
                [gtypes.Part.from_bytes(data=buf.tobytes(), mime_type="image/jpeg"), prompt],
                tier=gemini.FAST,
                timeout_ms=14_000,
            )
            with self._lock:
                self._stats["vision_fallbacks"] += 1
            raw_txt = (getattr(resp, "text", None) or "").strip()
            m_js = re.search(r"\{.*\}", raw_txt, re.S)
            if not m_js:
                return TargetMatchResult(found=False, query=description, reason="Vision grounding returned no structured target.")
            data = _json.loads(m_js.group(0))
            if not data.get("found") or not isinstance(data.get("box_2d"), list) or len(data["box_2d"]) != 4:
                return TargetMatchResult(
                    found=False,
                    query=description,
                    visible=False,
                    reason=f"Target '{description}' is not visible in the current view{f' ({reg_name})' if reg_name else ''}.",
                    snapshot_timestamp=snapshot.captured_at,
                    window_identity=win_id,
                )

            ymin, xmin, ymax, xmax = [max(0, min(1000, int(round(float(v))))) for v in data["box_2d"]]
            if xmax <= xmin or ymax <= ymin:
                return TargetMatchResult(found=False, query=description, reason="Vision grounding returned degenerate bounding box.")

            l = ox + crop_x0 + int(round((xmin / 1000.0) * orig_w))
            t = oy + crop_y0 + int(round((ymin / 1000.0) * orig_h))
            r = ox + crop_x0 + int(round((xmax / 1000.0) * orig_w))
            b = oy + crop_y0 + int(round((ymax / 1000.0) * orig_h))
            w, h = max(2, r - l), max(2, b - t)
            conf = float(data.get("confidence") or 0.78)
            lbl = str(data.get("label") or description).strip()
            is_amb = bool(data.get("ambiguous", False))
            cands_txt = [str(x).strip() for x in (data.get("candidates") or []) if str(x).strip()]
            ctrl = DetectedControl(
                element_id="el_vision_1",
                app_identity=str(win_id.get("process_name") or "desktop"),
                window_identity=win_id,
                control_type="app_control",
                visible_text=lbl,
                accessibility_name=lbl,
                automation_id="",
                bounding_rect={"left": l, "top": t, "right": r, "bottom": b, "width": w, "height": h, "cx": l + w // 2, "cy": t + h // 2},
                parent_container=reg_name or str(win_id.get("title") or "screen")[:48],
                locator=f"vision:{reg_name or 'full'}:norm({ymin},{xmin},{ymax},{xmax})",
                current_state={"vision_ms": round((time.perf_counter() - t0) * 1000.0, 1), "region": reg_name or "full"},
                enabled=True,
                visible=True,
                confidence=conf,
                screenshot_timestamp=snapshot.captured_at,
                identification_method="vision",
            )
            return TargetMatchResult(
                found=True,
                query=description,
                target=ctrl,
                candidates=[ctrl],
                ambiguous=is_amb,
                needs_clarification=is_amb,
                clarification_prompt=(
                    f"Multiple visual candidates match '{description}'"
                    + (f": {', '.join(cands_txt[:4])}" if cands_txt else "")
                    + ". Which one should I click?"
                ) if is_amb else "",
                reason=f"Grounded '{lbl}' via region-first Gemini Vision ({reg_name or 'full'}) at ({ctrl.bounding_rect['cx']},{ctrl.bounding_rect['cy']}).",
                snapshot_timestamp=snapshot.captured_at,
                window_identity=win_id,
            )
        except Exception as exc:
            return TargetMatchResult(found=False, query=description, reason=f"Visual grounding failed: {exc}")

    def resolve_natural_target(
        self,
        description: str,
        *,
        snapshot: Optional[ScreenSnapshot] = None,
        region: str = "",
        allow_vision_fallback: bool = True,
    ) -> TargetMatchResult:
        """Phase 2 & 3 Universal Natural-Language Directional + Visual Screen Element Resolver.
        STRICT RULE: NEVER scrolls the page — searches ONLY the current visible screen.
        Tier order:
          1. Parse directional region (all 13 zones: top-left..bottom-right, left/right side, upper/lower, center).
          2. Offline OpenCV color-button detector for explicit color queries.
          3. Relative anchors ('next to <X>', 'beside <X>', 'below <X>', 'above <X>', 'left/right of <X>').
          4. Region-filtered UIA/CDP/OCR text + ordinal + type matching (with website result & visual-query awareness).
          5. Region-cropped Gemini Vision grounding ONLY when visual content is described or text/UIA didn't match."""
        desc = (description or "").strip()
        low = desc.lower()
        if not desc:
            return TargetMatchResult(found=False, query="", reason="Empty target description.")

        if snapshot is None or self.is_snapshot_stale(snapshot):
            _need_cv = bool(re.search(r"\b(?:red|green|blue|yellow|orange)\b", low))
            snapshot = self.capture(mode="active_window", include_uia=True, include_ocr=True, include_cv=_need_cv)
            if not snapshot.capture_ok:
                snapshot = self.capture(mode="fullscreen", include_uia=True, include_ocr=True, include_cv=_need_cv)

        win_id = snapshot.target_window.to_dict() if snapshot.target_window else {}
        ox, oy = snapshot.origin
        rw, rh = max(1, snapshot.resolution[0]), max(1, snapshot.resolution[1])

        reg_name, reg_box = self.parse_directional_region(region or desc, (ox, oy), (rw, rh))

        def _in_region(c: DetectedControl) -> bool:
            if reg_box is None:
                return True
            cx, cy = c.bounding_rect["cx"], c.bounding_rect["cy"]
            return reg_box[0] <= cx <= reg_box[2] and reg_box[1] <= cy <= reg_box[3]

        # 1. Color button offline OpenCV path ('the red button', 'green button', etc.)
        m_col = re.search(r"\b(red|green|blue|yellow|orange)\s+(?:button|icon|box)\b", low)
        if m_col and snapshot.image_bgr is not None:
            col_hits = [c for c in self._detect_colored_button_cv(snapshot.image_bgr, snapshot.origin, m_col.group(1), win_id) if _in_region(c)]
            if len(col_hits) == 1:
                return TargetMatchResult(
                    found=True, query=desc, target=col_hits[0], candidates=col_hits,
                    reason=f"Detected {m_col.group(1)} button via offline OpenCV.",
                    snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                )

        # 2. Extract ordinal, element type, relative anchor, and whether query describes visual image appearance
        ord_map = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "last": -1}
        want_ord: Optional[int] = None
        for k, v in ord_map.items():
            if re.search(rf"\b{k}\b", low):
                want_ord = v
                break

        type_map = {
            "website result": "link", "search result": "link", "website": "link",
            "link": "link", "button": "button", "tab": "tab", "image": "image",
            "thumbnail": "thumbnail", "picture": "image", "photo": "image",
            "menu": "menu", "icon": "button", "option": "file_entry", "checkbox": "checkbox",
            "search bar": "text_field", "search field": "text_field", "text field": "text_field",
            "input": "text_field", "slider": "slider", "dropdown": "dropdown", "text": "text",
        }
        want_type = ""
        for k, v in type_map.items():
            if re.search(rf"\b{re.escape(k)}\b", low):
                want_type = v
                break

        # Detect relative spatial anchors ('button next to the search bar', 'text below that image', 'link below <X>')
        m_rel = re.search(r"\b(next\s+to|beside|below|under|above|right\s+of|left\s+of)\s+(?:the\s+|that\s+)?(.+?)(?:\s+heading)?$", low)
        if m_rel:
            rel_op = re.sub(r"\s+", " ", m_rel.group(1).strip())
            anchor_q = m_rel.group(2).strip()
            # Special case: "text below that image" -> let region-first Vision resolve cleanly if anchor is non-textual ("image")
            if anchor_q not in ("image", "thumbnail", "picture", "photo"):
                anc = self.find_target(anchor_q, snapshot=snapshot)
                if anc.found and anc.target is not None:
                    ar = anc.target.bounding_rect
                    pool = [
                        c for c in snapshot.controls
                        if c.visible and c.enabled and _in_region(c)
                        and not (abs(c.bounding_rect["cx"] - ar["cx"]) < 10 and abs(c.bounding_rect["cy"] - ar["cy"]) < 10)
                    ]
                    if want_type in ("button", "link", "menu", "text_field"):
                        t_pool = [c for c in pool if c.control_type == want_type or (want_type == "button" and c.control_type in ("button", "menu", "icon"))]
                        if t_pool:
                            pool = t_pool
                    if rel_op in ("next to", "beside"):
                        pool = [c for c in pool if abs(c.bounding_rect["cy"] - ar["cy"]) <= max(44, ar["height"])]
                        pool.sort(key=lambda c: min(abs(c.bounding_rect["left"] - ar["right"]), abs(ar["left"] - c.bounding_rect["right"])))
                    elif rel_op == "right of":
                        pool = [c for c in pool if c.bounding_rect["left"] >= ar["right"] - 8 and abs(c.bounding_rect["cy"] - ar["cy"]) <= max(50, ar["height"])]
                        pool.sort(key=lambda c: c.bounding_rect["left"] - ar["right"])
                    elif rel_op == "left of":
                        pool = [c for c in pool if c.bounding_rect["right"] <= ar["left"] + 8 and abs(c.bounding_rect["cy"] - ar["cy"]) <= max(50, ar["height"])]
                        pool.sort(key=lambda c: ar["left"] - c.bounding_rect["right"])
                    elif rel_op in ("below", "under"):
                        pool = [c for c in pool if c.bounding_rect["top"] >= ar["bottom"] - 6]
                        pool.sort(key=lambda c: (c.bounding_rect["top"] - ar["bottom"]) + abs(c.bounding_rect["cx"] - ar["cx"]) * 0.35)
                    elif rel_op == "above":
                        pool = [c for c in pool if c.bounding_rect["bottom"] <= ar["top"] + 6]
                        pool.sort(key=lambda c: (ar["top"] - c.bounding_rect["bottom"]) + abs(c.bounding_rect["cx"] - ar["cx"]) * 0.35)
                    if pool:
                        chosen = pool[0]
                        return TargetMatchResult(
                            found=True, query=desc, target=chosen, candidates=pool[:6],
                            reason=f"Matched relative target '{desc}' ({rel_op} '{anchor_q}') -> '{chosen.visible_text or chosen.accessibility_name or chosen.control_type}'.",
                            snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                        )

        # Strip directional, ordinal, and generic filler words to extract semantic content tokens
        content_q = low
        for strip_pat in (
            r"\b(?:top|middle|bottom|upper|lower|center)[\s\-]*(?:left|right|center|middle|section|half|bar)?\b",
            r"\b(?:left|right)[\s\-]*(?:hand|side|column|panel|section)?\b",
            r"\b(?:on|in|at)\s+the\s+(?:left|right|top|bottom|middle|center)\b",
            r"\b(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last|visible|current|that|this|the|a|an)\b",
            r"\b(?:website\s+result|search\s+result|website|button|icon|link|thumbnail|image|picture|photo|video|card|menu|option|section|field|bar|with|showing|having)\b",
        ):
            content_q = re.sub(strip_pat, " ", content_q, flags=re.I)
        content_tokens = [t for t in re.split(r"[^a-z0-9\u0B80-\u0BFF]+", content_q) if len(t) >= 2 and t not in ("and", "or", "of", "on", "in", "to", "for")]

        is_visual_image_query = bool(want_type in ("image", "thumbnail") or re.search(r"\b(?:image\s+with|thumbnail\s+with|picture\s+of|showing|looks\s+like)\b", low))

        # 3. Region-filtered UIA/CDP/OCR text match when semantic content tokens exist (e.g. "Spider-Man thumbnail on the right", "Skip button")
        if content_tokens:
            scored_reg: list[tuple[float, DetectedControl]] = []
            for c in snapshot.controls:
                if not c.visible or not c.enabled or not _in_region(c):
                    continue
                hay = f"{c.accessibility_name} {c.visible_text} {c.automation_id}".lower()
                hits = sum(1 for tok in content_tokens if tok in hay)
                if hits == 0:
                    continue
                coverage = hits / float(len(content_tokens))
                if coverage < 0.60:
                    continue
                sc = coverage
                if c.identification_method.startswith(("cdp", "uia")):
                    sc += 0.12
                if want_type == "link" and c.control_type == "link":
                    sc += 0.10
                elif want_type == "button" and c.control_type in ("button", "menu", "icon"):
                    sc += 0.10
                scored_reg.append((sc, c))

            scored_reg.sort(key=lambda kv: (-kv[0], kv[1].bounding_rect["top"] // 24, kv[1].bounding_rect["left"]))
            if scored_reg:
                top_sc = scored_reg[0][0]
                dedup: list[DetectedControl] = []
                for sc, c in scored_reg:
                    if (top_sc - sc) > 0.12:
                        continue
                    if not any(abs(c.bounding_rect["cx"] - k.bounding_rect["cx"]) < 24 and abs(c.bounding_rect["cy"] - k.bounding_rect["cy"]) < 20 for k in dedup):
                        dedup.append(c)
                if want_ord is not None and dedup:
                    dedup.sort(key=lambda c: (c.bounding_rect["top"] // 24, c.bounding_rect["left"]))
                    idx = (len(dedup) - 1) if want_ord == -1 else max(0, want_ord - 1)
                    if idx < len(dedup):
                        chosen = dedup[idx]
                        return TargetMatchResult(
                            found=True, query=desc, target=chosen, candidates=dedup[:6],
                            reason=f"Matched '{desc}' (#{want_ord} in {reg_name or 'visible screen'}) -> '{chosen.visible_text or chosen.accessibility_name}' via {chosen.identification_method}.",
                            snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                        )
                elif len(dedup) == 1:
                    chosen = dedup[0]
                    return TargetMatchResult(
                        found=True, query=desc, target=chosen, candidates=dedup,
                        reason=f"Matched '{desc}' in {reg_name or 'visible screen'} -> '{chosen.visible_text or chosen.accessibility_name}' via {chosen.identification_method}.",
                        snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                    )
                elif len(dedup) > 1:
                    # If multiple text/UIA matches cluster within the SAME card (e.g. thumbnail OCR + title text),
                    # resolve cleanly to the strongest card hit instead of stalling in cloud Vision!
                    first_c = dedup[0]
                    same_card = all(
                        abs(c.bounding_rect["cx"] - first_c.bounding_rect["cx"]) <= 220
                        and abs(c.bounding_rect["cy"] - first_c.bounding_rect["cy"]) <= 180
                        for c in dedup[1:]
                    )
                    if same_card:
                        return TargetMatchResult(
                            found=True, query=desc, target=first_c, candidates=dedup[:4],
                            reason=f"Matched '{desc}' in {reg_name or 'visible screen'} -> '{first_c.visible_text or first_c.accessibility_name}' via {first_c.identification_method}.",
                            snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                        )
                    if not is_visual_image_query:
                        labels = [f"#{i+1} '{(c.visible_text or c.accessibility_name)[:50]}'" for i, c in enumerate(dedup[:4])]
                        return TargetMatchResult(
                            found=True, query=desc, target=dedup[0], candidates=dedup[:5],
                            ambiguous=True, needs_clarification=True,
                            clarification_prompt=f"Multiple visible matches for '{desc}': " + "; ".join(labels) + ". Which one should I click?",
                            reason=f"Ambiguous visible target ({len(dedup)} matches).",
                            snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                        )

        # 4. Pure positional/ordinal/type resolution (e.g. "top-right button", "first website result", "bottom-left icon")
        # Skip for visual image/thumbnail content queries so Vision handles actual thumbnails accurately!
        if want_type and not content_tokens and not is_visual_image_query and (want_ord is not None or reg_box is not None):
            pool = [
                c for c in snapshot.controls
                if c.visible and c.enabled and _in_region(c)
                and (
                    c.control_type == want_type
                    or (want_type == "button" and c.control_type in ("button", "menu", "icon"))
                )
            ]
            # For website / search result links, exclude tiny browser toolbar/header links
            if want_type == "link" and re.search(r"\b(?:website|result)\b", low):
                page_links = [
                    c for c in pool
                    if c.bounding_rect["top"] >= oy + 190
                    and c.bounding_rect["width"] >= 110
                    and len((c.visible_text or c.accessibility_name or "").strip()) >= 8
                ]
                if page_links:
                    pool = page_links

            pool.sort(key=lambda c: (c.bounding_rect["top"] // 24, c.bounding_rect["left"]))
            if pool:
                idx = (len(pool) - 1) if want_ord == -1 else max(0, (want_ord or 1) - 1)
                if idx < len(pool):
                    chosen = pool[idx]
                    return TargetMatchResult(
                        found=True, query=desc, target=chosen, candidates=pool[:6],
                        reason=f"Matched directional/ordinal '{desc}' ({reg_name or 'screen'}) -> '{chosen.visible_text or chosen.accessibility_name or chosen.control_type}' via {chosen.identification_method}.",
                        snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
                    )

        # 5. Direct semantic DOM/UIA/OCR match (ONLY when no directional region was specified, so we never click the wrong side!)
        if not reg_box and not is_visual_image_query:
            clean_q = re.sub(r"^(?:the|a|an)\s+", "", desc, flags=re.I).strip()
            clean_q = re.sub(r"\s+(?:button|icon|link|section|field|bar)$", "", clean_q, flags=re.I).strip() or desc
            m_direct = self.find_target(clean_q, control_type=want_type if want_type not in ("image", "thumbnail", "text") else "", snapshot=snapshot)
            if m_direct.found:
                return m_direct
            if want_type:
                m_any = self.find_target(clean_q, control_type="", snapshot=snapshot)
                if m_any.found:
                    return m_any

        # 6. Region-First Gemini Vision Grounding (ONLY when UIA/CDP/OCR didn't match or query describes visual appearance)
        if allow_vision_fallback:
            return self.ground_visual_target(desc, snapshot=snapshot, region=reg_name, crop_rect=reg_box)

        return TargetMatchResult(
            found=False,
            query=desc,
            visible=False,
            reason=f"Target '{desc}' is not visible on the current screen{f' ({reg_name})' if reg_name else ''}.",
            snapshot_timestamp=snapshot.captured_at,
            window_identity=win_id,
        )

    # ── D. Semantic Target Matching ──────────────────────────────────────────

    def find_target(
        self,
        query: str,
        *,
        control_type: str = "",
        snapshot: Optional[ScreenSnapshot] = None,
        prefer_dialog: bool = True,
        require_enabled: bool = False,
        allow_self_uia: bool = False,
    ) -> TargetMatchResult:
        """Semantically match a control in the current fresh screen state.
        Detects ambiguity when multiple similar controls exist, verifies visibility/enabled,
        and reports inaccessible/unsupported controls honestly — never invents controls."""
        q_raw = (query or "").strip()
        q = q_raw.lower()
        ct_want = _ROLE_NORMALIZATION.get((control_type or "").strip().lower(), (control_type or "").strip().lower())

        # Refresh if snapshot missing or stale (preserving original mode/hwnd when provided)
        if snapshot is None or self.is_snapshot_stale(snapshot):
            ref_mode = snapshot.capture_mode if snapshot is not None else "active_window"
            ref_hwnd = (snapshot.target_window.hwnd if (snapshot is not None and snapshot.target_window) else None) if ref_mode == "app_window" else None
            snapshot = self.capture(mode=ref_mode, hwnd=ref_hwnd, include_uia=True, include_ocr=True, allow_self_uia=allow_self_uia)
            if not snapshot.capture_ok:
                snapshot = self.capture(mode="fullscreen", include_uia=True, include_ocr=True, allow_self_uia=allow_self_uia)

        win_id = snapshot.target_window.to_dict() if snapshot.target_window else None

        if not snapshot.capture_ok:
            return TargetMatchResult(
                found=False, query=q_raw, accessible=False,
                reason=f"Screen capture failed: {snapshot.capture_error}",
                snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
            )

        if not snapshot.uia_accessible and not snapshot.ocr_lines:
            return TargetMatchResult(
                found=False, query=q_raw, accessible=False,
                reason=f"Target window controls are inaccessible or unsupported: {snapshot.uia_note}",
                snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
            )

        scored: list[tuple[float, DetectedControl]] = []
        for c in snapshot.controls:
            # Filter by control type if requested (allow dropdown <-> combo_box equivalence)
            if ct_want:
                equiv = {ct_want}
                if ct_want in ("dropdown", "combo_box"):
                    equiv |= {"dropdown", "combo_box"}
                if ct_want in ("menu", "submenu"):
                    equiv |= {"menu", "submenu"}
                if ct_want in ("list", "file_entry"):
                    equiv |= {"list", "file_entry"}
                if c.control_type not in equiv and c.raw_role not in equiv:
                    continue

            score = 0.0
            an = c.accessibility_name.strip().lower()
            vt = c.visible_text.strip().lower()
            aid = c.automation_id.strip().lower()

            if not q:
                # Type-only query (e.g. find any text_field or checkbox)
                if ct_want:
                    score = 0.85 if c.identification_method.startswith("uia") else 0.65
            else:
                if an == q or vt == q or aid == q:
                    score = 1.0
                elif (an and an.startswith(q)) or (vt and vt.startswith(q)):
                    score = 0.90
                elif q in an or q in vt or q in aid:
                    score = 0.80
                else:
                    q_tokens = [t for t in re.split(r"\W+", q) if t]
                    hay = f"{an} {vt} {aid}"
                    if q_tokens and all(t in hay for t in q_tokens):
                        score = 0.76
                    elif len(q) >= 4:
                        try:
                            from core.universal_screen_grounder import fuzzy_score
                            fsc = max(fuzzy_score(q, an), fuzzy_score(q, vt))
                            if fsc >= 0.86:
                                score = round(fsc * 0.86, 3)
                        except Exception:
                            pass

            if score <= 0.0:
                continue

            # Boost genuine UIA controls over raw OCR-only hits
            if c.identification_method == "uia+ocr":
                score += 0.06
            elif c.identification_method == "uia":
                score += 0.04
            elif c.identification_method == "ocr":
                score -= 0.05

            # Prefer enabled & visible controls in scoring, but still surface disabled if matched directly
            if c.visible:
                score += 0.02
            if c.enabled:
                score += 0.02

            # Prefer controls inside an active dialog when prefer_dialog=True
            if prefer_dialog and snapshot.dialogs_detected:
                for dlg in snapshot.dialogs_detected:
                    dr = dlg.get("rect") or {}
                    if dr and c.bounding_rect["cx"] >= dr.get("left", 0) and c.bounding_rect["cx"] <= dr.get("right", 99999):
                        if c.bounding_rect["cy"] >= dr.get("top", 0) and c.bounding_rect["cy"] <= dr.get("bottom", 99999):
                            score += 0.03
                            break

            scored.append((score, c))

        if not scored and q and snapshot.ocr_lines:
            # Word-level WinRT OCR phrase bounding box fallback (clicks the EXACT word span, not an 800px line!)
            try:
                from core.universal_screen_grounder import match_ocr_phrase_rect
                ocr_hit = match_ocr_phrase_rect(q_raw, snapshot.ocr_lines)
                if ocr_hit is not None:
                    osc, otxt, orect = ocr_hit
                    win_dict = snapshot.target_window.to_dict() if snapshot.target_window else {}
                    scored.append((
                        osc * 0.92,
                        DetectedControl(
                            app_identity=str(win_dict.get("process_name") or "desktop"),
                            window_identity=win_dict,
                            control_type="text",
                            visible_text=otxt,
                            accessibility_name="",
                            automation_id="",
                            bounding_rect=orect,
                            current_state={"word_level_ocr": True},
                            enabled=True,
                            visible=True,
                            confidence=min(0.95, osc),
                            screenshot_timestamp=snapshot.captured_at,
                            identification_method="ocr_word",
                            locator=f"ocr_word:{otxt[:40]}",
                        ),
                    ))
            except Exception:
                pass

        if not scored:
            inacc = not snapshot.uia_accessible
            reason = (
                f"Control '{q_raw or ct_want}' not found; UIA is inaccessible ({snapshot.uia_note}) and no OCR match appeared."
                if inacc
                else f"No control matching '{q_raw or ct_want}' (type='{ct_want or 'any'}') was found in '{(snapshot.target_window.title if snapshot.target_window else 'screen')}'."
            )
            return TargetMatchResult(
                found=False, query=q_raw, accessible=not inacc, enabled=False, visible=False,
                reason=reason, snapshot_timestamp=snapshot.captured_at, window_identity=win_id,
            )

        scored.sort(key=lambda pair: pair[0], reverse=True)
        top_score = scored[0][0]

        # Deduplicate overlapping UIA + OCR detections of the same physical element
        deduped: list[tuple[float, DetectedControl]] = []
        for sc, ctrl in scored:
            dup = False
            for _, kept in deduped:
                if abs(ctrl.bounding_rect["cx"] - kept.bounding_rect["cx"]) < 18 and abs(ctrl.bounding_rect["cy"] - kept.bounding_rect["cy"]) < 14:
                    dup = True
                    break
            if not dup:
                deduped.append((sc, ctrl))

        # Ambiguity detection: multiple distinct physical controls with essentially equal top match score
        near_top = [c for sc, c in deduped if (top_score - sc) <= 0.04 and (not require_enabled or c.enabled)]
        if len(near_top) > 1 and q:
            labels = [
                f"#{i+1} '{c.visible_text or c.accessibility_name}' ({c.control_type} at {c.bounding_rect['cx']},{c.bounding_rect['cy']})"
                for i, c in enumerate(near_top[:5])
            ]
            return TargetMatchResult(
                found=True,
                query=q_raw,
                target=near_top[0],
                candidates=near_top,
                ambiguous=True,
                needs_clarification=True,
                clarification_prompt=f"Found {len(near_top)} matching '{q_raw}' controls: " + "; ".join(labels) + ". Which one should I interact with?",
                accessible=True,
                enabled=near_top[0].enabled,
                visible=near_top[0].visible,
                reason=f"Ambiguous target: {len(near_top)} matching controls detected.",
                snapshot_timestamp=snapshot.captured_at,
                window_identity=win_id,
            )

        best = deduped[0][1]
        if require_enabled and not best.enabled:
            return TargetMatchResult(
                found=True,
                query=q_raw,
                target=best,
                candidates=[c for _, c in deduped[:6]],
                accessible=True,
                enabled=False,
                visible=best.visible,
                reason=f"Control '{best.visible_text or best.accessibility_name}' was found, but it is currently DISABLED.",
                snapshot_timestamp=snapshot.captured_at,
                window_identity=win_id,
            )

        return TargetMatchResult(
            found=True,
            query=q_raw,
            target=best,
            candidates=[c for _, c in deduped[:6]],
            ambiguous=False,
            needs_clarification=False,
            accessible=best.accessible,
            enabled=best.enabled,
            visible=best.visible,
            reason=f"Matched '{best.visible_text or best.accessibility_name or best.control_type}' via {best.identification_method} (score={top_score:.2f}).",
            snapshot_timestamp=snapshot.captured_at,
            window_identity=win_id,
        )

    # ── E. Screen Change Detection (Visual + Control State) ──────────────────

    def detect_screen_change(self, before: ScreenSnapshot, after: ScreenSnapshot) -> ScreenChangeReport:
        """Compare two ScreenSnapshots using BOTH OpenCV visual diff AND UIA/OCR control-state diff."""
        visual_diff_pct = 0.0
        visual_mean = 0.0
        changed_boxes: list[dict[str, int]] = []

        if before.image_bgr is not None and after.image_bgr is not None:
            a = before.image_bgr
            b = after.image_bgr
            if a.shape != b.shape:
                b_cmp = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
            else:
                b_cmp = b
            diff = cv2.absdiff(a, b_cmp)
            gray_diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
            visual_mean = float(np.mean(gray_diff))
            mask = (gray_diff > 14).astype(np.uint8) * 255
            changed_px = int(np.count_nonzero(mask))
            visual_diff_pct = (changed_px / max(1, mask.size)) * 100.0

            # Bounding boxes of changed regions (dilate slightly to merge text clusters)
            if changed_px > 12:
                kernel = np.ones((7, 7), np.uint8)
                dil = cv2.dilate(mask, kernel, iterations=1)
                contours, _ = cv2.findContours(dil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                contours = sorted(contours, key=cv2.contourArea, reverse=True)[:10]
                ox, oy = after.origin
                for cnt in contours:
                    x, y, w, h = cv2.boundingRect(cnt)
                    if w * h >= 36:
                        changed_boxes.append({"left": ox + x, "top": oy + y, "width": w, "height": h})

        # Window change
        b_win = before.active_window
        a_win = after.active_window
        window_changed = bool(
            (b_win is None) != (a_win is None)
            or (b_win and a_win and (b_win.hwnd != a_win.hwnd or b_win.title != a_win.title))
        )

        # Control diff
        def _sig(c: DetectedControl) -> str:
            return f"{c.control_type}:{c.automation_id or c.accessibility_name or c.visible_text}"

        b_map = {_sig(c): c for c in before.controls if c.identification_method.startswith("uia")}
        a_map = {_sig(c): c for c in after.controls if c.identification_method.startswith("uia")}

        added = [k for k in a_map if k not in b_map]
        removed = [k for k in b_map if k not in a_map]

        state_changes: list[dict[str, Any]] = []
        scroll_changed = False
        for k, ac in a_map.items():
            bc = b_map.get(k)
            if bc is None:
                continue
            if bc.current_state != ac.current_state or bc.enabled != ac.enabled or bc.visible_text != ac.visible_text:
                state_changes.append({
                    "control": ac.accessibility_name or ac.visible_text or ac.automation_id,
                    "type": ac.control_type,
                    "before_state": bc.current_state,
                    "after_state": ac.current_state,
                    "before_enabled": bc.enabled,
                    "after_enabled": ac.enabled,
                })
                if ac.control_type == "scrollbar":
                    scroll_changed = True

        # Menu / Dialog transitions
        b_menus = sum(1 for c in before.controls if c.control_type in ("menu", "submenu"))
        a_menus = sum(1 for c in after.controls if c.control_type in ("menu", "submenu"))
        menu_opened = a_menus > b_menus or any(k.startswith(("menu:", "submenu:")) for k in added)
        menu_closed = a_menus < b_menus

        dialog_opened = len(after.dialogs_detected) > len(before.dialogs_detected)
        dialog_closed = len(after.dialogs_detected) < len(before.dialogs_detected)

        # OCR text diff
        b_txt = before.visible_text_joined(100)
        a_txt = after.visible_text_joined(100)
        text_changed = b_txt != a_txt

        # Loading transitions & new errors
        loading_detected = bool(after.loading_indicators)
        loading_finished = bool(before.loading_indicators) and not bool(after.loading_indicators)
        new_errors = [e for e in after.error_messages if e not in before.error_messages]

        page_changed = window_changed or (visual_diff_pct >= 12.0) or (len(added) >= 5 and len(removed) >= 5)

        # Scroll heuristic if controls shifted vertically inside the same window
        if not scroll_changed and not window_changed and len(b_map) >= 3:
            shifts = []
            for k in set(b_map) & set(a_map):
                dy = a_map[k].bounding_rect["top"] - b_map[k].bounding_rect["top"]
                if abs(dy) >= 12:
                    shifts.append(dy)
            if len(shifts) >= 2:
                scroll_changed = True

        completion: list[str] = []
        if loading_finished:
            completion.append("loading_indicator_cleared")
        if dialog_closed:
            completion.append("dialog_closed")

        changed = bool(
            window_changed
            or page_changed
            or menu_opened
            or menu_closed
            or dialog_opened
            or dialog_closed
            or state_changes
            or text_changed
            or scroll_changed
            or visual_diff_pct >= 0.08
            or len(added) > 0
            or len(removed) > 0
        )

        reasons = []
        if window_changed:
            reasons.append(f"window changed to '{a_win.title if a_win else 'none'}'")
        if dialog_opened:
            reasons.append("dialog opened")
        if menu_opened:
            reasons.append("menu opened")
        if state_changes:
            reasons.append(f"{len(state_changes)} control state(s) changed")
        if text_changed:
            reasons.append("visible text changed")
        if scroll_changed:
            reasons.append("scroll position changed")
        if visual_diff_pct >= 0.08:
            reasons.append(f"visual diff {visual_diff_pct:.2f}%")

        return ScreenChangeReport(
            changed=changed,
            visual_diff_percent=visual_diff_pct,
            visual_mean_delta=visual_mean,
            changed_boxes=changed_boxes,
            window_changed=window_changed,
            page_changed=page_changed,
            menu_opened=menu_opened,
            menu_closed=menu_closed,
            dialog_opened=dialog_opened,
            dialog_closed=dialog_closed,
            button_state_changed=state_changes,
            text_changed=text_changed,
            scroll_position_changed=scroll_changed,
            loading_detected=loading_detected,
            loading_finished=loading_finished,
            error_messages_detected=new_errors,
            controls_added=added,
            controls_removed=removed,
            app_ready=not loading_detected and (a_win is None or a_win.responding),
            completion_indicators=completion,
            before_timestamp=before.captured_at,
            after_timestamp=after.captured_at,
            summary="; ".join(reasons) if reasons else "No meaningful screen change detected.",
        )

    # ── F. Read-Only Screen Reading ──────────────────────────────────────────

    def read_screen(
        self,
        *,
        mode: str = "fullscreen",
        speak_fn: Optional[Callable[[str], Any]] = None,
    ) -> dict[str, Any]:
        """Strictly READ-ONLY screen reader: captures fresh screen, identifies active app,
        extracts visible text & interface layout, summarizes, and optionally speaks aloud.
        NEVER clicks, types, focuses, or modifies any window."""
        snap = self.capture(mode=mode, include_uia=True, include_ocr=True, include_cv=True, use_cache=False)
        if not snap.capture_ok:
            return {"ok": False, "read_only": True, "error": snap.capture_error}

        app_title = snap.active_window.title if snap.active_window else "Desktop"
        app_proc = snap.active_window.process_name if snap.active_window else "explorer.exe"
        text = snap.visible_text_joined(limit=80)

        # Summarize layout categories
        type_counts: dict[str, int] = {}
        for c in snap.controls:
            if c.identification_method.startswith("uia"):
                type_counts[c.control_type] = type_counts.get(c.control_type, 0) + 1

        layout_bits = [f"{cnt} {ctype}(s)" for ctype, cnt in sorted(type_counts.items(), key=lambda kv: -kv[1])[:6]]
        preview_lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:8]
        summary = (
            f"Active window: {app_title} ({app_proc}) at {snap.resolution[0]}x{snap.resolution[1]} ({snap.scale_percent}% scale). "
            + (f"Interface elements: {', '.join(layout_bits)}. " if layout_bits else "")
            + (f"Visible text sample: {' | '.join(preview_lines[:5])}" if preview_lines else "No readable OCR text detected.")
        )

        if speak_fn is not None and callable(speak_fn):
            try:
                speak_fn(summary[:360])
            except Exception:
                pass

        return {
            "ok": True,
            "read_only": True,
            "snapshot_id": snap.snapshot_id,
            "captured_at": snap.captured_at,
            "active_window": snap.active_window.to_dict() if snap.active_window else None,
            "layout_counts": type_counts,
            "ocr_line_count": len(snap.ocr_lines),
            "visible_text": text,
            "summary": summary,
            "timings_ms": snap.timings_ms,
        }

    # ── G. Reusable Application Readiness Detection ──────────────────────────

    def wait_for_app_ready(
        self,
        app_name: str,
        *,
        process_names: tuple[str, ...] = (),
        title_patterns: tuple[str, ...] = (),
        expected_control_type: str = "",
        expected_text: str = "",
        wait_loading_clear: bool = True,
        timeout_s: float = 15.0,
        poll_s: float = 0.15,
        allow_self_uia: bool = False,
    ) -> dict[str, Any]:
        """Event-driven application readiness check:
        process existence -> window existence -> Win32 responsiveness ->
        expected interface elements -> no active loading indicators.
        Returns immediately if already ready; never relies on arbitrary blind sleeps."""
        t0 = time.perf_counter()
        deadline = time.monotonic() + max(0.5, float(timeout_s))
        procs_low = {p.lower() for p in process_names if p}
        pats_low = tuple(p.lower() for p in (title_patterns or (app_name,)) if p)

        def _proc_running() -> bool:
            if not procs_low:
                return True
            try:
                import psutil
                for p in psutil.process_iter(["name"]):
                    nm = (p.info.get("name") or "").lower()
                    if nm in procs_low:
                        return True
            except Exception:
                return True
            return False

        last_reason = "Application window not yet visible."
        polls = 0
        while True:
            polls += 1
            proc_ok = _proc_running()
            wins = enumerate_visible_windows(limit=60)
            match: Optional[WindowIdentity] = None
            for w in wins:
                if (procs_low and w.process_name.lower() in procs_low) or any(p in w.title.lower() for p in pats_low):
                    if not w.minimized and w.rect["width"] >= 180 and w.rect["height"] >= 120:
                        match = w
                        break

            if match is not None:
                if not match.responding:
                    last_reason = f"Window '{match.title}' exists but is not yet responding."
                else:
                    # Check expected UI elements / loading indicators if requested
                    need_inspect = bool(expected_control_type or expected_text or wait_loading_clear)
                    if not need_inspect:
                        return {
                            "ready": True,
                            "app_name": app_name,
                            "process_exists": proc_ok,
                            "window": match.to_dict(),
                            "polls": polls,
                            "wait_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }

                    snap = self.capture(
                        mode="app_window",
                        hwnd=match.hwnd,
                        include_uia=True,
                        include_ocr=bool(expected_text),
                        include_cv=("paint" in app_name.lower()),
                        allow_self_uia=allow_self_uia,
                    )
                    elem_ok = True
                    if expected_control_type:
                        want_ct = _ROLE_NORMALIZATION.get(expected_control_type.lower(), expected_control_type.lower())
                        elem_ok = any(c.control_type == want_ct for c in snap.controls)
                        if not elem_ok:
                            last_reason = f"Expected control type '{want_ct}' not yet present in '{match.title}'."
                    if elem_ok and expected_text:
                        et = expected_text.lower()
                        elem_ok = (et in snap.visible_text_joined(120).lower()) or any(
                            et in c.visible_text.lower() or et in c.accessibility_name.lower() for c in snap.controls
                        )
                        if not elem_ok:
                            last_reason = f"Expected text '{expected_text}' not yet visible in '{match.title}'."

                    loading_ok = (not wait_loading_clear) or (len(snap.loading_indicators) == 0)
                    if not loading_ok:
                        last_reason = f"Loading indicator still active in '{match.title}'."

                    if elem_ok and loading_ok:
                        return {
                            "ready": True,
                            "app_name": app_name,
                            "process_exists": proc_ok,
                            "window": match.to_dict(),
                            "controls_count": len(snap.controls),
                            "loading_indicators": snap.loading_indicators,
                            "polls": polls,
                            "wait_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
            else:
                last_reason = (
                    f"Process for '{app_name}' not running."
                    if not proc_ok
                    else f"Process running, waiting for main window of '{app_name}'."
                )

            if time.monotonic() >= deadline:
                break
            time.sleep(poll_s)

        return {
            "ready": False,
            "app_name": app_name,
            "polls": polls,
            "wait_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": last_reason,
        }


_screen_agent: Optional[ScreenIntelligenceAgent] = None


def get_screen_intelligence_agent() -> ScreenIntelligenceAgent:
    global _screen_agent
    if _screen_agent is None:
        _screen_agent = ScreenIntelligenceAgent()
    return _screen_agent
