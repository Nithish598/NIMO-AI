# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/display_calibration.py — Shared Adaptive Display & Calibration Framework.

Provides a reusable, resolution- and DPI-independent calibration foundation designed
for all three ULTRON camera-tracking systems:
  - PROFILE_EYE  ("eye")  -> config/eye_gaze_calibration.json     (active now)
  - PROFILE_HAND ("hand") -> config/hand_calibration_profile.json (future extension point)
  - PROFILE_FACE ("face") -> config/face_calibration_profile.json (future extension point)

Guarantees:
  - Never hardcodes 1920x1080 or fixed pixel targets.
  - Dynamically queries Windows Per-Monitor DPI v2 display bounds, work area,
    monitor identity, orientation, and multi-monitor topology.
  - Generates proportional normalized `[0, 1]` calibration targets across all 9 screen zones.
  - Persists atomic, user/device-scoped profiles and detects display configuration changes
    that require recalibration.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import getpass
import json
import math
import os
import platform
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

PROFILE_EYE = "eye"
PROFILE_HAND = "hand"
PROFILE_FACE = "face"

PROFILE_PATHS: dict[str, Path] = {
    PROFILE_EYE: _CONFIG_DIR / "eye_gaze_calibration.json",
    PROFILE_HAND: _CONFIG_DIR / "hand_calibration_profile.json",
    PROFILE_FACE: _CONFIG_DIR / "face_calibration_profile.json",
}

EYE_CAL_SCHEMA_VERSION = 3
LEGACY_EYE_CAL_SCHEMA_VERSION = 2
GENERIC_PROFILE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class DisplayFingerprint:
    """Normalized physical & usable display geometry snapshot."""

    monitor_id: str
    left: int
    top: int
    width: int
    height: int
    work_left: int
    work_top: int
    work_width: int
    work_height: int
    dpi_x: int
    dpi_y: int
    scale: float
    orientation: str
    multi_monitor: bool
    monitor_count: int
    use_work_area: bool = False

    @property
    def active_left(self) -> int:
        return self.work_left if self.use_work_area else self.left

    @property
    def active_top(self) -> int:
        return self.work_top if self.use_work_area else self.top

    @property
    def active_width(self) -> int:
        return max(320, self.work_width if self.use_work_area else self.width)

    @property
    def active_height(self) -> int:
        return max(240, self.work_height if self.use_work_area else self.height)

    @property
    def diag_px(self) -> float:
        return math.hypot(float(self.active_width), float(self.active_height))

    @property
    def aspect_ratio(self) -> float:
        return round(float(self.active_width) / max(1.0, float(self.active_height)), 4)

    @property
    def label(self) -> str:
        pct = int(round(self.scale * 100))
        return f"{self.active_width}x{self.active_height} @ {pct}% ({self.orientation})"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["dpi"] = self.dpi_x
        d["dpi_scale"] = self.scale
        d["active_left"] = self.active_left
        d["active_top"] = self.active_top
        d["active_width"] = self.active_width
        d["active_height"] = self.active_height
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DisplayFingerprint":
        w = max(320, int(data.get("width", data.get("active_width", 0)) or 320))
        h = max(240, int(data.get("height", data.get("active_height", 0)) or 240))
        left = int(data.get("left", 0))
        top = int(data.get("top", 0))
        ww = max(320, int(data.get("work_width", w) or w))
        wh = max(240, int(data.get("work_height", h) or h))
        wl = int(data.get("work_left", left))
        wt_y = int(data.get("work_top", top))
        raw_scale = float(data.get("scale", data.get("dpi_scale", 0.0)) or 0.0)
        dpi_x = int(data.get("dpi_x", data.get("dpi", 0)) or 0)
        if dpi_x <= 0:
            dpi_x = int(round(raw_scale * 96.0)) if raw_scale > 0 else 96
        dpi_y = int(data.get("dpi_y", dpi_x) or dpi_x)
        scale = round(raw_scale if raw_scale > 0 else max(1.0, dpi_x / 96.0), 2)
        orient = str(data.get("orientation") or ("portrait" if h > w else "landscape"))
        return cls(
            monitor_id=str(data.get("monitor_id") or "primary"),
            left=left,
            top=top,
            width=w,
            height=h,
            work_left=wl,
            work_top=wt_y,
            work_width=ww,
            work_height=wh,
            dpi_x=dpi_x,
            dpi_y=dpi_y,
            scale=scale,
            orientation=orient,
            multi_monitor=bool(data.get("multi_monitor", False)),
            monitor_count=max(1, int(data.get("monitor_count", 1) or 1)),
            use_work_area=bool(data.get("use_work_area", False)),
        )


def _enable_per_monitor_dpi_v2() -> None:
    if platform.system() != "Windows":
        return
    try:
        u32 = ctypes.windll.user32
        u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        except Exception:
            pass


def _enumerate_windows_monitors() -> list[dict[str, Any]]:
    """Enumerate all connected Windows monitors with exact Per-Monitor DPI & device names."""
    monitors: list[dict[str, Any]] = []
    if platform.system() != "Windows":
        return monitors

    _enable_per_monitor_dpi_v2()

    class _MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
            ("szDevice", wt.WCHAR * 32),
        ]

    u32 = ctypes.windll.user32
    shcore = getattr(ctypes.windll, "shcore", None)
    cb_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def _callback(hmon, _hdc, _lprect, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not u32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return True
        rc = info.rcMonitor
        rw = info.rcWork
        w = max(1, int(rc.right - rc.left))
        h = max(1, int(rc.bottom - rc.top))
        ww = max(1, int(rw.right - rw.left))
        wh = max(1, int(rw.bottom - rw.top))
        dpi_x = 96
        dpi_y = 96
        if shcore is not None:
            dx = ctypes.c_uint(0)
            dy = ctypes.c_uint(0)
            try:
                hr = shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
                if hr == 0 and dx.value > 0:
                    dpi_x = int(dx.value)
                    dpi_y = int(dy.value or dx.value)
            except Exception:
                pass
        if dpi_x == 96:
            try:
                sys_dpi = int(u32.GetDpiForSystem())
                if sys_dpi > 0:
                    dpi_x = dpi_y = sys_dpi
            except Exception:
                pass
        is_primary = bool(info.dwFlags & 1)  # MONITORINFOF_PRIMARY
        monitors.append(
            {
                "monitor_id": str(info.szDevice or f"MONITOR_{len(monitors)}").strip(),
                "is_primary": is_primary,
                "left": int(rc.left),
                "top": int(rc.top),
                "width": w,
                "height": h,
                "work_left": int(rw.left),
                "work_top": int(rw.top),
                "work_width": ww,
                "work_height": wh,
                "dpi_x": dpi_x,
                "dpi_y": dpi_y,
                "scale": round(max(1.0, dpi_x / 96.0), 2),
                "orientation": "portrait" if h > w else "landscape",
            }
        )
        return True

    try:
        cb = cb_type(_callback)
        u32.EnumDisplayMonitors(None, None, cb, 0)
    except Exception:
        pass
    return monitors


def detect_display_configuration(
    *,
    multi_monitor: bool = False,
    use_work_area: bool = False,
    preferred_monitor_id: Optional[str] = None,
) -> DisplayFingerprint:
    """Detect active display resolution, work area, orientation, and Per-Monitor DPI dynamically."""
    if platform.system() == "Windows":
        _enable_per_monitor_dpi_v2()
        monitors = _enumerate_windows_monitors()
        mon_count = max(1, len(monitors))
        if multi_monitor and monitors:
            u32 = ctypes.windll.user32
            vl = int(u32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
            vt = int(u32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
            vw = max(320, int(u32.GetSystemMetrics(78)))  # SM_CXVIRTUALSCREEN
            vh = max(240, int(u32.GetSystemMetrics(79)))  # SM_CYVIRTUALSCREEN
            prim = next((m for m in monitors if m["is_primary"]), monitors[0])
            wl = min(m["work_left"] for m in monitors)
            wt_y = min(m["work_top"] for m in monitors)
            wr = max(m["work_left"] + m["work_width"] for m in monitors)
            wb = max(m["work_top"] + m["work_height"] for m in monitors)
            ids = "+".join(sorted(m["monitor_id"] for m in monitors))
            return DisplayFingerprint(
                monitor_id=f"VIRTUAL:{ids}",
                left=vl,
                top=vt,
                width=vw,
                height=vh,
                work_left=wl,
                work_top=wt_y,
                work_width=max(320, wr - wl),
                work_height=max(240, wb - wt_y),
                dpi_x=int(prim["dpi_x"]),
                dpi_y=int(prim["dpi_y"]),
                scale=float(prim["scale"]),
                orientation="portrait" if vh > vw else "landscape",
                multi_monitor=True,
                monitor_count=mon_count,
                use_work_area=bool(use_work_area),
            )
        if monitors:
            chosen = None
            if preferred_monitor_id:
                chosen = next((m for m in monitors if m["monitor_id"] == preferred_monitor_id), None)
            if chosen is None:
                chosen = next((m for m in monitors if m["is_primary"]), monitors[0])
            return DisplayFingerprint(
                monitor_id=chosen["monitor_id"],
                left=chosen["left"],
                top=chosen["top"],
                width=chosen["width"],
                height=chosen["height"],
                work_left=chosen["work_left"],
                work_top=chosen["work_top"],
                work_width=chosen["work_width"],
                work_height=chosen["work_height"],
                dpi_x=chosen["dpi_x"],
                dpi_y=chosen["dpi_y"],
                scale=chosen["scale"],
                orientation=chosen["orientation"],
                multi_monitor=False,
                monitor_count=mon_count,
                use_work_area=bool(use_work_area),
            )

        # Fallback to Win32 primary metrics if EnumDisplayMonitors yielded nothing
        try:
            u32 = ctypes.windll.user32
            w = max(320, int(u32.GetSystemMetrics(0)))
            h = max(240, int(u32.GetSystemMetrics(1)))
            dpi = int(u32.GetDpiForSystem()) or 96
            return DisplayFingerprint(
                monitor_id="primary",
                left=0,
                top=0,
                width=w,
                height=h,
                work_left=0,
                work_top=0,
                work_width=w,
                work_height=h,
                dpi_x=dpi,
                dpi_y=dpi,
                scale=round(max(1.0, dpi / 96.0), 2),
                orientation="portrait" if h > w else "landscape",
                multi_monitor=bool(multi_monitor),
                monitor_count=1,
                use_work_area=bool(use_work_area),
            )
        except Exception:
            pass

    # Cross-platform fallback via Qt if available
    try:
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            scr = app.primaryScreen()
            if scr is not None:
                geo = scr.geometry()
                avail = scr.availableGeometry()
                dpr = float(scr.devicePixelRatio() or 1.0)
                w = max(320, int(round(geo.width() * dpr)))
                h = max(240, int(round(geo.height() * dpr)))
                ww = max(320, int(round(avail.width() * dpr)))
                wh = max(240, int(round(avail.height() * dpr)))
                dpi = int(round(96.0 * dpr))
                return DisplayFingerprint(
                    monitor_id=str(scr.name() or "primary"),
                    left=int(round(geo.x() * dpr)),
                    top=int(round(geo.y() * dpr)),
                    width=w,
                    height=h,
                    work_left=int(round(avail.x() * dpr)),
                    work_top=int(round(avail.y() * dpr)),
                    work_width=ww,
                    work_height=wh,
                    dpi_x=dpi,
                    dpi_y=dpi,
                    scale=round(max(1.0, dpr), 2),
                    orientation="portrait" if h > w else "landscape",
                    multi_monitor=bool(multi_monitor),
                    monitor_count=max(1, len(app.screens())),
                    use_work_area=bool(use_work_area),
                )
    except Exception:
        pass

    # Ultimate minimal safe fallback (never crashes headless tests)
    return DisplayFingerprint(
        monitor_id="fallback",
        left=0,
        top=0,
        width=1280,
        height=720,
        work_left=0,
        work_top=0,
        work_width=1280,
        work_height=720,
        dpi_x=96,
        dpi_y=96,
        scale=1.0,
        orientation="landscape",
        multi_monitor=False,
        monitor_count=1,
        use_work_area=bool(use_work_area),
    )


def display_fp_to_bounds_dict(fp: DisplayFingerprint) -> dict[str, Any]:
    """Convert DisplayFingerprint to the legacy dict format used by existing overlays/trackers."""
    return {
        "monitor_id": fp.monitor_id,
        "left": fp.active_left,
        "top": fp.active_top,
        "width": fp.active_width,
        "height": fp.active_height,
        "work_left": fp.work_left,
        "work_top": fp.work_top,
        "work_width": fp.work_width,
        "work_height": fp.work_height,
        "dpi": fp.dpi_x,
        "dpi_x": fp.dpi_x,
        "dpi_y": fp.dpi_y,
        "scale": fp.scale,
        "orientation": fp.orientation,
        "multi_monitor": fp.multi_monitor,
        "monitor_count": fp.monitor_count,
        "use_work_area": fp.use_work_area,
    }


def display_change_requires_recalibration(
    saved_fp: Optional[dict[str, Any] | DisplayFingerprint],
    live_fp: DisplayFingerprint,
    *,
    dpi_tolerance: float = 0.05,
    size_tolerance_px: int = 8,
) -> tuple[bool, str]:
    """Determine whether a display change invalidates a saved calibration profile."""
    if saved_fp is None:
        return True, "No saved display fingerprint found."
    sf = saved_fp if isinstance(saved_fp, DisplayFingerprint) else DisplayFingerprint.from_dict(saved_fp)

    if bool(sf.multi_monitor) != bool(live_fp.multi_monitor):
        return True, f"Multi-monitor mode changed ({sf.multi_monitor} -> {live_fp.multi_monitor})."
    if sf.monitor_id not in ("primary", "fallback") and live_fp.monitor_id not in ("primary", "fallback"):
        if sf.monitor_id != live_fp.monitor_id:
            return True, f"Active monitor changed ({sf.monitor_id} -> {live_fp.monitor_id})."
    if sf.orientation != live_fp.orientation:
        return True, f"Monitor orientation changed ({sf.orientation} -> {live_fp.orientation})."
    if abs(sf.width - live_fp.width) > size_tolerance_px or abs(sf.height - live_fp.height) > size_tolerance_px:
        return True, f"Display resolution changed ({sf.width}x{sf.height} -> {live_fp.width}x{live_fp.height})."
    if abs(sf.scale - live_fp.scale) >= dpi_tolerance:
        return True, f"Windows DPI scaling changed ({int(round(sf.scale*100))}% -> {int(round(live_fp.scale*100))}%)."
    if bool(sf.use_work_area) != bool(live_fp.use_work_area):
        return True, "Usable work-area mapping preference changed."
    if sf.multi_monitor and sf.monitor_count != live_fp.monitor_count:
        return True, f"Connected monitor count changed ({sf.monitor_count} -> {live_fp.monitor_count})."
    return False, "Display configuration matches saved calibration."


def build_normalized_calibration_grid(
    num_points: int = 9,
    *,
    mode: str = "standard",
    margin_x: float = 0.04,
    margin_y: float = 0.05,
) -> list[tuple[str, float, float]]:
    """Generate proportional serpentine calibration targets in normalized `[0, 1]` space.

    Never hardcodes pixel coordinates — scales seamlessly to 1366x768, 1600x900,
    1920x1080, 2560x1440, ultrawide, and portrait displays.
    """
    mx = max(0.02, min(0.15, float(margin_x)))
    my = max(0.02, min(0.15, float(margin_y)))

    if mode == "corner_refine":
        return [
            ("TOP-LEFT", mx, my),
            ("TOP-RIGHT", 1.0 - mx, my),
            ("BOTTOM-RIGHT", 1.0 - mx, 1.0 - my),
            ("BOTTOM-LEFT", mx, 1.0 - my),
        ]

    if int(num_points) <= 9:
        # Anchor CENTER first so neutral head pose is captured straight ahead,
        # followed by a smooth perimeter loop covering all corners & mid-edges.
        return [
            ("CENTER", 0.5, 0.5),
            ("TOP-LEFT", round(mx, 4), round(my, 4)),
            ("TOP-CENTER", 0.5, round(my, 4)),
            ("TOP-RIGHT", round(1.0 - mx, 4), round(my, 4)),
            ("CENTER-RIGHT", round(1.0 - mx, 4), 0.5),
            ("BOTTOM-RIGHT", round(1.0 - mx, 4), round(1.0 - my, 4)),
            ("BOTTOM-CENTER", 0.5, round(1.0 - my, 4)),
            ("BOTTOM-LEFT", round(mx, 4), round(1.0 - my, 4)),
            ("CENTER-LEFT", round(mx, 4), 0.5),
        ]

    # 16-point optional full grid
    us16 = (mx, mx + (1.0 - 2.0 * mx) / 3.0, 1.0 - mx - (1.0 - 2.0 * mx) / 3.0, 1.0 - mx)
    vs16 = (my, my + (1.0 - 2.0 * my) / 3.0, 1.0 - my - (1.0 - 2.0 * my) / 3.0, 1.0 - my)
    row_names16 = ("TOP", "UPPER", "LOWER", "BOTTOM")
    col_names16 = ("LEFT", "MID-L", "MID-R", "RIGHT")
    pts16: list[tuple[str, float, float]] = []
    for r, v in enumerate(vs16):
        cols = list(enumerate(us16))
        if r % 2 == 1:
            cols.reverse()
        for c, u in cols:
            pts16.append((f"{row_names16[r]}-{col_names16[c]}", round(float(u), 4), round(float(v), 4)))
    return pts16


def normalized_to_display_px(u: float, v: float, fp: DisplayFingerprint) -> tuple[int, int]:
    """Map normalized `[0, 1]` coordinates into exact active display pixel coordinates."""
    uc = max(0.0, min(1.0, float(u)))
    vc = max(0.0, min(1.0, float(v)))
    x = fp.active_left + uc * max(1, fp.active_width - 1)
    y = fp.active_top + vc * max(1, fp.active_height - 1)
    return int(round(x)), int(round(y))


def display_px_to_normalized(sx: float, sy: float, fp: DisplayFingerprint) -> tuple[float, float]:
    """Map active display pixel coordinates into normalized `[0, 1]` coordinates."""
    u = (float(sx) - fp.active_left) / max(1.0, float(fp.active_width - 1))
    v = (float(sy) - fp.active_top) / max(1.0, float(fp.active_height - 1))
    return max(0.0, min(1.0, u)), max(0.0, min(1.0, v))


def grade_calibration_quality(mean_err_px: float, fp: Optional[DisplayFingerprint] = None) -> str:
    """Assign an honest quality grade normalized to display diagonal (1080p baseline = 2203 px)."""
    scale = 1.0 if fp is None else max(0.65, min(2.0, fp.diag_px / 2202.9))
    err = float(mean_err_px) / scale
    if err <= 55.0:
        return "EXCELLENT"
    if err <= 95.0:
        return "GOOD"
    if err <= 145.0:
        return "FAIR"
    return "POOR"


def current_device_identity() -> dict[str, str]:
    """Return local non-sensitive user/device identifiers to scope saved calibration profiles."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "default"
    return {
        "user": str(user),
        "device": str(platform.node() or "local"),
        "os": str(platform.system()),
    }


class DisplayCalibrationStore:
    """Reusable profile persistence store supporting Eye (active), Hand, and Face (future-ready)."""

    def __init__(self, base_paths: Optional[dict[str, Path]] = None) -> None:
        self._paths = dict(base_paths or PROFILE_PATHS)

    def path_for(self, profile_name: str) -> Path:
        name = str(profile_name or PROFILE_EYE).strip().lower()
        return self._paths.get(name, _CONFIG_DIR / f"{name}_calibration_profile.json")

    def load_profile(
        self,
        profile_name: str,
        *,
        path: Optional[Path] = None,
    ) -> Optional[dict[str, Any]]:
        name = str(profile_name or PROFILE_EYE).strip().lower()
        target = Path(path) if path is not None else self.path_for(name)
        if not target.is_file():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        sv = int(data.get("schema_version", 0) or 0)
        if name == PROFILE_EYE:
            if sv not in (EYE_CAL_SCHEMA_VERSION, LEGACY_EYE_CAL_SCHEMA_VERSION):
                return None
            model = data.get("model")
            if not isinstance(model, dict) or not model.get("ok"):
                return None
            for req in ("kind", "center", "mean", "std", "weights_u", "weights_v"):
                if req not in model:
                    return None
        else:
            if sv < 1:
                return None
        return data

    def save_profile(
        self,
        profile_name: str,
        payload: dict[str, Any],
        *,
        display_fp: Optional[DisplayFingerprint] = None,
        path: Optional[Path] = None,
    ) -> bool:
        name = str(profile_name or PROFILE_EYE).strip().lower()
        target = Path(path) if path is not None else self.path_for(name)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            out = dict(payload)
            out["profile_type"] = name
            out["schema_version"] = EYE_CAL_SCHEMA_VERSION if name == PROFILE_EYE else GENERIC_PROFILE_SCHEMA_VERSION
            out["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            out["device_scope"] = current_device_identity()
            if display_fp is not None:
                out["display"] = display_fp.to_dict()
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(json.dumps(out, indent=2), encoding="utf-8")
            os.replace(tmp, target)
            return True
        except Exception as exc:
            print(f"[DisplayCalibration] Failed to save '{name}' profile: {exc}")
            return False

    def needs_recalibration(
        self,
        profile_name: str,
        live_fp: DisplayFingerprint,
        *,
        path: Optional[Path] = None,
    ) -> tuple[bool, str, Optional[dict[str, Any]]]:
        data = self.load_profile(profile_name, path=path)
        if data is None:
            return True, f"No saved {profile_name} calibration profile found.", None
        saved_disp = data.get("display")
        changed, reason = display_change_requires_recalibration(saved_disp, live_fp)
        return changed, reason, data


_STORE_SINGLETON = DisplayCalibrationStore()


def get_display_calibration_store() -> DisplayCalibrationStore:
    return _STORE_SINGLETON
