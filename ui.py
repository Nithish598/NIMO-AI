from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}

# Qt's video backend prints the ffmpeg stream banner — codec, bitrate, the
# whole signed googlevideo URL — to the console for every stream it opens. That
# is two screenfuls per video, it looks like an error to anyone reading the log,
# and it puts a URL carrying the viewer's IP address into a terminal people
# paste into bug reports. Silenced here, before Qt initialises its logging.
# An explicit setting from the user is left alone.
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PyQt6.QtCore import (
    QEasingCurve, QEvent, QLineF, QMimeData, QObject, QParallelAnimationGroup, QPointF,
    QPoint, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer,
    QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QCursor, QDragEnterEvent, QDropEvent, QFont,
    QFontDatabase, QImage, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QPolygonF, QRadialGradient, QShortcut, QSurfaceFormat,
)
try:
    from PyQt6.QtOpenGL import QOpenGLPaintDevice, QOpenGLWindow
    HAVE_GL_WINDOW = True
except Exception:
    QOpenGLPaintDevice = None
    QOpenGLWindow = None
    HAVE_GL_WINDOW = False
try:
    from PyQt6.QtOpenGLWidgets import QOpenGLWidget
    HAVE_GL_WIDGET = True
except Exception:
    QOpenGLWidget = None
    HAVE_GL_WIDGET = False
# Video playback for the HUD. Part of PyQt6, so it costs no new dependency —
# but the multimedia plugins are a separate piece of the Qt install and can be
# absent on a stripped-down system, so a failure here disables one feature
# rather than stopping JARVIS from starting.
try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem, QVideoWidget
    HAVE_VIDEO = True
except Exception as _e:            # noqa: BLE001 - reported, never fatal
    QAudioOutput = QMediaPlayer = QGraphicsVideoItem = QVideoWidget = None
    HAVE_VIDEO = False
    print(f"[Video] playback unavailable ({_e}) — the HUD will not show video.")

from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter,
    QGraphicsScene, QGraphicsView,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget, QProgressBar,
)

try:
    from core.kawaii_avatar import KawaiiAvatar
except Exception as _ke:
    KawaiiAvatar = None
    print(f"[HUD] KawaiiAvatar import fallback: {_ke}")

try:
    from core.nimo_avatar import NimoAvatar
except Exception:
    NimoAvatar = None

try:
    from core.avatar import HoloAvatar
except Exception:      # pragma: no cover — HUD must never die over cosmetics
    HoloAvatar = None

try:
    from core.task_animator import TaskAnimator
except Exception:
    TaskAnimator = None


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

try:
    from core.subprocess_utils import patch_windows_subprocesses
    patch_windows_subprocesses()
except Exception:
    pass

BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"


def _read_full_config() -> dict:
    """Read api_keys.json config dict. Returns {} on any error."""
    try:
        return json.loads(API_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# Single source of truth for the release name — the window title, the header
# badge and the readme must never disagree again.
APP_VERSION  = "NIMO"
APP_PROTOCOL = APP_VERSION.split()[-1]

_DEFAULT_W, _DEFAULT_H = 1280, 740
_MIN_W,     _MIN_H     = 960, 620
_LEFT_W  = 222
_RIGHT_W = 328

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


def _os_badge() -> str:
    if _OS == "Windows":
        try:
            ver = sys.getwindowsversion()
            return "WIN11" if ver.build >= 22000 else "WIN10"
        except Exception:
            return "WIN"
    return {"Darwin": "macOS", "Linux": "LINUX"}.get(_OS, _OS.upper())


# Futuristic typography resolver — uses Orbitron / Rajdhani / Exo 2 / Inter when
# installed, falling back seamlessly to Windows built-in geometric fonts.
_RESOLVED_FONTS: dict[str, str] = {}


def _font_family(role: str) -> str:
    if role in _RESOLVED_FONTS:
        return _RESOLVED_FONTS[role]
    try:
        from PyQt6.QtGui import QFontDatabase
        fams = set(QFontDatabase.families())
    except Exception:
        fams = set()
    prefs = {
        "brand": ["Orbitron", "Audiowide", "Michroma", "Bahnschrift", "Segoe UI"],
        "head":  ["Rajdhani", "Chakra Petch", "Bahnschrift", "Segoe UI Semibold", "Segoe UI"],
        "ui":    ["Exo 2", "Inter", "Segoe UI Semibold", "Segoe UI"],
        "mono":  ["Cascadia Code", "JetBrains Mono", "Consolas", "Courier New"],
    }.get(role, ["Segoe UI"])
    chosen = next((f for f in prefs if f in fams), prefs[-1])
    _RESOLVED_FONTS[role] = chosen
    return chosen


def _hfont(role: str, size: int, bold: bool = False, spacing: float = 0.0) -> QFont:
    f = QFont(_font_family(role), size, QFont.Weight.Bold if bold else QFont.Weight.Normal)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


class C:
    BG        = "#03040A"
    PANEL     = "#050817"
    PANEL2    = "#0A102B"
    BORDER    = "#0F3A8A"
    BORDER_B  = "#006BFF"
    BORDER_A  = "#00E5FF"
    PRI       = "#00E5FF"   # Neon cyan primary
    PRI_DIM   = "#00A3CC"
    PRI_GHO   = "#06254A"
    ACC       = "#FF7A00"   # Vivid orange highlight
    ACC2      = "#FFB800"   # Golden amber
    GREEN     = "#00FF88"   # Emerald green status
    GREEN_D   = "#00B862"
    RED       = "#FF1744"   # Laser red
    PURPLE    = "#8B00FF"   # Bright purple
    MAGENTA   = "#FF00D4"   # Neon magenta
    BLUE      = "#006BFF"   # Electric blue
    MUTED_C   = "#8E3B59"
    TEXT      = "#F4F8FF"
    TEXT_DIM  = "#7E98C4"
    TEXT_MED  = "#B6CCEE"
    WHITE     = "#FFFFFF"
    DARK      = "#050817"
    BAR_BG    = "#0B1538"


# Keys tied to the accent colour — status colours (ACC, GREEN, RED…) stay fixed
_HUE_LINKED = (
    "BG", "PANEL", "PANEL2", "BORDER", "BORDER_B", "BORDER_A",
    "PRI", "PRI_DIM", "PRI_GHO", "TEXT", "TEXT_DIM", "TEXT_MED",
    "WHITE", "DARK", "BAR_BG",
)
_PALETTE_DEFAULTS: dict[str, str] = {k: getattr(C, k) for k in _HUE_LINKED}

DEFAULT_UI_COLOR = _PALETTE_DEFAULTS["PRI"]


def apply_ui_accent(accent_hex: str) -> bool:
    """
    Re-derives the whole teal-family palette from the chosen accent colour
    (hue shift — brightness/saturation ratios are preserved, design stays intact).
    Painted elements (HUD, waveform, metrics) pick up the new colour on the next
    frame; stylesheet-based panels pick it up when they are rebuilt.
    """
    import colorsys

    accent_hex = (accent_hex or "").strip().lower()
    if not (accent_hex.startswith("#") and len(accent_hex) == 7):
        return False
    try:
        int(accent_hex[1:], 16)
    except ValueError:
        return False

    def _hsv(h: str) -> tuple[float, float, float]:
        r = int(h[1:3], 16) / 255
        g = int(h[3:5], 16) / 255
        b = int(h[5:7], 16) / 255
        return colorsys.rgb_to_hsv(r, g, b)

    base_h            = _hsv(_PALETTE_DEFAULTS["PRI"])[0]
    acc_h, acc_s, _av = _hsv(accent_hex)
    dh   = acc_h - base_h
    grey = acc_s < 0.08   # near-grey accent → the whole theme is desaturated

    for key, hex0 in _PALETTE_DEFAULTS.items():
        h, s, v = _hsv(hex0)
        if grey:
            s *= 0.15
        r, g, b = colorsys.hsv_to_rgb((h + dh) % 1.0, s, v)
        setattr(C, key, "#{:02x}{:02x}{:02x}".format(
            int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5)))
    return True


def current_palette() -> dict[str, str]:
    """A snapshot of the accent-linked colours currently on class C."""
    return {k: getattr(C, k) for k in _HUE_LINKED}


def retheme_all_widgets(old: dict[str, str], new: dict[str, str]) -> None:
    """
    LIVE full theme change. Replaces the old palette colours with the new ones
    in EVERY widget's stylesheet across the app and repaints them. This way the
    colour change applies INSTANTLY across the whole interface — panels, buttons,
    borders included — not just the painted elements. No restart needed.
    """
    mapping = {old[k].lower(): new[k].lower()
               for k in old if old[k].lower() != new.get(k, old[k]).lower()}
    if not mapping:
        return
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        try:
            ss = w.styleSheet()
            if ss:
                s2 = ss
                for o, n in mapping.items():
                    if o in s2:
                        s2 = s2.replace(o, n)
                if s2 != ss:
                    w.setStyleSheet(s2)
            w.update()
        except Exception:
            pass


def qcol(h: str, a: int = 255) -> QColor:
    c = QColor(h); c.setAlpha(a); return c


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


# ── Windows GPU via NVML DLL (no subprocess, no console window) ──────────────
_nvml_lib: object = None   # cached ctypes DLL
_nvml_ok:  object = None   # None=untested, True=works, False=unavailable


def _nvml_gpu_windows() -> float:
    """Return NVIDIA GPU utilisation % using nvml.dll directly — zero subprocess."""
    global _nvml_lib, _nvml_ok
    if _nvml_ok is False:
        return -1.0
    try:
        import ctypes

        class _Util(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        if _nvml_lib is None:
            for dll_name in ("nvml", r"C:\Windows\System32\nvml.dll"):
                try:
                    lib = ctypes.WinDLL(dll_name)
                    lib.nvmlInit_v2()
                    _nvml_lib = lib
                    break
                except Exception:
                    continue

        if _nvml_lib is None:
            # Avoid importing deprecated pynvml on non-NVIDIA Windows hosts (zero FutureWarning)
            return -1.0

        dev = ctypes.c_void_p()
        _nvml_lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev))
        util = _Util()
        _nvml_lib.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(util))
        _nvml_ok = True
        return float(util.gpu)
    except Exception:
        _nvml_ok = False
        return -1.0


class _SysMetrics:
    def __init__(self):
        self.cpu  = 0.0
        self.mem  = 0.0
        self.net  = 0.0   
        self.gpu  = -1.0  
        self.tmp  = -1.0
        self.ping_ms = -1.0
        self._ping_tick = 0
        self._lock = threading.Lock()
        self._last_net = psutil.net_io_counters()
        self._last_net_t = time.time()
        self._running = True
        # Probe caches — GPU (NVML) and temperature (WMI) are the expensive
        # queries; initialise their handles once and reuse them instead of
        # rebuilding a connection on every poll.
        self._slow_tick = 0            # gpu/temp refreshed every 3rd cycle
        self._pynvml    = None         # cached pynvml module + device handle
        self._pynvml_h  = None
        self._pynvml_ok = None         # None=untested, False=unavailable here
        self._nv_unix   = None         # cached (lib, dev) for Linux/macOS NVML
        self._wmi_conn  = None         # cached WMI connection (creating one is slow)
        self._wmi_ok    = None         # None=untested, False=unavailable here
        self._stop_ev = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="NimoSysMetrics")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._stop_ev.set()

    def _loop(self):
        while self._running:
            try:
                self._update()
            except Exception:
                pass
            if self._stop_ev.wait(2.5):
                break

    def _update(self):
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory().percent

        nc  = psutil.net_io_counters()
        now = time.time()
        dt  = now - self._last_net_t
        if dt > 0:
            sent = (nc.bytes_sent - self._last_net.bytes_sent) / dt
            recv = (nc.bytes_recv - self._last_net.bytes_recv) / dt
            net  = (sent + recv) / (1024 * 1024)
        else:
            net = 0.0
        self._last_net   = nc
        self._last_net_t = now

        # GPU and temperature change slowly and are the most expensive probes
        # (NVML / WMI) — refresh them every 3rd cycle (~6 s) instead of every
        # cycle, reusing the previous reading in between.
        self._slow_tick = (self._slow_tick + 1) % 3
        if self._slow_tick == 1:
            gpu = self._get_gpu()
            tmp = self._get_temp()
        else:
            gpu = self.gpu
            tmp = self.tmp

        # Non-blocking lightweight TCP ping probe every ~12s (zero subprocess)
        self._ping_tick = (self._ping_tick + 1) % 6
        if self._ping_tick == 1:
            ping_ms = self._get_ping_ms()
        else:
            ping_ms = self.ping_ms

        with self._lock:
            self.cpu = cpu
            self.mem = mem
            self.net = net
            self.gpu = gpu
            self.tmp = tmp
            self.ping_ms = ping_ms

    def _get_gpu(self) -> float:
        # pynvml — subprocess-free; initialise once via ctypes on Windows first to avoid
        # deprecated pynvml FutureWarning on non-NVIDIA laptops.
        if _OS == "Windows":
            self._pynvml_ok = False
            return _nvml_gpu_windows()
        if self._pynvml_ok is not False:
            try:
                if self._pynvml_h is None:
                    import warnings as _w
                    with _w.catch_warnings():
                        _w.simplefilter("ignore", FutureWarning)
                        import pynvml  # type: ignore
                    pynvml.nvmlInit()
                    self._pynvml    = pynvml
                    self._pynvml_h  = pynvml.nvmlDeviceGetHandleByIndex(0)
                    self._pynvml_ok = True
                return float(self._pynvml.nvmlDeviceGetUtilizationRates(self._pynvml_h).gpu)
            except Exception:
                self._pynvml_ok = False

        # Linux / macOS: libnvidia-ml shared lib via ctypes — init once, reuse
        try:
            import ctypes

            class _Util(ctypes.Structure):
                _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

            if self._nv_unix is None:
                _lib = "libnvidia-ml.so.1" if _OS == "Linux" else "libnvidia-ml.dylib"
                nv = ctypes.CDLL(_lib)
                nv.nvmlInit_v2()
                dev = ctypes.c_void_p()
                nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev))
                self._nv_unix = (nv, dev)

            nv, dev = self._nv_unix
            u = _Util()
            nv.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(u))
            return float(u.gpu)
        except Exception:
            pass

        return -1.0   # N/A — zero subprocess on all platforms

    def _get_temp(self) -> float:
        # psutil — works on Linux; occasionally Windows with driver support
        try:
            temps = psutil.sensors_temperatures()
            for name in ["coretemp", "k10temp", "cpu_thermal", "acpitz",
                         "cpu-thermal", "zenpower", "it8688"]:
                if name in temps and temps[name]:
                    return temps[name][0].current
            for entries in temps.values():
                if entries:
                    return entries[0].current
        except Exception:
            pass

        # Windows: wmi module (pure Python COM, zero subprocess). Reuse a single
        # connection — building a fresh wmi.WMI() on every poll spins up a COM
        # connection each time and is very slow. Give up after one failure.
        if _OS == "Windows" and self._wmi_ok is not False:
            try:
                if self._wmi_conn is None:
                    import wmi  # type: ignore
                    self._wmi_conn = wmi.WMI(namespace="root/wmi")
                tz = self._wmi_conn.MSAcpi_ThermalZoneTemperature()
                if tz:
                    return (tz[0].CurrentTemperature / 10.0) - 273.15
            except Exception:
                self._wmi_ok   = False
                self._wmi_conn = None

        return -1.0   # N/A — zero subprocess on all platforms

    def _get_ping_ms(self) -> float:
        import socket
        for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
            try:
                t0 = time.perf_counter()
                with socket.create_connection((host, port), timeout=1.0):
                    return round((time.perf_counter() - t0) * 1000.0, 1)
            except OSError:
                continue
        return -1.0

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "cpu": self.cpu,
                "mem": self.mem,
                "net": self.net,
                "gpu": self.gpu,
                "tmp": self.tmp,
                "ping_ms": self.ping_ms,
            }


_metrics = _SysMetrics()

class HudCanvas(QWidget):
    def __init__(self, face_path: str, assistant_name: str = "NIMO", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self.setMinimumSize(300, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.muted    = False
        self.speaking = False
        self.state    = "INITIALISING"
        self._assistant_name = assistant_name

        # Real-time 3D Kawaii Companion (loaded from user's Blender .blend asset).
        # Falls back cleanly to NimoAvatar or HoloAvatar if OpenGL/asset unavailable.
        self._avatar = None
        if KawaiiAvatar is not None:
            try:
                self._avatar = KawaiiAvatar()
            except Exception as _ke:
                print(f"[HUD] KawaiiAvatar init fallback: {_ke}")
                self._avatar = None
        if self._avatar is None and NimoAvatar is not None:
            try:
                self._avatar = NimoAvatar(face_path)
            except Exception as _e:
                print(f"[HUD] NimoAvatar init fallback: {_e}")
                self._avatar = None
        if self._avatar is None and HoloAvatar is not None:
            try:
                self._avatar = HoloAvatar()
            except Exception:
                self._avatar = None

        # Which centrepiece to draw. Read once here and changed live by the
        # settings toggle; the avatar object is kept either way so switching
        # back is instant and costs no reload.
        try:
            from memory.config_manager import get_hud_style
            self.hud_style = get_hud_style()
        except Exception:
            self.hud_style = "face"
        self._core_phase = 0.0

        self._tick       = 0
        self._scale      = 1.0
        self._tgt_scale  = 1.0
        self._halo       = 55.0
        self._tgt_halo   = 55.0
        self._last_t     = time.time()
        self._step_t     = time.time()
        self._blink      = True
        self._blink_tick = 0

        # Rescaled-face cache: the smooth rescale is expensive, so we keep the
        # last result and only rebuild it when the (quantised) size changes.

        # Static grid-dot layer, pre-rendered once per size/theme into a pixmap
        # so paintEvent blits it in one call instead of thousands of drawPoint()s.
        self._grid_cache: QPixmap | None = None
        self._grid_key = None
        self._backdrop_cache: QPixmap | None = None
        self._backdrop_key = None
        self._particles = [
            (
                random.uniform(0.05, 0.95),
                random.uniform(0.05, 0.92),
                random.uniform(1.0, 2.6),
                random.uniform(0.00025, 0.00095),
                random.uniform(0.0, math.tau),
                random.choice(["#00f0ff", "#a855f7", "#e040fb", "#38bdf8", "#ff3b6b"]),
            )
            for _ in range(34)
        ]
        # Repaint throttle counter (idle frames drop to ~20 Hz — see _step()).
        self._paint_tick = 0

        # Live audio reactivity: _live_amp is written from the audio threads
        # (0.0–1.0), _amp_disp is the smoothed value the paint code reads.
        self._live_amp  = 0.0
        self._amp_disp  = 0.0
        # (frames, start_time, hop) posted by the playback thread — see
        # push_visemes(). None means "no schedule; use the plain level".
        self._visemes = None
        self._vis_i = None        # first schedule frame not yet handed to the mouth
        self._base_scale = 1.0    # slow "breathing" target; amp is added per-frame
        self._base_halo  = 55.0

        # Sci-Fi procedural task-specific animation engine
        self._task_animator = TaskAnimator() if TaskAnimator is not None else None

        # Minority gesture HUD badge (updated thread-safely from gesture_control)
        self.gesture_active: bool = False
        self.gesture_label: str = ""
        self.gesture_detail: str = ""

        # Live frame-time & FPS telemetry ring buffer (real measured 60 FPS tracking)
        self._frame_ts: list[float] = []
        self._frame_draw_ms: list[float] = []
        self._dropped_frames: int = 0
        self.on_amp_tick = None
        self._gl_stage = None
        self._gl_win = None
        self._hud_overlay = None
        self._last_gl_paint_t: float = 0.0

        if (
            HAVE_GL_WINDOW
            and self._avatar is not None
            and hasattr(self._avatar, "render_direct_gl")
        ):
            _canvas_ref = self

            class _KawaiiGLWindow(QOpenGLWindow):
                """Direct native-swapchain 60 FPS OpenGL stage (bypasses QOpenGLWidget FBO blit!)."""

                def __init__(self):
                    super().__init__()
                    fmt = QSurfaceFormat()
                    fmt.setVersion(3, 3)
                    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
                    fmt.setSamples(0)
                    fmt.setDepthBufferSize(24)
                    # True hardware VSync lock -> rock-solid 59/60 FPS, 0 drops, zero tearing
                    fmt.setSwapInterval(1)
                    self.setFormat(fmt)
                    self._pdev = None
                    self._pdev_key = (0, 0, 0.0)

                def release_paint_device(self) -> None:
                    self._pdev = None
                    self._pdev_key = (0, 0, 0.0)

                def paintGL(self):
                    if not _canvas_ref._use_direct_gl():
                        return
                    t0 = time.perf_counter()
                    dpr = float(self.devicePixelRatio() or 1.0)
                    lw = max(32, int(self.width()))
                    lh = max(32, int(self.height()))
                    pw = max(32, int(round(lw * dpr)))
                    ph = max(32, int(round(lh * dpr)))
                    _canvas_ref._avatar.render_direct_gl(pw, ph)
                    # Paint status pill & RGB visualizer straight onto the same GPU swapchain
                    if QOpenGLPaintDevice is not None:
                        key = (pw, ph, dpr)
                        if self._pdev is None or self._pdev_key != key:
                            self._pdev = QOpenGLPaintDevice(pw, ph)
                            self._pdev.setDevicePixelRatio(dpr)
                            self._pdev_key = key
                        p = QPainter(self._pdev)
                        if p.isActive():
                            p.setRenderHint(QPainter.RenderHint.Antialiasing)
                            _canvas_ref._paint_overlays(p, lw, lh)
                            p.end()
                    t1 = time.perf_counter()
                    _canvas_ref._last_gl_paint_t = t1
                    _canvas_ref._record_frame_metric(t0, t1)
                    # VSync-chained 60 FPS loop when awake & visible; sleeping/hidden paced gently by _step()
                    if _canvas_ref._on_screen() and _canvas_ref._should_chain_60fps():
                        self.update()

            self._gl_win = _KawaiiGLWindow()
            self._gl_stage = QWidget.createWindowContainer(self._gl_win, self)
            self._gl_stage.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._gl_stage.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._sync_gl_stage_visibility()
        elif (
            HAVE_GL_WIDGET
            and self._avatar is not None
            and hasattr(self._avatar, "render_direct_gl")
        ):
            _canvas_ref = self

            class _KawaiiGLStage(QOpenGLWidget):
                def __init__(self, parent=None):
                    super().__init__(parent)
                    fmt = QSurfaceFormat()
                    fmt.setVersion(3, 3)
                    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
                    fmt.setSamples(0)
                    fmt.setDepthBufferSize(24)
                    fmt.setSwapInterval(0)
                    self.setFormat(fmt)
                    self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

                def paintGL(self):
                    t0 = time.perf_counter()
                    dpr = self.devicePixelRatioF()
                    _canvas_ref._avatar.render_direct_gl(
                        max(32, int(self.width() * dpr)),
                        max(32, int(self.height() * dpr)),
                    )
                    _canvas_ref._record_frame_metric(t0, time.perf_counter())

            class _HudOverlay(QWidget):
                def __init__(self, parent=None):
                    super().__init__(parent)
                    self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                    self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                    self.setAutoFillBackground(False)

                def paintEvent(self, _):
                    p = QPainter(self)
                    if not p.isActive():
                        return
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    _canvas_ref._paint_overlays(p, self.width(), self.height())
                    p.end()

            self._gl_stage = _KawaiiGLStage(self)
            self._hud_overlay = _HudOverlay(self)
            self._sync_gl_stage_visibility()

        self._tmr = QTimer(self)
        self._tmr.setTimerType(Qt.TimerType.PreciseTimer)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(16)

    def _uses_gl_window(self) -> bool:
        return bool(self._gl_win is not None and self._use_direct_gl())

    def _should_chain_60fps(self) -> bool:
        if self.state == "SLEEPING" and not (
            self.speaking
            or self._amp_disp > 0.03
            or self.gesture_active
            or (self._task_animator is not None and self._task_animator.alpha > 0.02)
        ):
            return False
        try:
            from core.performance_monitor import get_performance_monitor
            return bool(get_performance_monitor().allow_60fps_chain())
        except Exception:
            return True

    def _use_direct_gl(self) -> bool:
        return bool(
            self._gl_stage is not None
            and self._avatar is not None
            and self.hud_style == "face"
            and getattr(self._avatar, "FULL_STAGE", False)
        )

    def _sync_gl_stage_visibility(self) -> None:
        show_gl = self._use_direct_gl()
        if self._gl_stage is not None:
            self._gl_stage.setVisible(show_gl)
        if self._hud_overlay is not None:
            self._hud_overlay.setVisible(show_gl)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._gl_stage is not None:
            # True edge-to-edge fullscreen stage (zero dark margin framing the galaxy background!)
            self._gl_stage.setGeometry(0, 0, max(32, self.width()), max(32, self.height()))
        if self._hud_overlay is not None:
            self._hud_overlay.setGeometry(0, 0, self.width(), self.height())

    def _record_frame_metric(self, t0: float, t1: float) -> None:
        draw_ms = (t1 - t0) * 1000.0
        if self._frame_ts:
            dt_ms = (t1 - self._frame_ts[-1]) * 1000.0
            drop_thresh = 28.0 if self._should_chain_60fps() else 48.0
            if dt_ms > drop_thresh:
                self._dropped_frames += 1
        self._frame_ts.append(t1)
        self._frame_draw_ms.append(draw_ms)
        if len(self._frame_ts) > 120:
            del self._frame_ts[:-120]
            del self._frame_draw_ms[:-120]
        try:
            from core.performance_monitor import get_performance_monitor
            get_performance_monitor().record_frame(draw_ms, t1)
        except Exception:
            pass

    def get_fps_stats(self) -> dict:
        """Return real measured UI/3D FPS and frame-time statistics."""
        ts = self._frame_ts
        dms = self._frame_draw_ms
        if len(ts) < 2:
            return {"fps": 0.0, "avg_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0,
                    "dropped_frames": self._dropped_frames, "direct_gl": self._use_direct_gl()}
        span = ts[-1] - ts[0]
        fps = (len(ts) - 1) / span if span > 1e-4 else 0.0
        sd = sorted(dms)
        return {
            "fps": round(fps, 1),
            "avg_ms": round(sum(sd) / len(sd), 2),
            "p95_ms": round(sd[min(len(sd) - 1, int(0.95 * len(sd)))], 2),
            "max_ms": round(sd[-1], 2),
            "dropped_frames": int(self._dropped_frames),
            "direct_gl": self._use_direct_gl(),
        }

    def cleanup_gl(self) -> None:
        """Safely release GPU textures/VAO/VBO inside the owning OpenGL context."""
        try:
            if self._gl_win is not None and self._avatar is not None and hasattr(self._avatar, "cleanup"):
                self._gl_win.release_paint_device()
                if self._gl_win.context() is not None:
                    self._gl_win.makeCurrent()
                    self._avatar.cleanup()
                    self._gl_win.doneCurrent()
                    return
        except Exception:
            pass
        try:
            if self._gl_stage is not None and self._avatar is not None and hasattr(self._avatar, "cleanup") and hasattr(self._gl_stage, "makeCurrent"):
                self._gl_stage.makeCurrent()
                self._avatar.cleanup()
                self._gl_stage.doneCurrent()
                return
        except Exception:
            pass
        try:
            if self._avatar is not None and hasattr(self._avatar, "cleanup"):
                self._avatar.cleanup()
        except Exception:
            pass

    def set_active_task(self, task_name: str, label: str = "", details: str = "") -> None:
        """Activate specialized Animated/NIMO procedural task animation."""
        if self._task_animator is not None:
            self._task_animator.set_task(task_name, label, details)
        self.update()

    def clear_active_task(self, success: bool = True) -> None:
        """Finish active task animation with completion flourish."""
        if self._task_animator is not None:
            self._task_animator.clear_task(success)
        self.update()

    def set_gesture_status(self, gesture: str, detail: str = "", active: bool = True) -> None:
        """Update Minority spatial gesture readout shown at the top of the HUD."""
        self.gesture_active = bool(active)
        self.gesture_label = str(gesture or "").strip()
        self.gesture_detail = str(detail or "").strip()
        self.update()

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        """Ask the avatar to look somewhere for a moment (see HoloAvatar.glance)."""
        try:
            if self._avatar is not None:
                self._avatar.glance(dx, dy, hold)
        except Exception:
            pass

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        try:
            w, h = max(1, self.width()), max(1, self.height())
            pos = e.position()
            nx = (pos.x() - w / 2.0) / (w / 2.0)
            ny = (pos.y() - h / 2.0) / (h / 2.0)
            if self._avatar is not None and hasattr(self._avatar, "set_cursor"):
                self._avatar.set_cursor(max(-1.0, min(1.0, nx)), max(-1.0, min(1.0, ny)), active=True)
            self.update()
        except Exception:
            pass

    def push_visemes(self, frames, hop: float, at: float) -> None:
        """Thread-safe: hand over a schedule of (level, openness, width) frames.

        The playback thread writes up to 200 ms of audio in one go, so a single
        averaged level would only move the mouth five times a second — enough to
        flap, nowhere near enough to articulate. It instead posts the whole
        slice's worth of 20 ms frames here and `_step()` plays them out against
        the wall clock, in step with the audio going to the speakers.

        `at` is the wall-clock time this batch will *begin to sound*, which the
        caller tracks as a playback cursor. It is not the time of the call, and
        the difference is the whole point: `stream.write` returns once the buffer
        accepts the samples, so consecutive batches are handed over far faster
        than they play. Anchoring each one to "now" made every batch start while
        its predecessor was still sounding, so each schedule replaced the last
        after a couple of frames and the mouth only ever played the opening
        instant of every 200 ms — the reason it did not match the words.

        Successive batches are therefore *appended* into one continuous
        timeline, not swapped in. A paragraph is one schedule; the mouth stops
        falling into a gap at every chunk boundary and having to climb back out.
        """
        try:
            if not frames:
                return
            hop = max(1e-3, float(hop))
            at = float(at)
            new = list(frames)
            cur = self._visemes
            if cur is not None:
                old, t0, ohop = cur
                if abs(ohop - hop) < 1e-6:
                    # Where in the existing timeline does this batch land?
                    i = int(round((at - t0) / hop))
                    if 0 <= i <= len(old) + 3:
                        if i > len(old):
                            merged = old + [(0.0, 0.0, 0.0)] * (i - len(old)) + new
                        else:
                            merged = old[:i] + new
                        played = int((time.time() - t0) / hop) - 2
                        if played > 60:
                            merged = merged[played:]
                            t0 += played * hop
                            if self._vis_i is not None:
                                self._vis_i = max(0, self._vis_i - played)
                        self._visemes = (merged, t0, hop)
                        return
            self._visemes = (new, at, hop)
            self._vis_i = None
        except Exception:
            pass

    def clear_visemes(self) -> None:
        """Thread-safe: discard any queued viseme timeline and reset live level immediately."""
        try:
            self._visemes = None
            self._vis_i = None
            self._live_amp = 0.0
        except Exception:
            pass

    def set_audio_level(self, level: float) -> None:
        """Thread-safe entry point for the audio threads. Stores the louder of
        the incoming level and the current value so brief gaps between chunks
        don't make the waveform stutter; _step() decays it back down."""
        try:
            lv = float(level)
        except (TypeError, ValueError):
            return
        if lv < 0.0:
            lv = 0.0
        elif lv > 1.0:
            lv = 1.0
        if lv > self._live_amp:
            self._live_amp = lv

    def _make_grid(self, W: int, H: int) -> QPixmap:
        """Pre-render the static grid-dot background into a transparent pixmap so
        paintEvent can blit it once per frame instead of running a nested
        drawPoint() loop across the whole widget every 16 ms."""
        pm = QPixmap(max(1, W), max(1, H))
        pm.fill(Qt.GlobalColor.transparent)
        gp = QPainter(pm)
        gp.setPen(QPen(qcol(C.PRI_GHO), 1))
        for x in range(0, W, 48):
            for y in range(0, H, 48):
                gp.drawPoint(x, y)
        gp.end()
        return pm

    def _step(self):
        # Skip cursor polling, media queries, avatar math, and GL repaints when hidden/minimized!
        if not self._on_screen():
            self._step_t = time.time()
            return
        self._tick += 1
        now = time.time()

        # ── Live audio reactivity ────────────────────────────────────────────
        # A viseme schedule, if one is playing, gives both the level and the
        # mouth shape for this exact instant; otherwise fall back to the peak
        # level the audio threads pushed in.
        v_open = v_wide = v_level = None
        v_seq = None
        sched = self._visemes
        if sched is not None:
            frames, t0, hop = sched
            i = int((now - t0) / hop)
            if 0 <= i < len(frames):
                # Hand over *every* frame since the last tick, not just the one
                # under the cursor. This timer runs at 60 Hz but the paint is
                # throttled and the machine may be busy, so a tick can span two
                # or three 20 ms frames — and a consonant closure is only two
                # frames long. Sampling one and discarding the rest is how the
                # closures between words went missing.
                j = self._vis_i if self._vis_i is not None else i
                v_seq = frames[max(0, j):i + 1]
                self._vis_i = max(j, i + 1)
                v_level, v_open, v_wide = frames[i][:3]
                if v_seq:
                    peak = max(f[0] for f in v_seq)
                    if peak > self._live_amp:
                        self._live_amp = peak
            elif i >= len(frames):
                self._visemes = None        # schedule spent
                self._vis_i = None

        # Audio threads push peaks into _live_amp; decay it toward silence so
        # gaps between chunks fade out instead of freezing, then smooth it.
        self._live_amp *= 0.86
        self._amp_disp += (self._live_amp - self._amp_disp) * 0.45
        amp = self._amp_disp

        # The avatar animates off the very same smoothed level the waveform
        # uses — one audio source, so the mouth can never drift out of sync.
        dt = now - self._step_t
        self._step_t = now
        # Integrated, not derived from absolute time: multiplying wall-clock by
        # a rate that changes with state jumps the rings the instant JARVIS
        # starts talking. Same lesson the head's sway taught.
        self._core_phase += min(0.10, max(0.0, dt))

        # Sample cursor position smoothly for HUD avatar tracking
        cursor_x, cursor_y, cursor_active = None, None, None
        try:
            from PyQt6.QtGui import QCursor
            g_pos = QCursor.pos()
            loc = self.mapFromGlobal(g_pos)
            w, h = max(1, self.width()), max(1, self.height())
            nx = (loc.x() - w / 2.0) / (w / 2.0)
            ny = (loc.y() - h / 2.0) / (h / 2.0)
            if -3.5 <= nx <= 3.5 and -3.5 <= ny <= 3.5:
                cursor_x = max(-1.0, min(1.0, nx))
                cursor_y = max(-1.0, min(1.0, ny))
                cursor_active = True
            else:
                cursor_active = False
        except Exception:
            pass

        if self._task_animator is not None:
            self._task_animator.step(dt)
            if self._task_animator.alpha > 0.05 and self._avatar is not None:
                gdx, gdy, gshutter = self._task_animator.get_eye_offsets()
                if hasattr(self._avatar, "glance") and (abs(gdx) > 0.01 or abs(gdy) > 0.01):
                    self._avatar.glance(gdx, gdy, hold=0.12)
                if hasattr(self._avatar, "_tgt_shutter") and gshutter < 0.85:
                    self._avatar._tgt_shutter = gshutter

        if self._avatar is not None and self.hud_style == "face":
            # Sync Disco Dance animation beat smoothly to NIMO's active mini music player when playing!
            music_beat = 0.0
            try:
                win = self.window()
                mp_panel = getattr(win, "_media_panel", None)
                mp = getattr(mp_panel, "_music_player", None) if mp_panel is not None else None
                if mp is not None and mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                    pos_s = float(mp.position()) / 1000.0
                    # Tempo-locked energetic dual-harmonic beat pulse synced to live music playback position!
                    music_beat = 0.5 + 0.35 * math.sin(pos_s * 12.9) + 0.15 * math.sin(pos_s * 25.8)
            except Exception:
                music_beat = 0.0
            self._avatar.step(dt, amp, speaking=self.speaking,
                              muted=self.muted, state=self.state,
                              v_open=v_open or 0.0, v_wide=v_wide or 0.0,
                              v_level=v_level or 0.0, v_seq=v_seq,
                              v_hop=(sched[2] if sched is not None else 0.02),
                              cursor_x=cursor_x, cursor_y=cursor_y,
                              cursor_active=cursor_active,
                              music_beat=music_beat)
        else:
            # Fallback core: slow "breathing" base target, lifted by the level.
            if now - self._last_t > (0.12 if self.speaking else 0.5):
                if self.speaking:
                    self._base_scale = 1.03
                    self._base_halo  = 122.0
                elif self.muted:
                    self._base_scale = random.uniform(0.998, 1.002)
                    self._base_halo  = random.uniform(15, 28)
                else:
                    self._base_scale = random.uniform(1.001, 1.008)
                    self._base_halo  = random.uniform(48, 68)
                self._last_t = now

            if self.muted:
                self._tgt_scale, self._tgt_halo = self._base_scale, self._base_halo
            elif self.speaking:
                self._tgt_scale = self._base_scale + amp * 0.13
                self._tgt_halo  = self._base_halo  + amp * 95.0
            else:
                self._tgt_scale = self._base_scale + amp * 0.06
                self._tgt_halo  = self._base_halo  + amp * 75.0

            sp = 0.38 if self.speaking else (0.30 if amp > 0.02 else 0.15)
            self._scale += (self._tgt_scale - self._scale) * sp
            self._halo  += (self._tgt_halo  - self._halo)  * sp

        self._blink_tick += 1
        if self._blink_tick >= 38:
            self._blink = not self._blink
            self._blink_tick = 0
            _blinked = True
        else:
            _blinked = False

        self._sync_gl_stage_visibility()
        if self._gl_win is not None and self._use_direct_gl():
            # Direct native-swapchain 60 FPS QOpenGLWindow mode:
            # - Awake/Speaking/Listening self-chains via VSync swapInterval(1) -> locked 60 FPS, 0 drops!
            # - Watchdog kick restarts chain after window restore/resize if idle >45 ms.
            # - Sleeping ticks at calm 30 Hz to keep laptop cool while staying silky smooth.
            self._paint_tick = (self._paint_tick + 1) % 60
            if self.on_amp_tick is not None and (self._paint_tick % 2 == 0 or self.speaking or amp > 0.03):
                try:
                    self.on_amp_tick(float(self._tick), float(self._amp_disp))
                except Exception:
                    pass
            now_pc = time.perf_counter()
            if self._should_chain_60fps():
                if (now_pc - self._last_gl_paint_t) > 0.045:
                    self._gl_win.update()
            elif _blinked or (self._paint_tick % 2 == 0):
                self._gl_win.update()
        elif self._use_direct_gl():
            self._paint_tick = (self._paint_tick + 1) % 60
            _is_active = bool(
                self.speaking
                or amp > 0.03
                or self.state in ("THINKING", "PROCESSING")
                or self.gesture_active
                or (self._task_animator is not None and self._task_animator.alpha > 0.02)
            )
            _is_sleep = (self.state == "SLEEPING" and not _is_active)
            _gl_stride = 2 if _is_sleep else 1
            if _blinked or (self._paint_tick % _gl_stride == 0):
                self._gl_stage.update()
            if self._hud_overlay is not None:
                has_full_ov = bool(
                    self.gesture_active
                    or (
                        not getattr(self._avatar, "FULL_STAGE", False)
                        and self._task_animator is not None
                        and self._task_animator.alpha > 0.02
                    )
                )
                ov_due = (
                    _blinked
                    or (self._paint_tick % (2 if _is_active else 4) == 0)
                )
                if ov_due:
                    if self.on_amp_tick is not None:
                        try:
                            self.on_amp_tick(float(self._tick), float(self._amp_disp))
                        except Exception:
                            pass
                    if has_full_ov:
                        self._hud_overlay.update()
                    else:
                        oh = self._hud_overlay.height()
                        y0 = max(0, int(oh * 0.64))
                        self._hud_overlay.update(0, y0, self._hud_overlay.width(), oh - y0)
        else:
            # Non-GL fallback: full 60 Hz when active, 30 Hz when idle
            self._paint_tick = (self._paint_tick + 1) % 2
            active = (self.speaking or amp > 0.02
                      or self.state in ("THINKING", "PROCESSING")
                      or bool(cursor_active))
            if _blinked or active or self._paint_tick == 0:
                self.update()

    def _on_screen(self) -> bool:
        """True only when this canvas can actually be seen by the user."""
        try:
            if not self.isVisible():
                return False
            win = self.window()
            return not (win.isMinimized() or win.isHidden())
        except Exception:
            return True      # never let a visibility check stop the HUD drawing

    # ── reactor core ─────────────────────────────────────────────────────────
    # The centrepiece for anyone who did not want a face looking back at them.
    # Built from the same budget as the head — software QPainter, no GPU — and
    # from the same principle: everything on it means something. The rings turn
    # at a rate the state sets, the spectrum ring is the real audio level, and
    # the core brightens with the voice. Nothing here is decoration that moves
    # for its own sake, which is what made the old glowing orb feel dead.

    def _core_colours(self):
        if self.muted:
            return qcol(C.MUTED_C), qcol(C.MUTED_C)
        if self.speaking:
            return qcol(C.PRI), qcol(C.ACC)
        if self.state in ("THINKING", "PROCESSING"):
            return qcol(C.PRI), qcol(C.ACC2)
        if self.state == "LISTENING":
            return qcol(C.PRI), qcol(C.GREEN)
        return qcol(C.PRI), qcol(C.PRI_DIM)

    def _paint_core(self, p: QPainter, cx: float, cy: float, r: float,
                    W: float = 0.0, H: float = 0.0):
        """Draw the reactor at (cx, cy) with outer radius r, using the whole
        canvas (W x H) for the marks that frame it."""
        main, acc = self._core_colours()
        bg = qcol(C.BG)
        amp = self._amp_disp
        t = self._core_phase
        live = (self.speaking or amp > 0.04) and not self.muted

        def blend(col: QColor, a: float) -> QColor:
            """Pre-mix onto the background instead of asking Qt to composite.
            The raster engine's opaque path is several times faster than its
            translucent one, and everything here is a line or an arc."""
            k = max(0.0, min(1.0, a))
            return QColor(int(bg.red()   + (col.red()   - bg.red())   * k),
                          int(bg.green() + (col.green() - bg.green()) * k),
                          int(bg.blue()  + (col.blue()  - bg.blue())  * k))

        p.setBrush(Qt.BrushStyle.NoBrush)

        # 1. The atmosphere. One radial gradient doing what a stack of discs did
        #    badly: a wide, soft body of light that gives the thing presence
        #    before any detail is read. This single element decides whether the
        #    HUD looks vast or looks small, so it is drawn first and drawn big.
        # Concentrated rather than spread: a gradient reaching the outer rim
        # washes the whole disc a flat dim blue and reads as fog. Ending it at
        # two thirds leaves it a body of light with somewhere to fall off to,
        # which is what makes it look lit rather than tinted.
        lift = 1.0 + 0.55 * amp + (0.18 if self.speaking else 0.0)
        p.setPen(Qt.PenStyle.NoPen)
        for gr, a0, a1 in ((r * 0.70, 0.30, 0.0), (r * 0.34, 0.34, 0.0)):
            g = QRadialGradient(cx, cy, gr)
            g.setColorAt(0.00, blend(main, min(0.95, a0 * lift)))
            g.setColorAt(0.45, blend(main, min(0.95, a0 * lift * 0.52)))
            g.setColorAt(0.78, blend(main, min(0.95, a0 * lift * 0.18)))
            g.setColorAt(1.00, blend(main, a1))
            p.setBrush(QBrush(g))
            p.drawEllipse(QRectF(cx - gr, cy - gr, gr * 2, gr * 2))
        p.setBrush(Qt.BrushStyle.NoBrush)

        # 2. Frame marks at the corners of the whole canvas, not of the circle.
        #    They are what set the scale: the eye reads the reactor as filling
        #    the room rather than sitting in the middle of it.
        if W > 40 and H > 40:
            m, arm = min(W, H) * 0.035, min(W, H) * 0.055
            p.setPen(QPen(blend(main, 0.45), 1.4))
            for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                x = cx + sx * (W / 2 - m)
                y = cy + sy * (H / 2 - m)
                p.drawLine(QLineF(x, y, x - sx * arm, y))
                p.drawLine(QLineF(x, y, x, y - sy * arm))

        # 3. Crosshair across the full canvas, broken around the core so it
        #    frames the reactor rather than crossing it.
        p.setPen(QPen(blend(main, 0.16), 1))
        gap = r * 0.62
        if W > 40:
            p.drawLine(QLineF(cx - W / 2, cy, cx - gap, cy))
            p.drawLine(QLineF(cx + gap, cy, cx + W / 2, cy))
        if H > 40:
            p.drawLine(QLineF(cx, cy - H / 2, cx, cy - gap))
            p.drawLine(QLineF(cx, cy + gap, cx, cy + H / 2))

        # 4. Two thin outer circles. Sparse on purpose — a dense ring reads as a
        #    grey band at this size, and restraint is what made the original
        #    look expensive.
        for rr, a in ((1.00, 0.34), (0.93, 0.16)):
            rad = r * rr
            p.setPen(QPen(blend(main, a), 1))
            p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2, rad * 2))

        # 5. Long, sparse graduations: 24 majors reaching well in from the rim,
        #    with shorter minors between them.
        major, minor = [], []
        for i in range(72):
            a = math.radians(i * 5.0)
            ca, sa = math.cos(a), math.sin(a)
            if i % 3 == 0:
                major.append(QLineF(cx + ca * r * 0.885, cy + sa * r * 0.885,
                                    cx + ca * r * 0.985, cy + sa * r * 0.985))
            else:
                minor.append(QLineF(cx + ca * r * 0.945, cy + sa * r * 0.945,
                                    cx + ca * r * 0.985, cy + sa * r * 0.985))
        p.setPen(QPen(blend(main, 0.42), 1.3))
        p.drawLines(major)
        p.setPen(QPen(blend(main, 0.18), 1))
        p.drawLines(minor)

        # 6. Sweeping arcs. Long spans, not dashes — the original's grandeur
        #    came from a few big strokes. Speed is the state: idle drifts,
        #    thinking hurries, speaking runs.
        rate = 1.0 + (1.9 if self.state in ("THINKING", "PROCESSING") else 0.0) \
                   + (1.2 if self.speaking else 0.0)
        for k, (rr, span, count, dirn, col, a, wid) in enumerate((
                (0.955, 118, 2, +1, acc,  0.75, 2.0),
                (0.845, 82,  3, -1, main, 0.38, 1.3),
                (0.760, 150, 1, +1, acc,  0.45, 1.6),
                (0.660, 64,  4, -1, main, 0.26, 1.1),
                (0.545, 128, 2, +1, main, 0.30, 1.2))):
            rad = r * rr
            p.setPen(QPen(blend(col, a), wid))
            box = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)
            base = (t * rate * (9 + k * 6) * dirn) % 360.0
            for sgm in range(count):
                p.drawArc(box, int((base + sgm * (360.0 / count)) * 16),
                          int(span * 16))

        # 7. The voice, as a ring of graduations that grow with it. Kept out at
        #    a wide radius so it never crowds the middle.
        n = 60
        ring = r * 0.415
        spikes = []
        for i in range(n):
            a = math.radians(i * (360.0 / n))
            ca, sa = math.cos(a), math.sin(a)
            wob = 0.5 + 0.5 * math.sin(t * 2.3 + i * 0.42)
            idle = 0.018 + 0.012 * math.sin(t * 1.2 + i * 0.7)
            h = r * (idle + (amp * 0.20 * wob if live else 0.0))
            spikes.append(QLineF(cx + ca * ring, cy + sa * ring,
                                 cx + ca * (ring + h), cy + sa * (ring + h)))
        p.setPen(QPen(blend(acc if live else main, 0.25 + 0.5 * amp), 1.6))
        p.drawLines(spikes)

        # 8. The inner ring the name sits in.
        inner = r * 0.355
        p.setPen(QPen(blend(acc, 0.30 + 0.45 * amp), 1.5))
        p.drawEllipse(QRectF(cx - inner, cy - inner, inner * 2, inner * 2))

        # 9. The name, sized from the string rather than from the radius alone:
        #    "NIMO" and a short name like "MAX" are very
        #    different widths, and a fixed fraction of r spills one of them past
        #    the ring it is supposed to sit inside.
        name = self._assistant_name or ""
        if name:
            space = max(1.0, r * 0.018)
            fsz = max(8, int(min(r * 0.105,
                                 (inner * 1.75) / max(1, len(name)) * 1.6 - space)))
            f = QFont("Courier New", fsz, QFont.Weight.Bold)
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, space)
            p.setFont(f)
            p.setPen(QPen(blend(qcol(C.WHITE), 0.6 + 0.4 * min(1.0, amp * 2)), 1))
            p.drawText(QRectF(cx - r, cy - fsz, r * 2, fsz * 2),
                       Qt.AlignmentFlag.AlignCenter, name)

    def _make_cosmic_backdrop(self, W: int, H: int) -> QPixmap:
        """Cached high-intensity RGB nebula backdrop matching the reference lighting."""
        pm = QPixmap(max(1, W), max(1, H))
        pm.fill(QColor(3, 4, 10))
        pp = QPainter(pm)
        pp.setRenderHint(QPainter.RenderHint.Antialiasing)

        cx, cy = W * 0.5, H * 0.44
        fw = min(W, H)

        # Intense RGB cosmic blooms: electric blue, bright purple, neon magenta, laser red, cyan floor
        blooms = [
            (cx, cy, fw * 0.78, QColor(0, 107, 255, 118)),
            (W * 0.14, H * 0.40, fw * 0.56, QColor(139, 0, 255, 148)),
            (W * 0.21, H * 0.44, fw * 0.34, QColor(255, 0, 212, 132)),
            (W * 0.86, H * 0.32, fw * 0.52, QColor(0, 107, 255, 128)),
            (W * 0.80, H * 0.70, fw * 0.46, QColor(139, 0, 255, 122)),
            (cx, H * 0.78, fw * 0.52, QColor(0, 229, 255, 115)),
            (cx, cy - fw * 0.03, fw * 0.42, QColor(255, 23, 68, 86)),
            # Bottom magenta/purple platform spill
            (cx * 0.68, H * 0.76, fw * 0.32, QColor(255, 0, 212, 82)),
            (cx * 1.32, H * 0.76, fw * 0.32, QColor(0, 229, 255, 86)),
        ]
        pp.setPen(Qt.PenStyle.NoPen)
        for bx, by, br, col in blooms:
            g = QRadialGradient(bx, by, max(10.0, br))
            g.setColorAt(0.0, col)
            g.setColorAt(0.45, QColor(col.red(), col.green(), col.blue(), int(col.alpha() * 0.45)))
            g.setColorAt(1.0, QColor(0, 0, 0, 0))
            pp.setBrush(QBrush(g))
            pp.drawEllipse(QRectF(bx - br, by - br, br * 2, br * 2))

        # Subtle cosmic light streaks / star dust
        rng = random.Random(42)
        for _ in range(90):
            sx = rng.uniform(0.0, W)
            sy = rng.uniform(0.0, H)
            sr = rng.uniform(0.6, 1.9)
            sc = QColor(rng.choice(["#00E5FF", "#FF00D4", "#8B00FF", "#006BFF", "#FFFFFF"]))
            sc.setAlpha(rng.randint(55, 185))
            pp.setBrush(QBrush(sc))
            pp.drawEllipse(QPointF(sx, sy), sr, sr)

        # Blazing magenta/pink starburst flare at 9 o'clock ring rim (matches reference!)
        fx, fy = cx - fw * 0.35, cy - fw * 0.01
        gf = QRadialGradient(fx, fy, fw * 0.14)
        gf.setColorAt(0.0, QColor(255, 255, 255, 225))
        gf.setColorAt(0.22, QColor(255, 0, 212, 185))
        gf.setColorAt(0.55, QColor(139, 0, 255, 88))
        gf.setColorAt(1.0, QColor(0, 0, 0, 0))
        pp.setBrush(QBrush(gf))
        pp.drawEllipse(QRectF(fx - fw * 0.14, fy - fw * 0.14, fw * 0.28, fw * 0.28))

        # Subtle crisp grid dots
        step = 32
        pp.setPen(QColor(0, 229, 255, 26))
        for gx in range(step // 2, W, step):
            for gy in range(step // 2, H, step):
                pp.drawPoint(gx, gy)

        # Glowing Avengers-style "A" emblem upper-left of ring (matches reference!)
        a_sz = max(46.0, fw * 0.16)
        ax, ay = cx - fw * 0.40, cy - fw * 0.23
        self._draw_avengers_a(pp, ax, ay, a_sz, QColor(0, 175, 255, 185), QColor(180, 50, 255, 165))

        pp.end()
        return pm

    @staticmethod
    def _draw_avengers_a(p: QPainter, cx: float, cy: float, size: float,
                         col_main: QColor, col_glow: QColor) -> None:
        """Vector Avengers-inspired futuristic 'A' monogram with circular arc."""
        p.save()
        p.translate(cx, cy)
        r = size * 0.44
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(col_glow, max(2.2, size * 0.055)))
        p.drawArc(QRectF(-r, -r, r * 2, r * 2), 35 * 16, 265 * 16)
        p.setPen(QPen(col_main, max(1.2, size * 0.025)))
        p.drawArc(QRectF(-r, -r, r * 2, r * 2), 35 * 16, 265 * 16)

        path = QPainterPath()
        path.moveTo(-size * 0.26, size * 0.38)
        path.lineTo(size * 0.05, -size * 0.44)
        path.lineTo(size * 0.22, -size * 0.44)
        path.lineTo(size * 0.22, size * 0.34)
        path.lineTo(size * 0.08, size * 0.34)
        path.lineTo(size * 0.08, -size * 0.15)
        path.lineTo(-size * 0.12, size * 0.38)
        path.closeSubpath()

        p.setBrush(QBrush(QColor(col_main.red(), col_main.green(), col_main.blue(), int(col_main.alpha() * 0.35))))
        p.setPen(QPen(col_main, max(1.4, size * 0.032)))
        p.drawPath(path)

        # Crossbar arrow
        p.setPen(QPen(col_glow, max(1.8, size * 0.045)))
        p.drawLine(QLineF(-size * 0.06, size * 0.10, size * 0.28, size * 0.10))
        p.restore()

    def _paint_holo_environment(self, p: QPainter, cx: float, cy: float, r: float,
                                W: float, H: float, amp: float) -> None:
        """Render Iron Man / NIMO concentric neon rings, energy platform & floating particles
        behind the live animated character (never interferes with lip-sync/avatar)."""
        t = self._tick * 0.016
        live = (self.speaking or amp > 0.03) and not self.muted

        # 1. Floating cosmic energy particles
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        for px0, py0, rad, spd, phase, hex_c in self._particles:
            py = (py0 - t * spd * 14.0) % 1.0
            px = px0 + 0.012 * math.sin(t * 0.8 + phase)
            twinkle = 0.45 + 0.55 * math.sin(t * 2.4 + phase)
            col = QColor(hex_c)
            col.setAlpha(int((55 + 95 * amp) * twinkle if not self.muted else 24 * twinkle))
            p.setBrush(QBrush(col))
            p.drawEllipse(QPointF(px * W, py * H), rad, rad)
        p.restore()

        # 2. Concentric HIGH-INTENSITY RGB holographic rings (multi-pass neon bloom!)
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        ring_speed = 1.0 + (0.9 if self.speaking else 0.0) + (1.1 if self.state in ("THINKING", "PROCESSING") else 0.0)

        def _glow_arc(rect: QRectF, start_deg: float, span_deg: float, col: QColor, core_w: float):
            for mult, alpha in ((3.4, 52), (2.0, 118), (1.0, 245)):
                c = QColor(col.red(), col.green(), col.blue(), int(_clamp(alpha + 35 * amp, 20, 255)))
                p.setPen(QPen(c, core_w * mult))
                p.drawArc(rect, int(start_deg * 16), int(span_deg * 16))
            p.setPen(QPen(QColor(255, 255, 255, int(_clamp(140 + 70 * amp, 90, 240))), max(0.8, core_w * 0.36)))
            p.drawArc(rect, int(start_deg * 16), int(span_deg * 16))

        # Outer Bright Purple aura ring
        r_ext = r * 1.28
        p.setPen(QPen(QColor(139, 0, 255, int(_clamp(65 + 45 * amp, 30, 180))), 6.0))
        p.drawEllipse(QRectF(cx - r_ext, cy - r_ext, r_ext * 2, r_ext * 2))
        p.setPen(QPen(QColor(139, 0, 255, int(_clamp(190 + 50 * amp, 80, 255))), 2.0))
        p.drawEllipse(QRectF(cx - r_ext, cy - r_ext, r_ext * 2, r_ext * 2))

        # Thick Electric Blue & Neon Cyan segmented arc ring
        r_blue = r * 1.19
        b_rect = QRectF(cx - r_blue, cy - r_blue, r_blue * 2, r_blue * 2)
        base1 = (t * 14.0 * ring_speed) % 360.0
        for ang, span in ((15, 95), (145, 72), (245, 82)):
            _glow_arc(b_rect, base1 + ang, span, QColor("#00E5FF"), 2.8)

        # Neon cyan tick ring
        r_tick = r * 1.13
        ticks = []
        for i in range(60):
            a = math.radians(i * 6.0 + (t * 4.0 * ring_speed))
            ca, sa = math.cos(a), math.sin(a)
            ln = 10.0 if i % 5 == 0 else 4.5
            ticks.append(QLineF(cx + ca * (r_tick - ln), cy + sa * (r_tick - ln),
                                cx + ca * r_tick, cy + sa * r_tick))
        p.setPen(QPen(QColor(0, 229, 255, int(_clamp(155 + 75 * amp, 70, 255))), 1.5))
        p.drawLines(ticks)

        # Counter-rotating Neon Magenta & Bright Purple arc ring
        r_mag = r * 1.07
        m_rect = QRectF(cx - r_mag, cy - r_mag, r_mag * 2, r_mag * 2)
        base2 = (-t * 20.0 * ring_speed) % 360.0
        for ang, span in ((40, 74), (185, 86), (300, 48)):
            _glow_arc(m_rect, base2 + ang, span, QColor("#FF00D4"), 2.4)

        # Inner Laser Red glowing ring framing live NIMO's glowing eyes & furnace
        r_red = r * 0.99
        red_rect = QRectF(cx - r_red, cy - r_red, r_red * 2, r_red * 2)
        red_c = QColor("#FF1744") if not self.muted else QColor("#8E3B59")
        for ang, span in ((75, 118), (218, 108)):
            _glow_arc(red_rect, t * 9.0 + ang, span, red_c, 2.5)
        p.restore()

        # 3. Blazing Holographic Energy Platform directly beneath NIMO
        plat_y = cy + r * 0.89
        p.save()
        for scale_x, scale_y, col, lw in (
            (1.36, 0.22, QColor("#006BFF"), 2.2),
            (1.14, 0.18, QColor("#00E5FF"), 2.6),
            (0.88, 0.14, QColor("#8B00FF"), 2.2),
            (0.60, 0.095, QColor("#FF00D4"), 2.0),
        ):
            rx, ry = r * scale_x, r * scale_y
            er = QRectF(cx - rx, plat_y - ry, rx * 2, ry * 2)
            p.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 26)))
            p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 75), lw * 3.0))
            p.drawEllipse(er)
            p.setPen(QPen(col, lw))
            p.drawEllipse(er)

        # Blazing warm Orange / Gold / White energy core flare on platform center
        g_flare = QRadialGradient(cx, plat_y, r * 0.48)
        a_f = int(_clamp(175 + 70 * amp + (25 if live else 0), 90, 255))
        g_flare.setColorAt(0.0, QColor(255, 255, 235, a_f))
        g_flare.setColorAt(0.22, QColor(255, 122, 0, int(a_f * 0.85)))
        g_flare.setColorAt(0.55, QColor(255, 0, 212, int(a_f * 0.45)))
        g_flare.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g_flare))
        p.drawEllipse(QRectF(cx - r * 0.48, plat_y - r * 0.26, r * 0.96, r * 0.52))

        # Bright central vertical laser beam
        g_beam = QLinearGradient(cx, plat_y - r * 0.58, cx, plat_y + r * 0.05)
        g_beam.setColorAt(0.0, QColor(0, 229, 255, 0))
        g_beam.setColorAt(0.55, QColor(255, 122, 0, int(_clamp(130 + 90 * amp, 90, 240))))
        g_beam.setColorAt(1.0, QColor(255, 255, 235, int(_clamp(210 + 45 * amp, 160, 255))))
        p.setBrush(QBrush(g_beam))
        p.drawRect(QRectF(cx - 2.6, plat_y - r * 0.58, 5.2, r * 0.63))
        p.restore()

    def paintEvent(self, _):
        # When native 60 FPS QOpenGLWidget stage is active, only paint the thin 4px dark frame border;
        # the 3D Kawaii Companion paints in _gl_stage.paintGL() and HUD overlays in _hud_overlay!
        if self._use_direct_gl():
            p = QPainter(self)
            if p.isActive():
                p.fillRect(self.rect(), QColor(5, 8, 23))
                p.end()
            return
        t0 = time.perf_counter()
        p = QPainter(self)
        if not p.isActive():      # device not ready (e.g. 0-size during layout) — skip cleanly
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        W, H = self.width(), self.height()
        cx, cy = W / 2, H / 2
        fw = min(W, H)

        # Cached cosmic midnight-navy / purple / cyan nebula backdrop
        _bkey = (W, H)
        if self._backdrop_cache is None or self._backdrop_key != _bkey:
            self._backdrop_cache = self._make_cosmic_backdrop(W, H)
            self._backdrop_key = _bkey
        p.drawPixmap(0, 0, self._backdrop_cache)

        _sy_status = min(H - 60.0, cy + fw * 0.415)
        _band_t = 6.0
        _band_h = max(90.0, _sy_status - 14.0 - _band_t)
        # Larger, more dominant live NIMO character preserving exact aspect ratio & lip-sync!
        _r_head = min(fw * 0.405, _band_h / ((self._avatar.SPAN if self._avatar is not None else 1.35) + 0.04))
        _head_cy = _band_t + (_band_h - (self._avatar.SPAN if self._avatar is not None else 1.35) * _r_head) / 2.0 + _r_head * 0.94

        # ── LIVE 3D KAWAII COMPANION / AVATAR STAGE ─────────────────────────
        if self._avatar is not None and self.hud_style == "face" and getattr(self._avatar, "FULL_STAGE", False):
            # Full galaxy stage edge-to-edge without any margin crop or dark border
            self._avatar.paint_stage(p, QRectF(0.0, 0.0, max(32.0, float(W)), max(32.0, float(H))))
        else:
            # Legacy holographic rings & NIMO/Holo avatar fallback
            self._paint_holo_environment(p, cx, _head_cy - _r_head * 0.04, _r_head, W, H, self._amp_disp)
            if self._avatar is not None and self.hud_style == "face":
                if self.muted:
                    _main = _acc = qcol(C.MUTED_C)
                else:
                    _main = qcol(C.PRI)
                    if self.speaking:
                        _acc = qcol(C.RED)
                    elif self.state in ("THINKING", "PROCESSING"):
                        _acc = qcol(C.ACC2)
                    elif self.state == "LISTENING":
                        _acc = qcol(C.GREEN)
                    else:
                        _acc = qcol(C.MAGENTA)
                self._avatar.paint(p, cx, _head_cy, _r_head, _main, _acc, QColor(0, 0, 0, 0))
            else:
                _r = min(W * 0.44, _band_h / 2.0)
                self._paint_core(p, cx, _band_t + _band_h / 2.0, _r, W, _band_h)

        self._paint_overlays(p, W, H)
        p.end()   # end deterministically so the backing store never flushes an active painter
        self._record_frame_metric(t0, time.perf_counter())

    def _paint_overlays(self, p: QPainter, W: int, H: int) -> None:
        """Draw IMAGE 2's clean status pill ('● Listening') & RGB audio visualizer directly underneath
        the Kawaii character and cleanly above the floating bottom glass chat input bar."""
        cx, cy = W / 2.0, H / 2.0
        fw = min(W, H)
        # Position cleanly underneath the character's bottom glow & above the bottom 64px glass chat bar!
        _sy_status = max(120.0, H - 178.0)
        _band_t = 6.0
        _band_h = max(90.0, _sy_status - 14.0 - _band_t)
        _r_head = min(fw * 0.405, _band_h / ((self._avatar.SPAN if self._avatar is not None else 1.35) + 0.04))
        _head_cy = _band_t + (_band_h - (self._avatar.SPAN if self._avatar is not None else 1.35) * _r_head) / 2.0 + _r_head * 0.94
        _r = min(W * 0.44, _band_h / 2.0)

        # Keep Kawaii 3D companion face 100% clean & unobstructed
        if self._task_animator is not None and not getattr(self._avatar, "FULL_STAGE", False):
            try:
                _anim_cy = _head_cy if (self._avatar is not None and self.hud_style == "face") else (_band_t + _band_h / 2.0)
                _anim_r  = _r_head  if (self._avatar is not None and self.hud_style == "face") else _r
                self._task_animator.paint(p, cx, _anim_cy, _anim_r, W, H)
            except Exception:
                pass

        # Minimalist IMAGE 2 status label directly underneath character ('●  Listening')
        sy = _sy_status
        st_up = (self.state or "LISTENING").upper()
        if self._task_animator is not None and self._task_animator.active_task and self._task_animator.alpha > 0.05:
            lbl_txt = str(self._task_animator.label or "Working").title()
            dot_col = QColor("#E879F9") if self._blink else QColor("#38BDF8")
            txt_col = QColor("#E0F2FE")
        elif self.muted:
            lbl_txt = "Muted"
            dot_col = QColor("#94A3B8")
            txt_col = QColor("#CBD5E1")
        elif st_up == "OFFLINE":
            lbl_txt = "Offline"
            dot_col = QColor("#94A3B8")
            txt_col = QColor("#CBD5E1")
        elif st_up == "CONNECTING":
            lbl_txt = "Connecting"
            dot_col = QColor("#A78BFA")
            txt_col = QColor("#EDE9FE")
        elif st_up == "DISCONNECTING":
            lbl_txt = "Disconnecting"
            dot_col = QColor("#F59E0B")
            txt_col = QColor("#FDE68A")
        elif st_up == "ERROR":
            lbl_txt = "Error"
            dot_col = QColor("#FB7185")
            txt_col = QColor("#FECDD3")
        elif self.speaking or st_up == "SPEAKING":
            lbl_txt = "Speaking"
            dot_col = QColor("#F472B6")
            txt_col = QColor("#FCE7F3")
        elif st_up in ("THINKING", "PROCESSING"):
            lbl_txt = "Thinking"
            dot_col = QColor("#C084FC")
            txt_col = QColor("#EDE9FE")
        elif st_up == "SLEEPING":
            lbl_txt = "Sleeping"
            dot_col = QColor("#A5B4FC")
            txt_col = QColor("#E0E7FF")
        elif st_up in ("LISTENING", "ONLINE"):
            lbl_txt = "Listening"
            dot_col = QColor("#22D3EE")
            txt_col = QColor("#38BDF8")
        else:
            lbl_txt = (self.state or "Listening").title()
            dot_col = QColor("#22D3EE")
            txt_col = QColor("#38BDF8")

        st_font = QFont("Segoe UI", 11, QFont.Weight.DemiBold)
        p.setFont(st_font)
        fm = p.fontMetrics()
        tw = float(fm.horizontalAdvance(lbl_txt))
        dot_r = 4.2
        gap = 8.0
        total_w = dot_r * 2.0 + gap + tw
        dx0 = cx - total_w * 0.5 + dot_r
        dy0 = sy + 12.0

        # Soft dark readability halo behind status text so '● Listening' stays crisp over floor glow
        p.setPen(Qt.PenStyle.NoPen)
        pill_bg = QRadialGradient(cx, dy0, total_w * 0.65)
        pill_bg.setColorAt(0.0, QColor(8, 12, 38, 145))
        pill_bg.setColorAt(0.7, QColor(8, 12, 38, 70))
        pill_bg.setColorAt(1.0, QColor(8, 12, 38, 0))
        p.setBrush(QBrush(pill_bg))
        p.drawRoundedRect(QRectF(cx - total_w * 0.68, sy - 2.0, total_w * 1.36, 28.0), 14.0, 14.0)

        # Glowing status dot
        g_dot = QRadialGradient(dx0, dy0, dot_r * 2.8)
        g_dot.setColorAt(0.0, QColor(dot_col.red(), dot_col.green(), dot_col.blue(), 195 if self._blink else 130))
        g_dot.setColorAt(1.0, QColor(dot_col.red(), dot_col.green(), dot_col.blue(), 0))
        p.setBrush(QBrush(g_dot))
        p.drawEllipse(QPointF(dx0, dy0), dot_r * 2.8, dot_r * 2.8)
        p.setBrush(QBrush(dot_col))
        p.drawEllipse(QPointF(dx0, dy0), dot_r, dot_r)

        p.setPen(QPen(txt_col, 1))
        p.drawText(QRectF(dx0 + dot_r + gap, sy, tw + 8.0, 24.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, lbl_txt)

        # IMAGE 2 symmetric neon audio visualizer directly beneath status label:
        # cyan edges -> electric blue -> vibrant purple -> hot magenta -> warm coral center
        wy_base = sy + 64.0
        N = 52
        step_x = 8.4
        bar_w = 5.2
        wx0 = cx - (N * step_x - (step_x - bar_w)) * 0.5
        amp = self._amp_disp
        mid = (N - 1) / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(N):
            dist = abs(i - mid) / max(1.0, mid)
            if self.muted or st_up in ("OFFLINE", "DISCONNECTING", "ERROR"):
                hgt = 3.0
                cl = QColor(148, 163, 184, 72)
            elif st_up == "CONNECTING":
                hgt = 4.0 + 3.0 * (0.5 + 0.5 * math.sin(self._tick * 0.14 + i * 0.35))
                cl = QColor(167, 139, 250, 145)
            else:
                # Smooth multi-peak symmetric contour matching IMAGE 2's rich luminous equalizer silhouette
                env = (1.0 - dist) ** 0.65
                lobe = 0.55 + 0.45 * math.cos(dist * math.pi * 4.2)
                shimmer = 0.52 + 0.48 * math.sin(self._tick * 0.24 + i * 0.58)
                idle = (4.5 + 17.5 * env * lobe) * (0.76 + 0.24 * math.sin(self._tick * 0.11 + i * 0.48))
                hgt = max(4.0, min(38.0, idle + amp * 30.0 * env * shimmer))
                if dist < 0.16:
                    cl = QColor("#FB7185" if not self.speaking else "#FF4D79")
                elif dist < 0.36:
                    cl = QColor("#EC4899")
                elif dist < 0.58:
                    cl = QColor("#A855F7")
                elif dist < 0.78:
                    cl = QColor("#3B82F6")
                else:
                    cl = QColor("#22D3EE")
                if amp <= 0.03 and not self.speaking:
                    cl.setAlpha(225)
            bx = wx0 + i * step_x
            # Subtle vertical glow halo
            p.setBrush(QBrush(QColor(cl.red(), cl.green(), cl.blue(), 82)))
            p.drawRoundedRect(QRectF(bx - 1.3, wy_base - hgt - 1.3, bar_w + 2.6, hgt + 2.6), 3.6, 3.6)
            # Crisp glowing bar pill
            p.setBrush(QBrush(cl))
            p.drawRoundedRect(QRectF(bx, wy_base - hgt, bar_w, hgt), 2.6, 2.6)

        if self.gesture_active:
            _g_txt = f"🖐  MINORITY // {self.gesture_label or 'ACTIVE'}"
            if self.gesture_detail:
                _g_txt += f"  ·  {self.gesture_detail}"
            _pill_w = min(W - 24, max(240, len(_g_txt) * 7 + 28))
            _pill_r = QRectF((W - _pill_w) / 2.0, 14.0, _pill_w, 26.0)
            p.setBrush(QBrush(QColor(12, 16, 44, 210)))
            p.setPen(QPen(QColor("#38BDF8"), 1.2))
            p.drawRoundedRect(_pill_r, 13, 13)
            p.setFont(_hfont("ui", 8, bold=True))
            p.drawText(_pill_r, Qt.AlignmentFlag.AlignCenter, _g_txt)


# ── Futuristic Chamfered Holographic Components ──────────────────────────────

def _chamfer_path(rect: QRectF, cut: float = 12.0) -> QPainterPath:
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    c = min(cut, w * 0.25, h * 0.25)
    path = QPainterPath()
    path.moveTo(x + c, y)
    path.lineTo(x + w - c, y)
    path.lineTo(x + w, y + c)
    path.lineTo(x + w, y + h - c)
    path.lineTo(x + w - c, y + h)
    path.lineTo(x + c, y + h)
    path.lineTo(x, y + h - c)
    path.lineTo(x, y + c)
    path.closeSubpath()
    return path


def _paint_rgb_neon_path(p: QPainter, path: QPainterPath, c1: str, c2: str, c3: str,
                         bounds: QRectF, core_w: float = 2.0) -> None:
    """True 4-pass RGB neon bloom along any chamfered QPainterPath."""
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    for lw, alpha in ((core_w * 5.2, 34), (core_w * 3.0, 78), (core_w * 1.65, 145), (core_w, 255)):
        g = QLinearGradient(bounds.left(), bounds.top(), bounds.right(), bounds.bottom())
        qc1 = QColor(c1); qc1.setAlpha(alpha)
        qc2 = QColor(c2); qc2.setAlpha(alpha)
        qc3 = QColor(c3); qc3.setAlpha(alpha)
        g.setColorAt(0.0, qc1)
        g.setColorAt(0.5, qc2)
        g.setColorAt(1.0, qc3)
        p.setPen(QPen(QBrush(g), lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
    p.setPen(QPen(QColor(255, 255, 255, 135), 0.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(path)
    p.restore()


class _HoloCardFrame(QFrame):
    """Chamfered dark-glass panel with neon gradient border and optional radar watermark."""

    def __init__(self, title: str, icon_kind: str = "pulse",
                 c_left: str = "#00e5ff", c_right: str = "#9b30ff",
                 chevrons: bool = True, watermark: bool = False,
                 cut: float = 12.0, parent=None):
        super().__init__(parent)
        self._title = title
        self._icon_kind = icon_kind
        self._c_left = c_left
        self._c_right = c_right
        self._chevrons = chevrons
        self._watermark = watermark
        self._cut = cut
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._body = QVBoxLayout(self)
        self._body.setContentsMargins(12, 34, 12, 10)
        self._body.setSpacing(6)

    def body_layout(self) -> QVBoxLayout:
        return self._body

    def _draw_header_icon(self, p: QPainter, x: float, y: float, sz: float) -> None:
        p.save()
        if self._icon_kind == "pulse":
            p.setPen(QPen(QColor("#ff2a55"), 2.0))
            pts = [
                QPointF(x, y + sz * 0.52),
                QPointF(x + sz * 0.22, y + sz * 0.52),
                QPointF(x + sz * 0.36, y + sz * 0.14),
                QPointF(x + sz * 0.52, y + sz * 0.88),
                QPointF(x + sz * 0.68, y + sz * 0.34),
                QPointF(x + sz * 0.80, y + sz * 0.52),
                QPointF(x + sz, y + sz * 0.52),
            ]
            p.drawPolyline(QPolygonF(pts))
        elif self._icon_kind == "log":
            p.setBrush(QBrush(QColor(0, 229, 255, 45)))
            p.setPen(QPen(QColor("#00f0ff"), 1.5))
            p.drawRoundedRect(QRectF(x + 2, y + 1, sz - 4, sz - 2), 2, 2)
            for ry in (0.32, 0.54, 0.74):
                p.drawLine(QLineF(x + 5, y + sz * ry, x + sz - 5, y + sz * ry))
        elif self._icon_kind == "upload":
            p.setBrush(QBrush(QColor(155, 48, 255, 50)))
            p.setPen(QPen(QColor("#38bdf8"), 1.6))
            p.drawRoundedRect(QRectF(x + 1, y + sz * 0.34, sz - 2, sz * 0.52), 5, 5)
            p.drawLine(QLineF(x + sz * 0.5, y + sz * 0.66, x + sz * 0.5, y + sz * 0.16))
            p.drawLine(QLineF(x + sz * 0.3, y + sz * 0.36, x + sz * 0.5, y + sz * 0.16))
            p.drawLine(QLineF(x + sz * 0.7, y + sz * 0.36, x + sz * 0.5, y + sz * 0.16))
        elif self._icon_kind == "keyboard":
            p.setBrush(QBrush(QColor(0, 210, 255, 45)))
            p.setPen(QPen(QColor("#00e5ff"), 1.4))
            p.drawRoundedRect(QRectF(x, y + sz * 0.18, sz, sz * 0.64), 2, 2)
            for kx in (0.2, 0.4, 0.6, 0.8):
                p.drawPoint(QPointF(x + sz * kx, y + sz * 0.42))
            p.drawLine(QLineF(x + sz * 0.25, y + sz * 0.66, x + sz * 0.75, y + sz * 0.66))
        p.restore()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        outer = QRectF(1.5, 1.5, W - 3.0, H - 3.0)
        path = _chamfer_path(outer, self._cut)

        # Rich luminous dark-glass fill
        g_bg = QLinearGradient(0, 0, W, H)
        g_bg.setColorAt(0.0, QColor(8, 18, 56, 238))
        g_bg.setColorAt(0.45, QColor(5, 8, 28, 232))
        g_bg.setColorAt(1.0, QColor(24, 6, 56, 238))
        p.setBrush(QBrush(g_bg))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)

        # Subtle circular radar watermark inside Activity Log
        if self._watermark:
            rcx, rcy = W * 0.5, H * 0.58
            rr = min(W, H) * 0.26
            p.setBrush(Qt.BrushStyle.NoBrush)
            for k, a in ((1.0, 52), (0.72, 42), (0.42, 60)):
                p.setPen(QPen(QColor(0, 229, 255, a), 1.6))
                p.drawEllipse(QRectF(rcx - rr * k, rcy - rr * k, rr * 2 * k, rr * 2 * k))

        # High-intensity 4-pass RGB neon border!
        _paint_rgb_neon_path(p, path, self._c_left, "#006BFF", self._c_right, outer, core_w=1.9)

        # Luminous header divider line
        g_div = QLinearGradient(12, 29, W - 12, 29)
        g_div.setColorAt(0.0, QColor(self._c_left))
        g_div.setColorAt(0.5, QColor("#006BFF"))
        g_div.setColorAt(1.0, QColor(self._c_right))
        p.setPen(QPen(QBrush(g_div), 1.5))
        p.drawLine(QLineF(12, 29, W - 12, 29))

        # Header icon + crisp title
        self._draw_header_icon(p, 12, 7, 17)
        p.setFont(_hfont("head", 10, bold=True, spacing=1.8))
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.drawText(QRectF(35, 4, W - 66, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)

        if self._chevrons:
            p.setFont(_hfont("head", 12, bold=True))
            p.setPen(QPen(QColor("#00E5FF"), 1))
            p.drawText(QRectF(W - 34, 3, 22, 24), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "»")

        p.end()


class _HoloStatusCard(QWidget):
    """Glowing chamfered status badge (AI CORE ONLINE, TACTICAL SECURED, PROTOCOL NIMO)."""

    def __init__(self, title: str, subtitle: str, color: str, icon_kind: str,
                 dots: bool = False, parent=None):
        super().__init__(parent)
        self._title = title
        self._subtitle = subtitle
        self._color = color
        self._icon_kind = icon_kind
        self._dots = dots
        self.setFixedHeight(44)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        rect = QRectF(1.5, 1.5, W - 3.0, H - 3.0)
        path = _chamfer_path(rect, 9.0)
        col = QColor(self._color)

        g_bg = QLinearGradient(0, 0, W, H)
        g_bg.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), 110))
        g_bg.setColorAt(0.55, QColor(8, 12, 34, 236))
        g_bg.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 86))
        p.setBrush(QBrush(g_bg))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)

        _paint_rgb_neon_path(p, path, self._color, col.lighter(125).name(), self._color, rect, core_w=1.8)

        # Left glowing icon pill
        ix, iy, sz = 16.0, H * 0.5, 18.0
        p.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 55)))
        p.setPen(QPen(col, 1.5))
        if self._icon_kind == "core":
            p.drawEllipse(QRectF(ix - 8, iy - 8, 16, 16))
            p.setBrush(QBrush(col))
            p.drawEllipse(QRectF(ix - 3, iy - 3, 6, 6))
        elif self._icon_kind == "shield":
            sp = QPainterPath()
            sp.moveTo(ix, iy - 9)
            sp.lineTo(ix + 8, iy - 5)
            sp.lineTo(ix + 7, iy + 3)
            sp.lineTo(ix, iy + 9)
            sp.lineTo(ix - 7, iy + 3)
            sp.lineTo(ix - 8, iy - 5)
            sp.closeSubpath()
            p.drawPath(sp)
        else:
            rp = QPainterPath()
            rp.moveTo(ix, iy - 9)
            rp.lineTo(ix + 6, iy + 2)
            rp.lineTo(ix + 2, iy + 2)
            rp.lineTo(ix + 2, iy + 9)
            rp.lineTo(ix - 2, iy + 9)
            rp.lineTo(ix - 2, iy + 2)
            rp.lineTo(ix - 6, iy + 2)
            rp.closeSubpath()
            p.drawPath(rp)

        # Title + Subtitle
        tx = 38.0
        tw = W - 46.0
        p.setFont(_hfont("head", 10, bold=True, spacing=1.6))
        p.setPen(QPen(QColor("#ffffff"), 1))
        p.drawText(QRectF(tx, 5, tw, 18), Qt.AlignmentFlag.AlignCenter, self._title)

        p.setFont(_hfont("mono", 8, bold=True, spacing=1.2))
        p.setPen(QPen(col.lighter(125), 1))
        p.drawText(QRectF(tx, 21, tw, 16), Qt.AlignmentFlag.AlignCenter, self._subtitle)

        if self._dots:
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(tx + 22, 29), 3.0, 3.0)
            p.drawEllipse(QPointF(W - 22, 29), 3.0, 3.0)
        p.end()


class _BrandLogoWidget(QWidget):
    """Glowing purple/cyan Avengers-inspired 'A' shield emblem for the top header."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(44, 44)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        HudCanvas._draw_avengers_a(p, 22, 22, 38, QColor("#00f0ff"), QColor("#c026d3"))
        p.end()


class _HeaderBannerWidget(QWidget):
    """Vibrant animated RGB angled holographic top header bar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(68)
        self._phase = 0.0
        self._left_widget = None
        self._right_widget = None
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._tick)
        self._tmr.start(250)  # Gentle 4 Hz RGB shimmer — avoids 1280x720 software backing-store stalls!

    def set_side_widgets(self, left_widget, right_widget):
        """Keep center tagline strictly inside the open gap between header controls."""
        self._left_widget = left_widget
        self._right_widget = right_widget

    def _tick(self):
        self._phase = (self._phase + 0.12) % (math.tau)
        win = self.window()
        if self.isVisible() and not (win is not None and (win.isMinimized() or win.isHidden())):
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        g = QLinearGradient(0, 0, W, H)
        g.setColorAt(0.0, QColor("#050817"))
        g.setColorAt(0.30, QColor("#0C0A33"))
        g.setColorAt(0.68, QColor("#18083A"))
        g.setColorAt(1.0, QColor("#040E2B"))
        p.fillRect(self.rect(), g)

        # Animated shifting RGB bottom line (Cyan -> Electric Blue -> Purple -> Magenta)
        s = 0.5 + 0.5 * math.sin(self._phase)
        gl = QLinearGradient(0, H - 2, W, H - 2)
        gl.setColorAt(0.0, QColor("#8B00FF"))
        gl.setColorAt(max(0.08, min(0.45, 0.20 + 0.14 * s)), QColor("#00E5FF"))
        gl.setColorAt(max(0.50, min(0.88, 0.62 + 0.14 * (1.0 - s))), QColor("#FF00D4"))
        gl.setColorAt(1.0, QColor("#006BFF"))
        p.setPen(QPen(QBrush(gl), 5.0))
        p.drawLine(QLineF(0, H - 2, W, H - 2))
        p.setPen(QPen(QBrush(gl), 2.0))
        p.drawLine(QLineF(0, H - 1, W, H - 1))

        # Compute guaranteed non-overlapping horizontal bounds between VOICE ON and Clock
        left_edge = 0.0
        right_edge = float(W)
        if self._left_widget is not None and self._left_widget.isVisible():
            left_edge = float(self._left_widget.geometry().right() + 1)
        if self._right_widget is not None and self._right_widget.isVisible():
            right_edge = float(self._right_widget.geometry().left())

        gap_pad = 18.0
        wing_w = 42.0
        avail = max(0.0, (right_edge - gap_pad) - (left_edge + gap_pad))
        if avail < 180.0:
            p.end()
            return

        # Center at true window center whenever it fits cleanly; otherwise center in open gap
        max_bw = min(450.0, avail - 24.0)
        bw = max(220.0, min(max_bw, W * 0.34))
        by = 10.0
        bh = 36.0
        center_x = W * 0.5
        if (center_x - bw * 0.5) < (left_edge + gap_pad) or (center_x + bw * 0.5) > (right_edge - gap_pad):
            center_x = (left_edge + right_edge) * 0.5
        bx = center_x - bw * 0.5

        poly = QPolygonF([
            QPointF(bx + 22, by),
            QPointF(bx + bw - 22, by),
            QPointF(bx + bw, by + bh),
            QPointF(bx, by + bh),
        ])
        path = QPainterPath()
        path.addPolygon(poly)
        path.closeSubpath()   # CRITICAL: closes the left slanted edge cleanly!

        gb = QLinearGradient(bx, by, bx + bw, by + bh)
        gb.setColorAt(0.0, QColor(8, 22, 68, 240))
        gb.setColorAt(0.5, QColor(34, 8, 72, 244))
        gb.setColorAt(1.0, QColor(8, 26, 76, 240))
        p.setBrush(QBrush(gb))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)

        _paint_rgb_neon_path(p, path, "#00E5FF", "#FF00D4", "#006BFF", QRectF(bx, by, bw, bh), core_w=2.0)

        # Glowing side accent bars — clipped safely inside gap so they never touch VOICE ON or Clock
        left_bar_end = bx - 10.0
        left_bar_start = max(left_edge + 12.0, left_bar_end - wing_w)
        right_bar_start = bx + bw + 10.0
        right_bar_end = min(right_edge - 12.0, right_bar_start + wing_w)
        for lx1, lx2, lc in (
            (left_bar_start, left_bar_end, "#00E5FF"),
            (right_bar_start, right_bar_end, "#FF00D4"),
        ):
            if lx2 - lx1 >= 12.0:
                p.setPen(QPen(QColor(lc).darker(120), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QLineF(lx1, by + bh * 0.5 + 8, lx2, by + bh * 0.5 + 8))
                p.setPen(QPen(QColor(lc), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QLineF(lx1, by + bh * 0.5 + 8, lx2, by + bh * 0.5 + 8))

        p.setFont(_hfont("ui", 11 if bw >= 340 else 9, bold=True, spacing=0.9))
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.drawText(QRectF(bx + 18, by, bw - 36, bh), Qt.AlignmentFlag.AlignCenter,
                   "Smarter   •   Faster   •   Always With You")
        p.end()


class _HoloWaveButton(QPushButton):
    """Glowing emerald/crimson chamfered microphone bar with animated side waveforms."""

    def __init__(self, text: str = "MICROPHONE ACTIVE", parent=None):
        super().__init__(text, parent)
        self._muted = False
        self._amp = 0.0
        self._phase = 0.0
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._tick)
        self._tmr.start(180)  # Smooth ~5.5 Hz mic bar shimmer without blocking 60 FPS GPU compositor

    def set_muted_state(self, muted: bool):
        self._muted = muted
        self.setText("MICROPHONE MUTED" if muted else "MICROPHONE ACTIVE")
        self.update()

    def set_level(self, amp: float):
        self._amp = max(0.0, min(1.0, float(amp)))

    def _tick(self):
        if self._muted:
            return  # Zero idle repaints when muted!
        self._phase += 0.55
        win = self.window()
        if self.isVisible() and not (win is not None and (win.isMinimized() or win.isHidden())):
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        rect = QRectF(1.5, 1.5, W - 3.0, H - 3.0)
        path = _chamfer_path(rect, 9.0)
        col = QColor("#8f3247" if self._muted else "#00ff88")
        bg_c = QColor(48, 8, 22, 240) if self._muted else QColor(6, 78, 42, 242)
        if self.underMouse():
            bg_c = bg_c.lighter(130)

        p.setBrush(QBrush(bg_c))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)
        _paint_rgb_neon_path(
            p, path,
            "#8E3B59" if self._muted else "#00FF88",
            "#FF1744" if self._muted else "#00E5FF",
            "#8E3B59" if self._muted else "#00FF88",
            rect, core_w=1.8,
        )

        # Mini animated waveforms on left and right
        p.setPen(QPen(col, 2.0))
        cy = H * 0.5
        for side in (-1, 1):
            for i in range(7):
                x = (14 + i * 5.0) if side == -1 else (W - 14 - i * 5.0)
                wob = abs(math.sin(self._phase + i * 0.85))
                env = 1.0 - abs(i - 3) / 4.0
                h = 2.5 if self._muted else (3.0 + (7.5 + 4.5 * self._amp) * wob * env)
                p.drawLine(QLineF(x, cy - h, x, cy + h))

        p.setFont(_hfont("head", 10, bold=True, spacing=1.4))
        p.setPen(QPen(QColor("#e9fff4" if not self._muted else "#ffd2dc"), 1))
        label = ("⊘  " if self._muted else "🎙  ") + self.text()
        p.drawText(QRectF(48, 0, W - 96, H), Qt.AlignmentFlag.AlignCenter, label)
        p.end()


class _HoloInterruptButton(QPushButton):
    """Prominent glowing red chamfered INTERRUPT [ESC] button."""

    def __init__(self, parent=None):
        super().__init__("INTERRUPT [ESC]", parent)
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()
        rect = QRectF(1.5, 1.5, W - 3.0, H - 3.0)
        path = _chamfer_path(rect, 9.0)

        g = QLinearGradient(0, 0, W, 0)
        if self.isDown():
            g.setColorAt(0.0, QColor(140, 12, 24, 245))
            g.setColorAt(0.5, QColor(190, 22, 34, 245))
            g.setColorAt(1.0, QColor(140, 12, 24, 245))
        elif self.underMouse():
            g.setColorAt(0.0, QColor(110, 10, 24, 238))
            g.setColorAt(0.5, QColor(156, 18, 30, 238))
            g.setColorAt(1.0, QColor(110, 10, 24, 238))
        else:
            g.setColorAt(0.0, QColor(115, 8, 28, 240))
            g.setColorAt(0.5, QColor(168, 18, 36, 240))
            g.setColorAt(1.0, QColor(115, 8, 28, 240))

        p.setBrush(QBrush(g))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)
        _paint_rgb_neon_path(p, path, "#FF1744", "#FF7A00", "#FF1744", rect, core_w=1.8)

        # Left/right glowing lines
        p.setPen(QPen(QColor(255, 100, 100, 160), 1.4))
        p.drawLine(QLineF(14, H * 0.5, 48, H * 0.5))
        p.drawLine(QLineF(W - 48, H * 0.5, W - 14, H * 0.5))

        p.setFont(_hfont("head", 10, bold=True, spacing=1.6))
        p.setPen(QPen(QColor("#ffffff"), 1))
        p.drawText(QRectF(0, 0, W, H), Qt.AlignmentFlag.AlignCenter, "✕   INTERRUPT [ESC]")
        p.end()


class _HoloFooterWidget(QWidget):
    """Premium metallic holographic nameplate with exact single-baseline 'Made with ♥ by Nithish'."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(48)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        p.fillRect(self.rect(), QColor("#03040A"))

        # Luminous RGB top hairline
        g_line = QLinearGradient(0, 1, W, 1)
        g_line.setColorAt(0.0, QColor("#006BFF"))
        g_line.setColorAt(0.32, QColor("#00E5FF"))
        g_line.setColorAt(0.5, QColor("#FF00D4"))
        g_line.setColorAt(0.68, QColor("#00E5FF"))
        g_line.setColorAt(1.0, QColor("#8B00FF"))
        p.setPen(QPen(QBrush(g_line), 3.0))
        p.drawLine(QLineF(0, 1.5, W, 1.5))
        p.setPen(QPen(QBrush(g_line), 1.2))
        p.drawLine(QLineF(0, 1.5, W, 1.5))

        # Centered glossy dark metallic chamfered nameplate with full vertical glow clearance
        bw = 344.0
        bx = (W - bw) * 0.5
        by = 7.0
        bh = 34.0
        poly = QPolygonF([
            QPointF(bx + 20, by),
            QPointF(bx + bw - 20, by),
            QPointF(bx + bw, by + bh),
            QPointF(bx, by + bh),
        ])
        plate = QPainterPath()
        plate.addPolygon(poly)
        plate.closeSubpath()   # CRITICAL: closes the left slanted edge cleanly!

        # Glossy metallic gradient with purple/magenta sheen
        gb = QLinearGradient(bx, by, bx, by + bh)
        gb.setColorAt(0.0, QColor(28, 34, 78, 250))
        gb.setColorAt(0.45, QColor(12, 10, 38, 250))
        gb.setColorAt(0.52, QColor(32, 10, 64, 250))
        gb.setColorAt(1.0, QColor(10, 18, 50, 250))
        p.setBrush(QBrush(gb))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(plate)

        # Multi-pass bright cyan / magenta outer glow border around ALL 4 sides
        _paint_rgb_neon_path(p, plate, "#00E5FF", "#FF00D4", "#00E5FF", QRectF(bx, by, bw, bh), core_w=2.0)

        # Subtle golden metallic top highlight inside plate
        p.setPen(QPen(QColor(255, 198, 60, 145), 1.1))
        p.drawLine(QLineF(bx + 28, by + 2.5, bx + bw - 28, by + 2.5))

        # Flanking glowing golden/amber chevrons (symmetric, aligned with slanted edges)
        for dx, s in ((-14, -1), (-30, -1), (bw + 14, 1), (bw + 30, 1)):
            cx = bx + dx
            ch_poly = QPolygonF([
                QPointF(cx, by + 6),
                QPointF(cx + 9 * s, by + 6),
                QPointF(cx + 15 * s, by + bh - 6),
                QPointF(cx + 6 * s, by + bh - 6),
            ])
            p.setBrush(QBrush(QColor(255, 122, 0, 95)))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPolygon(ch_poly)
            p.setBrush(QBrush(QColor("#FFB800")))
            p.drawPolygon(ch_poly)

        # PIXEL-PERFECT SINGLE-BASELINE ALIGNMENT: "Made with ♥ by Nithish"
        # Single consistent font family & size guarantees zero vertical drift or mismatch!
        font = _hfont("ui", 11, bold=True, spacing=0.5)
        font.setItalic(True)
        p.setFont(font)
        fm = p.fontMetrics()

        segments = [
            ("Made with ", "white"),
            ("♥", "heart"),
            (" by ", "white"),
            ("Nithish", "name"),
        ]
        widths = [fm.horizontalAdvance(seg) for seg, _ in segments]
        total_w = sum(widths)
        x = bx + (bw - total_w) * 0.5
        baseline_y = by + (bh + fm.ascent() - fm.descent()) * 0.5

        for (txt, kind), seg_w in zip(segments, widths):
            if kind == "heart":
                # Subtle radial heart glow behind exact glyph position
                hcx = x + seg_w * 0.5
                hcy = by + bh * 0.5
                gh = QRadialGradient(hcx, hcy, 12.0)
                gh.setColorAt(0.0, QColor(255, 0, 128, 170))
                gh.setColorAt(1.0, QColor(255, 0, 128, 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(gh))
                p.drawEllipse(QRectF(hcx - 12, hcy - 12, 24, 24))
                p.setPen(QPen(QColor("#FF2E88"), 1))
                p.drawText(QPointF(x, baseline_y), txt)
            elif kind == "name":
                g_name = QLinearGradient(x, by, x + seg_w, by)
                g_name.setColorAt(0.0, QColor("#00E5FF"))
                g_name.setColorAt(0.55, QColor("#FFFFFF"))
                g_name.setColorAt(1.0, QColor("#FF00D4"))
                p.setPen(QPen(QBrush(g_name), 1))
                p.drawText(QPointF(x, baseline_y), txt)
            else:
                p.setPen(QPen(QColor("#F4F8FF"), 1))
                p.drawText(QPointF(x, baseline_y), txt)
            x += seg_w

        p.end()


class MetricBar(QWidget):
    """Reference-matched telemetry row with glowing icon, label, value, and neon gradient bar."""

    def __init__(self, label: str, color: str = C.PRI, color2: str = "#e040fb",
                 icon_kind: str = "cpu", show_bar: bool = True, parent=None):
        super().__init__(parent)
        self._label = label
        self._color = color
        self._color2 = color2
        self._icon_kind = icon_kind
        self._show_bar = show_bar
        self._value = 0.0       # 0–100
        self._text  = "--"
        self.setFixedHeight(42 if show_bar else 28)
        self.setMinimumWidth(120)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_value(self, pct: float, text: str):
        v = max(0.0, min(100.0, pct))
        if v == self._value and text == self._text:
            return
        self._value = v
        self._text  = text
        self.update()

    def _draw_icon(self, p: QPainter, x: float, y: float, sz: float, col: QColor) -> None:
        p.save()
        p.setPen(QPen(col, 1.5))
        p.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 36)))
        if self._icon_kind == "cpu":
            p.drawRoundedRect(QRectF(x + 3, y + 3, sz - 6, sz - 6), 2, 2)
            p.drawRect(QRectF(x + 6, y + 6, sz - 12, sz - 12))
            for k in (0.35, 0.65):
                p.drawLine(QLineF(x + sz * k, y, x + sz * k, y + 3))
                p.drawLine(QLineF(x + sz * k, y + sz - 3, x + sz * k, y + sz))
                p.drawLine(QLineF(x, y + sz * k, x + 3, y + sz * k))
                p.drawLine(QLineF(x + sz - 3, y + sz * k, x + sz, y + sz * k))
        elif self._icon_kind == "mem":
            p.drawRoundedRect(QRectF(x + 1, y + 4, sz - 2, sz - 8), 2, 2)
            for k in (0.28, 0.5, 0.72):
                p.drawLine(QLineF(x + sz * k, y + 7, x + sz * k, y + sz - 7))
        elif self._icon_kind == "net":
            p.drawEllipse(QRectF(x + 1, y + 1, sz - 2, sz - 2))
            p.drawEllipse(QRectF(x + 5, y + 1, sz - 10, sz - 2))
            p.drawLine(QLineF(x + 1, y + sz * 0.5, x + sz - 1, y + sz * 0.5))
        elif self._icon_kind == "gpu":
            p.drawRoundedRect(QRectF(x + 1, y + 3, sz - 2, sz - 6), 2, 2)
            p.drawEllipse(QRectF(x + 4, y + 6, sz * 0.35, sz * 0.35))
            p.drawEllipse(QRectF(x + sz * 0.56, y + 6, sz * 0.28, sz * 0.28))
        elif self._icon_kind == "tmp":
            p.drawRoundedRect(QRectF(x + sz * 0.38, y + 1, sz * 0.24, sz * 0.65), 3, 3)
            p.setBrush(QBrush(col))
            p.drawEllipse(QRectF(x + sz * 0.24, y + sz * 0.56, sz * 0.52, sz * 0.40))
        p.restore()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        icon_c = QColor(self._color)
        self._draw_icon(p, 2, (H - 18) * 0.5 if not self._show_bar else 8, 18, icon_c)

        text_x = 26
        val_col = qcol(C.ACC2 if self._text == "N/A" else self._color)
        if self._show_bar and self._value > 85:
            val_col = qcol(C.RED)

        top_y = 2 if self._show_bar else 0
        top_h = 19 if self._show_bar else H
        p.setFont(_hfont("head", 10, bold=True, spacing=0.8))
        p.setPen(QPen(qcol("#dbeafe"), 1))
        p.drawText(QRectF(text_x, top_y, W * 0.56, top_h),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._label)

        p.setFont(_hfont("mono", 9, bold=True))
        p.setPen(QPen(val_col if self._text != "--" else qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, top_y, W - 2, top_h),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._text)

        if self._show_bar:
            bar_h = 8
            bar_y = H - bar_h - 6
            bar_x = text_x
            bar_w = max(20, W - text_x - 2)
            fill_w = int(bar_w * self._value / 100.0)

            p.setBrush(QBrush(QColor(11, 21, 56, 235)))
            p.setPen(QPen(QColor(0, 107, 255, 115), 1.0))
            p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 4.0, 4.0)

            if fill_w > 0:
                g_fill = QLinearGradient(bar_x, bar_y, bar_x + fill_w, bar_y)
                g_fill.setColorAt(0.0, QColor(self._color))
                g_fill.setColorAt(0.65, QColor(self._color2))
                g_fill.setColorAt(1.0, QColor(C.RED if self._value > 85 else "#FF00D4"))
                # Neon glow halo under progress bar
                p.setBrush(QBrush(QColor(self._color2)))
                p.setOpacity(0.28)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(bar_x - 1, bar_y - 2, fill_w + 2, bar_h + 4), 5.0, 5.0)
                p.setOpacity(1.0)
                p.setBrush(QBrush(g_fill))
                p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 4.0, 4.0)

        p.end()

class LogWidget(QTextEdit):
    _sig = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        # Cap scrollback so an hours-long session can't grow the document
        # without bound — keeps memory flat and every insert cheap. Oldest
        # lines drop off the top automatically.
        self.document().setMaximumBlockCount(600)
        self.setFont(_hfont("mono", 9))
        self.setStyleSheet(f"""
            QTextEdit {{
                background: transparent;
                color: {C.TEXT};
                border: none;
                padding: 4px;
                selection-background-color: #2b1d5a;
            }}
            QScrollBar:vertical {{
                background: rgba(8, 14, 42, 120);
                width: 6px;
                border: none;
                border-radius: 3px;
            }}
            QScrollBar::handle:vertical {{
                background: qlineargradient(y1:0, y2:1, stop:0 #00f0ff, stop:1 #9b30ff);
                border-radius: 3px;
                min-height: 22px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
        """)
        self._queue: list[str] = []
        self._typing  = False
        self._text    = ""
        self._pos     = 0
        self._tag     = "sys"
        self._ai_name_lc = "nimo"   # updated when assistant name changes
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._sig.connect(self._enqueue)

    def append_log(self, text: str):
        self._sig.emit(text)

    def _enqueue(self, text: str):
        self._queue.append(text)
        if not self._typing:
            self._next()

    def _next(self):
        if not self._queue:
            self._typing = False
            return
        self._typing = True
        self._text   = self._queue.pop(0)
        self._pos    = 0
        tl = self._text.lower()
        _ai_pfx = f"{self._ai_name_lc}:"
        if   tl.startswith("you:"):                              self._tag = "you"
        elif tl.startswith(_ai_pfx) or tl.startswith("jarvis:"): self._tag = "ai"
        elif tl.startswith("file:"):                             self._tag = "file"
        elif "err" in tl:                                        self._tag = "err"
        else:                                                    self._tag = "sys"
        self._tmr.start(16)  # 60 Hz typewriter tick (3 chars/frame -> same smooth speed, 3x fewer repaints)

    def _step(self):
        if self._pos < len(self._text):
            ch  = self._text[self._pos:self._pos + 3]
            cur = self.textCursor()
            fmt = cur.charFormat()
            col = {
                "you":  qcol(C.WHITE),
                "ai":   qcol(C.PRI),
                "err":  qcol(C.RED),
                "file": qcol(C.GREEN),
                # SYS lines are the bulk of the log. Amber fought the cyan HUD
                # and, being a fixed status colour rather than a hue-linked one,
                # stayed amber even after the accent picker retinted everything
                # else. TEXT_MED follows the theme and drops the contrast to a
                # level you can read past.
                "sys":  qcol(C.TEXT_MED),
            }.get(self._tag, qcol(C.TEXT))
            fmt.setForeground(QBrush(col))
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText(ch, fmt)
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            self._pos += len(ch)
        else:
            self._tmr.stop()
            cur = self.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText("\n")
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            QTimer.singleShot(20, self._next)

_FILE_ICONS = {
    "image":   ("🖼", "#00d4ff"), "video":   ("🎬", "#ff6b00"),
    "audio":   ("🎵", "#cc44ff"), "pdf":     ("📄", "#ff4444"),
    "word":    ("📝", "#4488ff"), "excel":   ("📊", "#44bb44"),
    "code":    ("💻", "#ffcc00"), "archive": ("📦", "#ff8844"),
    "pptx":    ("📊", "#ff6622"), "text":    ("📃", "#aaaaaa"),
    "data":    ("🔧", "#88ddff"), "unknown": ("📎", "#888888"),
}
_EXT_TO_CAT = {
    **dict.fromkeys(["jpg","jpeg","png","gif","webp","bmp","tiff","svg","ico"], "image"),
    **dict.fromkeys(["mp4","avi","mov","mkv","wmv","flv","webm","m4v"],         "video"),
    **dict.fromkeys(["mp3","wav","ogg","m4a","aac","flac","wma","opus"],        "audio"),
    **dict.fromkeys(["pdf"],                                                     "pdf"),
    **dict.fromkeys(["doc","docx"],                                              "word"),
    **dict.fromkeys(["xls","xlsx","ods"],                                        "excel"),
    **dict.fromkeys(["ppt","pptx"],                                              "pptx"),
    **dict.fromkeys(["py","js","ts","jsx","tsx","html","css","java","c","cpp",
                     "cs","go","rs","rb","php","swift","kt","sh","sql","lua"],   "code"),
    **dict.fromkeys(["zip","rar","tar","gz","7z","bz2","xz"],                   "archive"),
    **dict.fromkeys(["txt","md","rst","log"],                                    "text"),
    **dict.fromkeys(["csv","tsv","json","xml"],                                  "data"),
}

def _file_category(path: Path) -> str:
    return _EXT_TO_CAT.get(path.suffix.lower().lstrip("."), "unknown")

def _fmt_size(size: int) -> str:
    if   size < 1024:    return f"{size} B"
    elif size < 1024**2: return f"{size/1024:.1f} KB"
    elif size < 1024**3: return f"{size/1024**2:.1f} MB"
    else:                return f"{size/1024**3:.1f} GB"


class FileDropZone(QWidget):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(100)
        self._current_file: str | None = None
        self._hovering  = False
        self._drag_over = False
        self._dash_offset = 0.0
        self._anim_tmr = QTimer(self)
        self._anim_tmr.timeout.connect(self._animate)
        self._anim_tmr.start(40)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._canvas = _DropCanvas(self)
        layout.addWidget(self._canvas)

    def _animate(self):
        # The marching-ants dashed border is only meaningful while the user is
        # hovering or dragging a file over the zone. When idle, skip the repaint
        # entirely instead of redrawing the whole zone 25×/s forever — that idle
        # repaint held the GIL and stole time from the audio/response threads.
        if not (self._hovering or self._drag_over):
            return
        self._dash_offset = (self._dash_offset + 0.8) % 20
        self._canvas.update()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._drag_over = True; self._canvas.update()

    def dragLeaveEvent(self, e):
        self._drag_over = False; self._canvas.update()

    def dropEvent(self, e: QDropEvent):
        self._drag_over = False
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).is_file():
                self._set_file(path)
        self._canvas.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._browse()

    def enterEvent(self, e):
        self._hovering = True; self._canvas.update()

    def leaveEvent(self, e):
        self._hovering = False; self._canvas.update()

    def current_file(self) -> str | None:
        return self._current_file

    def clear_file(self):
        self._current_file = None; self._canvas.update()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a file for NIMO", str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path:
            self._set_file(path)

    def _set_file(self, path: str):
        self._current_file = path
        self._canvas.update()
        self.file_selected.emit(path)


class _DropCanvas(QWidget):
    def __init__(self, zone: FileDropZone):
        super().__init__(zone)
        self._z = zone

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        z    = self._z
        W, H = self.width(), self.height()
        pad  = 6
        rect = QRectF(pad, pad, W - pad * 2, H - pad * 2)

        bg_col = QColor(18, 22, 66, 200) if z._drag_over else (QColor(14, 18, 52, 190) if z._hovering else QColor(8, 12, 36, 175))
        p.setBrush(QBrush(bg_col)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 8, 8)

        if z._current_file:
            border_pen = QPen(qcol(C.GREEN, 220), 1.8, Qt.PenStyle.DashLine)
        elif z._drag_over:
            border_pen = QPen(qcol("#00f0ff", 240), 2.0, Qt.PenStyle.DashLine)
        else:
            g_dash = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
            g_dash.setColorAt(0.0, QColor("#00f0ff"))
            g_dash.setColorAt(0.5, QColor("#9b30ff"))
            g_dash.setColorAt(1.0, QColor("#e040fb"))
            border_pen = QPen(QBrush(g_dash), 1.5, Qt.PenStyle.DashLine)

        border_pen.setDashOffset(z._dash_offset)
        p.setPen(border_pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 8, 8)

        if z._current_file:   self._paint_file(p, W, H)
        elif z._drag_over:    self._paint_drag_over(p, W, H)
        else:                 self._paint_idle(p, W, H, z._hovering)

        p.end()

    def _paint_idle(self, p, W, H, hover):
        cx, cy = W / 2, H / 2
        # Glowing purple/magenta cloud icon
        cloud_y = cy - 16
        g_c = QRadialGradient(cx, cloud_y, 30)
        g_c.setColorAt(0.0, QColor(255, 0, 212, 185 if hover else 140))
        g_c.setColorAt(0.55, QColor(139, 0, 255, 95))
        g_c.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g_c))
        p.drawEllipse(QRectF(cx - 30, cloud_y - 26, 60, 52))

        p.setPen(QPen(QColor("#FF00D4" if hover else "#E040FB"), 2.4))
        p.setBrush(QBrush(QColor(139, 0, 255, 110)))
        cloud = QPainterPath()
        cloud.moveTo(cx - 14, cloud_y + 7)
        cloud.cubicTo(cx - 22, cloud_y + 7, cx - 22, cloud_y - 5, cx - 12, cloud_y - 6)
        cloud.cubicTo(cx - 10, cloud_y - 17, cx + 8, cloud_y - 17, cx + 10, cloud_y - 6)
        cloud.cubicTo(cx + 21, cloud_y - 5, cx + 21, cloud_y + 7, cx + 13, cloud_y + 7)
        cloud.closeSubpath()
        p.drawPath(cloud)
        p.setPen(QPen(QColor("#ffffff"), 1.8))
        p.drawLine(QLineF(cx, cloud_y + 3, cx, cloud_y - 8))
        p.drawLine(QLineF(cx - 4.5, cloud_y - 3.5, cx, cloud_y - 8))
        p.drawLine(QLineF(cx + 4.5, cloud_y - 3.5, cx, cloud_y - 8))

        p.setFont(_hfont("ui", 9, bold=True))
        p.setPen(QPen(QColor("#00f0ff"), 1))
        p.drawText(QRectF(0, cy + 5, W, 18), Qt.AlignmentFlag.AlignCenter,
                   "Drag & Drop Files  or  Click to Browse")
        p.setFont(_hfont("mono", 7))
        p.setPen(QPen(QColor("#94a3b8"), 1))
        p.drawText(QRectF(0, cy + 23, W, 14), Qt.AlignmentFlag.AlignCenter,
                   "(PDF · DOCX · TXT · JPG · PNG · ZIP)")

    def _paint_drag_over(self, p, W, H):
        cx, cy = W / 2, H / 2
        p.setFont(QFont("Courier New", 20))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy - 24, W, 32), Qt.AlignmentFlag.AlignCenter, "⬇")
        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy + 12, W, 16), Qt.AlignmentFlag.AlignCenter, "Release to load")

    def _paint_file(self, p, W, H):
        path = Path(self._z._current_file)
        cat  = _file_category(path)
        icon, icon_col = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size_str = _fmt_size(path.stat().st_size)
        ext_str  = path.suffix.upper().lstrip(".") or "FILE"

        block_x, block_w = 10, 60
        p.setFont(QFont("Segoe UI Emoji", 22) if _OS == "Windows" else QFont("Arial", 22))
        p.setPen(QPen(qcol(icon_col), 1))
        p.drawText(QRectF(block_x, 0, block_w, H), Qt.AlignmentFlag.AlignCenter, icon)

        tx = block_x + block_w + 6
        tw = W - tx - 38

        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.WHITE), 1))
        name = path.name if len(path.name) <= 34 else path.name[:31] + "..."
        p.drawText(QRectF(tx, H * 0.18, tw, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)

        p.setFont(QFont("Courier New", 7))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(tx, H * 0.18 + 18, tw, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   f"{ext_str}  ·  {size_str}")

        p.setFont(QFont("Courier New", 6))
        p.setPen(QPen(qcol("#1e5c6a"), 1))
        par = str(path.parent)
        if len(par) > 42: par = "…" + par[-41:]
        p.drawText(QRectF(tx, H * 0.18 + 34, tw, 12),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, par)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.RED, 180), 1))
        p.drawText(QRectF(W - 34, 0, 28, H), Qt.AlignmentFlag.AlignCenter, "✕")

    def mousePressEvent(self, e):
        z = self._z
        if z._current_file and e.pos().x() > self.width() - 34:
            z.clear_file()
        else:
            z.mousePressEvent(e)


class _CameraPreview(QWidget):
    """Floating overlay that briefly shows what the camera captured."""

    _W, _H = 244, 188

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            _CameraPreview {{
                background: rgba(0, 6, 10, 242);
                border: 1px solid {C.PRI};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 6)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        title = QLabel("◈  VISUAL INPUT")
        title.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(16, 16)
        close_btn.setFont(QFont("Courier New", 8))
        close_btn.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: transparent; border: none;"
        )
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self._img_lbl)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

        self.hide()

    def show_frame(self, img_bytes: bytes) -> None:
        px = QPixmap()
        px.loadFromData(img_bytes)
        if not px.isNull():
            max_w = self._W - 12
            scaled = px.scaled(
                max_w, 160,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_lbl.setPixmap(scaled)
            self._img_lbl.setFixedSize(scaled.width(), scaled.height())
            self.adjustSize()
        self.show()
        self.raise_()
        self._timer.start(6_000)   # auto-dismiss after 6 s


class DwellRingOverlay(QWidget):
    """Click-through floating circular progress indicator rendered around the OS cursor."""

    _SIZE = 104
    _R = _SIZE // 2

    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self._SIZE, self._SIZE)
        self._progress: float = 0.0
        self._remaining: float = 0.0
        self._status: str = "IDLE"
        self.hide()

    def update_dwell(
        self,
        sx: int,
        sy: int,
        progress: float,
        remaining_s: float,
        status: str,
        visible: bool,
    ) -> None:
        self._progress = max(0.0, min(1.0, float(progress)))
        self._remaining = max(0.0, float(remaining_s))
        self._status = str(status or "IDLE")

        if not visible or (self._progress <= 0.0 and self._status not in ("CLICKED",)):
            if self.isVisible():
                self.hide()
            return

        cpos = QCursor.pos()
        self.move(cpos.x() - self._R, cpos.y() - self._R)
        if not self.isVisible():
            self.show()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self._R, self._R
        rad = 24.0
        rect = QRectF(cx - rad, cy - rad, rad * 2.0, rad * 2.0)

        if self._status == "CLICKED":
            p.setPen(QPen(qcol(C.GREEN), 4.0))
            p.setBrush(QBrush(QColor(0, 230, 120, 40)))
            p.drawEllipse(rect)
            p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            p.setPen(QPen(qcol(C.GREEN), 1))
            p.drawText(QRectF(0, cy + rad + 4, self._SIZE, 16), Qt.AlignmentFlag.AlignCenter, "CLICKED!")
        else:
            p.setPen(QPen(QColor(0, 180, 255, 70), 3.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(rect)

            pen_col = qcol(C.GREEN if self._progress >= 0.85 else C.PRI)
            p.setPen(QPen(pen_col, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(rect, 90 * 16, int(-self._progress * 360 * 16))

            p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            p.setPen(QPen(QColor(230, 245, 255), 1))
            p.drawText(
                QRectF(0, cy + rad + 4, self._SIZE, 16),
                Qt.AlignmentFlag.AlignCenter,
                f"{self._remaining:.1f}s",
            )
        p.end()


class EyeCalibrationOverlay(QWidget):
    """Full-screen translucent 16-pt / 9-pt iris calibration overlay for Eye Tracking Mode."""

    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._state: dict = {}
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)

    def start_calibration(self) -> None:
        try:
            from core.display_calibration import detect_display_configuration
            from memory.config_manager import get_eye_tracking_config
            ecfg = get_eye_tracking_config()
            fp = detect_display_configuration(
                multi_monitor=bool(ecfg.get("multi_monitor", False)),
                use_work_area=bool(ecfg.get("use_work_area", False)),
            )
            scr = QApplication.primaryScreen()
            dpr = float(scr.devicePixelRatio() or 1.0) if scr is not None else float(fp.scale or 1.0)
            if fp.multi_monitor:
                self.setGeometry(
                    int(round(fp.active_left / dpr)),
                    int(round(fp.active_top / dpr)),
                    max(320, int(round(fp.active_width / dpr))),
                    max(240, int(round(fp.active_height / dpr))),
                )
            elif scr is not None:
                self.setGeometry(scr.availableGeometry() if fp.use_work_area else scr.geometry())
            else:
                self.setGeometry(fp.active_left, fp.active_top, fp.active_width, fp.active_height)
        except Exception:
            scr = QApplication.primaryScreen()
            if scr is not None:
                self.setGeometry(scr.geometry())
        self._state = {}
        self.show()
        self.raise_()
        self.activateWindow()
        self._timer.start(35)

    def stop_calibration(self) -> None:
        self._timer.stop()
        if self.isVisible():
            self.hide()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape:
            try:
                from core.camera_tracking_manager import get_camera_tracking_manager
                trk = get_camera_tracking_manager().get_active_tracker()
                if trk is not None and hasattr(trk, "skip_calibration"):
                    trk.skip_calibration()
            except Exception:
                pass
            self.stop_calibration()
        super().keyPressEvent(ev)

    def mousePressEvent(self, ev):
        # Allow clicking the instruction pill (or top edge) to cancel calibration cleanly
        h = max(1, self.height())
        if ev.position().y() <= 80 or (h * 0.14 <= ev.position().y() <= h * 0.28):
            try:
                from core.camera_tracking_manager import get_camera_tracking_manager
                trk = get_camera_tracking_manager().get_active_tracker()
                if trk is not None and hasattr(trk, "skip_calibration"):
                    trk.skip_calibration()
            except Exception:
                pass
            self.stop_calibration()

    def _poll(self) -> None:
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            mgr = get_camera_tracking_manager()
            if not mgr.is_running("eye"):
                self.stop_calibration()
                return
            trk = mgr.get_active_tracker()
            ui_st = (
                trk.calibrator.get_ui_state()
                if (trk is not None and hasattr(trk, "calibrator"))
                else (mgr.get_telemetry().get("calibration_ui") or {})
            )
            if not ui_st.get("active", False):
                self.stop_calibration()
                return
            self._state = ui_st
            self.update()
        except Exception:
            self.stop_calibration()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(5, 9, 20, 210))

        st = self._state
        phase = str(st.get("phase", "COLLECTING"))
        total = int(st.get("total_steps", 9))
        mode_lbl = str(st.get("mode_label") or f"{total}-POINT GUIDED")
        disp_lbl = str(st.get("display_label") or "")
        completed = list(st.get("completed_uvs") or [])
        all_pts = list(st.get("all_points") or [])

        # Subtle guide markers for remaining grid points + green checkmarks for captured points
        for gu, gv in all_pts:
            gx, gy = int(gu * w), int(gv * h)
            p.setPen(QPen(QColor(100, 140, 200, 55), 1.5))
            p.setBrush(QBrush(QColor(20, 40, 75, 45)))
            p.drawEllipse(QRectF(gx - 6, gy - 6, 12, 12))

        for cu, cv in completed:
            cx, cy = int(cu * w), int(cv * h)
            p.setPen(QPen(QColor(52, 211, 153, 210), 2.0))
            p.setBrush(QBrush(QColor(16, 185, 129, 70)))
            p.drawEllipse(QRectF(cx - 10, cy - 10, 20, 20))
            p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            p.setPen(QPen(QColor(236, 253, 245), 1))
            p.drawText(QRectF(cx - 10, cy - 10, 20, 20), Qt.AlignmentFlag.AlignCenter, "✓")

        if phase == "RESULT":
            res = st.get("result") or {}
            ok = bool(res.get("ok"))
            accent = QColor(52, 211, 153) if ok else QColor(248, 113, 113)
            card = QRectF(w * 0.5 - 290, h * 0.5 - 64, 580, 128)
            p.setPen(QPen(accent, 2.5))
            p.setBrush(QBrush(QColor(10, 16, 36, 245)))
            p.drawRoundedRect(card, 14, 14)
            p.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
            p.setPen(QPen(accent, 1))
            p.drawText(QRectF(card.x(), card.y() + 18, card.width(), 34), Qt.AlignmentFlag.AlignCenter,
                       "IRIS CALIBRATION COMPLETE" if ok else "CALIBRATION NOT APPLIED")
            p.setFont(QFont("Segoe UI", 10))
            p.setPen(QPen(QColor(226, 232, 240), 1))
            p.drawText(QRectF(card.x() + 18, card.y() + 58, card.width() - 36, 52),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       str(res.get("message", "")))
            p.end()
            return

        step = int(st.get("step_index", 0))
        name = str(st.get("target_name", "CENTER"))
        prog = float(st.get("step_progress", 0.0))
        overall = float(st.get("overall_progress", 0.0))
        stability = str(st.get("stability", "SETTLING"))
        head_ok = bool(st.get("head_ok", True))
        tu, tv = st.get("target_uv", (0.5, 0.5))

        # Centered floating banner in open band (y ~ 19%): zero overlap with top, mid, or corner dots!
        band_w = min(760.0, w * 0.64)
        band_h = 84.0
        band_x = (w - band_w) * 0.5
        band_y = max(h * 0.145, min(h * 0.21, h * 0.19 - band_h * 0.5))
        p.setPen(QPen(QColor(0, 229, 255, 110), 1.5))
        p.setBrush(QBrush(QColor(8, 15, 34, 225)))
        p.drawRoundedRect(QRectF(band_x, band_y, band_w, band_h), 12, 12)

        p.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        p.setPen(QPen(QColor(110, 245, 220), 1))
        p.drawText(
            QRectF(band_x + 12, band_y + 8, band_w - 24, 26),
            Qt.AlignmentFlag.AlignCenter,
            f"{mode_lbl} ({step + 1}/{total})  —  KEEP HEAD STILL, LOOK AT {name}" + (f"  [{disp_lbl}]" if disp_lbl else ""),
        )
        # Overall progress bar
        bar_w = min(460.0, band_w - 48.0)
        bar_x = (w - bar_w) * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(30, 41, 70, 220)))
        p.drawRoundedRect(QRectF(bar_x, band_y + 40, bar_w, 6), 3, 3)
        p.setBrush(QBrush(QColor(0, 229, 255)))
        p.drawRoundedRect(QRectF(bar_x, band_y + 40, bar_w * max(0.0, min(1.0, overall)), 6), 3, 3)

        # Status / stability pill + skip hint
        stab_col = (
            QColor(52, 211, 153) if stability == "STABLE"
            else QColor(248, 113, 113) if (not head_ok or "NO" in stability)
            else QColor(251, 191, 36)
        )
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        p.setPen(QPen(stab_col, 1))
        p.drawText(
            QRectF(band_x + 12, band_y + 52, band_w - 24, 22),
            Qt.AlignmentFlag.AlignCenter,
            f"● {stability}    |    HEAD: {'STEADY ✓' if head_ok else 'HOLD STILL!'}    |    Click banner or Esc to cancel",
        )

        # Glowing pulsing target dot + radial sample progress arc
        tx, ty = int(tu * w), int(tv * h)
        ring_r = 28.0
        ring_rect = QRectF(tx - ring_r, ty - ring_r, ring_r * 2, ring_r * 2)
        p.setPen(QPen(QColor(80, 180, 255, 115), 3.5))
        p.setBrush(QBrush(QColor(10, 24, 52, 200)))
        p.drawEllipse(ring_rect)

        p.setPen(QPen(QColor(52, 211, 153), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(ring_rect, 90 * 16, int(-prog * 360 * 16))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(255, 255, 255)))
        p.drawEllipse(QRectF(tx - 6, ty - 6, 12, 12))
        p.setBrush(QBrush(QColor(0, 229, 255)))
        p.drawEllipse(QRectF(tx - 2.5, ty - 2.5, 5, 5))
        p.end()


class GestureCalibrationOverlay(QWidget):
    """Calibration interface for cursor stabilization, dead-zone, One Euro, and 0.5s dwell."""

    _OW = 480

    _SPECS = (
        ("cursor_speed",          "Cursor Sensitivity",     0.40,  2.50, 100.0, "x"),
        ("precision_sensitivity", "Fine Precision Scale",   0.30,  1.00, 100.0, "x"),
        ("deadzone_enter_px",     "Dead-Zone Enter",        0.50, 20.00,  10.0, "px"),
        ("deadzone_exit_px",      "Dead-Zone Exit",         1.00, 35.00,  10.0, "px"),
        ("smoothing_strength",    "Extra EMA Smoothing",    0.00,  0.95, 100.0, ""),
        ("min_cutoff",            "One Euro Min Cutoff",    0.10,  5.00, 100.0, "Hz"),
        ("beta",                  "One Euro Beta (Speed)",  0.00, 20.00,  10.0, ""),
        ("dwell_time_s",          "Dwell Click Duration",   0.25,  3.00, 100.0, "s"),
        ("dwell_radius_px",       "Dwell Stability Radius", 8.00, 60.00,  10.0, "px"),
        ("tracking_loss_grace_s", "Loss Recovery Grace",    0.20,  1.50, 100.0, "s"),
    )

    _DEFAULTS = {
        "cursor_speed": 1.15,
        "precision_sensitivity": 1.00,
        "deadzone_enter_px": 5.0,
        "deadzone_exit_px": 9.5,
        "smoothing_strength": 0.44,
        "min_cutoff": 0.30,
        "beta": 1.8,
        "dwell_time_s": 0.50,
        "dwell_radius_px": 26.0,
        "tracking_loss_grace_s": 0.35,
    }

    def __init__(self, on_ensure_running=None, parent=None):
        super().__init__(parent)
        self._on_ensure_running = on_ensure_running
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            GestureCalibrationOverlay {{
                background: rgba(0, 6, 12, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self._sliders: dict[str, tuple[QSlider, QLabel, float, str]] = {}
        self._cal_samples: list[tuple[tuple[float, float], tuple[int, int], str]] = []
        self._cal_deadline = 0.0
        self._cal_timer = QTimer(self)
        self._cal_timer.timeout.connect(self._tick_calibration)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(6)

        hdr = QLabel("⚙  MINORITY GESTURE & CURSOR CALIBRATION")
        hdr.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        root.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};")
        root.addWidget(sep)

        from memory.config_manager import get_gesture_config
        cfg = get_gesture_config()

        for key, title, lo, hi, scale, unit in self._SPECS:
            row = QHBoxLayout(); row.setSpacing(8)
            lbl = QLabel(title)
            lbl.setFixedWidth(185)
            lbl.setFont(QFont("Courier New", 8))
            lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
            row.addWidget(lbl)

            sld = QSlider(Qt.Orientation.Horizontal)
            sld.setRange(int(round(lo * scale)), int(round(hi * scale)))
            val = float(cfg.get(key, self._DEFAULTS[key]))
            sld.setValue(int(round(max(lo, min(hi, val)) * scale)))
            sld.setStyleSheet(f"""
                QSlider::groove:horizontal {{ height: 4px; background: {C.BORDER}; border-radius: 2px; }}
                QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -4px 0;
                    background: {C.PRI}; border-radius: 6px; }}
            """)
            row.addWidget(sld, 1)

            val_lbl = QLabel(f"{val:.2f}{unit}")
            val_lbl.setFixedWidth(64)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            val_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
            row.addWidget(val_lbl)

            sld.valueChanged.connect(lambda v, k=key: self._on_slider_change(k, v))
            self._sliders[key] = (sld, val_lbl, scale, unit)
            root.addLayout(row)

        # Primary Hand + Mirror Horizontal + Persistent Workspace Calibration row
        opt_row = QHBoxLayout(); opt_row.setSpacing(8)
        ph_lbl = QLabel("Primary Hand")
        ph_lbl.setFont(QFont("Courier New", 8))
        ph_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        opt_row.addWidget(ph_lbl)

        self._hand_combo = QComboBox()
        self._hand_combo.addItems(["auto", "right", "left"])
        cur_ph = str(cfg.get("primary_hand", "auto")).lower()
        idx_ph = self._hand_combo.findText(cur_ph if cur_ph in ("auto", "right", "left") else "auto")
        self._hand_combo.setCurrentIndex(max(0, idx_ph))
        self._hand_combo.setFixedWidth(90)
        self._hand_combo.setStyleSheet(f"QComboBox {{ background: #000c14; color: {C.PRI}; border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 6px; font-family: 'Courier New'; font-size: 11px; }}")
        opt_row.addWidget(self._hand_combo)

        self._mirror_on = bool(cfg.get("mirror_horizontal", True))
        self._mirror_btn = QPushButton("MIRROR: ON" if self._mirror_on else "MIRROR: OFF")
        self._mirror_btn.setFixedHeight(24)
        self._mirror_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._mirror_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mirror_btn.setStyleSheet(f"QPushButton {{ background: #00131d; color: {C.PRI}; border: 1px solid {C.BORDER}; border-radius: 3px; padding: 0 8px; }}")
        self._mirror_btn.clicked.connect(self._toggle_mirror)
        opt_row.addWidget(self._mirror_btn)
        opt_row.addStretch(1)
        root.addLayout(opt_row)

        # Calibration & Stability Test Controls
        self._ws_cal_timer = QTimer(self)
        self._ws_cal_timer.timeout.connect(self._tick_ws_cal)
        ws_state = "Saved workspace active." if cfg.get("ws_calibrated", False) else "Auto workspace active."
        self._cal_status = QLabel(f"{ws_state} Calibrate once to save your comfortable reach, or run a 5s stability check.")
        self._cal_status.setWordWrap(True)
        self._cal_status.setFont(QFont("Courier New", 8))
        self._cal_status.setStyleSheet(f"color: {C.TEXT_DIM}; background: #000c14; border: 1px solid {C.BORDER}; border-radius: 4px; padding: 6px;")
        root.addWidget(self._cal_status)

        ws_row = QHBoxLayout(); ws_row.setSpacing(8)
        self._ws_cal_btn = QPushButton("◎  CALIBRATE WORKSPACE (4.5s)")
        self._ws_cal_btn.setFixedHeight(28)
        self._ws_cal_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._ws_cal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ws_cal_btn.setStyleSheet(f"QPushButton {{ background: #001e2b; color: {C.PRI}; border: 1px solid {C.PRI_DIM}; border-radius: 3px; }} QPushButton:hover {{ border: 1px solid {C.PRI}; }}")
        self._ws_cal_btn.clicked.connect(self._start_ws_calibration)
        ws_row.addWidget(self._ws_cal_btn, 1)

        self._ws_rst_btn = QPushButton("↺  RESET CAL")
        self._ws_rst_btn.setFixedHeight(28)
        self._ws_rst_btn.setFont(QFont("Courier New", 8))
        self._ws_rst_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ws_rst_btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; border-radius: 3px; padding: 0 8px; }} QPushButton:hover {{ color: {C.PRI}; }}")
        self._ws_rst_btn.clicked.connect(self._reset_ws_calibration)
        ws_row.addWidget(self._ws_rst_btn)
        root.addLayout(ws_row)

        test_row = QHBoxLayout(); test_row.setSpacing(8)
        self._cal_btn = QPushButton("🎯  TEST STABILITY (5s)")
        self._cal_btn.setFixedHeight(28)
        self._cal_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._cal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cal_btn.setStyleSheet(f"QPushButton {{ background: #001a22; color: {C.PRI}; border: 1px solid {C.PRI_DIM}; border-radius: 3px; }} QPushButton:hover {{ border: 1px solid {C.PRI}; }}")
        self._cal_btn.clicked.connect(self._start_stability_test)
        test_row.addWidget(self._cal_btn, 1)

        self._hover_clicks = 0
        self._hover_btn = QPushButton("⌖  DWELL TARGET (0)")
        self._hover_btn.setFixedHeight(28)
        self._hover_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._hover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover_btn.setStyleSheet(f"QPushButton {{ background: #001a0e; color: {C.GREEN}; border: 1px solid {C.GREEN_D}; border-radius: 3px; }} QPushButton:hover {{ background: #002816; }}")
        self._hover_btn.clicked.connect(self._on_hover_clicked)
        test_row.addWidget(self._hover_btn, 1)
        root.addLayout(test_row)

        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        apply_btn = QPushButton("▸  SAVE & APPLY")
        apply_btn.setFixedHeight(30)
        apply_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.GREEN}; border: 1px solid {C.GREEN_D}; border-radius: 3px; }} QPushButton:hover {{ background: #001f10; }}")
        apply_btn.clicked.connect(self._save_and_apply)
        btn_row.addWidget(apply_btn, 1)

        rst_btn = QPushButton("↺  DEFAULTS")
        rst_btn.setFixedHeight(30)
        rst_btn.setFont(QFont("Courier New", 8))
        rst_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rst_btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; border-radius: 3px; }} QPushButton:hover {{ color: {C.TEXT}; }}")
        rst_btn.clicked.connect(self._reset_defaults)
        btn_row.addWidget(rst_btn)

        close_btn = QPushButton("✕  CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(QFont("Courier New", 8))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; border-radius: 3px; }} QPushButton:hover {{ color: {C.PRI}; }}")
        close_btn.clicked.connect(self._close)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    def _on_slider_change(self, key: str, raw_val: int) -> None:
        _, lbl, scale, unit = self._sliders[key]
        val = raw_val / scale
        lbl.setText(f"{val:.2f}{unit}")

    def _toggle_mirror(self) -> None:
        self._mirror_on = not self._mirror_on
        self._mirror_btn.setText("MIRROR: ON" if self._mirror_on else "MIRROR: OFF")

    def _current_values(self) -> dict:
        out = {}
        for key, (sld, _, scale, _) in self._sliders.items():
            out[key] = round(sld.value() / scale, 3)
        if out["deadzone_exit_px"] <= out["deadzone_enter_px"]:
            out["deadzone_exit_px"] = round(out["deadzone_enter_px"] + 2.0, 1)
        out["mirror_horizontal"] = bool(self._mirror_on)
        out["primary_hand"] = str(self._hand_combo.currentText() or "auto").lower()
        return out

    def _start_ws_calibration(self) -> None:
        self._save_and_apply()
        if self._on_ensure_running:
            try:
                self._on_ensure_running()
            except Exception:
                pass
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            tr = get_camera_tracking_manager().get_active_tracker()
            if tr is not None and hasattr(tr, "start_workspace_calibration"):
                msg = tr.start_workspace_calibration(4.5)
                self._cal_status.setText(msg)
                self._ws_cal_btn.setEnabled(False)
                self._ws_cal_timer.start(150)
                return
        except Exception:
            pass
        self._cal_status.setText("Open Hand Gesture Camera first, then click Calibrate Workspace.")

    def _tick_ws_cal(self) -> None:
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            tr = get_camera_tracking_manager().get_active_tracker()
            if tr is None or not hasattr(tr, "get_workspace_calibration_status"):
                self._ws_cal_timer.stop()
                self._ws_cal_btn.setEnabled(True)
                return
            st = tr.get_workspace_calibration_status()
            self._cal_status.setText(str(st.get("message", "")))
            if not st.get("active"):
                self._ws_cal_timer.stop()
                self._ws_cal_btn.setEnabled(True)
                self._ws_cal_btn.setText("◎  CALIBRATE WORKSPACE (4.5s)")
            else:
                self._ws_cal_btn.setText(f"⏳  SWEEP ({st.get('remaining_s', 0):.1f}s)...")
        except Exception:
            self._ws_cal_timer.stop()
            self._ws_cal_btn.setEnabled(True)

    def _reset_ws_calibration(self) -> None:
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            tr = get_camera_tracking_manager().get_active_tracker()
            if tr is not None and hasattr(tr, "reset_workspace_calibration"):
                self._cal_status.setText(str(tr.reset_workspace_calibration()))
            else:
                from memory.config_manager import reset_gesture_calibration
                reset_gesture_calibration()
                self._cal_status.setText("Workspace calibration reset to defaults.")
            self._mirror_on = True
            self._mirror_btn.setText("MIRROR: ON")
            self._hand_combo.setCurrentIndex(0)
            for key, val in self._DEFAULTS.items():
                sld, _, scale, _ = self._sliders[key]
                sld.setValue(int(round(val * scale)))
        except Exception as exc:
            self._cal_status.setText(f"Reset failed: {exc}")

    def _save_and_apply(self) -> None:
        from memory.config_manager import save_gesture_config
        vals = self._current_values()
        save_gesture_config(vals)
        try:
            from actions.gesture_control import notify_config_updated
            notify_config_updated()
        except Exception:
            pass
        self._cal_status.setText(
            f"Saved & applied live: speed={vals['cursor_speed']:.2f}x | prec={vals['precision_sensitivity']:.2f}x | "
            f"DZ={vals['deadzone_enter_px']:.1f}/{vals['deadzone_exit_px']:.1f}px | dwell={vals['dwell_time_s']:.2f}s | hand={vals['primary_hand']}"
        )

    def _reset_defaults(self) -> None:
        self._mirror_on = True
        self._mirror_btn.setText("MIRROR: ON")
        self._hand_combo.setCurrentIndex(0)
        for key, val in self._DEFAULTS.items():
            sld, _, scale, _ = self._sliders[key]
            sld.setValue(int(round(val * scale)))
        self._save_and_apply()

    def _on_hover_clicked(self) -> None:
        self._hover_clicks += 1
        self._hover_btn.setText(f"⌖  DWELL TARGET ({self._hover_clicks})")
        self._cal_status.setText(f"Dwell target clicked! Total clicks on target: {self._hover_clicks}")

    def _start_stability_test(self) -> None:
        self._save_and_apply()
        if self._on_ensure_running:
            try:
                self._on_ensure_running()
            except Exception:
                pass
        self._cal_samples.clear()
        self._cal_deadline = time.monotonic() + 5.0
        self._cal_btn.setEnabled(False)
        self._cal_status.setText("Measuring stationary cursor stability for 5.0s... hold index finger steady.")
        self._cal_timer.start(33)

    def _tick_calibration(self) -> None:
        try:
            from actions.gesture_control import get_debug_telemetry
            t = get_debug_telemetry()
            if t.get("hand_detected"):
                self._cal_samples.append((t["raw_index_xy"], t["screen_xy"], t["deadzone_status"]))
        except Exception:
            pass

        rem = self._cal_deadline - time.monotonic()
        if rem > 0:
            self._cal_btn.setText(f"⏳  TESTING ({rem:.1f}s)...")
            return

        self._cal_timer.stop()
        self._cal_btn.setEnabled(True)
        self._cal_btn.setText("🎯  TEST STABILITY (5s)")

        if len(self._cal_samples) < 10:
            self._cal_status.setText("No hand detected during calibration window. Keep hand inside the ROI and retry.")
            return

        sxs = [s[1][0] for s in self._cal_samples]
        sys_ = [s[1][1] for s in self._cal_samples]
        moves = sum(1 for a, b in zip(self._cal_samples, self._cal_samples[1:]) if a[1] != b[1])
        span = math.hypot(max(sxs) - min(sxs), max(sys_) - min(sys_))
        locked_pct = 100.0 * sum(1 for s in self._cal_samples if s[2] == "LOCKED") / len(self._cal_samples)
        verdict = "ROCK-STEADY" if span <= 6.0 else ("GOOD" if span <= 15.0 else "INCREASE DEAD-ZONE / SMOOTHING")
        self._cal_status.setText(
            f"5s Stability [{verdict}]: span={span:.1f}px | cursor moves={moves}/{len(self._cal_samples)} | locked={locked_pct:.0f}%"
        )

    def _close(self) -> None:
        self._cal_timer.stop()
        if hasattr(self, "_ws_cal_timer"):
            self._ws_cal_timer.stop()
        self.hide()


PROVIDER_INFO = {
    "gemini": {
        "name": "Google Gemini",
        "models": [
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-live-preview",
            "gemini-2.5-pro",
        ],
        "default_model": "gemini-2.5-flash",
        "key_label": "GEMINI API KEY",
        "key_placeholder": "AIzaSy...",
        "has_url": False,
        "default_url": "",
    },
    "ollama": {
        "name": "Ollama (Local / Offline)",
        "models": [
            "llama3.2",
            "llama3.3",
            "deepseek-r1",
            "qwen2.5",
            "mistral",
            "phi4",
            "gemma2",
            "codellama",
        ],
        "default_model": "llama3.2",
        "key_label": "API KEY (OPTIONAL)",
        "key_placeholder": "Leave blank for local Ollama",
        "has_url": True,
        "url_label": "OLLAMA SERVER URL",
        "default_url": "http://localhost:11434",
    },
    "gpt": {
        "name": "OpenAI (GPT)",
        "models": [
            "gpt-4o",
            "gpt-4o-mini",
            "gpt-4.5-preview",
            "o3-mini",
            "o1",
            "gpt-4-turbo",
        ],
        "default_model": "gpt-4o",
        "key_label": "OPENAI API KEY",
        "key_placeholder": "sk-proj-...",
        "has_url": False,
        "default_url": "https://api.openai.com/v1",
    },
    "nvidia_nim": {
        "name": "NVIDIA NIM",
        "models": [
            "meta/llama-3.3-70b-instruct",
            "deepseek-ai/deepseek-r1",
            "meta/llama-3.1-405b-instruct",
            "nvidia/nemotron-4-340b-instruct",
            "mistralai/mistral-large-2-instruct",
        ],
        "default_model": "meta/llama-3.3-70b-instruct",
        "key_label": "NVIDIA NIM API KEY",
        "key_placeholder": "nvapi-...",
        "has_url": True,
        "url_label": "NIM BASE URL",
        "default_url": "https://integrate.api.nvidia.com/v1",
    },
    "opencode_zen": {
        "name": "OpenCode Zen",
        "models": [
            "opencode/zen-coder-34b",
            "qwen/qwen-2.5-coder-32b-instruct",
            "deepseek/deepseek-coder",
            "meta-llama/llama-3.3-70b-instruct",
        ],
        "default_model": "opencode/zen-coder-34b",
        "key_label": "OPENCODE ZEN API KEY",
        "key_placeholder": "sk-...",
        "has_url": True,
        "url_label": "BASE URL",
        "default_url": "https://api.opencode.zen/v1",
    },
    "claude": {
        "name": "Anthropic Claude",
        "models": [
            "claude-3-7-sonnet-20250219",
            "claude-3-5-sonnet-20241022",
            "claude-3-5-haiku-20241022",
            "claude-3-opus-20240229",
        ],
        "default_model": "claude-3-7-sonnet-20250219",
        "key_label": "ANTHROPIC API KEY",
        "key_placeholder": "sk-ant-...",
        "has_url": False,
        "default_url": "https://api.anthropic.com/v1",
    },
    "deepseek": {
        "name": "DeepSeek",
        "models": [
            "deepseek-chat",
            "deepseek-reasoner",
        ],
        "default_model": "deepseek-chat",
        "key_label": "DEEPSEEK API KEY",
        "key_placeholder": "sk-...",
        "has_url": True,
        "url_label": "DEEPSEEK BASE URL",
        "default_url": "https://api.deepseek.com",
    },
    "groq": {
        "name": "Groq (Ultra-Fast)",
        "models": [
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "deepseek-r1-distill-llama-70b",
            "mixtral-8x7b-32768",
        ],
        "default_model": "llama-3.3-70b-versatile",
        "key_label": "GROQ API KEY",
        "key_placeholder": "gsk_...",
        "has_url": False,
        "default_url": "https://api.groq.com/openai/v1",
    },
    "openrouter": {
        "name": "OpenRouter / Custom",
        "models": [
            "meta-llama/llama-3.3-70b-instruct",
            "anthropic/claude-3.5-sonnet",
            "deepseek/deepseek-r1",
            "google/gemini-2.5-flash",
            "openai/gpt-4o",
        ],
        "default_model": "meta-llama/llama-3.3-70b-instruct",
        "key_label": "API KEY",
        "key_placeholder": "sk-or-...",
        "has_url": True,
        "url_label": "BASE URL",
        "default_url": "https://openrouter.ai/api/v1",
    },
}


class SetupOverlay(QWidget):
    done = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SetupOverlay {{
                background: rgba(0, 6, 10, 250);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)

        cfg = _read_full_config()

        detected = {"darwin": "mac", "windows": "windows"}.get(
            _OS.lower(), "linux"
        )
        self._sel_os = cfg.get("os_system") or detected

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(6)

        def _lbl(txt, font_size=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Courier New", font_size,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        layout.addWidget(_lbl("◈  INITIALISATION REQUIRED", 12, True))
        layout.addWidget(_lbl("Configure NIMO AI Companion before startup.", 8, color=C.PRI_DIM))
        layout.addSpacing(3)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep)
        layout.addSpacing(2)

        _combo_style = f"""
            QComboBox {{
                background: #000d12; color: {C.PRI};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
                font-family: 'Courier New'; font-size: 9pt;
            }}
            QComboBox:focus {{ border: 1px solid {C.PRI}; }}
            QComboBox::drop-down {{ border: none; }}
            QComboBox QAbstractItemView {{
                background: #000d12; color: {C.TEXT};
                selection-background-color: #002b36; selection-color: {C.PRI};
                border: 1px solid {C.BORDER_B};
            }}
        """
        _input_style = f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
                font-family: 'Courier New'; font-size: 9pt;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """

        # ── 1. AI Provider ───────────────────────────
        layout.addWidget(_lbl("1. SELECT AI PROVIDER", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._provider_combo = QComboBox()
        self._provider_combo.setStyleSheet(_combo_style)
        self._provider_combo.setFixedHeight(30)

        for p_key, p_info in PROVIDER_INFO.items():
            self._provider_combo.addItem(p_info["name"], p_key)

        saved_prov = cfg.get("ai_provider", "gemini").lower()
        idx = self._provider_combo.findData(saved_prov)
        if idx >= 0:
            self._provider_combo.setCurrentIndex(idx)

        self._provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        layout.addWidget(self._provider_combo)
        layout.addSpacing(4)

        # ── 2. AI Model ──────────────────────────────
        layout.addWidget(_lbl("2. SELECT AI MODEL", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._model_combo = QComboBox()
        self._model_combo.setEditable(True)
        self._model_combo.setStyleSheet(_combo_style)
        self._model_combo.setFixedHeight(30)
        layout.addWidget(self._model_combo)
        layout.addSpacing(4)

        # ── 3. API Key & URL Fields ──────────────────
        self._key_lbl = _lbl("3. API KEY", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._key_lbl)

        self._key_input = QLineEdit()
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.setFont(QFont("Courier New", 9))
        self._key_input.setFixedHeight(30)
        self._key_input.setStyleSheet(_input_style)
        layout.addWidget(self._key_input)
        layout.addSpacing(4)

        self._url_lbl = _lbl("SERVER / BASE URL", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._url_lbl)

        self._url_input = QLineEdit()
        self._url_input.setFont(QFont("Courier New", 9))
        self._url_input.setFixedHeight(30)
        self._url_input.setStyleSheet(_input_style)
        layout.addWidget(self._url_input)
        layout.addSpacing(6)

        # Trigger initial population of model and fields
        self._on_provider_changed()

        # Preload saved model / key if present
        saved_model = cfg.get("ai_model", "")
        if saved_model:
            self._model_combo.setCurrentText(saved_model)

        # ── 4. Operating System ───────────────────────
        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep2)
        layout.addSpacing(2)

        layout.addWidget(_lbl("OPERATING SYSTEM", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        det_name = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}.get(detected, detected)
        layout.addWidget(_lbl(f"Auto-detected: {det_name}", 7, color=C.ACC2,
                               align=Qt.AlignmentFlag.AlignLeft))

        os_row = QHBoxLayout(); os_row.setSpacing(6)
        self._os_btns: dict[str, QPushButton] = {}
        for key, label in [("windows","⊞  Windows"),("mac","  macOS"),("linux","🐧  Linux")]:
            btn = QPushButton(label)
            btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self._sel(k))
            os_row.addWidget(btn)
            self._os_btns[key] = btn
        layout.addLayout(os_row)
        self._sel(self._sel_os)
        layout.addSpacing(8)

        # ── 5. Submit Button ─────────────────────────
        init_btn = QPushButton("▸  INITIALISE NIMO")
        init_btn.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        init_btn.setFixedHeight(34)
        init_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        init_btn.setStyleSheet(f"""
            QPushButton {{
                background: #00121d; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        init_btn.clicked.connect(self._submit)
        layout.addWidget(init_btn)

    def _on_provider_changed(self):
        p_key = self._provider_combo.currentData() or "gemini"
        info = PROVIDER_INFO.get(p_key, PROVIDER_INFO["gemini"])

        # Populate models
        self._model_combo.clear()
        for m in info["models"]:
            self._model_combo.addItem(m)
        self._model_combo.setCurrentText(info.get("default_model", ""))

        # Update API key label and placeholder
        self._key_lbl.setText(f"3. {info.get('key_label', 'API KEY')}")
        self._key_input.setPlaceholderText(info.get("key_placeholder", ""))

        # Pre-fill key from config
        cfg = _read_full_config()
        p_key_val = (
            cfg.get(f"{p_key}_api_key") or
            (cfg.get("gemini_api_key") if p_key == "gemini" else "") or
            (cfg.get("openai_api_key") if p_key == "gpt" else "") or
            (cfg.get("api_key") if cfg.get("ai_provider") == p_key else "") or
            ""
        )
        self._key_input.setText(p_key_val)

        # Update URL field visibility & placeholder
        if info.get("has_url", False):
            self._url_lbl.show()
            self._url_lbl.setText(info.get("url_label", "SERVER / BASE URL"))
            self._url_input.show()
            saved_url = (
                cfg.get(f"{p_key}_base_url") or
                (cfg.get("llm_url") if p_key == "ollama" else "")
            ) or info.get("default_url", "")
            self._url_input.setText(saved_url)
            self._url_input.setPlaceholderText(info.get("default_url", ""))
        else:
            self._url_lbl.hide()
            self._url_input.hide()

    def _sel(self, key: str):
        self._sel_os = key
        pal = {"windows":(C.PRI,"#001a22"),"mac":(C.ACC2,"#1a1400"),"linux":(C.GREEN,"#001a0d")}
        for k, btn in self._os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
                """)

    def _submit(self):
        p_key = self._provider_combo.currentData() or "gemini"
        model = self._model_combo.currentText().strip()
        key = self._key_input.text().strip()
        url = self._url_input.text().strip()

        # Validate
        if p_key != "ollama" and not key:
            self._key_input.setStyleSheet(
                f"""
                QLineEdit {{
                    background: #000d12; color: {C.TEXT};
                    border: 1px solid {C.RED}; border-radius: 3px; padding: 4px 8px;
                    font-family: 'Courier New'; font-size: 9pt;
                }}
                """
            )
            return

        res = {
            "provider": p_key,
            "model": model,
            "api_key": key,
            "base_url": url,
            "os_system": self._sel_os,
            "assistant_name": "NIMO",
        }
        self.done.emit(res)


class HueWheel(QWidget):
    """
    Circular colour picker. The user drags the handle (small white circle)
    around the wheel to choose from ALL hues. The filled circle in the centre
    is a live preview of the selected colour.
    """

    hue_picked    = pyqtSignal(str)   # while dragging (live)
    hue_committed = pyqtSignal(str)   # when the handle is released

    _RING = 16   # ring thickness (px)

    def __init__(self, initial_hex: str = DEFAULT_UI_COLOR, parent=None):
        super().__init__(parent)
        self.setFixedSize(148, 148)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hue  = 0.53
        self._drag = False
        self.set_color(initial_hex)

    # ── API ──────────────────────────────────────────────────────────────────
    def color(self) -> str:
        return QColor.fromHsvF(self._hue, 1.0, 1.0).name()

    def set_color(self, hex_str: str):
        c = QColor((hex_str or "").strip())
        if c.isValid() and c.hsvHueF() >= 0:
            self._hue = c.hsvHueF()
            self.update()

    # ── geometry helpers ─────────────────────────────────────────────────────
    def _ring_rect(self) -> QRectF:
        m = self._RING / 2 + 3
        return QRectF(self.rect()).adjusted(m, m, -m, -m)

    def _hue_from_pos(self, pos: QPointF) -> float:
        c  = QRectF(self.rect()).center()
        dx = pos.x() - c.x()
        dy = c.y() - pos.y()          # screen y goes down — flip to math axis
        ang = math.atan2(dy, dx)      # [-π, π], counter-clockwise
        return (ang / (2 * math.pi)) % 1.0

    # ── drawing ──────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect   = self._ring_rect()
        center = rect.center()

        grad = QConicalGradient(center, 0)
        for i in range(0, 361, 20):
            grad.setColorAt(i / 360.0, QColor.fromHsvF((i % 360) / 360.0, 1.0, 1.0))
        p.setPen(QPen(QBrush(grad), self._RING))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)

        # centre preview circle
        preview = QColor.fromHsvF(self._hue, 1.0, 1.0)
        inner   = rect.adjusted(30, 30, -30, -30)
        p.setPen(QPen(qcol(C.BORDER_B), 1))
        p.setBrush(QBrush(preview))
        p.drawEllipse(inner)

        # draggable handle
        r   = rect.width() / 2
        ang = self._hue * 2 * math.pi
        hx  = center.x() + r * math.cos(ang)
        hy  = center.y() - r * math.sin(ang)
        p.setPen(QPen(QColor("#00060a"), 2))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawEllipse(QPointF(hx, hy), 7.5, 7.5)
        p.end()

    # ── fare ─────────────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        self._drag = True
        self._hue  = self._hue_from_pos(e.position())
        self.update()
        self.hue_picked.emit(self.color())

    def mouseMoveEvent(self, e):
        if self._drag:
            self._hue = self._hue_from_pos(e.position())
            self.update()
            self.hue_picked.emit(self.color())

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = False
            self.hue_committed.emit(self.color())


class CustomizeOverlay(QWidget):
    """Floating overlay — change assistant name, user name, UI colour and voice."""

    saved = pyqtSignal(str, str, str, str)   # assistant_name, user_name, ui_color, voice
    _OW, _OH = 460, 660

    def __init__(self, assistant_name="NIMO", user_name="",
                 ui_color=DEFAULT_UI_COLOR, voice="", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            CustomizeOverlay {{
                background: rgba(0, 6, 10, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(7)

        def _lbl(txt, fs=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt); w.setAlignment(align)
            w.setFont(QFont("Courier New", fs,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        _fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
               f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
               f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        lay.addWidget(_lbl("🎙  VOICE & SYSTEM CUSTOMIZATION", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_lbl("ASSISTANT NAME", 8, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        self._name_input = QLineEdit(assistant_name)
        self._name_input.setFont(QFont("Courier New", 10))
        self._name_input.setFixedHeight(30)
        self._name_input.setStyleSheet(_fs)
        lay.addWidget(self._name_input)

        lay.addSpacing(2)
        lay.addWidget(_lbl("YOUR NAME (for briefings)", 8,
                            color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._user_input = QLineEdit(user_name)
        self._user_input.setPlaceholderText("e.g.  Tony   (leave blank for auto)")
        self._user_input.setFont(QFont("Courier New", 10))
        self._user_input.setFixedHeight(30)
        self._user_input.setStyleSheet(_fs)
        lay.addWidget(self._user_input)

        # ── Assistant voice selection ─────────────────────────────────────────
        from memory.config_manager import AVAILABLE_VOICES, DEFAULT_VOICE, VOICE_OPTIONS, get_voice_rate
        lay.addSpacing(2)
        v_hdr = QHBoxLayout()
        v_hdr.addWidget(_lbl("VOICE PROFILE", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        v_hdr.addStretch()
        test_btn = QPushButton("🔊 PREVIEW")
        test_btn.setFixedSize(78, 20)
        test_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_btn.setStyleSheet(f"""
            QPushButton {{ background: #1a0f00; color: {C.ACC2};
                border: 1px solid {C.ACC2}; border-radius: 3px; }}
            QPushButton:hover {{ background: #331f00; }}
        """)
        test_btn.clicked.connect(self._test_voice)
        v_hdr.addWidget(test_btn)
        lay.addLayout(v_hdr)

        self._sel_voice = (voice or DEFAULT_VOICE)
        if self._sel_voice not in AVAILABLE_VOICES:
            self._sel_voice = DEFAULT_VOICE
        self._sel_rate  = get_voice_rate() or "+15%"

        self._voice_btns: dict[str, QPushButton] = {}
        v_grid = QGridLayout(); v_grid.setSpacing(4)
        for i, _v in enumerate(AVAILABLE_VOICES):
            b = QPushButton(_v)
            b.setCheckable(True)
            b.setFixedHeight(26)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, name=_v: self._on_voice_pick(name))
            self._voice_btns[_v] = b
            v_grid.addWidget(b, i // 4, i % 4)
        lay.addLayout(v_grid)

        # Voice description banner
        self._voice_desc = _lbl(self._get_voice_desc(self._sel_voice), 8, color=C.PRI, align=Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self._voice_desc)
        self._refresh_voice_btns()

        # ── Speech Pace / Speed ──────────────────────────────────────────────
        lay.addSpacing(2)
        lay.addWidget(_lbl("SPEECH PACE", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._rate_btns: dict[str, QPushButton] = {}
        rate_row = QHBoxLayout(); rate_row.setSpacing(4)
        rates = [("+0%", "NORMAL (1.0x)"), ("+15%", "BRISK (1.15x)"), ("+25%", "RAPID (1.25x)")]
        for r_val, r_lbl in rates:
            rb = QPushButton(r_lbl)
            rb.setCheckable(True)
            rb.setFixedHeight(24)
            rb.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            rb.setCursor(Qt.CursorShape.PointingHandCursor)
            rb.clicked.connect(lambda _=False, val=r_val: self._on_rate_pick(val))
            self._rate_btns[r_val] = rb
            rate_row.addWidget(rb)
        lay.addLayout(rate_row)
        self._refresh_rate_btns()

        # ── NIMO Voice Warp DSP ───────────────────────────────────────────
        lay.addSpacing(3)
        warp_row = QHBoxLayout(); warp_row.setSpacing(6)
        warp_row.addWidget(_lbl("NIMO VOICE WARP", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        warp_row.addStretch()

        from memory.config_manager import get_nimo_voice_warp, save_nimo_voice_warp
        self._warp_btn = QPushButton()
        self._warp_btn.setFixedSize(150, 22)
        self._warp_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._warp_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        def _update_warp_btn():
            active = get_nimo_voice_warp()
            txt = "⚡ MOVIE WARP: ON" if active else "BYPASS: OFF"
            bg = "#330005" if active else "#1a1a1a"
            border = C.PRI if active else C.TEXT_DIM
            color = C.PRI if active else C.TEXT_DIM
            self._warp_btn.setText(txt)
            self._warp_btn.setStyleSheet(f"""
                QPushButton {{ background: {bg}; color: {color}; border: 1px solid {border}; border-radius: 3px; }}
                QPushButton:hover {{ background: #4d000a; color: #fff; }}
            """)

        def _toggle_warp():
            curr = get_nimo_voice_warp()
            save_nimo_voice_warp(not curr)
            _update_warp_btn()

        self._warp_btn.clicked.connect(_toggle_warp)
        _update_warp_btn()
        warp_row.addWidget(self._warp_btn)
        lay.addLayout(warp_row)

        # ── UI colour — colour wheel ─────────────────────────────────────────
        lay.addSpacing(4)
        clr_hdr = QHBoxLayout()
        clr_hdr.addWidget(_lbl("UI COLOUR  —  drag the handle", 8,
                               color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        clr_hdr.addStretch()
        df_btn = QPushButton("DEFAULT")
        df_btn.setFixedSize(64, 20)
        df_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        df_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        df_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        df_btn.clicked.connect(lambda: self._set_color(DEFAULT_UI_COLOR))
        clr_hdr.addWidget(df_btn)
        lay.addLayout(clr_hdr)

        self._initial_color = (ui_color or DEFAULT_UI_COLOR).strip().lower()
        self._sel_color     = self._initial_color
        self.on_preview     = None   # callable(hex) — live preview; MainWindow wires it

        self._wheel = HueWheel(self._sel_color)
        wheel_row = QHBoxLayout()
        wheel_row.addStretch(); wheel_row.addWidget(self._wheel); wheel_row.addStretch()
        lay.addLayout(wheel_row)
        self._wheel.hue_picked.connect(self._on_wheel_pick)
        self._wheel.hue_committed.connect(self._on_wheel_commit)

        self._hex_input = QLineEdit(self._sel_color)
        self._hex_input.setPlaceholderText("#00d4ff   (custom hex colour)")
        self._hex_input.setFont(QFont("Courier New", 10))
        self._hex_input.setFixedHeight(28)
        self._hex_input.setStyleSheet(_fs)
        self._hex_input.textEdited.connect(self._on_hex_edited)
        lay.addWidget(self._hex_input)

        lay.addSpacing(6)
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)

        save_btn = QPushButton("▸  APPLY CHANGES")
        save_btn.setFixedHeight(34)
        save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setFont(QFont("Courier New", 9))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel_btn.clicked.connect(self._cancel)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

    # ── voice selection & preview ────────────────────────────────────────────
    def _get_voice_desc(self, name: str) -> str:
        from memory.config_manager import VOICE_OPTIONS
        entry = VOICE_OPTIONS.get(name, {})
        lbl = entry.get("label", name)
        desc = entry.get("desc", "")
        return f"▸ {lbl} — {desc}"

    def _on_voice_pick(self, name: str):
        self._sel_voice = name
        self._refresh_voice_btns()
        if hasattr(self, "_voice_desc"):
            self._voice_desc.setText(self._get_voice_desc(name))

    def _refresh_voice_btns(self):
        """Highlight the selected voice pill; dim the rest."""
        for name, b in self._voice_btns.items():
            on = (name == self._sel_voice)
            b.setChecked(on)
            if on:
                b.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                b.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_MED};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
                """)

    def _on_rate_pick(self, rate_val: str):
        self._sel_rate = rate_val
        self._refresh_rate_btns()

    def _refresh_rate_btns(self):
        for rate_val, b in getattr(self, "_rate_btns", {}).items():
            on = (rate_val == getattr(self, "_sel_rate", "+15%"))
            b.setChecked(on)
            if on:
                b.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                b.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_MED};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
                """)

    def _test_voice(self):
        """Play a quick voice preview through the centralized UnifiedVoiceManager."""
        from core.voice_manager import get_voice_manager
        from memory.config_manager import get_response_language
        rate = getattr(self, "_sel_rate", "+0%")
        active_lang = get_response_language()
        preview_text = (
            "நிமோ குரல் அமைப்பு தயாராக உள்ளது, பாஸ்."
            if active_lang == "ta" or "tamil" in (self._sel_voice or "").lower()
            else f"NIMO voice synthesis online. Profile {self._sel_voice} calibrated."
        )
        get_voice_manager().speak_preview(self._sel_voice, preview_text, rate=rate)

    # ── colour flow ──────────────────────────────────────────────────────────
    def _set_color(self, hx: str, update_wheel: bool = True, preview: bool = True):
        """Updates the selected colour; hex box + wheel stay in sync, theme is live-previewed."""
        self._sel_color = hx.strip().lower()
        self._hex_input.blockSignals(True)
        self._hex_input.setText(self._sel_color)
        self._hex_input.blockSignals(False)
        if update_wheel:
            self._wheel.set_color(self._sel_color)
        if preview and self.on_preview:
            self.on_preview(self._sel_color)

    def _on_wheel_pick(self, hx: str):
        # While dragging: update the hex box, don't apply the theme yet
        self._sel_color = hx
        self._hex_input.blockSignals(True)
        self._hex_input.setText(hx)
        self._hex_input.blockSignals(False)

    def _on_wheel_commit(self, hx: str):
        # Handle released → live-preview the whole interface
        self._set_color(hx, update_wheel=False)

    def _on_hex_edited(self, text: str):
        t = text.strip().lower()
        if t.startswith("#") and len(t) == 7:
            try:
                int(t[1:], 16)
            except ValueError:
                return
            self._set_color(t, update_wheel=True, preview=True)

    def _cancel(self):
        # If a preview was applied, revert to the colour from launch
        if self.on_preview and self._sel_color != self._initial_color:
            self.on_preview(self._initial_color)
        self.hide()

    def _save(self):
        name = self._name_input.text().strip() or "NIMO"
        user = self._user_input.text().strip()
        from memory.config_manager import save_voice_rate
        save_voice_rate(getattr(self, "_sel_rate", "+15%"))
        self.saved.emit(name, user, self._sel_color or DEFAULT_UI_COLOR, self._sel_voice)
        self.hide()

    def hideEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        super().hideEvent(e)


class PluginManagerOverlay(QWidget):
    """Floating overlay — lists discovered plugins with per-plugin ON/OFF toggles."""

    _OW = 420

    def __init__(self, plugins: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginManagerOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🧩  PLUGIN MANAGER")
        hdr.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        if not plugins:
            empty = QLabel("No plugins found in /plugins.")
            empty.setFont(QFont("Courier New", 8))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(empty)

        for p in plugins:
            lay.addLayout(self._build_row(p))

        lay.addSpacing(4)
        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(QFont("Courier New", 9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.hide)
        lay.addWidget(close_btn)
        self.adjustSize()

    def _build_row(self, p: dict) -> QHBoxLayout:
        row = QHBoxLayout(); row.setSpacing(6)

        label_text = p["name"] if p["valid"] else f"{p['name']}  (⚠ {p['file']})"
        lbl = QLabel(label_text)
        lbl.setFont(QFont("Courier New", 8))
        lbl.setStyleSheet(f"color: {C.TEXT if p['valid'] else C.TEXT_DIM}; background: transparent;")
        lbl.setToolTip(p["description"] if p["valid"] else p["error"])
        lbl.setWordWrap(False)
        row.addWidget(lbl, stretch=1)

        btn = QPushButton()
        btn.setFixedSize(72, 24)
        btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        if not p["valid"]:
            btn.setText("BROKEN")
            btn.setEnabled(False)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
            """)
        else:
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._style_toggle(btn, p["enabled"])
            btn.clicked.connect(lambda _, name=p["name"], b=btn: self._toggle(name, b))
        row.addWidget(btn)
        return row

    def _style_toggle(self, btn: QPushButton, enabled: bool):
        if enabled:
            btn.setText("ON")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            btn.setText("OFF")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
            """)

    def _toggle(self, name: str, btn: QPushButton):
        from memory.config_manager import get_plugin_enabled, save_plugin_enabled
        new_val = not get_plugin_enabled(name)
        save_plugin_enabled(name, new_val)
        self._style_toggle(btn, new_val)


class _HudOverlay(QWidget):
    """Base for the floating panels placed by hand over the HUD.

    They are children of the central widget but sit in no layout, so Qt never
    invalidates the region they occupy when they hide or shrink: the HUD keeps
    painting around them and their last frame stays on screen as a ghost. Any
    overlay positioned with _centre_overlay needs this."""

    def hideEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            # Repaint exactly what we were covering, before we stop covering it.
            p.update(self.geometry())
        super().hideEvent(e)

    def closeEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        super().closeEvent(e)


class ConfirmBanner(_HudOverlay):
    """The gate in front of an action that cannot be taken back.

    The old confirmation was a tool parameter the model filled in itself, which
    means it confirmed its own shutdown requests. This is the interface asking,
    and the answer travels from a human finger to core/confirm.py without the
    model in the loop. Nothing blocks while it is up: the assistant keeps
    talking, so this costs no latency — unlike the old gate, which spent two
    tool round trips on every power command."""

    answered = pyqtSignal(bool)
    _OW = 430

    def __init__(
        self,
        title: str,
        detail: str,
        parent=None,
        confirm_label: str = "▸  CONFIRM",
        cancel_label: str = "CANCEL",
        confirmation_id: str = "",
    ):
        super().__init__(parent)
        self.confirmation_id = confirmation_id
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ConfirmBanner {{
                background: rgba(14, 3, 0, 250);
                border: 1px solid {C.ACC};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(8)
        lay.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
        inner_w = self._OW - 40

        hdr = QLabel("⚠  CONFIRM")
        hdr.setFixedWidth(inner_w)
        hdr.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.ACC}; background: transparent;")
        lay.addWidget(hdr)

        ttl = QLabel(title)
        ttl.setWordWrap(True)
        ttl.setFixedWidth(inner_w)
        ttl.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        ttl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        lay.addWidget(ttl)

        if detail:
            dtl = QLabel(detail)
            dtl.setWordWrap(True)
            dtl.setFixedWidth(inner_w)
            dtl.setFont(QFont("Courier New", 8))
            dtl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            dtl.adjustSize()
            lay.addWidget(dtl)

        hint = QLabel("Voice or click: say 'Confirm' / 'Cancel' or press a button below")
        hint.setWordWrap(True)
        hint.setFixedWidth(inner_w)
        hint.setFont(QFont("Courier New", 7))
        hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addWidget(hint)

        row = QHBoxLayout(); row.setSpacing(8)

        yes = QPushButton(confirm_label or "▸  CONFIRM")
        yes.setFixedHeight(32)
        yes.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        yes.setCursor(Qt.CursorShape.PointingHandCursor)
        yes.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.ACC};
                border: 1px solid {C.ACC}; border-radius: 3px; }}
            QPushButton:hover {{ background: rgba(255,107,0,40); }}
        """)
        yes.clicked.connect(lambda: self.answered.emit(True))
        row.addWidget(yes)
        self.confirm_btn = yes

        no = QPushButton(cancel_label or "CANCEL")
        no.setFixedHeight(32)
        no.setFont(QFont("Courier New", 9))
        no.setCursor(Qt.CursorShape.PointingHandCursor)
        no.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        no.clicked.connect(lambda: self.answered.emit(False))
        row.addWidget(no)
        self.cancel_btn = no
        lay.addLayout(row)

        # Default focus on CANCEL: if someone hits Enter without reading, the
        # safe answer wins.
        no.setDefault(True)
        no.setFocus()


class AudioDeviceOverlay(_HudOverlay):
    """Choose which microphone JARVIS listens to and which speakers it uses.

    Both audio streams used to open with no `device=` at all, so they always
    took the OS default — which on Windows moves by itself the moment a headset
    is plugged in. 'JARVIS can't hear me' is usually 'JARVIS is listening to the
    webcam'."""

    picked = pyqtSignal()      # emitted after Apply, when something changed
    _OW = 460

    def __init__(self, parent=None):
        super().__init__(parent)
        from core.audio_devices import list_devices, DEFAULT_LABEL
        from memory.config_manager import get_input_device, get_output_device

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            AudioDeviceOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🎧  AUDIO DEVICES")
        hdr.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        _combo_css = (
            f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
            f"QComboBox:hover {{ border-color: {C.BORDER_B}; }}"
            f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
            f"selection-background-color: {C.PRI_GHO}; border: 1px solid {C.BORDER}; }}"
        )

        def _row(label: str, kind: str, current: str) -> QComboBox:
            cap = QLabel(label)
            cap.setFont(QFont("Courier New", 8))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)

            box = QComboBox()
            box.setFont(QFont("Courier New", 9))
            box.setFixedHeight(30)
            box.setStyleSheet(_combo_css)
            # The list is served from a cache warmed on a background thread at
            # startup, so opening this panel never blocks the Qt thread on the
            # host audio API.
            box.addItem(DEFAULT_LABEL, "")
            for name in list_devices(kind):
                box.addItem(name, name)
            idx = box.findData(current) if current else 0
            box.setCurrentIndex(idx if idx >= 0 else 0)
            if current and idx < 0:
                # Saved device is not plugged in right now. Show it rather than
                # silently resetting the user's choice to default.
                box.addItem(f"{current}  (not connected)", current)
                box.setCurrentIndex(box.count() - 1)
            lay.addWidget(box)
            return box

        self._in_box  = _row("MICROPHONE — what JARVIS hears you with",
                             "input", get_input_device())
        lay.addSpacing(4)
        self._out_box = _row("SPEAKERS — what JARVIS talks through",
                             "output", get_output_device())

        note = QLabel("Applying reconnects the session. Your conversation is kept.")
        note.setWordWrap(True)
        note.setFont(QFont("Courier New", 7))
        note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addSpacing(6)
        lay.addWidget(note)

        row = QHBoxLayout(); row.setSpacing(8)
        ok = QPushButton("▸  APPLY")
        ok.setFixedHeight(32)
        ok.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """)
        ok.clicked.connect(self._apply)
        row.addWidget(ok)

        cancel = QPushButton("CLOSE")
        cancel.setFixedHeight(32)
        cancel.setFont(QFont("Courier New", 9))
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel.clicked.connect(self.hide)
        row.addWidget(cancel)
        lay.addLayout(row)

    def _apply(self):
        from memory.config_manager import (
            get_input_device, get_output_device,
            save_input_device, save_output_device,
        )
        new_in  = self._in_box.currentData()  or ""
        new_out = self._out_box.currentData() or ""
        changed = (new_in != get_input_device()) or (new_out != get_output_device())
        save_input_device(new_in)
        save_output_device(new_out)
        self.hide()
        # Only rebuild the session if something actually moved — a no-op Apply
        # should not cost a reconnect.
        if changed:
            self.picked.emit()


class TelegramOverlay(_HudOverlay):
    """Setup and control the Telegram Remote Control Bot."""

    _OW = 480

    def __init__(self, parent=None, on_update=None):
        super().__init__(parent)
        from memory.config_manager import get_telegram_config, save_telegram_config
        self._on_update = on_update

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            TelegramOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(8)

        # Header
        hdr = QLabel("✈  TELEGRAM REMOTE CONTROL")
        hdr.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        desc = QLabel(
            "Command NIMO from your phone via your own Telegram Bot. "
            "Send natural language directives, receive live screenshots, and trigger security protocols from anywhere."
        )
        desc.setWordWrap(True)
        desc.setFont(QFont("Courier New", 7))
        desc.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        lay.addWidget(desc)

        cfg = get_telegram_config()

        # Status row
        from core.telegram_bot import get_telegram_bot
        bot = get_telegram_bot()
        is_active = bot.is_running if bot else False
        self._status_lbl = QLabel("● STATUS: ONLINE (Polling)" if is_active else "○ STATUS: OFFLINE (Stopped)")
        self._status_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._status_lbl.setStyleSheet(f"color: {C.GREEN if is_active else C.TEXT_DIM}; background: transparent;")
        lay.addWidget(self._status_lbl)

        # Token input
        lbl_tok = QLabel("TELEGRAM BOT TOKEN (From @BotFather):")
        lbl_tok.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        lbl_tok.setStyleSheet(f"color: {C.TEXT_DIM};")
        lay.addWidget(lbl_tok)

        self._token_in = QLineEdit()
        self._token_in.setText(cfg.get("token", ""))
        self._token_in.setPlaceholderText("e.g. 123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ")
        self._token_in.setStyleSheet(f"""
            QLineEdit {{
                background: {C.PANEL}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                padding: 6px; font-family: 'Courier New'; font-size: 8pt;
            }}
            QLineEdit:focus {{ border-color: {C.PRI}; }}
        """)
        lay.addWidget(self._token_in)

        # Chat ID input
        lbl_cid = QLabel("ALLOWED CHAT ID (Leave blank to auto-pair on first message):")
        lbl_cid.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        lbl_cid.setStyleSheet(f"color: {C.TEXT_DIM};")
        lay.addWidget(lbl_cid)

        self._cid_in = QLineEdit()
        self._cid_in.setText(cfg.get("chat_id", ""))
        self._cid_in.setPlaceholderText("Optional: e.g. 987654321")
        self._cid_in.setStyleSheet(f"""
            QLineEdit {{
                background: {C.PANEL}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                padding: 6px; font-family: 'Courier New'; font-size: 8pt;
            }}
            QLineEdit:focus {{ border-color: {C.PRI}; }}
        """)
        lay.addWidget(self._cid_in)

        lay.addSpacing(6)

        # Action Buttons
        row_act = QHBoxLayout(); row_act.setSpacing(6)

        save_btn = QPushButton("▸ SAVE & START BOT")
        save_btn.setFixedHeight(30)
        save_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"""
            QPushButton {{ background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """)
        save_btn.clicked.connect(self._save_and_start)
        row_act.addWidget(save_btn)

        stop_btn = QPushButton("STOP BOT")
        stop_btn.setFixedHeight(30)
        stop_btn.setFont(QFont("Courier New", 8))
        stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        stop_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.ACC};
                border: 1px solid {C.ACC}; border-radius: 3px; }}
            QPushButton:hover {{ background: rgba(255,107,0,40); }}
        """)
        stop_btn.clicked.connect(self._stop_bot)
        row_act.addWidget(stop_btn)

        lay.addLayout(row_act)

        row_foot = QHBoxLayout(); row_foot.setSpacing(6)
        test_btn = QPushButton("TEST PING")
        test_btn.setFixedHeight(28)
        test_btn.setFont(QFont("Courier New", 7))
        test_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        test_btn.clicked.connect(self._test_ping)
        row_foot.addWidget(test_btn)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(28)
        close_btn.setFont(QFont("Courier New", 7))
        close_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.hide)
        row_foot.addWidget(close_btn)

        lay.addLayout(row_foot)

    def _save_and_start(self):
        from memory.config_manager import save_telegram_config
        from core.telegram_bot import get_telegram_bot, init_telegram_bot
        token = self._token_in.text().strip()
        chat_id = self._cid_in.text().strip()
        if not token:
            self._status_lbl.setText("⚠ TOKEN REQUIRED")
            self._status_lbl.setStyleSheet(f"color: {C.ACC};")
            return
        save_telegram_config(token, chat_id, enabled=True)
        bot = get_telegram_bot()
        if bot:
            bot.update_credentials(token, chat_id)
            bot.start()
        else:
            bot = init_telegram_bot()
            if bot:
                bot.start()
        self._status_lbl.setText("● STATUS: ONLINE (Polling)")
        self._status_lbl.setStyleSheet(f"color: {C.GREEN};")
        if self._on_update:
            self._on_update(token, chat_id, True)

    def _stop_bot(self):
        from memory.config_manager import save_telegram_config
        from core.telegram_bot import get_telegram_bot
        token = self._token_in.text().strip()
        chat_id = self._cid_in.text().strip()
        save_telegram_config(token, chat_id, enabled=False)
        bot = get_telegram_bot()
        if bot:
            bot.stop()
        self._status_lbl.setText("○ STATUS: OFFLINE (Stopped)")
        self._status_lbl.setStyleSheet(f"color: {C.TEXT_DIM};")
        if self._on_update:
            self._on_update(token, chat_id, False)

    def _test_ping(self):
        from core.telegram_bot import send_telegram_alert
        token = self._token_in.text().strip()
        chat_id = self._cid_in.text().strip()
        if not token or not chat_id:
            self._status_lbl.setText("⚠ Pair with phone first or enter Chat ID")
            self._status_lbl.setStyleSheet(f"color: {C.ACC};")
            return
        ok = send_telegram_alert("🤖 NIMO Telemetry Link: Test ping acknowledged. Workstation is operational, Boss.")
        if ok:
            self._status_lbl.setText("✔ Ping delivered to Telegram!")
            self._status_lbl.setStyleSheet(f"color: {C.GREEN};")
        else:
            self._status_lbl.setText("❌ Ping failed — check Token and Chat ID")
            self._status_lbl.setStyleSheet(f"color: {C.ACC};")


class MemoryOverlay(_HudOverlay):
    """Everything JARVIS has stored about you, and when it learned it.

    Memory used to be a 2200-character store that deleted its oldest entries
    when full and mentioned it only on stdout. The cap is gone; this panel is
    the other half of that change — a memory you cannot inspect is a memory you
    cannot trust, and 'delete' has to be something the person can do."""

    _OW = 520

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            MemoryOverlay {{
                background: rgba(0, 6, 10, 246);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(20, 16, 20, 16)
        self._lay.setSpacing(5)
        self._rebuild()

    def _clear_layout(self):
        """Take every item out of the layout and detach it from the widget tree
        in this call.

        deleteLater() on its own is not enough: it queues destruction for the
        next event-loop pass, and until then the old rows are still children of
        this widget and still paint — which is what drew half of the previous
        panel over the new one. setParent(None) removes them from the tree now;
        deleteLater() then frees them safely."""
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w is not None:
                # hide() stops it painting in this frame; deleteLater() frees it
                # safely afterwards. setParent(None) would also stop the paint,
                # but it turns the widget into a top-level window for the moment
                # between the two calls, which is not something to leave lying
                # around inside a click handler.
                w.hide()
                w.deleteLater()
                continue
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    si = sub.takeAt(0)
                    sw = si.widget()
                    if sw is not None:
                        sw.hide()
                        sw.deleteLater()
                sub.deleteLater()

    def _settle(self, before):
        """Size the panel to its content, re-centre it, and repaint what the old
        size covered.

        The re-size has to happen here rather than at the end of _rebuild
        because Qt has not polished the freshly-created children at that point,
        so the size hint it would read is the empty-layout one. Measured: a
        first adjustSize() returned 32 px for a panel whose content needed 155,
        and a second call — after the same widgets had been through the event
        loop — returned 155. So this runs twice: once now, once on the next
        turn, from _rebuild.

        The re-centre and the repaint are needed because the overlay is placed
        by hand and is in no layout: shrinking it leaves it off-centre and
        leaves its former pixels on screen, since nothing tells the parent that
        region changed. The repaint has to cover the union of the old and new
        rectangles."""
        self._lay.invalidate()
        self._lay.activate()
        self.updateGeometry()
        self.adjustSize()

        p = self.parentWidget()
        if p is None:
            self.update()
            return
        self.move(max(0, (p.width()  - self.width())  // 2),
                  max(0, (p.height() - self.height()) // 2))
        p.update(before.united(self.geometry()))
        self.update()

    def _rebuild(self):
        before = self.geometry()
        self._clear_layout()

        from memory.memory_manager import all_entries_for_ui

        hdr = QLabel("🧠  WHAT JARVIS REMEMBERS")
        hdr.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._lay.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        self._lay.addWidget(sep)

        rows = all_entries_for_ui()

        cap = QLabel(f"{len(rows)} stored facts — newest first. "
                     f"Nothing here is sent anywhere; it lives in "
                     f"memory/long_term.json on this machine.")
        cap.setWordWrap(True)
        cap.setFont(QFont("Courier New", 7))
        cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._lay.addWidget(cap)

        if not rows:
            empty = QLabel("Nothing stored yet.")
            empty.setFont(QFont("Courier New", 9))
            empty.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            self._lay.addWidget(empty)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFixedHeight(min(420, 34 * len(rows) + 10))
            scroll.setStyleSheet(
                f"QScrollArea {{ border: 1px solid {C.BORDER}; border-radius: 3px; "
                f"background: transparent; }}"
            )
            inner = QWidget()
            ilay  = QVBoxLayout(inner)
            ilay.setContentsMargins(6, 6, 6, 6)
            ilay.setSpacing(3)

            for r in rows:
                line = QHBoxLayout(); line.setSpacing(6)
                txt = QLabel(f"<b>{r['key'].replace('_', ' ')}</b> "
                             f"<span style='color:{C.TEXT_MED}'>— {r['value']}</span>")
                txt.setWordWrap(True)
                txt.setFont(QFont("Courier New", 8))
                txt.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
                line.addWidget(txt, 1)

                meta = QLabel(f"{r['category'][:4]} · {r['updated'] or '—'}")
                meta.setFont(QFont("Courier New", 7))
                meta.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
                line.addWidget(meta)

                rm = QPushButton("✕")
                rm.setFixedSize(20, 20)
                rm.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
                rm.setCursor(Qt.CursorShape.PointingHandCursor)
                rm.setToolTip("Forget this")
                rm.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.RED}; border-color: {C.RED}; }}
                """)
                rm.clicked.connect(
                    lambda _=False, c=r["category"], k=r["key"]: self._forget(c, k))
                line.addWidget(rm)

                holder = QWidget()
                holder.setLayout(line)
                ilay.addWidget(holder)

            ilay.addStretch()
            scroll.setWidget(inner)
            self._lay.addWidget(scroll)

        close = QPushButton("CLOSE")
        close.setFixedHeight(30)
        close.setFont(QFont("Courier New", 9))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close.clicked.connect(self.hide)
        self._lay.addWidget(close)

        self._settle(before)
        # …and again once Qt has polished the new children, because the size
        # hint is not final until then. Harmless when the first pass already
        # got it right: _settle is idempotent.
        QTimer.singleShot(0, lambda g=before: self._settle(g))

    def _forget(self, category: str, key: str):
        from memory.memory_manager import forget
        forget(key, category)
        # Rebuild on the NEXT event-loop turn, not inside this click handler.
        # The rebuild destroys the very ✕ button that emitted this signal, and
        # Qt is entitled to touch the sender after a slot returns; tearing it
        # down mid-emission is how a widget ends up half-alive on screen.
        QTimer.singleShot(0, self._rebuild)


class ClipboardPanel(QWidget):
    """Floating panel shown when text is copied — offers quick Jarvis actions."""

    action_requested = pyqtSignal(str)
    _W, _H = 326, 112

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ClipboardPanel {{
                background: rgba(0, 8, 14, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)
        self._clip_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 7)
        lay.setSpacing(4)

        hdr = QHBoxLayout(); hdr.setSpacing(4)
        icon_lbl = QLabel("◈  CLIPBOARD DETECTED")
        icon_lbl.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        icon_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        hdr.addWidget(icon_lbl); hdr.addStretch()
        x_btn = QPushButton("✕")
        x_btn.setFixedSize(16, 16)
        x_btn.setFont(QFont("Courier New", 8))
        x_btn.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        x_btn.clicked.connect(self.hide)
        hdr.addWidget(x_btn)
        lay.addLayout(hdr)

        self._preview = QLabel()
        self._preview.setFont(QFont("Courier New", 8))
        self._preview.setStyleSheet(f"""
            color: {C.TEXT}; background: {C.PANEL2};
            border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
        """)
        self._preview.setWordWrap(False)
        self._preview.setFixedHeight(28)
        lay.addWidget(self._preview)

        btn_row = QHBoxLayout(); btn_row.setSpacing(4)
        _bs = (f"QPushButton {{ background: {C.PANEL2}; color: {C.TEXT_MED}; "
               f"border: 1px solid {C.BORDER}; border-radius: 2px; }}"
               f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}")
        for label, cmd_fmt in [
            ("TRANSLATE", "Translate this text to English: {text}"),
            ("SUMMARISE", "Summarise this: {text}"),
            ("EXPLAIN",   "Explain this: {text}"),
            ("FIX",       "Fix grammar and spelling: {text}"),
        ]:
            b = QPushButton(label)
            b.setFixedHeight(22)
            b.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_bs)
            b.clicked.connect(lambda _, c=cmd_fmt: self._trigger(c))
            btn_row.addWidget(b)
        lay.addLayout(btn_row)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.hide)
        self.hide()

    def _trigger(self, cmd_fmt: str):
        if self._clip_text:
            self.action_requested.emit(cmd_fmt.format(text=self._clip_text[:800]))
        self.hide()

    def show_clipboard(self, text: str):
        self._clip_text = text
        preview = text[:58].replace('\n', ' ')
        if len(text) > 58:
            preview += "…"
        self._preview.setText(f'"{preview}"')
        self.show(); self.raise_()
        self._dismiss_timer.start(8000)


class PluginSettingsOverlay(QWidget):
    """Floating overlay — renders per-plugin settings forms.

    Fully generic: it iterates the settings schemas a plugin declared via its
    PLUGIN_SETTINGS constant (delivered by PluginRegistry.settings_schemas) and
    builds a form for each. It knows NOTHING about any specific plugin, so the
    core stays clean and plugins remain pure drop-in — install a plugin that
    declares fields (e.g. the 3D-printer suite) and its section appears here;
    install none and this panel simply says there's nothing to configure.
    """

    _test_done = pyqtSignal(str, bool, str)   # namespace, ok, message
    _OW = 460

    def __init__(self, sections: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginSettingsOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self._sections = sections or []
        self._widgets: dict[tuple, object] = {}    # (namespace, key) -> input widget
        self._types:   dict[tuple, str]    = {}     # (namespace, key) -> field type
        self._status_labels: dict[str, QLabel] = {} # namespace -> status QLabel
        self._test_done.connect(self._on_test_done)

        self._fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
                    f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
                    f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(8)

        root.addWidget(self._lbl("⚙  PLUGIN SETTINGS", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        root.addWidget(sep)

        if not self._sections:
            root.addWidget(self._lbl(
                "No configurable plugins are installed.\nDrop a plugin that needs "
                "settings (like the 3D-printer suite) into the plugins folder and "
                "it will show up here.", 9, color=C.TEXT_DIM))
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setStyleSheet("QScrollArea { background: transparent; }")
            inner = QWidget()
            inner.setStyleSheet("background: transparent;")
            form = QVBoxLayout(inner)
            form.setContentsMargins(0, 0, 6, 0)
            form.setSpacing(6)
            for sec in self._sections:
                self._build_section(form, sec)
            form.addStretch(1)
            scroll.setWidget(inner)
            root.addWidget(scroll, 1)

        # ── bottom buttons ───────────────────────────────────────────────────
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        if self._sections:
            save_btn = QPushButton("▸  SAVE")
            save_btn.setFixedHeight(34)
            save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
            save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            save_btn.setStyleSheet(f"""
                QPushButton {{ background: transparent; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
                QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
            """)
            save_btn.clicked.connect(self._save_all)
            btn_row.addWidget(save_btn)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(34)
        close_btn.setFont(QFont("Courier New", 9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.hide)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    # ── helpers ───────────────────────────────────────────────────────────────
    def _lbl(self, txt, fs=9, bold=False, color=C.PRI,
             align=Qt.AlignmentFlag.AlignLeft):
        w = QLabel(txt); w.setAlignment(align); w.setWordWrap(True)
        w.setFont(QFont("Courier New", fs,
                        QFont.Weight.Bold if bold else QFont.Weight.Normal))
        w.setStyleSheet(f"color: {color}; background: transparent;")
        return w

    def _build_section(self, form: QVBoxLayout, sec: dict):
        ns     = sec.get("namespace") or sec.get("plugin") or "plugin"
        title  = sec.get("title") or ns
        fields = sec.get("fields") or []
        values = sec.get("values") or {}

        form.addSpacing(4)
        form.addWidget(self._lbl(title, 10, True, C.PRI))

        for field in fields:
            if not isinstance(field, dict) or not field.get("key"):
                continue
            key   = field["key"]
            ftype = (field.get("type") or "text").lower()
            label = field.get("label") or key
            default = field.get("default")
            stored  = values.get(key, default)

            form.addWidget(self._lbl(label.upper(), 8, color=C.TEXT_DIM))

            if ftype == "choice":
                w = QComboBox()
                w.addItems([str(o) for o in field.get("options", [])])
                w.setFont(QFont("Courier New", 9))
                w.setFixedHeight(30)
                w.setStyleSheet(
                    f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
                    f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 8px; }}"
                    f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
                    f"selection-background-color: {C.PRI_GHO}; }}")
                if stored is not None:
                    w.setCurrentText(str(stored))
            elif ftype == "toggle":
                w = QPushButton()
                w.setCheckable(True)
                w.setChecked(bool(stored))
                w.setFixedHeight(28)
                w.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
                w.setCursor(Qt.CursorShape.PointingHandCursor)
                self._style_toggle(w)
                w.toggled.connect(lambda _=False, b=w: self._style_toggle(b))
            else:  # text / password
                w = QLineEdit("" if stored is None else str(stored))
                w.setFont(QFont("Courier New", 10))
                w.setFixedHeight(30)
                w.setStyleSheet(self._fs)
                if field.get("placeholder"):
                    w.setPlaceholderText(str(field["placeholder"]))
                if ftype == "password":
                    w.setEchoMode(QLineEdit.EchoMode.Password)

            self._widgets[(ns, key)] = w
            self._types[(ns, key)]   = ftype
            form.addWidget(w)

        # optional test/connect action button + status line
        action = sec.get("action")
        if isinstance(action, dict) and callable(action.get("run")):
            form.addSpacing(2)
            ab = QPushButton(str(action.get("label") or "TEST"))
            ab.setFixedHeight(30)
            ab.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            ab.setCursor(Qt.CursorShape.PointingHandCursor)
            ab.setStyleSheet(f"""
                QPushButton {{ background: #00091a; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
                QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
            """)
            ab.clicked.connect(lambda _=False, n=ns: self._run_action(n))
            form.addWidget(ab)

        status = self._lbl("", 8, color=C.TEXT_DIM)
        self._status_labels[ns] = status
        form.addWidget(status)

        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {C.BORDER}; margin: 4px 0;")
        form.addWidget(line)

    def _style_toggle(self, btn: QPushButton):
        on = btn.isChecked()
        btn.setText("ON" if on else "OFF")
        if on:
            btn.setStyleSheet(f"QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; "
                              f"border: 1px solid {C.PRI}; border-radius: 3px; }}")
        else:
            btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.TEXT_MED}; "
                              f"border: 1px solid {C.BORDER}; border-radius: 3px; }}")

    # ── data ──────────────────────────────────────────────────────────────────
    def _gather(self, ns: str) -> dict:
        out = {}
        for (n, key), w in self._widgets.items():
            if n != ns:
                continue
            t = self._types.get((n, key), "text")
            if t == "choice":
                out[key] = w.currentText()
            elif t == "toggle":
                out[key] = w.isChecked()
            else:
                out[key] = w.text().strip()
        return out

    def _save_ns(self, ns: str):
        from memory.config_manager import save_plugin_config
        save_plugin_config(ns, self._gather(ns))

    def _save_all(self):
        for sec in self._sections:
            ns = sec.get("namespace") or sec.get("plugin")
            if ns:
                self._save_ns(ns)
                lbl = self._status_labels.get(ns)
                if lbl:
                    lbl.setText("Saved ✓")
                    lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")

    def _run_action(self, ns: str):
        sec = next((s for s in self._sections
                    if (s.get("namespace") or s.get("plugin")) == ns), None)
        if not sec:
            return
        run_fn = (sec.get("action") or {}).get("run")
        if not callable(run_fn):
            return
        self._save_ns(ns)                 # persist what the user typed before testing
        values = self._gather(ns)
        lbl = self._status_labels.get(ns)
        if lbl:
            lbl.setText("Testing…")
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")

        def worker():
            try:
                res = run_fn(values)
                if isinstance(res, tuple) and len(res) == 2:
                    ok, msg = bool(res[0]), str(res[1])
                else:
                    ok, msg = bool(res), str(res)
            except Exception as e:
                ok, msg = False, str(e)
            self._test_done.emit(ns, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, ns: str, ok: bool, msg: str):
        lbl = self._status_labels.get(ns)
        if not lbl:
            return
        lbl.setText(msg)
        color = C.PRI if ok else "#ff6b6b"
        lbl.setStyleSheet(f"color: {color}; background: transparent;")


class RemoteKeyOverlay(QWidget):
    """Floating overlay — QR code for instant phone pairing + manual key fallback."""

    closed = pyqtSignal()

    _OW, _OH = 400, 465

    def __init__(self, url: str, key: str, auto_login_url: str = "",
                 manual_url: str = "", expiry_secs: int = 600, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            RemoteKeyOverlay {{
                background: rgba(7, 8, 14, 0.98);
                border: 1.5px solid {C.PRI};
                border-radius: 14px;
            }}
        """)
        self._expiry          = time.time() + expiry_secs
        self._on_new_key      = None
        self._auto_login_url  = auto_login_url
        self._manual_url      = manual_url or url

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(5)

        def _lbl(txt, fs=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Courier New", fs,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            w.setWordWrap(True)
            return w

        lay.addWidget(_lbl("◈  NIMO // NEURAL UPLINK  ◈", 11, True, color=C.PRI))
        lay.addWidget(_lbl("MOBILE WORKSTATION SYNCHRONIZATION", 7, False, color=C.TEXT_DIM))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 1px 0;")
        lay.addWidget(sep)

        # ── QR code ───────────────────────────────────────────────────────────
        self._qr_label = QLabel()
        self._qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._qr_label.setFixedSize(176, 176)
        self._qr_label.setStyleSheet(
            f"background: white; border: 2px solid {C.PRI_DIM}; border-radius: 10px; padding: 4px;"
        )
        qr_row = QHBoxLayout()
        qr_row.addStretch()
        qr_row.addWidget(self._qr_label)
        qr_row.addStretch()
        lay.addLayout(qr_row)

        self._update_qr(auto_login_url)

        lay.addWidget(_lbl("Scan with phone camera to connect instantly", 8, color=C.TEXT_DIM))

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; margin: 1px 0;")
        lay.addWidget(sep2)

        lay.addWidget(_lbl("Or enter manually:", 7, color=C.TEXT_DIM,
                           align=Qt.AlignmentFlag.AlignLeft))

        self._url_lbl = QLabel(self._manual_url)
        self._url_lbl.setFont(QFont("Courier New", 8))
        self._url_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        self._url_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._url_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self._url_lbl)

        self._key_lbl = QLabel(key)
        self._key_lbl.setFont(QFont("Courier New", 26, QFont.Weight.Bold))
        self._key_lbl.setStyleSheet(f"""
            color: {C.PRI};
            background: #140408;
            border: 1.5px solid {C.PRI_DIM};
            border-radius: 8px;
            padding: 6px 4px;
            letter-spacing: 10px;
        """)
        self._key_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._key_lbl)

        self._timer_lbl = QLabel()
        self._timer_lbl.setFont(QFont("Courier New", 8))
        self._timer_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._timer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._timer_lbl)

        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        new_btn = QPushButton("NEW KEY")
        new_btn.setFixedHeight(32)
        new_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.setStyleSheet(f"""
            QPushButton {{
                background: #15060b; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 5px;
                letter-spacing: 1px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; color: #ffffff; }}
        """)
        new_btn.clicked.connect(self._refresh_key)
        btn_row.addWidget(new_btn)

        close_btn = QPushButton("DISMISS")
        close_btn.setFixedHeight(32)
        close_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: #0d0f15; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 5px;
                letter-spacing: 1px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; background: #181c28; }}
        """)
        close_btn.clicked.connect(self._do_close)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        self._ctimer = QTimer(self)
        self._ctimer.timeout.connect(self._tick)
        self._ctimer.start(1000)
        self._tick()

    def set_new_key_callback(self, fn) -> None:
        self._on_new_key = fn

    def _update_qr(self, url: str) -> None:
        if not url:
            self._qr_label.setText("—")
            return
        try:
            import qrcode as _qrmod
            from io import BytesIO
            qr = _qrmod.QRCode(
                box_size=5, border=2,
                error_correction=_qrmod.constants.ERROR_CORRECT_M,
            )
            qr.add_data(url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = BytesIO()
            img.save(buf, format="PNG")
            px = QPixmap()
            px.loadFromData(buf.getvalue())
            self._qr_label.setPixmap(
                px.scaled(170, 170,
                          Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
            )
        except ImportError:
            self._qr_label.setText("pip install\nqrcode[pil]")
            self._qr_label.setFont(QFont("Courier New", 8))
            self._qr_label.setStyleSheet(
                "color: #888; background: white; border-radius: 10px; padding: 4px;"
            )
        except Exception:
            self._qr_label.setText(url[:28])
            self._qr_label.setFont(QFont("Courier New", 7))
            self._qr_label.setStyleSheet(
                f"color: {C.PRI}; background: white; border-radius: 10px; padding: 4px;"
            )

    def _tick(self):
        remaining = max(0, int(self._expiry - time.time()))
        m, s = divmod(remaining, 60)
        self._timer_lbl.setText(f"Key expires in  {m:02d}:{s:02d}")
        if remaining == 0:
            self._do_close()

    def mark_connected(self) -> None:
        """Call from any thread when a phone successfully connects."""
        self._ctimer.stop()
        self._key_lbl.setText("CONNECTED")
        self._key_lbl.setStyleSheet(f"""
            color: {C.GREEN};
            background: rgba(34,197,94,0.08);
            border: 2px solid rgba(34,197,94,0.4);
            border-radius: 8px;
            padding: 6px 4px;
            letter-spacing: 4px;
        """)
        self._qr_label.setText("✓")
        self._qr_label.setFont(QFont("Courier New", 54, QFont.Weight.Bold))
        self._qr_label.setStyleSheet(
            "color: #00ff88; background: #001a0d; border-radius: 10px;"
        )
        self._timer_lbl.setText("DEVICE UPLINK ACTIVE — NIMO READY")
        self._timer_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")

    def _refresh_key(self):
        if self._on_new_key:
            result = self._on_new_key()
            if result:
                url    = result[0]
                key    = result[1]
                auto   = result[2] if len(result) >= 3 else ""
                manual = result[3] if len(result) >= 4 else url
                self._manual_url     = manual or url
                self._url_lbl.setText(self._manual_url)
                self._key_lbl.setText(key)
                self._auto_login_url = auto
                self._update_qr(auto or url)
                self._expiry = time.time() + 600
                self._key_lbl.setStyleSheet(f"""
                    color: {C.ACC};
                    background: {C.PANEL2};
                    border: 1px solid {C.BORDER_B};
                    border-radius: 8px;
                    padding: 6px 4px;
                    letter-spacing: 10px;
                """)
                self._timer_lbl.setStyleSheet(
                    f"color: {C.TEXT_MED}; background: transparent;"
                )
                self._ctimer.start(1000)
                self._tick()

    def _do_close(self):
        self._ctimer.stop()
        self.hide()
        self.closed.emit()


class MainWindow(QMainWindow):
    _log_sig        = pyqtSignal(str)
    _state_sig      = pyqtSignal(str)
    _content_sig    = pyqtSignal(str, str)   # (title, text) — thread-safe content display
    _media_images_sig  = pyqtSignal(str, list, str)       # (query, items, error)
    _media_info_sig    = pyqtSignal(str, dict)            # (title, payload)
    _media_videos_sig  = pyqtSignal(str, list, str)       # (query, items, error)
    _media_music_sig   = pyqtSignal(str, list, bool, str) # (query, items, auto_play, error)
    _media_loading_sig = pyqtSignal(str)                  # (label)
    _media_ctrl_sig    = pyqtSignal(str, object)          # (action, req_dict) — thread-safe playback control
    _reconfig_sig   = pyqtSignal()           # trigger setup overlay from any thread
    _camera_sig     = pyqtSignal(bytes)      # show camera frame preview (small overlay)
    _cam_stream_sig = pyqtSignal(bool)       # True=start live stream, False=stop
    _cam_frame_sig  = pyqtSignal(bytes)      # live camera frame (legacy JPEG fallback)
    _cam_image_sig  = pyqtSignal(object, str)  # fast direct QImage + HUD telemetry string
    _eye_cal_sig    = pyqtSignal(bool)       # True=open 5-pt Eye Calibration, False=close
    _video_open_sig  = pyqtSignal(str, str, bool, str)  # video, title, muted, audio
    _wake_btns_sig   = pyqtSignal()          # wake state resolved off-thread
    _video_close_sig = pyqtSignal()
    _video_mute_sig  = pyqtSignal(bool)
    _video_quality_sig = pyqtSignal(int)
    _expr_showcase_sig = pyqtSignal(int)     # >0 start auto Expression Test Mode (interval ms), <=0 stop
    _clipboard_sig  = pyqtSignal(str)        # clipboard text changed (thread-safe)
    _confirm_sig    = pyqtSignal(str, str, str, str, str)   # (title, detail, confirm_label, cancel_label, confirmation_id)
    _confirm_hide_sig = pyqtSignal()
    _wake_dl_sig    = pyqtSignal(bool, str)  # wake-word install finished (ok, message)
    _quiz_sig       = pyqtSignal(str, object, object)  # (topic, questions, grader)
    _quiz_hide_sig  = pyqtSignal()
    _review_sig     = pyqtSignal(str, str, object, object)  # document review payload
    _task_sig       = pyqtSignal(str, str, str)            # (task_name, label, details)
    _task_clear_sig = pyqtSignal(bool)                     # (success)
    _gesture_sig    = pyqtSignal(str, str, bool)           # (gesture, detail, active)
    _dwell_sig      = pyqtSignal(int, int, float, float, str, bool)  # (sx, sy, progress, rem, status, visible)
    _conn_state_sig = pyqtSignal(str, str)                 # (state, detail) for synchronized HUD + Settings badge

    def write_log(self, text: str) -> None:
        """Thread-safe activity log helper directly on MainWindow (prevents slot AttributeError crashes)."""
        try:
            self._log_sig.emit(str(text))
        except Exception:
            pass

    def update_live_message(self, role: str, text: str, final: bool = False) -> None:
        """Thread-safe real-time progressive Activity Log streaming for User & NIMO."""
        try:
            if hasattr(self, "_activity_panel"):
                self._activity_panel.update_live_message(role, text, final=final)
        except Exception:
            pass

    def notify_voice_applied(self, voice_name: str, ok: bool = True, detail: str = "") -> None:
        """Thread-safe status feedback inside Settings -> Voice Synthesis after Apply."""
        try:
            if hasattr(self, "_settings_drawer"):
                msg = detail or (f"Active voice: {voice_name} ✓" if ok else f"Voice switch failed ({voice_name})")
                self._settings_drawer._voice_status_sig.emit(msg, bool(ok))
        except Exception:
            pass

    def __init__(self, face_path: str):
        super().__init__()
        self._face_path = face_path

        # Load customization from config
        _cfg = _read_full_config()
        self._assistant_name: str = (_cfg.get("assistant_name") or "NIMO").strip()
        _display = self._assistant_name.upper()

        # Apply the saved UI colour BEFORE panels/stylesheets are built
        _ui_color = (_cfg.get("ui_color") or "").strip()
        # Preserve the multi-color Iron Man / NIMO holographic palette by default;
        # ignore legacy monochrome crimson (#ff1f43) so cyan/blue/purple/magenta shine.
        if _ui_color and _ui_color.lower() not in (DEFAULT_UI_COLOR, "#ff1f43", "#00d4ff"):
            apply_ui_accent(_ui_color)

        self.setWindowTitle(f"{_display} — Your Intelligent AI Companion")
        self.setMinimumSize(_MIN_W, _MIN_H)
        screen = QApplication.primaryScreen().availableGeometry()
        win_w = min(_DEFAULT_W, max(_MIN_W, screen.width() - 40))
        win_h = min(_DEFAULT_H, max(_MIN_H, screen.height() - 40))
        self.resize(win_w, win_h)
        self.move(
            screen.x() + (screen.width() - win_w) // 2,
            screen.y() + (screen.height() - win_h) // 2,
        )

        self.on_text_command   = None
        self.on_remote_clicked = None   # callable: () -> (url, key) | None
        self.on_telegram_update = None  # callable: (token: str, chat_id: str, enabled: bool) -> None
        self._telegram_overlay = None
        self.on_interrupt      = None   # callable: () -> None — stop JARVIS mid-speech
        self.on_voice_change   = None   # callable: () -> None — rebuild session with new voice
        self.on_audio_device_change = None  # callable: () -> None — reopen audio streams
        self.on_ai_provider_change = None   # callable: () -> None — switch AI provider
        self.on_activate_nimo  = None   # callable: (api_key: str) -> dict
        self.on_deactivate_nimo = None  # callable: (remove_key: bool) -> dict
        self.on_test_gemini_key = None  # callable: (api_key: str) -> dict
        self.get_connection_state = None # callable: () -> str
        self._confirm_overlay  = None   # live ConfirmBanner, if one is on screen
        self.get_plugins       = None   # callable: () -> list[dict], set by JarvisLive
        self.get_plugin_settings = None # callable: () -> list[dict] settings schemas, set by JarvisLive
        self.on_wake_toggle    = None   # callable: (enable: bool) -> str, set by JarvisLive
        self.on_wake_manual    = None   # callable: () -> None — manual sleep/wake
        self.on_push_to_talk   = None   # callable: (enable: bool) -> str scope
        self.on_gesture_toggle = None   # callable: (enable: bool) -> bool active
        self.ptt_hold          = None   # callable: (held: bool) -> None — windowed chord
        self.wake_get_state    = None   # callable: () -> dict {enabled, awake, ready}
        self._muted            = False
        self._current_file: str | None = None
        self._remote_overlay: RemoteKeyOverlay | None = None
        self._customize_overlay: CustomizeOverlay | None = None

        central = QWidget()
        central.setStyleSheet("background: #040614;")
        self.setCentralWidget(central)
        self.setAcceptDrops(True)

        # Fullscreen edge-to-edge layout: original Kawaii 3D stage fills 100% x 100% of window!
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.hud = HudCanvas(face_path, _display)
        self.hud.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._content_panel = self._build_content_panel()
        self._quiz_panel = self._build_quiz_panel()

        # Live camera container — replaces HUD when camera stream is active
        _cam_cont = QWidget()
        _cam_cont.setStyleSheet("background: #000308;")
        _cam_v = QVBoxLayout(_cam_cont)
        _cam_v.setContentsMargins(0, 0, 0, 0)
        _cam_v.setSpacing(0)
        _cam_hdr = QHBoxLayout()
        _cam_hdr.setContentsMargins(8, 5, 8, 5)
        self._cam_title = QLabel("◈  CAMERA FEED")
        self._cam_title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._cam_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _cam_hdr.addWidget(self._cam_title)
        self._cam_metrics_lbl = QLabel("")
        self._cam_metrics_lbl.setFont(QFont("Courier New", 8))
        self._cam_metrics_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
        _cam_hdr.addWidget(self._cam_metrics_lbl)
        _cam_hdr.addStretch()
        _cam_x = QPushButton("✕  CLOSE")
        _cam_x.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_x.setCursor(Qt.CursorShape.PointingHandCursor)
        _cam_x.setStyleSheet(f"""
            QPushButton {{
                color: {C.TEXT_DIM}; background: transparent;
                border: none; padding: 2px 6px;
            }}
            QPushButton:hover {{ color: {C.PRI}; }}
        """)
        _cam_x.clicked.connect(self._stop_camera_and_tracking)
        _cam_hdr.addWidget(_cam_x)
        _cam_v.addLayout(_cam_hdr)
        self._cam_live_lbl = QLabel()
        self._cam_live_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cam_live_lbl.setStyleSheet("background: transparent;")
        self._cam_live_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        _cam_v.addWidget(self._cam_live_lbl, stretch=1)

        # ── Video surface ────────────────────────────────────────────────
        # Built exactly like the camera page above and stacked beside it,
        # because it is the same idea: something takes the centre of the HUD
        # for a while and then gives it back. Sharing the stack rather than
        # inventing a second mechanism means the avatar, the camera and a video
        # can never be on screen at once.
        self._video_split = False        # is the sound a separate stream?
        self._video_auto_muted = False   # did JARVIS close the mic, or the user?
        # A plain flag rather than reading the widget. video_is_playing() is
        # called from plugin threads, and reading a widget's state from one is
        # not something to rely on; an attribute is.
        self._video_on = False
        self._video_cont = QWidget()
        self._video_cont.setStyleSheet(f"background: {C.BG};")
        _vid_v = QVBoxLayout(self._video_cont)
        _vid_v.setContentsMargins(8, 6, 8, 8)
        _vid_v.setSpacing(4)

        _vid_hdr = QHBoxLayout()
        self._video_title = QLabel("▶  VIDEO")
        self._video_title.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        self._video_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _vid_hdr.addWidget(self._video_title)
        _vid_hdr.addStretch()

        def _vid_btn(text: str) -> QPushButton:
            b = QPushButton(text)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"""
                QPushButton {{
                    color: {C.TEXT_DIM}; background: transparent;
                    border: none; padding: 2px 6px;
                }}
                QPushButton:hover {{ color: {C.PRI}; }}
            """)
            return b

        # Muted is the default and the button says so, because a soundtrack
        # talking over JARVIS is the one way this feature could make the
        # assistant worse rather than better.
        self._video_mute_btn = _vid_btn("🔇  SOUND OFF")
        self._video_mute_btn.clicked.connect(self._toggle_video_mute)
        _vid_hdr.addWidget(self._video_mute_btn)

        self._video_fill_mode = True  # Default: edge-to-edge FILL (no black gaps!)
        self._video_fs_win = None
        self._video_base_title = "VIDEO"
        self._video_gen = 0           # Generation counter: kills stale song #1 callbacks!
        self._video_muted_pref = True
        self._video_vol_pref = 0.75
        self._video_speed_pref = 1.0
        self._video_catalog: dict | None = None
        self._video_quality_mode = 0   # 0 = Auto, or 360/480/720/1080/1440/2160
        self._video_active_height = 0
        self._video_pending_seek_ms = -1
        self._video_resume_playing = True
        self._video_source_url = ""
        self._video_audio_url = ""
        self._video_last_pos_ms = 0
        self._video_stall_ticks = 0

        _cb_style = f"""
            QComboBox {{
                color: #00E5FF; background: rgba(12, 18, 44, 220);
                border: 1px solid #00E5FF; border-radius: 4px;
                padding: 1px 6px; font-family: 'Courier New';
                font-size: 10px; font-weight: bold;
            }}
            QComboBox:hover {{ border-color: #FF00D4; color: #FFFFFF; }}
            QComboBox::drop-down {{ border: none; width: 14px; }}
            QComboBox QAbstractItemView {{
                background: #080d24; color: #EAF6FF;
                border: 1px solid #8B00FF;
                selection-background-color: #8B00FF;
                selection-color: #FFFFFF;
            }}
            QComboBox QAbstractItemView::item:disabled {{
                color: #4A5578;
            }}
        """
        self._video_qual_cb = QComboBox()
        self._video_qual_cb.setToolTip("Select video quality (360p → 4K where available)")
        self._video_qual_cb.setStyleSheet(_cb_style)
        self._video_qual_cb.setMinimumWidth(116)
        self._video_qual_cb.addItem("Auto", 0)
        self._video_qual_cb.currentIndexChanged.connect(self._on_video_quality_changed)
        _vid_hdr.addWidget(self._video_qual_cb)

        self._video_speed_cb = QComboBox()
        self._video_speed_cb.setToolTip("Playback speed")
        self._video_speed_cb.setStyleSheet(_cb_style)
        self._video_speed_cb.setFixedWidth(58)
        for spd in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            self._video_speed_cb.addItem(f"{spd:g}×", spd)
        self._video_speed_cb.setCurrentIndex(2)  # 1×
        self._video_speed_cb.currentIndexChanged.connect(self._on_video_speed_changed)
        _vid_hdr.addWidget(self._video_speed_cb)

        self._video_fit_btn = _vid_btn("⬚  FIT")
        self._video_fit_btn.setToolTip("Toggle Fit / Fill screen")
        self._video_fit_btn.clicked.connect(self._toggle_video_fit_mode)
        _vid_hdr.addWidget(self._video_fit_btn)

        self._video_fs_btn = _vid_btn("⛶  FULLSCREEN")
        self._video_fs_btn.setToolTip("Fullscreen video (ESC to exit)")
        self._video_fs_btn.clicked.connect(self._toggle_video_fullscreen)
        _vid_hdr.addWidget(self._video_fs_btn)

        _vid_x = _vid_btn("✕  CLOSE")
        _vid_x.clicked.connect(self.stop_video)
        _vid_hdr.addWidget(_vid_x)
        _vid_v.addLayout(_vid_hdr)

        if HAVE_VIDEO:
            # Hardware-accelerated zero-copy GPU QVideoWidget (D3D11VA/RHI)!
            # Eliminates QGraphicsVideoItem's 33 MB/frame CPU readback so 4K VP9
            # plays at locked 24/24fps with ~29% CPU instead of stuttering!
            _on_dbl_cb = self._toggle_video_fullscreen
            _on_play_cb = self._toggle_video_play
            _on_seek_rel_cb = self._seek_video_relative
            _is_playing_cb = lambda: bool(
                getattr(self, "_video_player", None) is not None
                and self._video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            )

            class _AutoFitVideoWidget(QVideoWidget):
                """YouTube-style video surface interactions:
                - Single click: Play / Pause (NEVER pauses during a left/right double-click seek!)
                - Double click left third (<35% width): Rewind 10 seconds & keep playing smoothly
                - Double click right third (>65% width): Forward 10 seconds & keep playing smoothly
                - Rapid extra clicks on same side within 650ms: chain another ±10s immediately!
                - Double click center: Toggle Fullscreen
                """
                def __init__(self, parent=None):
                    super().__init__(parent)
                    self._click_tmr = QTimer(self)
                    self._click_tmr.setSingleShot(True)
                    self._click_tmr.timeout.connect(self._fire_single_click)
                    self._pre_click_playing = False
                    self._last_seek_ts = 0.0
                    self._last_seek_dir = 0
                    self._seek_acc_s = 0
                    self.setCursor(Qt.CursorShape.PointingHandCursor)

                def _fire_single_click(self) -> None:
                    _on_play_cb()

                def mousePressEvent(self, ev):
                    if ev.button() == Qt.MouseButton.LeftButton:
                        w = max(1.0, float(self.width()))
                        x = float(ev.position().x())
                        now = time.monotonic()
                        zone_dir = -1 if x < w * 0.35 else (1 if x > w * 0.65 else 0)

                        # YouTube rapid-tap chaining: tapping same left/right side within 650ms seeks another ±10s immediately!
                        if zone_dir != 0 and zone_dir == self._last_seek_dir and (now - self._last_seek_ts) < 0.65:
                            self._click_tmr.stop()
                            self._last_seek_ts = now
                            self._seek_acc_s += 10
                            _on_seek_rel_cb(zone_dir * 10_000, self._pre_click_playing, self._seek_acc_s)
                            ev.accept()
                            return

                        # Capture whether video was playing BEFORE this click sequence began
                        if not self._click_tmr.isActive():
                            self._pre_click_playing = _is_playing_cb()
                        # Give left/right double-click zones a generous debounce so a normal Windows
                        # double-click NEVER accidentally triggers Play/Pause before Click 2 arrives!
                        dbl_ms = max(280, min(380, QApplication.doubleClickInterval() - 80)) if zone_dir != 0 else 230
                        self._click_tmr.start(dbl_ms)
                        ev.accept()
                        return
                    super().mousePressEvent(ev)

                def mouseDoubleClickEvent(self, ev):
                    if ev.button() == Qt.MouseButton.LeftButton:
                        self._click_tmr.stop()
                        w = max(1.0, float(self.width()))
                        x = float(ev.position().x())
                        if x < w * 0.35:
                            self._last_seek_ts = time.monotonic()
                            self._last_seek_dir = -1
                            self._seek_acc_s = 10
                            _on_seek_rel_cb(-10_000, self._pre_click_playing, 10)
                        elif x > w * 0.65:
                            self._last_seek_ts = time.monotonic()
                            self._last_seek_dir = 1
                            self._seek_acc_s = 10
                            _on_seek_rel_cb(10_000, self._pre_click_playing, 10)
                        else:
                            # Restore pre-click play state if center double-click toggled fullscreen cleanly
                            _on_dbl_cb()
                        ev.accept()
                        return
                    super().mouseDoubleClickEvent(ev)

            _get_vid_dur_cb = lambda: (
                self._video_player.duration()
                if getattr(self, "_video_player", None) is not None else 0
            )
            _fmt_ms_cb = self._fmt_vid_ms
            _seek_cb = self._seek_video

            class _YouTubeSeekSlider(QSlider):
                """YouTube-style timeline scrubber:
                - Single click anywhere on track jumps immediately to that exact timestamp & keeps playing
                - Dragging scrubs smoothly in real time
                - Hovering shows live timestamp tooltip (e.g. 2:14)
                """
                def __init__(self, parent=None):
                    super().__init__(Qt.Orientation.Horizontal, parent)
                    self._dragging = False
                    self.setMouseTracking(True)
                    self.setCursor(Qt.CursorShape.PointingHandCursor)

                def _val_from_x(self, x: float) -> int:
                    w = max(1.0, float(self.width()))
                    frac = max(0.0, min(1.0, x / w))
                    return int(round(self.minimum() + frac * (self.maximum() - self.minimum())))

                def mousePressEvent(self, ev):
                    if ev.button() == Qt.MouseButton.LeftButton:
                        self._dragging = True
                        val = self._val_from_x(float(ev.position().x()))
                        self.setValue(val)
                        _seek_cb(val, True)
                        ev.accept()
                        return
                    super().mousePressEvent(ev)

                def mouseMoveEvent(self, ev):
                    x = float(ev.position().x())
                    val = self._val_from_x(x)
                    dur = int(_get_vid_dur_cb() or 0)
                    if dur > 0:
                        from PyQt6.QtWidgets import QToolTip
                        t_ms = int((val / max(1, self.maximum())) * dur)
                        QToolTip.showText(
                            self.mapToGlobal(QPoint(int(x), -22)),
                            _fmt_ms_cb(t_ms),
                            self,
                        )
                    if self._dragging:
                        self.setValue(val)
                        _seek_cb(val, False)
                        ev.accept()
                        return
                    super().mouseMoveEvent(ev)

                def mouseReleaseEvent(self, ev):
                    if ev.button() == Qt.MouseButton.LeftButton and self._dragging:
                        self._dragging = False
                        val = self._val_from_x(float(ev.position().x()))
                        self.setValue(val)
                        _seek_cb(val, True)
                        ev.accept()
                        return
                    super().mouseReleaseEvent(ev)

            class _VideoItemShim:
                """Compatibility shim exposing nativeSize() from QVideoWidget's QVideoSink."""
                def __init__(self, vw):
                    self._vw = vw
                def nativeSize(self) -> QSizeF:
                    try:
                        sink = self._vw.videoSink()
                        if sink is not None:
                            sz = sink.videoSize()
                            if sz.isValid() and sz.width() > 0 and sz.height() > 0:
                                return QSizeF(float(sz.width()), float(sz.height()))
                    except Exception:
                        pass
                    return QSizeF(0.0, 0.0)

            self._video_scene = None
            self._video_widget = _AutoFitVideoWidget(self._video_cont)
            self._video_widget.setStyleSheet("background: #000; border: none;")
            self._video_widget.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            self._video_widget.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            self._video_item = _VideoItemShim(self._video_widget)
            _vid_v.addWidget(self._video_widget, stretch=1)

            # Players & audio outputs are created fresh per video in _start_fresh_video()
            # and disposed cleanly in _dispose_video_players() (eliminates Qt 6.12 FFmpeg
            # reuse segfaults/black screens when switching songs or playing after EndOfMedia).
            self._video_audio = None
            self._video_player = None
            self._video_sound = None
            self._video_sound_out = None
            self._video_audio_retries = 0

            # YouTube-like bottom transport bar: Prev / Play-Pause / Next / CurTime / Seek / TotalTime / Volume
            _vid_ctrl = QHBoxLayout()
            _vid_ctrl.setContentsMargins(2, 2, 2, 0)
            _vid_ctrl.setSpacing(6)
            self._vid_prev_btn = _vid_btn("⏮")
            self._vid_prev_btn.setToolTip("Previous video")
            self._vid_prev_btn.clicked.connect(self._video_play_prev)
            _vid_ctrl.addWidget(self._vid_prev_btn)
            self._vid_play_btn = _vid_btn("❚❚")
            self._vid_play_btn.setToolTip("Play / Pause")
            self._vid_play_btn.clicked.connect(self._toggle_video_play)
            _vid_ctrl.addWidget(self._vid_play_btn)
            self._vid_next_btn = _vid_btn("⏭")
            self._vid_next_btn.setToolTip("Next video")
            self._vid_next_btn.clicked.connect(self._video_play_next)
            _vid_ctrl.addWidget(self._vid_next_btn)
            self._vid_time_cur = QLabel("0:00")
            self._vid_time_cur.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            self._vid_time_cur.setStyleSheet("color: #00E5FF; background: transparent;")
            _vid_ctrl.addWidget(self._vid_time_cur)
            self._vid_action_badge = QLabel("")
            self._vid_action_badge.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            self._vid_action_badge.setStyleSheet(
                "color: #FFFFFF; background: rgba(0,229,255,0.22); "
                "border: 1px solid #00E5FF; border-radius: 4px; padding: 1px 6px;"
            )
            self._vid_action_badge.hide()
            self._vid_badge_tmr = QTimer(self)
            self._vid_badge_tmr.setSingleShot(True)
            self._vid_badge_tmr.timeout.connect(self._vid_action_badge.hide)
            _vid_ctrl.addWidget(self._vid_action_badge)
            self._vid_seek = _YouTubeSeekSlider()
            self._vid_seek.setRange(0, 1000)
            self._vid_seek.sliderMoved.connect(lambda v: self._seek_video(v, False))
            self._vid_seek.setStyleSheet("""
                QSlider::groove:horizontal { height: 5px; background: #1e2a50; border-radius: 2px; }
                QSlider::sub-page:horizontal { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #00E5FF, stop:1 #FF00D4); border-radius: 2px; }
                QSlider::handle:horizontal { width: 12px; height: 12px; margin: -4px 0; background: #FFFFFF; border-radius: 6px; }
                QSlider::handle:horizontal:hover { width: 14px; height: 14px; margin: -5px 0; background: #00E5FF; border-radius: 7px; }
            """)
            _vid_ctrl.addWidget(self._vid_seek, stretch=1)
            self._vid_time_dur = QLabel("0:00")
            self._vid_time_dur.setFont(QFont("Consolas", 8))
            self._vid_time_dur.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            _vid_ctrl.addWidget(self._vid_time_dur)
            self._vid_vol = QSlider(Qt.Orientation.Horizontal)
            self._vid_vol.setRange(0, 100)
            self._vid_vol.setValue(75)
            self._vid_vol.setFixedWidth(72)
            self._vid_vol.valueChanged.connect(self._set_video_volume)
            _vid_ctrl.addWidget(self._vid_vol)
            _vid_v.addLayout(_vid_ctrl)

            self._video_sync = QTimer(self)
            self._video_sync.setInterval(350)
            self._video_sync.timeout.connect(self._sync_video_sound)
        else:
            self._video_scene = None
            self._video_item = None
            self._video_widget = None
            self._video_player = None
            self._video_audio = None
            self._video_sound = None
            self._video_sound_out = None
            self._video_sync = None
            _miss = QLabel("Video playback is not available in this Qt install.")
            _miss.setAlignment(Qt.AlignmentFlag.AlignCenter)
            _miss.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            _vid_v.addWidget(_miss, stretch=1)

        # Lightweight 30s runtime health telemetry (FPS, RAM, CPU, active decoders)
        self._winmm_tbp = False
        if _OS == "Windows":
            try:
                import ctypes as _ct
                _ct.windll.winmm.timeBeginPeriod(1)
                self._winmm_tbp = True
            except Exception:
                self._winmm_tbp = False
        self._health_tmr = QTimer(self)
        self._health_tmr.setInterval(30000)
        self._health_tmr.timeout.connect(self._emit_runtime_health)
        self._health_tmr.start()

        # Stack: 0 = animated HUD, 1 = live camera, 2 = video
        self._hud_cam_stack = QStackedWidget()
        self._hud_cam_stack.addWidget(self.hud)
        self._hud_cam_stack.addWidget(_cam_cont)
        self._hud_cam_stack.addWidget(self._video_cont)

        self._center_split = QSplitter(Qt.Orientation.Vertical)
        self._center_split.setStyleSheet(f"""
            QSplitter::handle {{
                background: {C.BORDER};
                height: 4px;
            }}
            QSplitter::handle:hover {{
                background: {C.PRI_DIM};
            }}
        """)
        self._center_split.addWidget(self._hud_cam_stack)
        self._center_split.addWidget(self._content_panel)
        self._center_split.addWidget(self._quiz_panel)
        self._center_split.setStretchFactor(0, 3)
        self._center_split.setStretchFactor(1, 1)
        self._center_split.setCollapsible(0, False)
        root.addWidget(self._center_split, stretch=1)

        # ── Minimalist Glassmorphism Floating UI Layers (IMAGE 2 Design) ─────
        # Layered transparently directly over the untouched fullscreen Kawaii stage.
        from core.minimal_ui_widgets import (
            ActivityLogCollapsedTab,
            GlassActivityLogPanel,
            GlassChatInputBar,
            GlassSettingsDrawer,
            SettingsCollapsedTab,
        )
        from memory.config_manager import get_ui_theme as _get_ui_theme

        self._ui_theme: str = _get_ui_theme()
        self._activity_minimized: bool = False
        self._settings_open: bool = False
        self._media_chrome_active: bool = False
        self._activity_restore_after_media: bool | None = None
        self._settings_restore_after_media: bool | None = None
        self._activity_anim = None
        self._settings_anim = None

        # ── Transparent Owned Glass Host (renders rounded glass pills crisply above native QOpenGLWindow!)
        self._glass_host = None
        if getattr(self.hud, "_gl_win", None) is not None:
            gh = QWidget(self, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
            gh.setObjectName("NimoGlassHost")
            gh.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            gh.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self._glass_host = gh
        _ov_host = self._glass_host if self._glass_host is not None else central

        # 1. Top-left Settings pill button (gear icon + "Settings", aligned 1:1 with Activity Log!)
        self._settings_btn = SettingsCollapsedTab(theme=self._ui_theme, parent=_ov_host)
        self._settings_btn.clicked.connect(self._toggle_settings_drawer)

        # 2. Right-side collapsible Activity Log panel + collapsed tab pill
        self._activity_panel = GlassActivityLogPanel(
            assistant_name=self._assistant_name,
            theme=self._ui_theme,
            parent=_ov_host,
        )
        self._activity_panel.minimize_requested.connect(lambda: self._set_activity_minimized(True, animate=True))
        self._activity_tab = ActivityLogCollapsedTab(theme=self._ui_theme, parent=_ov_host)
        self._activity_tab.clicked.connect(lambda: self._set_activity_minimized(False, animate=True))
        self._activity_tab.hide()

        # 3. Left-side slide-out Settings panel (CLOSED by default; ONLY Voice Synthesis / Appearance / Memory!)
        self._settings_drawer = GlassSettingsDrawer(theme=self._ui_theme, parent=_ov_host)
        self._settings_drawer.hide()
        self._settings_drawer.close_requested.connect(lambda: self._set_settings_open(False, animate=True))
        self._settings_drawer.theme_changed.connect(self._apply_glass_theme)
        self._settings_drawer.voice_changed.connect(self._on_glass_voice_changed)
        self._settings_drawer.gmail_log_event.connect(self._log_sig.emit)
        self._settings_drawer.on_activate_nimo = lambda k: self.on_activate_nimo(k) if callable(self.on_activate_nimo) else {"ok": False, "error": "Activation engine not ready."}
        self._settings_drawer.on_deactivate_nimo = lambda rm: self.on_deactivate_nimo(rm) if callable(self.on_deactivate_nimo) else {"ok": True, "state": "OFFLINE"}
        self._conn_state_sig.connect(self._on_conn_state_sig)

        # 4. Bottom centered glassmorphism Chat Input Bar (+, Message..., mic, wave/interrupt, send)
        self._chat_bar = GlassChatInputBar(theme=self._ui_theme, parent=_ov_host)
        self._chat_bar.send_requested.connect(self._send_text)
        self._chat_bar.file_selected.connect(self._on_file_selected)
        self._chat_bar.file_cleared.connect(self._on_file_cleared)
        self._chat_bar.mic_toggled.connect(self._toggle_mute)
        self._chat_bar.interrupt_requested.connect(self._do_interrupt)
        self.hud.on_amp_tick = self._chat_bar.set_wave_state

        # Auto-hide chat bar whenever the image/video/audio/content panel opens,
        # and restore it automatically the moment the user closes that panel.
        self._content_panel.installEventFilter(self)
        self._quiz_panel.installEventFilter(self)

        # Seamless compatibility aliases so every existing backend/UI hook continues working 100%
        self._log = self._activity_panel
        self._input = self._chat_bar.input_edit
        self._mute_btn = self._chat_bar
        self._voice_hdr_btn = None
        self._file_hint = None

        self._position_minimal_ui()
        self._warm_wake_state()

        self._log_sig.connect(self._log.append_log)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._media_images_sig.connect(self._on_media_images)
        self._media_info_sig.connect(self._on_media_info)
        self._media_videos_sig.connect(self._on_media_videos)
        self._media_music_sig.connect(self._on_media_music)
        self._media_loading_sig.connect(self._on_media_loading)
        self._media_ctrl_sig.connect(self._on_media_ctrl_sig)
        self._reconfig_sig.connect(self._show_setup)
        self._camera_sig.connect(self._show_camera_frame)
        self._confirm_sig.connect(self._show_confirm_banner)
        self._confirm_hide_sig.connect(self._hide_confirm_banner)
        self._cam_stream_sig.connect(self._on_cam_stream)
        self._cam_frame_sig.connect(self._on_cam_frame)
        self._cam_image_sig.connect(self._on_cam_image)
        self._eye_cal_sig.connect(self._on_eye_cal_sig)
        self._wake_btns_sig.connect(self._refresh_wake_btns)
        self._video_open_sig.connect(self._on_video_open)
        self._video_close_sig.connect(self._on_video_close)
        self._video_mute_sig.connect(self._on_video_mute)
        self._video_quality_sig.connect(self.set_video_quality)
        self._clipboard_sig.connect(self._show_clipboard_panel)
        self._wake_dl_sig.connect(self._on_wake_install_done)
        self._quiz_sig.connect(self._show_quiz)
        self._quiz_hide_sig.connect(self._hide_quiz)
        self._review_sig.connect(self._show_review)
        self._task_sig.connect(self._on_task_sig)
        self._task_clear_sig.connect(self._on_task_clear_sig)
        self._gesture_sig.connect(self._on_gesture_sig)
        self._dwell_sig.connect(self._on_dwell_sig)
        self._dwell_overlay = DwellRingOverlay()
        self._eye_cal_overlay = EyeCalibrationOverlay()
        self._cam_stop = threading.Event()
        self._cam_thread: Optional[threading.Thread] = None

        # Camera preview overlay (child of overlay host so it stays above native GL stage)
        self._cam_preview = _CameraPreview(self._overlay_host())

        # Clipboard panel (child of overlay host, bottom-center)
        self._clipboard_panel = ClipboardPanel(self._overlay_host())
        self._clipboard_panel.action_requested.connect(self._on_clipboard_action)
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)

        self._overlay: SetupOverlay | None = None
        # Preserve existing configured users seamlessly; start offline only for genuinely new/unconfigured users
        self._ready = True
        try:
            from memory.config_manager import is_existing_configured_user
            _initial_hud_state = "THINKING" if is_existing_configured_user() else "OFFLINE"
        except Exception:
            _initial_hud_state = "OFFLINE"
        self._apply_state(_initial_hud_state)

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)
        sc_intr = QShortcut(QKeySequence("Escape"), self)
        sc_intr.activated.connect(self._do_interrupt)
        self._expr_test_idx: int = -1
        self._expr_showcase_timer: Optional[QTimer] = None
        self._expr_showcase_idx: int = -1
        self._expr_showcase_sig.connect(self._on_expr_showcase_cmd)
        sc_expr = QShortcut(QKeySequence("F9"), self)
        sc_expr.activated.connect(self._cycle_expression_test)

    def _get_image1_showcase_items(self) -> list[tuple[str, str]]:
        """Ordered 30-item Image 1 verification sequence: 24 facial expressions + 6 cube animations."""
        from core.kawaii_expressions import IMAGE1_EXPRESSION_ORDER, IMAGE1_ANIMATION_ORDER
        items: list[tuple[str, str]] = [("expr", name) for name in IMAGE1_EXPRESSION_ORDER]
        items.extend(("anim", name) for name in IMAGE1_ANIMATION_ORDER)
        return items

    def _apply_showcase_item(self, idx: int, items: list[tuple[str, str]], hold_s: float = 8.0) -> None:
        kind, name = items[idx]
        av = getattr(self.hud, "_avatar", None)
        if av is None:
            return
        if kind == "expr":
            if hasattr(av, "stop_animation"):
                av.stop_animation()
            if hasattr(av, "set_emotion"):
                av.set_emotion(name, hold=hold_s)
            self.write_log(f"SYS: [Expression Test {idx + 1}/{len(items)}] Expression → {name}")
        else:
            if hasattr(av, "trigger_body_animation"):
                emo_map = {
                    "squeeze": "cute_smile", "bounce": "happy", "stretch": "shocked",
                    "float": "relaxed", "dance": "cheerful", "wave": "cheerful",
                }
                reps = 3 if name == "bounce" else 1
                av.trigger_body_animation(
                    name,
                    emotion=emo_map.get(name),
                    repetitions=reps,
                    clear_previous=True,
                )
            self.write_log(f"SYS: [Expression Test {idx + 1}/{len(items)}] Animation → {name}")

    def _on_expr_showcase_cmd(self, interval_ms: int) -> None:
        """Main-thread slot to start or stop automated 30-state Expression Test Mode."""
        if interval_ms <= 0:
            if self._expr_showcase_timer is not None:
                self._expr_showcase_timer.stop()
            self._expr_showcase_idx = -1
            return
        if self._expr_showcase_timer is None:
            self._expr_showcase_timer = QTimer(self)
            self._expr_showcase_timer.timeout.connect(self._step_expression_showcase)
        self._expr_showcase_idx = -1
        self._expr_showcase_timer.start(max(1200, int(interval_ms)))
        self._step_expression_showcase()

    def _step_expression_showcase(self) -> None:
        try:
            items = self._get_image1_showcase_items()
            self._expr_showcase_idx += 1
            if self._expr_showcase_idx >= len(items):
                if self._expr_showcase_timer is not None:
                    self._expr_showcase_timer.stop()
                self._expr_showcase_idx = -1
                av = getattr(self.hud, "_avatar", None)
                if av is not None and hasattr(av, "stop_animation"):
                    av.stop_animation()
                self.write_log("SYS: [Expression Test] Completed all 30 Image-1 expressions & animations → returned to neutral.")
                return
            self._apply_showcase_item(self._expr_showcase_idx, items, hold_s=5.0)
        except Exception as _e:
            print(f"[UI] Expression showcase error: {_e}")

    def _cycle_expression_test(self):
        """Interactive Expression Test Mode [F9]: step through all 30 Image-1 expressions & animations."""
        try:
            if self._expr_showcase_timer is not None and self._expr_showcase_timer.isActive():
                self._expr_showcase_timer.stop()
            items = self._get_image1_showcase_items()
            if not items:
                return
            self._expr_test_idx = (self._expr_test_idx + 1) % len(items)
            self._apply_showcase_item(self._expr_test_idx, items, hold_s=8.0)
        except Exception as _e:
            print(f"[UI] Expression test error: {_e}")

    def _show_camera_frame(self, img_bytes: bytes):
        """Slot — display camera preview overlay (main thread)."""
        self._cam_preview.show_frame(img_bytes)
        cw = self.centralWidget()
        pw = _CameraPreview._W
        ph = self._cam_preview.height()
        self._cam_preview.setGeometry(
            cw.width() - _RIGHT_W - pw - 12,
            cw.height() - ph - 28,
            pw, ph,
        )

    # --- Live camera stream in HUD area ------------------------------------
    def _toggle_tracking_pause(self) -> None:
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            mgr = get_camera_tracking_manager()
            if mgr.is_running():
                if mgr.is_paused():
                    mgr.resume_mode()
                else:
                    mgr.pause_mode()
        except Exception:
            pass

    def _trigger_tracking_recal(self) -> None:
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            mgr = get_camera_tracking_manager()
            if mgr.is_running():
                mgr.recalibrate_mode()
        except Exception:
            pass

    def _stop_camera_and_tracking(self) -> None:
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            mgr = get_camera_tracking_manager()
            if mgr.is_running():
                mgr.stop_all("HUD Stop button")
        except Exception:
            pass
        self.stop_camera_stream()

    def _on_eye_cal_sig(self, show: bool) -> None:
        if show:
            self._eye_cal_overlay.start_calibration()
        else:
            self._eye_cal_overlay.stop_calibration()

    def _on_cam_stream(self, start: bool) -> None:
        if start:
            self._hud_cam_stack.setCurrentIndex(1)
        else:
            self._hud_cam_stack.setCurrentIndex(0)
            self._cam_live_lbl.clear()
            self._cam_metrics_lbl.setText("")

    def _on_cam_image(self, qimg: object, metrics_text: str) -> None:
        if metrics_text:
            self._cam_metrics_lbl.setText(metrics_text)
        if not isinstance(qimg, QImage) or qimg.isNull():
            return
        w, h = self._cam_live_lbl.width(), self._cam_live_lbl.height()
        if w > 1 and h > 1:
            px = QPixmap.fromImage(qimg)
            self._cam_live_lbl.setPixmap(
                px.scaled(
                    w, h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
            )

    def _on_cam_frame(self, data: bytes) -> None:
        px = QPixmap()
        px.loadFromData(data)
        if not px.isNull():
            w, h = self._cam_live_lbl.width(), self._cam_live_lbl.height()
            if w > 1 and h > 1:
                self._cam_live_lbl.setPixmap(
                    px.scaled(w, h,
                              Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.FastTransformation)
                )

    def start_camera_stream(self) -> None:
        self._cam_stop.clear()
        self._cam_stream_sig.emit(True)
        if self._cam_thread is not None and self._cam_thread.is_alive():
            return
        t = threading.Thread(target=self._cam_loop, daemon=True, name="cam-stream")
        self._cam_thread = t
        t.start()

    def _cam_loop(self) -> None:
        try:
            import cv2
            from core.camera_tracking_manager import get_camera_tracking_manager
            mgr = get_camera_tracking_manager()

            cam_idx = 0
            try:
                import json as _j
                cfg = _j.loads((CONFIG_DIR / "api_keys.json").read_text())
                cam_idx = int(cfg.get("camera_index", 0))
            except Exception:
                pass
            try:
                backend = cv2.CAP_DSHOW if _OS == "Windows" else cv2.CAP_ANY
            except AttributeError:
                backend = 0

            cap = None
            last_ts = 0.0
            if not mgr.is_running():
                cap = cv2.VideoCapture(cam_idx, backend)
                if not cap.isOpened():
                    cap = cv2.VideoCapture(0)
                if not cap.isOpened():
                    return
                for _ in range(5):
                    cap.read()

            while not self._cam_stop.wait(0.036):
                if mgr.is_running():
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
                        cap = None
                    prev = mgr.get_latest_rgb_preview(max_age_s=1.0)
                    if prev is None:
                        continue
                    rgb, ts = prev
                    if ts == last_ts:
                        continue
                    last_ts = ts
                    h, w, ch = rgb.shape
                    qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
                    t = mgr.get_telemetry()
                    mode = str(t.get("active_mode", "")).upper()
                    status_s = (
                        "PAUSED"
                        if t.get("paused")
                        else f"Cam {t.get('inference_fps', 0.0):.0f} / Cur {t.get('cursor_fps', 0.0):.0f} FPS"
                    )
                    metrics_txt = (
                        f"{mode} | {status_s} | Conf {int(t.get('confidence', 0.0)*100)}% | "
                        f"{t.get('deadzone_status', 'IDLE')} | {t.get('latency_ms', 0.0):.0f}ms"
                    )
                    self._cam_image_sig.emit(qimg, metrics_txt)
                elif cap is not None and cap.isOpened():
                    ret, frame = cap.read()
                    if ret and frame is not None:
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        h, w, ch = rgb.shape
                        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
                        self._cam_image_sig.emit(qimg, "LIVE CAMERA")
                else:
                    break
            if cap is not None:
                cap.release()
        except Exception as e:
            print(f"[Camera] Stream error: {e}")
        finally:
            self._cam_thread = None
            self._cam_stream_sig.emit(False)

    def stop_camera_stream(self) -> None:
        self._cam_stop.set()

    # --- Video in the HUD area ---------------------------------------------
    #
    # Everything below runs on the Qt thread. Plugins and the assistant reach it
    # through the signals above, the same way every other panel is driven, so a
    # background thread never touches a widget.
    def _dispose_video_players(self, *, keep_sound: bool = False) -> None:
        """Safely detach and schedule deletion of existing QMediaPlayer instances.

        Pass keep_sound=True during a quality switch on the SAME video so the already
        RAM-cached soundtrack stays alive with <0.1 ms seek and zero audio stutter!
        """
        try:
            if self._video_sync:
                self._video_sync.stop()
        except Exception:
            pass
        attrs = ("_video_player",) if keep_sound else ("_video_player", "_video_sound")
        for attr in attrs:
            p = getattr(self, attr, None)
            if p is not None:
                try:
                    p.errorOccurred.disconnect()
                except Exception:
                    pass
                try:
                    p.mediaStatusChanged.disconnect()
                except Exception:
                    pass
                try:
                    p.positionChanged.disconnect()
                except Exception:
                    pass
                try:
                    p.playbackStateChanged.disconnect()
                except Exception:
                    pass
                try:
                    p.stop()
                    if attr == "_video_player":
                        p.setVideoOutput(None)
                    p.setAudioOutput(None)
                    p.setSource(QUrl())
                except Exception:
                    pass
                try:
                    p.deleteLater()
                except Exception:
                    pass
                setattr(self, attr, None)
        out_attrs = ("_video_audio",) if keep_sound else ("_video_audio", "_video_sound_out")
        for out_attr in out_attrs:
            ao = getattr(self, out_attr, None)
            if ao is not None:
                try:
                    ao.setMuted(True)
                    ao.deleteLater()
                except Exception:
                    pass
                setattr(self, out_attr, None)

    @staticmethod
    def _fmt_vid_ms(ms: int) -> str:
        s = max(0, int(ms // 1000))
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"

    def _populate_video_qualities(self, catalog: dict | None, active_height: int, is_auto: bool) -> None:
        """Populate quality dropdown truthfully — mark unavailable resolutions disabled."""
        cb = getattr(self, "_video_qual_cb", None)
        if cb is None:
            return
        from actions.video_player import QUALITY_LABELS, QUALITY_TIERS
        cb.blockSignals(True)
        try:
            cb.clear()
            if not catalog or not catalog.get("qualities"):
                cb.addItem("Direct", 0)
                cb.setCurrentIndex(0)
                cb.setEnabled(False)
                return
            cb.setEnabled(True)
            quals = catalog["qualities"]
            rec_h = int(catalog.get("recommended_height") or active_height or 720)
            auto_lbl = f"Auto ({QUALITY_LABELS.get(rec_h, f'{rec_h}p')})"
            cb.addItem(auto_lbl, 0)
            sel_idx = 0
            model = cb.model()
            for tier_h, tier_lbl in QUALITY_TIERS:
                if tier_h in quals:
                    meta = quals[tier_h]
                    codec = meta.get("codec") or ""
                    fps = meta.get("fps") or 30
                    cb.addItem(f"{tier_lbl}", tier_h)
                    idx = cb.count() - 1
                    cb.setItemData(idx, f"{tier_lbl} · {codec} {fps}fps ({meta.get('tbr', 0)} kbps)", Qt.ItemDataRole.ToolTipRole)
                    if not is_auto and tier_h == active_height:
                        sel_idx = idx
                else:
                    cb.addItem(f"{tier_lbl} (N/A)", -tier_h)
                    idx = cb.count() - 1
                    cb.setItemData(idx, f"{tier_lbl} is unavailable for this video", Qt.ItemDataRole.ToolTipRole)
                    if model is not None and hasattr(model, "item"):
                        it = model.item(idx)
                        if it is not None:
                            it.setEnabled(False)
            cb.setCurrentIndex(sel_idx)
        finally:
            cb.blockSignals(False)

    def _video_quality_badge(self) -> str:
        from actions.video_player import QUALITY_LABELS
        h = int(getattr(self, "_video_active_height", 0) or 0)
        if h <= 0:
            return ""
        short = QUALITY_LABELS.get(h, f"{h}p")
        return f" [{short}]"

    def _on_video_quality_changed(self, idx: int) -> None:
        if idx < 0 or not self._video_on or not self._video_catalog:
            return
        target_h = self._video_qual_cb.itemData(idx)
        if target_h is None or int(target_h) < 0:
            return
        target_h = int(target_h)
        from actions.video_player import QUALITY_LABELS, get_quality_stream
        v_url, meta, err = get_quality_stream(self._video_catalog, target_h)
        if err or not v_url or not meta:
            self.write_log(f"SYS: Quality unavailable — {err}")
            self._populate_video_qualities(self._video_catalog, self._video_active_height, self._video_quality_mode == 0)
            return

        new_h = int(meta.get("height") or target_h)
        if new_h == self._video_active_height and (target_h == 0) == (self._video_quality_mode == 0):
            return

        # Preserve exact playback position, play/pause state, mute, and speed across quality switch!
        resume_pos = 0
        was_playing = True
        if self._video_player:
            try:
                resume_pos = max(0, int(self._video_player.position()))
                was_playing = (
                    self._video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                    or bool(getattr(self, "_video_want_playing", False))
                )
            except Exception:
                pass
        a_url = "" if meta.get("combined") else str(self._video_catalog.get("audio_url") or "")
        same_audio_alive = bool(
            a_url
            and a_url == getattr(self, "_video_audio_url", "")
            and getattr(self, "_video_sound", None) is not None
        )
        self._video_quality_mode = target_h
        self._video_active_height = new_h
        self._video_pending_seek_ms = resume_pos
        self._video_resume_playing = was_playing
        self._video_want_playing = was_playing
        self._video_stall_ticks = 0
        self._video_source_url = v_url
        self._video_audio_url = a_url
        self._video_split = bool(a_url)

        # Bump generation, dispose ONLY old video player (keep RAM-cached soundtrack alive!),
        # hold audio paused at exact resume_pos so there is ZERO 0:00 bleed and instant resume!
        self._video_gen = getattr(self, "_video_gen", 0) + 1
        gen = self._video_gen
        if same_audio_alive and self._video_sound:
            try:
                self._video_sound.pause()
                self._video_sound.setPosition(resume_pos)
            except Exception:
                same_audio_alive = False
        self._dispose_video_players(keep_sound=same_audio_alive)
        q_lbl = QUALITY_LABELS.get(new_h, f"{new_h}p")
        self._video_title.setText(f"⏳  SWITCHING TO {q_lbl} — {self._video_base_title}…")
        self._flash_video_badge(f"⚙ {q_lbl}")
        self.write_log(f"SYS: Switching video quality → {q_lbl} ({meta.get('codec', '')}) at {self._fmt_vid_ms(resume_pos)}")
        QTimer.singleShot(
            25,
            lambda: self._start_fresh_video(
                gen, v_url, self._video_base_title, bool(self._video_muted_pref), a_url,
                reuse_sound=same_audio_alive,
            ),
        )

    def set_video_quality(self, height: int) -> bool:
        """Programmatic quality switch (0=Auto, 360, 480, 720, 1080, 1440, 2160)."""
        cb = getattr(self, "_video_qual_cb", None)
        if cb is None:
            return False
        for i in range(cb.count()):
            if cb.itemData(i) == height:
                cb.setCurrentIndex(i)
                return True
        return False

    def _on_video_speed_changed(self, idx: int) -> None:
        if idx < 0:
            return
        spd = float(self._video_speed_cb.itemData(idx) or 1.0)
        self._video_speed_pref = spd
        try:
            if self._video_player:
                self._video_player.setPlaybackRate(spd)
            if self._video_split and self._video_sound:
                self._video_sound.setPlaybackRate(spd)
        except Exception:
            pass

    def _video_play_next(self) -> None:
        if hasattr(self, "_media_panel") and self._media_panel is not None:
            if not self._media_panel.play_next_video():
                self.write_log("SYS: No next video in playlist.")

    def _video_play_prev(self) -> None:
        if hasattr(self, "_media_panel") and self._media_panel is not None:
            if not self._media_panel.play_prev_video():
                self.write_log("SYS: No previous video in playlist.")

    def _emit_runtime_health(self) -> None:
        try:
            from core.perf_monitor import record_runtime_health
            fps = self.hud.get_fps_stats() if hasattr(self.hud, "get_fps_stats") else {}
            med = self.get_active_media_stats()
            record_runtime_health(fps_stats=fps, media_stats=med, tag="heartbeat")
        except Exception:
            pass

    def get_active_media_stats(self) -> dict:
        """Report active media decoders & video playback state for resource monitoring."""
        v_dec = int(self._video_player is not None) + int(self._video_sound is not None)
        m_dec = 0
        if hasattr(self, "_media_panel") and self._media_panel is not None:
            m_dec = int(getattr(self._media_panel, "_music_player", None) is not None)
        return {
            "video_on": bool(self._video_on),
            "video_height": int(getattr(self, "_video_active_height", 0) or 0),
            "video_speed": float(getattr(self, "_video_speed_pref", 1.0)),
            "active_decoders": v_dec + m_dec,
        }

    def _on_video_open(self, source: str, title: str, muted: bool,
                       audio_source: str = "") -> None:
        if not HAVE_VIDEO or not self._video_item:
            self.write_log("SYS: Video playback is not available in this Qt "
                           "install.")
            return
        # Bump generation immediately so any late error/status from the previous song is ignored!
        self._video_gen = getattr(self, "_video_gen", 0) + 1
        gen = self._video_gen

        # A video, the mini music player, and the live camera must not compete for RAM/audio.
        self._cam_stop.set()
        try:
            if hasattr(self, "_media_panel") and self._media_panel is not None:
                self._media_panel.stop_music()
        except Exception:
            pass

        had_prev = bool(self._video_player or self._video_sound)
        self._dispose_video_players()

        # Look up multi-quality YouTube catalog automatically (zero caller breaking changes!)
        cat = None
        active_h = 0
        try:
            from actions.video_player import get_catalog_for_url
            cat = get_catalog_for_url(source)
            if cat:
                active_h = int(cat.get("recommended_height") or 0)
                for h_k, m_v in (cat.get("qualities") or {}).items():
                    if m_v.get("proxy_url") == source:
                        active_h = int(h_k)
                        break
        except Exception:
            cat = None
        self._video_catalog = cat
        rec_h = int((cat or {}).get("recommended_height") or 0)
        is_explicit_q = bool(cat and active_h > 0 and rec_h > 0 and active_h != rec_h)
        self._video_quality_mode = active_h if is_explicit_q else 0
        self._video_active_height = active_h
        self._video_pending_seek_ms = -1
        self._video_resume_playing = True
        self._video_source_url = source
        self._video_audio_url = audio_source
        self._video_last_pos_ms = 0
        self._video_stall_ticks = 0
        self._video_audio_retries = 0
        self._populate_video_qualities(cat, active_h, is_auto=not is_explicit_q)

        self._video_base_title = (title or "VIDEO")[:36].upper()
        self._video_title.setText(f"⏳  LOADING {self._video_base_title}…")
        self._video_split = bool(audio_source)
        self._video_muted_pref = bool(muted)
        if self._hud_cam_stack.indexOf(self._video_cont) < 0:
            self._hud_cam_stack.addWidget(self._video_cont)
        self._hud_cam_stack.setCurrentWidget(self._video_cont)
        self._video_on = True
        self._sync_chat_bar_visibility()
        self._vid_seek.setValue(0)
        if hasattr(self, "_vid_time_cur"):
            self._vid_time_cur.setText("0:00")
            self._vid_time_dur.setText("0:00")
        self._vid_play_btn.setText("❚❚")

        # Give old FFmpeg demuxer 120ms to unwind cleanly when switching songs!
        delay_ms = 120 if had_prev else 15
        QTimer.singleShot(
            delay_ms,
            lambda: self._start_fresh_video(gen, source, title, bool(muted), audio_source),
        )

    def _start_fresh_video(
        self, gen: int, source: str, title: str, muted: bool, audio_source: str,
        *, reuse_sound: bool = False,
    ) -> None:
        if gen != getattr(self, "_video_gen", 0) or not self._video_on:
            return
        try:
            vol = getattr(self, "_video_vol_pref", 0.75)
            spd = float(getattr(self, "_video_speed_pref", 1.0))
            vp = QMediaPlayer(self)
            va = QAudioOutput(self)
            va.setVolume(vol)
            va.setMuted(muted)
            vp.setAudioOutput(va)
            vp.setVideoOutput(self._video_widget)
            vp.setPlaybackRate(spd)
            vp.errorOccurred.connect(lambda err, msg, g=gen: self._on_video_error(err, msg, gen=g))
            vp.mediaStatusChanged.connect(lambda st, g=gen: self._on_video_status(st, gen=g))
            vp.positionChanged.connect(lambda pos, g=gen: g == self._video_gen and self._on_video_pos(pos))
            vp.durationChanged.connect(lambda dur, g=gen: g == self._video_gen and self._on_video_dur(dur))
            vp.playbackStateChanged.connect(
                lambda st, g=gen: g == self._video_gen and self._vid_play_btn.setText(
                    "❚❚" if st == QMediaPlayer.PlaybackState.PlayingState else "▶"
                )
            )
            self._video_player = vp
            self._video_audio = va

            if audio_source and reuse_sound and self._video_sound is not None:
                # Reusing already RAM-cached audio soundtrack! Zero reload, <0.1 ms seek!
                self._video_sound.setPlaybackRate(spd)
                if self._video_sound_out is not None:
                    self._video_sound_out.setVolume(vol)
                    self._video_sound_out.setMuted(muted)
            elif audio_source:
                ap = QMediaPlayer(self)
                aa = QAudioOutput(self)
                aa.setVolume(vol)
                aa.setMuted(muted)
                ap.setAudioOutput(aa)
                ap.setPlaybackRate(spd)
                ap.errorOccurred.connect(lambda err, msg, g=gen: self._on_video_audio_error(err, msg, gen=g))
                self._video_sound = ap
                self._video_sound_out = aa
                self._video_sound.setSource(QUrl(audio_source))
            else:
                self._video_sound = None
                self._video_sound_out = None

            self._set_video_muted(muted)
            url = QUrl.fromLocalFile(source) if Path(source).exists() else QUrl(source)
            self._video_player.setSource(url)

            self._sync_mic_for_video()
            want_play = bool(getattr(self, "_video_resume_playing", True))
            self._video_want_playing = want_play
            p_seek = int(getattr(self, "_video_pending_seek_ms", -1))

            if p_seek > 0:
                # Quality switch mid-video: hold audio cleanly at p_seek (ZERO 0:00 audio bleed!),
                # let new video stream probe its header and jump directly to p_seek in _on_video_status!
                if self._video_split and self._video_sound:
                    self._video_sound.pause()
                    self._video_sound.setPosition(p_seek)
                self._video_player.pause()
                # Safety kick: ensure playback never stalls even if LoadedMedia arrives early/late
                QTimer.singleShot(1400, lambda g=gen: self._ensure_quality_resumed(g))
            elif want_play:
                self._video_player.play()
                if self._video_split and self._video_sound:
                    self._video_sound.play()
                    self._video_sync.start()
            else:
                self._video_player.pause()
                if self._video_split and self._video_sound:
                    self._video_sound.pause()
            QTimer.singleShot(80, self._fit_video)
            QTimer.singleShot(450, self._fit_video)
        except Exception as e:
            self.write_log(f"SYS: Video playback error — {e}")
            QTimer.singleShot(0, lambda g=gen: self._close_if_gen(g))

    def _ensure_quality_resumed(self, gen: int) -> None:
        """Safety fallback so a quality switch can never remain stuck paused/loading."""
        if gen != getattr(self, "_video_gen", 0) or not self._video_on or not self._video_player:
            return
        p_seek = int(getattr(self, "_video_pending_seek_ms", -1))
        if p_seek > 0:
            self._video_pending_seek_ms = -1
            self._video_player.setPosition(p_seek)
            if self._video_split and self._video_sound:
                self._video_sound.setPosition(p_seek)
        if getattr(self, "_video_want_playing", True):
            if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._video_player.play()
            if self._video_split and self._video_sound:
                if self._video_sound.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._video_sound.setPosition(max(0, int(self._video_player.position())))
                    self._video_sound.play()
                if self._video_sync:
                    self._video_sync.start()

    def _on_video_dur(self, dur: int) -> None:
        if dur > 0 and hasattr(self, "_vid_time_dur"):
            self._vid_time_dur.setText(self._fmt_vid_ms(dur))

    def _on_video_audio_error(self, _err, msg: str = "", gen: int = -1) -> None:
        if gen != -1 and gen != getattr(self, "_video_gen", 0):
            return
        # Automatic silent soundtrack self-recovery (up to 2 retries per video generation)
        # so a transient CDN blip NEVER leaves the video muted or stuck on "Demuxing failed"!
        retries = int(getattr(self, "_video_audio_retries", 0))
        a_url = str(getattr(self, "_video_audio_url", "") or "")
        if retries < 2 and a_url and self._video_on and self._video_player:
            self._video_audio_retries = retries + 1
            cur_g = getattr(self, "_video_gen", 0)
            self.write_log(f"SYS: Recovering video soundtrack (attempt {self._video_audio_retries})…")
            QTimer.singleShot(180, lambda g=cur_g, u=a_url: self._recover_video_sound(g, u))
            return
        self.write_log(f"SYS: Video soundtrack warning — {str(msg)[:80]}")

    def _recover_video_sound(self, gen: int, audio_source: str) -> None:
        if gen != getattr(self, "_video_gen", 0) or not self._video_on or not self._video_player:
            return
        try:
            old_ap = self._video_sound
            if old_ap is not None:
                try:
                    old_ap.errorOccurred.disconnect()
                except Exception:
                    pass
                try:
                    old_ap.stop()
                    old_ap.setAudioOutput(None)
                    old_ap.setSource(QUrl())
                    old_ap.deleteLater()
                except Exception:
                    pass
                self._video_sound = None
            old_aa = self._video_sound_out
            if old_aa is not None:
                try:
                    old_aa.deleteLater()
                except Exception:
                    pass
                self._video_sound_out = None

            vol = getattr(self, "_video_vol_pref", 0.75)
            muted = bool(getattr(self, "_video_muted_pref", False))
            spd = float(getattr(self, "_video_speed_pref", 1.0))
            pos = max(0, int(self._video_player.position()))
            playing = self._video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

            ap = QMediaPlayer(self)
            aa = QAudioOutput(self)
            aa.setVolume(vol)
            aa.setMuted(muted)
            ap.setAudioOutput(aa)
            ap.setPlaybackRate(spd)
            ap.errorOccurred.connect(lambda err, m, g=gen: self._on_video_audio_error(err, m, gen=g))
            self._video_sound = ap
            self._video_sound_out = aa
            ap.setSource(QUrl(audio_source))
            if pos > 0:
                ap.setPosition(pos)
            if playing:
                ap.play()
        except Exception as e:
            self.write_log(f"SYS: Soundtrack recovery note — {e}")

    def _on_video_status(self, status, gen: int = -1) -> None:
        if gen != -1 and gen != getattr(self, "_video_gen", 0):
            return
        try:
            qbadge = self._video_quality_badge()
            if status in (
                QMediaPlayer.MediaStatus.LoadingMedia,
                QMediaPlayer.MediaStatus.BufferingMedia,
            ):
                self._video_title.setText(f"⏳  BUFFERING {self._video_base_title}{qbadge}…")
                # Hold split audio cleanly while video buffers so audio never drifts ahead & stutters!
                if status == QMediaPlayer.MediaStatus.BufferingMedia and self._video_split and self._video_sound:
                    if self._video_sound.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                        self._video_sound.pause()
            elif status in (
                QMediaPlayer.MediaStatus.BufferedMedia,
                QMediaPlayer.MediaStatus.LoadedMedia,
            ):
                # Apply seamless saved seek position ONCE after a quality switch!
                p_seek = int(getattr(self, "_video_pending_seek_ms", -1))
                if p_seek > 0 and self._video_player:
                    self._video_pending_seek_ms = -1
                    self._video_player.setPosition(p_seek)
                    if self._video_split and self._video_sound:
                        self._video_sound.setPosition(p_seek)
                    if getattr(self, "_video_want_playing", True):
                        self._video_player.play()
                        if self._video_split and self._video_sound:
                            self._video_sound.play()
                            if self._video_sync:
                                self._video_sync.start()
                elif (
                    status == QMediaPlayer.MediaStatus.BufferedMedia
                    and self._video_split
                    and self._video_sound
                    and getattr(self, "_video_want_playing", False)
                    and self._video_player
                    and self._video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                ):
                    # Video finished buffering after seek/quality switch -> snap audio into lockstep!
                    vpos = max(0, int(self._video_player.position()))
                    if abs(self._video_sound.position() - vpos) > 120:
                        self._video_sound.setPosition(vpos)
                    if self._video_sound.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                        self._video_sound.play()
                    if self._video_sync and not self._video_sync.isActive():
                        self._video_sync.start()
                self._video_title.setText(f"▶  {self._video_base_title}{qbadge}")
                self._fit_video()
            elif status == QMediaPlayer.MediaStatus.EndOfMedia:
                # Cleanly finalize finished video so choosing another song never crashes!
                if self._video_sync:
                    self._video_sync.stop()
                if self._video_sound:
                    try:
                        self._video_sound.stop()
                    except Exception:
                        pass
                self._video_title.setText(f"✓  FINISHED — {self._video_base_title}")
                self._vid_play_btn.setText("▶")
                # Restore microphone cleanly once video finishes playing!
                if self._video_auto_muted:
                    self._video_auto_muted = False
                    self._set_muted(False, "The video finished — microphone active.")
        except Exception:
            pass

    def _fit_video(self, *_a) -> None:
        """GPU-accelerated edge-to-edge FILL (default) or aspect-FIT directly on QVideoWidget."""
        if not self._video_widget:
            return
        try:
            mode = (
                Qt.AspectRatioMode.KeepAspectRatioByExpanding
                if getattr(self, "_video_fill_mode", True)
                else Qt.AspectRatioMode.KeepAspectRatio
            )
            self._video_widget.setAspectRatioMode(mode)
        except Exception:
            pass

    def _toggle_video_fit_mode(self) -> None:
        self._video_fill_mode = not getattr(self, "_video_fill_mode", True)
        self._video_fit_btn.setText("⬚  FIT" if self._video_fill_mode else "⬕  FILL")
        self._fit_video()

    def _toggle_video_fullscreen(self) -> None:
        """True in-window fullscreen — NEVER reparents QGraphicsVideoItem (fixes black screen!)."""
        try:
            in_fs = bool(getattr(self, "_video_in_fullscreen", False))
            chrome_widgets = []
            for attr in ("_left_panel", "_right_panel", "_hdr_widget", "_ftr_widget", "_content_panel", "_quiz_panel"):
                w = getattr(self, attr, None)
                if w is not None:
                    chrome_widgets.append(w)

            if in_fs:
                # Restore saved HUD chrome & splitter state
                self._video_in_fullscreen = False
                for w, was_vis in getattr(self, "_video_fs_saved_vis", []):
                    try:
                        w.setVisible(was_vis)
                    except Exception:
                        pass
                self._video_fs_saved_vis = []
                # Restore saved margins
                if getattr(self, "_video_fs_saved_margins", None) is not None:
                    cw_lay = self.centralWidget().layout() if self.centralWidget() else None
                    if cw_lay is not None:
                        cw_lay.setContentsMargins(*self._video_fs_saved_margins)
                if getattr(self, "_video_fs_was_full", False):
                    self.showFullScreen()
                elif getattr(self, "_video_fs_was_max", False):
                    self.showMaximized()
                else:
                    self.showNormal()
                self._video_fs_btn.setText("⛶  FULLSCREEN")
                QTimer.singleShot(40, self._fit_video)
                return

            # Enter true in-window fullscreen (zero reparenting -> zero black screen!)
            self._video_in_fullscreen = True
            self._video_fs_was_full = self.isFullScreen()
            self._video_fs_was_max = self.isMaximized()
            self._video_fs_saved_vis = []
            for w in chrome_widgets:
                self._video_fs_saved_vis.append((w, w.isVisible()))
                w.hide()
            cw_lay = self.centralWidget().layout() if self.centralWidget() else None
            if cw_lay is not None:
                m = cw_lay.contentsMargins()
                self._video_fs_saved_margins = (m.left(), m.top(), m.right(), m.bottom())
                cw_lay.setContentsMargins(0, 0, 0, 0)
            if self._hud_cam_stack.indexOf(self._video_cont) < 0:
                self._hud_cam_stack.addWidget(self._video_cont)
            self._hud_cam_stack.setCurrentWidget(self._video_cont)
            self._video_fs_btn.setText("⛶  EXIT FULL")
            if not self.isFullScreen():
                self.showFullScreen()
            QTimer.singleShot(50, self._fit_video)
            QTimer.singleShot(200, self._fit_video)
        except Exception as e:
            self.write_log(f"ERR: Fullscreen toggle failed — {e}")

    def _flash_video_badge(self, text: str, duration_ms: int = 900) -> None:
        badge = getattr(self, "_vid_action_badge", None)
        tmr = getattr(self, "_vid_badge_tmr", None)
        if badge is None:
            return
        badge.setText(text)
        badge.show()
        if tmr is not None:
            tmr.start(max(350, int(duration_ms)))

    def _toggle_video_play(self) -> None:
        if not self._video_player:
            return
        playing = self._video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if playing:
            self._video_want_playing = False
            self._video_player.pause()
            if self._video_split and self._video_sound:
                self._video_sound.pause()
            self._flash_video_badge("❚❚ PAUSED")
        else:
            self._video_want_playing = True
            if self._video_player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                self._video_player.setPosition(0)
                if self._video_split and self._video_sound:
                    self._video_sound.setPosition(0)
            self._video_player.play()
            if self._video_split and self._video_sound:
                vpos = max(0, int(self._video_player.position()))
                if abs(self._video_sound.position() - vpos) > 150:
                    self._video_sound.setPosition(vpos)
                self._video_sound.play()
                if self._video_sync:
                    self._video_sync.start()
            self._sync_mic_for_video()
            self._flash_video_badge("▶ PLAYING")

    def _seek_video_relative(
        self,
        delta_ms: int,
        keep_playing: bool | None = None,
        display_sec: int | None = None,
    ) -> None:
        """Rewind or fast-forward smoothly like YouTube — NEVER pauses a playing video!"""
        if not self._video_player:
            return
        if keep_playing is None:
            keep_playing = (
                self._video_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                or bool(getattr(self, "_video_want_playing", False))
            )
        self._video_want_playing = bool(keep_playing)
        dur = int(self._video_player.duration() or 0)
        cur = int(self._video_player.position() or 0)
        if dur > 0:
            upper = max(0, dur - 250)
            target = max(0, min(upper, cur + int(delta_ms)))
        else:
            target = max(0, cur + int(delta_ms))
        self._video_player.setPosition(target)
        if self._video_split and self._video_sound:
            self._video_sound.setPosition(target)
        if keep_playing:
            if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._video_player.play()
            if self._video_split and self._video_sound:
                if self._video_sound.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._video_sound.play()
                if self._video_sync and not self._video_sync.isActive():
                    self._video_sync.start()
        if hasattr(self, "_vid_time_cur"):
            self._vid_time_cur.setText(self._fmt_vid_ms(target))
        if dur > 0 and hasattr(self, "_vid_seek"):
            self._vid_seek.setValue(int((target / dur) * 1000))
        sec = int(display_sec) if display_sec is not None else abs(int(delta_ms // 1000))
        self._flash_video_badge(f"⏪ -{sec}s" if delta_ms < 0 else f"⏩ +{sec}s")
        QTimer.singleShot(140, self._sync_video_sound)

    def _seek_video(self, val: int, keep_playing: bool = False) -> None:
        if not self._video_player or self._video_player.duration() <= 0:
            return
        dur = int(self._video_player.duration())
        clamped_val = max(0, min(1000, int(val)))
        pos = int((clamped_val / 1000.0) * dur)
        if dur > 500 and pos >= dur:
            pos = dur - 250
        self._video_player.setPosition(pos)
        if self._video_split and self._video_sound:
            self._video_sound.setPosition(pos)
        if hasattr(self, "_vid_time_cur"):
            self._vid_time_cur.setText(self._fmt_vid_ms(pos))
        if keep_playing:
            self._video_want_playing = True
            if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._video_player.play()
            if self._video_split and self._video_sound:
                if self._video_sound.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._video_sound.play()
                if self._video_sync:
                    self._video_sync.start()
            self._sync_mic_for_video()
            self._flash_video_badge(f"⏩ {self._fmt_vid_ms(pos)}")
            QTimer.singleShot(140, self._sync_video_sound)

    def _on_video_pos(self, pos: int) -> None:
        if hasattr(self, "_vid_time_cur"):
            self._vid_time_cur.setText(self._fmt_vid_ms(pos))
        scrubbing = self._vid_seek.isSliderDown() or getattr(self._vid_seek, "_dragging", False)
        if self._video_player and self._video_player.duration() > 0 and not scrubbing:
            self._vid_seek.setValue(int(pos * 1000 / self._video_player.duration()))
            if hasattr(self, "_vid_time_dur") and self._vid_time_dur.text() == "0:00":
                self._vid_time_dur.setText(self._fmt_vid_ms(self._video_player.duration()))

    def _set_video_volume(self, val: int) -> None:
        v = max(0.0, min(1.0, val / 100.0))
        self._video_vol_pref = v
        if self._video_audio:
            self._video_audio.setVolume(v)
        if self._video_sound_out:
            self._video_sound_out.setVolume(v)

    def _close_if_gen(self, gen: int) -> None:
        if gen == getattr(self, "_video_gen", 0):
            self._on_video_close()

    def _on_video_close(self) -> None:
        # Bump generation so any queued start/error for an old video becomes a no-op
        self._video_gen = getattr(self, "_video_gen", 0) + 1
        # Exit in-window fullscreen first so HUD chrome is restored cleanly
        if getattr(self, "_video_in_fullscreen", False):
            try:
                self._toggle_video_fullscreen()
            except Exception:
                pass
        self._dispose_video_players()
        # NOTE: Do NOT call global clear_streams() here! media_proxy keeps a bounded
        # 24-slot LRU automatically, so an incoming new song's tokens are never wiped.
        self._video_split = False
        self._video_on = False
        self._sync_chat_bar_visibility()
        try:
            self._hud_cam_stack.setCurrentIndex(0)
            self._sync_mic_for_video()      # gives the microphone back
        except Exception:
            pass

    def cleanup_media(self) -> None:
        """Stop and release all video/music players, GPU avatar resources, timers, and thumbnails cleanly."""
        try:
            if getattr(self, "_health_tmr", None) is not None:
                self._health_tmr.stop()
        except Exception:
            pass
        try:
            _metrics.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_winmm_tbp", False) and _OS == "Windows":
                import ctypes as _ct
                _ct.windll.winmm.timeEndPeriod(1)
                self._winmm_tbp = False
        except Exception:
            pass
        self._on_video_close()
        try:
            if hasattr(self, "_media_panel") and self._media_panel is not None:
                self._media_panel.cleanup()
        except Exception:
            pass
        try:
            if getattr(self, "_glass_host", None) is not None:
                self._glass_host.hide()
                self._glass_host.close()
        except Exception:
            pass
        try:
            if hasattr(self.hud, "cleanup_gl"):
                self.hud.cleanup_gl()
        except Exception:
            pass

    def _set_video_muted(self, muted: bool) -> None:
        """Silence whichever output is carrying the sound for this video."""
        muted = bool(muted)
        if self._video_audio:
            # When the sound is a separate stream this player has none, but
            # muting it too costs nothing and keeps the two paths identical.
            self._video_audio.setMuted(muted)
        if self._video_sound_out:
            self._video_sound_out.setMuted(muted)
        self._sync_video_mute_btn()
        self._sync_mic_for_video()

    def _on_video_mute(self, muted: bool) -> None:
        self._set_video_muted(muted)

    def _sync_mic_for_video(self) -> None:
        """Close the microphone while the video is making sound.

        JARVIS subtracts its OWN output from the microphone — that is what
        core/echo.py does — but a video plays through a different output
        entirely, so the guard has never heard of it and the assistant answers
        the film. There is no arrangement in which an open microphone and a
        loudspeaker in the same room do not do that.

        So the microphone closes for exactly as long as the sound is on, and
        opens again by itself the moment it goes off or the video is closed.
        Only if JARVIS closed it: a microphone the user muted themselves stays
        muted, and pressing the mute key during a video hands the decision back
        to them for good.
        """
        out = self._video_sound_out if self._video_split else self._video_audio
        sound_on = bool(self._video_on and out and not out.isMuted())
        if sound_on and not self._muted:
            self._video_auto_muted = True
            self._set_muted(True, "The video's sound is on — silence it, close "
                                  "it, or press F4 to talk. Typing still works.")
        elif not sound_on and self._video_auto_muted:
            self._video_auto_muted = False
            self._set_muted(False, "The video is quiet again.")

    def _sync_video_sound(self) -> None:
        """Keep separate soundtrack in sync AND watch for high-res (4K/2K) stalls for adaptive fallback."""
        if not self._video_player:
            return
        try:
            if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._video_stall_ticks = 0
                return
            pos = int(self._video_player.position())
            # Adaptive stall fallback for 1440p/4K on tight network/RAM: if stuck >8s, step down 1 tier
            if int(getattr(self, "_video_active_height", 0) or 0) >= 1440 and self._video_catalog:
                if pos == self._video_last_pos_ms:
                    self._video_stall_ticks += 1
                    if self._video_stall_ticks >= 8:
                        self._video_stall_ticks = 0
                        from actions.video_player import QUALITY_LABELS, next_lower_quality
                        lower = next_lower_quality(self._video_catalog, self._video_active_height)
                        if lower:
                            self.write_log(
                                f"SYS: {QUALITY_LABELS.get(self._video_active_height, '')} stalled — "
                                f"gracefully falling back to {QUALITY_LABELS.get(lower, f'{lower}p')}."
                            )
                            self.set_video_quality(lower)
                            return
                else:
                    self._video_stall_ticks = 0
                self._video_last_pos_ms = pos

            if not (self._video_split and self._video_sound):
                return
            if self._video_player.mediaStatus() == QMediaPlayer.MediaStatus.BufferingMedia:
                return
            if self._video_sound.mediaStatus() not in (
                QMediaPlayer.MediaStatus.BufferedMedia,
                QMediaPlayer.MediaStatus.LoadedMedia,
            ):
                return
            drift = self._video_sound.position() - pos
            # Tight YouTube-style lip-sync threshold (>220 ms) checked every 350 ms
            if abs(drift) > 220:
                self._video_sound.setPosition(pos)
            if self._video_sound.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._video_sound.play()
        except Exception:
            pass

    def _sync_video_mute_btn(self) -> None:
        out = self._video_sound_out if self._video_split else self._video_audio
        muted = bool(out and out.isMuted())
        self._video_mute_btn.setText("🔇  SOUND OFF" if muted else "🔊  SOUND ON")

    def _toggle_video_mute(self) -> None:
        out = self._video_sound_out if self._video_split else self._video_audio
        if out:
            self._set_video_muted(not out.isMuted())

    def _on_video_error(self, *_a, gen: int = -1) -> None:
        if gen != -1 and gen != getattr(self, "_video_gen", 0):
            return
        err = ""
        try:
            if self._video_player:
                err = self._video_player.errorString()
        except Exception:
            pass

        # Automatic graceful fallback to a lower quality tier if 4K/2K/1080p failed!
        if self._video_catalog and int(getattr(self, "_video_active_height", 0) or 0) > 360:
            try:
                from actions.video_player import QUALITY_LABELS, next_lower_quality
                lower = next_lower_quality(self._video_catalog, self._video_active_height)
                if lower:
                    cur_lbl = QUALITY_LABELS.get(self._video_active_height, f"{self._video_active_height}p")
                    low_lbl = QUALITY_LABELS.get(lower, f"{lower}p")
                    self.write_log(f"SYS: {cur_lbl} playback failed ({err[:60]}) — falling back to {low_lbl}.")
                    self._video_title.setText(f"⚠  FALLBACK → {low_lbl}")
                    QTimer.singleShot(50, lambda h=lower: self.set_video_quality(h))
                    return
            except Exception:
                pass

        # Clear cached signed stream URLs on error (e.g. HTTP 403) so next play gets fresh ones
        try:
            from actions.video_player import invalidate_youtube_cache
            invalidate_youtube_cache()
        except Exception:
            pass
        self._video_title.setText(f"⚠  PLAYBACK ERROR — {self._video_base_title}")
        self.write_log(f"SYS: The video could not be played{(' — ' + err) if err else ''}.")
        # Defer teardown to next event-loop tick gated by generation!
        cur_g = getattr(self, "_video_gen", 0)
        QTimer.singleShot(0, lambda g=cur_g: self._close_if_gen(g))

    def stop_video(self) -> None:
        self._video_close_sig.emit()

    def video_is_playing(self) -> bool:
        return bool(self._video_on)

    # ------------------------------------------------------------------
    # Icon generation — arc-reactor style, rendered with Pillow
    # ------------------------------------------------------------------
    @staticmethod
    def _build_jarvis_icon(out_path: Path) -> bool:
        """
        Render a JARVIS arc-reactor icon at 4× resolution and downsample
        for crisp results at all sizes. Saves a multi-res .ico to out_path.
        Returns True on success.
        """
        try:
            import math
            import PIL.Image
            import PIL.ImageDraw
            import PIL.ImageFilter
        except ImportError:
            return False

        CYAN   = (0, 212, 255)
        DIM    = (0, 100, 140)
        DARK   = (0, 6, 10)
        GLOW   = (0, 160, 200)
        WHITE  = (220, 240, 255)

        def _render(sz: int) -> PIL.Image.Image:
            S  = sz * 4                     # draw at 4× then downscale
            img = PIL.Image.new("RGBA", (S, S), (0, 0, 0, 0))
            d   = PIL.ImageDraw.Draw(img)
            cx = cy = S // 2

            # ── filled background circle ──────────────────────────────────
            R = S // 2 - 2
            d.ellipse([cx-R, cy-R, cx+R, cy+R], fill=(*DARK, 255))

            # ── outer border ring ─────────────────────────────────────────
            lw = max(2, S // 40)
            d.ellipse([cx-R, cy-R, cx+R, cy+R],
                      outline=(*CYAN, 220), width=lw)

            # ── mid decorative ring ───────────────────────────────────────
            R2 = int(R * 0.72)
            d.ellipse([cx-R2, cy-R2, cx+R2, cy+R2],
                      outline=(*DIM, 180), width=max(1, lw // 2))

            # ── 6 radial spokes (hex bolt) ────────────────────────────────
            R_inner = int(R * 0.30)
            R_outer = int(R * 0.62)
            spoke_w = max(1, S // 80)
            for i in range(6):
                angle = math.radians(i * 60 - 30)
                x1 = cx + int(R_inner * math.cos(angle))
                y1 = cy + int(R_inner * math.sin(angle))
                x2 = cx + int(R_outer * math.cos(angle))
                y2 = cy + int(R_outer * math.sin(angle))
                d.line([x1, y1, x2, y2], fill=(*GLOW, 200), width=spoke_w)

            # ── 6 tick marks on outer ring ────────────────────────────────
            for i in range(6):
                angle = math.radians(i * 60)
                for dr in range(lw * 2):
                    rx = (R - lw - dr)
                    d.point(
                        [cx + int(rx * math.cos(angle)),
                         cy + int(rx * math.sin(angle))],
                        fill=(*WHITE, 220),
                    )

            # ── inner glowing ring ────────────────────────────────────────
            Ri = int(R * 0.26)
            d.ellipse([cx-Ri, cy-Ri, cx+Ri, cy+Ri],
                      outline=(*CYAN, 255), width=max(2, lw))

            # ── bright glow soft blur applied before core ─────────────────
            # (draw a slightly larger cyan circle on a separate layer)
            glow_layer = PIL.Image.new("RGBA", (S, S), (0, 0, 0, 0))
            gd = PIL.ImageDraw.Draw(glow_layer)
            Rc = int(R * 0.13)
            gd.ellipse([cx-Rc*2, cy-Rc*2, cx+Rc*2, cy+Rc*2],
                       fill=(*CYAN, 110))
            glow_layer = glow_layer.filter(PIL.ImageFilter.GaussianBlur(S // 14))
            img = PIL.Image.alpha_composite(img, glow_layer)
            d   = PIL.ImageDraw.Draw(img)

            # ── core dot ──────────────────────────────────────────────────
            d.ellipse([cx-Rc, cy-Rc, cx+Rc, cy+Rc], fill=(*WHITE, 255))

            # ── downscale to target size ──────────────────────────────────
            return img.resize((sz, sz), PIL.Image.LANCZOS)

        try:
            sizes  = [256, 128, 64, 48, 32, 16]
            frames = [_render(s) for s in sizes]
            frames[0].save(
                out_path,
                format="ICO",
                append_images=frames[1:],
                sizes=[(s, s) for s in sizes],
            )
            return True
        except Exception as e:
            print(f"[Shortcut] ⚠️  Icon generation failed: {e}")
            return False

    @staticmethod
    def _create_lnk_windows(lnk: str, target: str, args: str,
                             work_dir: str, icon_loc: str) -> None:
        """
        Create a Windows .lnk shortcut WITHOUT launching PowerShell or cmd.
        Tries win32com (pywin32) first; falls back to wscript.exe + VBScript.
        wscript.exe is a GUI-mode host — it never opens a console window.
        """
        # ── Option 1: pywin32 (pure Python COM, zero subprocess) ──────────
        try:
            from win32com.client import Dispatch   # type: ignore
            sh = Dispatch("WScript.Shell")
            sc = sh.CreateShortCut(lnk)
            sc.TargetPath       = target
            sc.Arguments        = f'"{args}"'
            sc.WorkingDirectory = work_dir
            sc.Description      = "NIMO — Intelligent AI Desktop Assistant (Developed by Nithish)"
            sc.IconLocation     = icon_loc
            sc.save()
            return
        except ImportError:
            pass

        # ── Option 2: wscript.exe + VBScript (always available on Windows,
        #    GUI-mode executable — never opens a console window) ────────────
        vbs = "\n".join([
            'Set ws = CreateObject("WScript.Shell")',
            f'Set sc = ws.CreateShortcut("{lnk}")',
            f'sc.TargetPath = "{target}"',
            f'sc.Arguments = Chr(34) & "{args}" & Chr(34)',
            f'sc.WorkingDirectory = "{work_dir}"',
            'sc.Description = "NIMO — Intelligent AI Desktop Assistant (Developed by Nithish)"',
            f'sc.IconLocation = "{icon_loc}"',
            'sc.Save',
        ])
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".vbs")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(vbs)
            proc = subprocess.Popen(
                ["wscript.exe", "/nologo", tmp],
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            )
            proc.wait(timeout=10)
        finally:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    @staticmethod
    def _get_desktop_dir() -> Path:
        """
        Resolve the user's REAL desktop directory instead of assuming
        ~/Desktop, which breaks when:
          • OneDrive "Known Folder Move" relocates the desktop
            (C:/Users/x/OneDrive/Desktop) — very common on Win 10/11;
          • the XDG desktop is localized on Linux (~/Masaüstü,
            ~/Schreibtisch, ~/Bureau, …).
        Falls back to ~/Desktop only as a last resort.
        """
        home = Path.home()
        _os = platform.system()

        if _os == "Windows":
            # ── 1) SHGetKnownFolderPath(FOLDERID_Desktop) — the canonical
            #       answer; follows OneDrive redirection. No dependencies. ──
            try:
                import ctypes
                from ctypes import wintypes

                class _GUID(ctypes.Structure):
                    _fields_ = [("Data1", wintypes.DWORD),
                                ("Data2", wintypes.WORD),
                                ("Data3", wintypes.WORD),
                                ("Data4", ctypes.c_ubyte * 8)]

                # FOLDERID_Desktop {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
                fid = _GUID(0xB4BFCC3A, 0xDB2C, 0x424C,
                            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9,
                                                 0x9A, 0x87, 0xC6, 0x41))
                buf = ctypes.c_wchar_p()
                if ctypes.windll.shell32.SHGetKnownFolderPath(
                        ctypes.byref(fid), 0, None, ctypes.byref(buf)) == 0:
                    p = Path(buf.value)
                    ctypes.windll.ole32.CoTaskMemFree(buf)
                    if p.is_dir():
                        return p
            except Exception:
                pass

            # ── 2) Registry: User Shell Folders (may contain %VARS%) ──────
            try:
                import winreg
                with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion"
                        r"\Explorer\User Shell Folders") as key:
                    val, _t = winreg.QueryValueEx(key, "Desktop")
                p = Path(os.path.expandvars(val))
                if p.is_dir():
                    return p
            except Exception:
                pass

        elif _os == "Linux":
            # ── xdg-user-dir honours localized names (~/Masaüstü, …) ──────
            try:
                out = subprocess.run(["xdg-user-dir", "DESKTOP"],
                                     capture_output=True, text=True, timeout=5)
                p = Path(out.stdout.strip())
                if out.stdout.strip() and p != home and p.is_dir():
                    return p
            except Exception:
                pass
            try:
                cfg = home / ".config" / "user-dirs.dirs"
                for line in cfg.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("XDG_DESKTOP_DIR"):
                        val = line.split("=", 1)[1].strip().strip('"')
                        p = Path(val.replace("$HOME", str(home)))
                        if p != home and p.is_dir():
                            return p
            except Exception:
                pass

        # macOS: ~/Desktop is always the real path (localization is
        # display-only). Everything else lands here as a last resort.
        return home / "Desktop"

    def _create_desktop_shortcut(self):
        """
        Create a desktop shortcut on Windows / macOS / Linux.
        Never opens a terminal, console, or PowerShell window on any platform.
        """
        import stat as _stat
        script  = Path(__file__).resolve().parent / "main.py"
        python  = Path(sys.executable)
        desktop = self._get_desktop_dir()

        # NIMO Kawaii application icon (.ico — also exported as .png for Linux/macOS)
        ico_path = Path(__file__).resolve().parent / "config" / "nimo.ico"
        if not ico_path.exists():
            ico_path = Path(__file__).resolve().parent / "config" / "nimo.ico"
        if not ico_path.exists():
            self._build_jarvis_icon(ico_path)

        try:
            _os = platform.system()

            # ── Windows ───────────────────────────────────────────────────────
            if _os == "Windows":
                pythonw  = python.parent / "pythonw.exe"
                target   = str(pythonw if pythonw.exists() else python)
                lnk      = str(desktop / "NIMO.lnk")
                icon_loc = str(ico_path) if ico_path.exists() else f"{target},0"
                self._create_lnk_windows(lnk, target, str(script),
                                         str(script.parent), icon_loc)

            # ── macOS — proper .app bundle (no Terminal window) ───────────────
            elif _os == "Darwin":
                app     = desktop / "NIMO.app"
                mac_dir = app / "Contents" / "MacOS"
                res_dir = app / "Contents" / "Resources"
                mac_dir.mkdir(parents=True, exist_ok=True)
                res_dir.mkdir(exist_ok=True)

                # Launcher executable (bash — runs as background process,
                # macOS does NOT open Terminal for executables inside .app bundles)
                launcher = mac_dir / "NIMO"
                launcher.write_text(
                    "#!/usr/bin/env bash\n"
                    f'cd "{script.parent}"\n'
                    f'exec "{python}" "{script}"\n'
                )
                launcher.chmod(launcher.stat().st_mode
                               | _stat.S_IEXEC | _stat.S_IXGRP | _stat.S_IXOTH)

                # Minimal Info.plist (required for .app recognition)
                (app / "Contents" / "Info.plist").write_text(
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                    '<plist version="1.0"><dict>\n'
                    '  <key>CFBundleExecutable</key><string>NIMO</string>\n'
                    '  <key>CFBundleIdentifier</key>'
                    '<string>com.nimo.assistant</string>\n'
                    '  <key>CFBundleName</key><string>NIMO</string>\n'
                    '  <key>CFBundlePackageType</key><string>APPL</string>\n'
                    '  <key>CFBundleVersion</key><string>1.0</string>\n'
                    '</dict></plist>\n'
                )

                # Optional: copy icon as .icns (skip silently if Pillow is missing)
                try:
                    import PIL.Image
                    icns = res_dir / "AppIcon.icns"
                    PIL.Image.open(ico_path).save(icns, format="ICNS")
                    # Inject icon reference into plist
                    plist = app / "Contents" / "Info.plist"
                    txt = plist.read_text()
                    plist.write_text(
                        txt.replace(
                            '</dict></plist>',
                            '  <key>CFBundleIconFile</key>'
                            '<string>AppIcon</string>\n</dict></plist>\n',
                        )
                    )
                except Exception:
                    pass  # icon is optional

            # ── Linux — .desktop file (Terminal=false, no console) ────────────
            else:
                # Export .ico → .png for better desktop integration
                png_path = ico_path.with_suffix(".png")
                if not png_path.exists() and ico_path.exists():
                    try:
                        import PIL.Image
                        PIL.Image.open(ico_path).resize(
                            (256, 256), PIL.Image.LANCZOS
                        ).save(png_path, format="PNG")
                    except Exception:
                        png_path = ico_path  # fallback to .ico

                icon_line = f"Icon={png_path}\n" if png_path.exists() else ""
                desk = desktop / "NIMO.desktop"
                desk.write_text(
                    "[Desktop Entry]\n"
                    "Name=NIMO\n"
                    f"Exec={python} {script}\n"
                    f"Path={script.parent}\n"
                    "Type=Application\n"
                    "Terminal=false\n"
                    "Categories=Utility;\n"
                    + icon_line
                )
                desk.chmod(desk.stat().st_mode | 0o755)

            self._log.append_log("SYS: Desktop shortcut created.")
        except Exception as e:
            self._log.append_log(f"ERR: Shortcut failed — {e}")

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _overlay_host(self) -> QWidget:
        gh = getattr(self, "_glass_host", None)
        return gh if gh is not None else self.centralWidget()

    def _sync_glass_host(self) -> None:
        gh = getattr(self, "_glass_host", None)
        cw = self.centralWidget()
        if gh is None or cw is None:
            return
        should_show = bool(self.isVisible() and not self.isMinimized() and not self.isHidden())
        if not should_show:
            if gh.isVisible():
                gh.hide()
            return
        gp = cw.mapToGlobal(QPoint(0, 0))
        rect = QRect(gp.x(), gp.y(), max(32, cw.width()), max(32, cw.height()))
        if gh.geometry() != rect:
            gh.setGeometry(rect)
        if not gh.isVisible():
            gh.show()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_glass_host()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_glass_host()
        if getattr(self.hud, "_gl_win", None) is not None and self.hud._use_direct_gl():
            self.hud._gl_win.update()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_glass_host()

    def changeEvent(self, event):
        super().changeEvent(event)
        self._sync_glass_host()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_glass_host()
        cw = self.centralWidget()
        if self._overlay and self._overlay.isVisible():
            ow, oh = 460, 390
            self._overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        if self._remote_overlay and self._remote_overlay.isVisible():
            ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
            self._remote_overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        if self._customize_overlay and self._customize_overlay.isVisible():
            ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
            oh = min(oh, cw.height() - 16)
            self._customize_overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        # Camera preview — bottom-right corner of the center/HUD area
        pw = _CameraPreview._W
        ph = self._cam_preview.height() or _CameraPreview._H
        self._cam_preview.setGeometry(
            cw.width() - _RIGHT_W - pw - 12,
            cw.height() - ph - 28,
            pw, ph,
        )
        # Clipboard panel — bottom-center
        if hasattr(self, '_clipboard_panel') and self._clipboard_panel.isVisible():
            self._position_clipboard_panel()
        # Minimalist floating glass UI layers
        if hasattr(self, '_position_minimal_ui'):
            self._position_minimal_ui()
        # Quick drawer — reposition if open
        if hasattr(self, '_quick_drawer') and self._quick_drawer.isVisible():
            self._position_quick_drawer()
        if hasattr(self, '_ctrl_drawer') and self._ctrl_drawer.isVisible():
            self._position_ctrl_drawer()
        self._fit_video()

    # ── Minimalist Glassmorphism Layout & Smooth Panel Animations (IMAGE 2) ──
    _PANEL_TOP_Y: int = 24
    _PANEL_MARGIN_X: int = 18

    def _minimal_panel_rect(self, width: int, side: str = "right") -> QRect:
        cw = self.centralWidget()
        W, H = cw.width(), cw.height()
        pw = min(width, max(230, int(W * 0.25)))
        top_y = self._PANEL_TOP_Y
        bot_pad = 108
        ph = max(240, H - top_y - bot_pad)
        x = self._PANEL_MARGIN_X if side == "left" else (W - pw - self._PANEL_MARGIN_X)
        return QRect(x, top_y, pw, ph)

    def _position_minimal_ui(self) -> None:
        cw = self.centralWidget()
        if cw is None or not hasattr(self, "_chat_bar"):
            return
        W, H = cw.width(), cw.height()
        if W < 100 or H < 100:
            return

        # 1. Bottom centered glass Chat Input Bar (matching IMAGE 2 proportions!)
        bar_w = min(1060, max(440, W - 72))
        bar_h = self._chat_bar.height()
        bar_x = (W - bar_w) // 2
        bar_y = H - bar_h - 14
        self._chat_bar.setGeometry(bar_x, bar_y, bar_w, bar_h)

        # 2. Coordinate Chat Bar, Settings, and Activity Log cleanly around media & video!
        self._sync_chat_bar_visibility()

    def _sync_chat_bar_visibility(self) -> None:
        """Auto-manage Chat Bar, Activity Log, and Settings around Images, Videos & Audio:
        - Images / Audio / Videos list / Info open (no HUD video):
            * Hide bottom chat bar
            * Auto-collapse Activity Log to top-right pill (and Settings to top-left pill)
              so DISMISS ✕ and media cards are 100% unobstructed
        - HUD Video playing:
            * Hide chat bar, Activity Log (panel AND pill), and Settings (drawer AND pill)
              so video controls (Quality, Speed, Fullscreen, CLOSE, Seek) are 100% unobstructed
        - All media & video closed:
            * Automatically restore chat bar, Activity Log, and Settings to their pre-media state.
        """
        bar = getattr(self, "_chat_bar", None)
        cw = self.centralWidget()
        if bar is None or cw is None:
            return
        W, H = cw.width(), cw.height()
        top_y = self._PANEL_TOP_Y
        mx = self._PANEL_MARGIN_X

        video_open = bool(getattr(self, "_video_on", False))
        content_open = bool(
            (hasattr(self, "_content_panel") and not self._content_panel.isHidden())
            or (hasattr(self, "_quiz_panel") and not self._quiz_panel.isHidden())
        )
        any_media = video_open or content_open

        if any_media and not getattr(self, "_media_chrome_active", False):
            self._media_chrome_active = True
            self._activity_restore_after_media = not getattr(self, "_activity_minimized", False)
            self._settings_restore_after_media = bool(getattr(self, "_settings_open", False))
            for anim_attr in ("_activity_anim", "_settings_anim"):
                anim = getattr(self, anim_attr, None)
                if anim is not None:
                    try:
                        anim.stop()
                    except Exception:
                        pass
            self._activity_minimized = True
            self._settings_open = False
            if hasattr(self, "_settings_btn"):
                self._settings_btn.set_active(False)
        elif not any_media and getattr(self, "_media_chrome_active", False):
            self._media_chrome_active = False
            if self._activity_restore_after_media is not None:
                self._activity_minimized = not bool(self._activity_restore_after_media)
            if self._settings_restore_after_media is not None:
                self._settings_open = bool(self._settings_restore_after_media)
                if hasattr(self, "_settings_btn"):
                    self._settings_btn.set_active(self._settings_open)
            self._activity_restore_after_media = None
            self._settings_restore_after_media = None

        # 1. Chat Bar visibility
        if any_media:
            bar.hide()
        else:
            bar.show()
            bar.raise_()

        if not hasattr(self, "_activity_panel") or not hasattr(self, "_settings_drawer"):
            return

        # 2. HUD Video playing OR Search/Content Fullscreen -> hide BOTH expanded panels AND top pills completely!
        if video_open or getattr(self, "_content_in_fullscreen", False):
            self._activity_panel.hide()
            self._activity_tab.hide()
            self._settings_drawer.hide()
            self._settings_btn.hide()
            return

        # 3. Idle OR Images/Audio/Videos list (no HUD video) -> place Settings & Activity Log cleanly
        if W >= 100 and H >= 100:
            set_rect = self._minimal_panel_rect(308, side="left")
            if self._settings_open:
                self._settings_btn.hide()
                self._settings_drawer.setGeometry(set_rect)
                self._settings_drawer.show()
                self._settings_drawer.raise_()
            else:
                self._settings_drawer.hide()
                self._settings_btn.move(mx, top_y)
                self._settings_btn.show()
                self._settings_btn.raise_()

            act_rect = self._minimal_panel_rect(308, side="right")
            if self._activity_minimized:
                self._activity_panel.hide()
                self._activity_tab.move(W - self._activity_tab.width() - mx, top_y)
                self._activity_tab.show()
                self._activity_tab.raise_()
            else:
                self._activity_tab.hide()
                self._activity_panel.setGeometry(act_rect)
                self._activity_panel.show()
                self._activity_panel.raise_()

    def eventFilter(self, obj, ev):
        if obj in (getattr(self, "_content_panel", None), getattr(self, "_quiz_panel", None)):
            et = ev.type()
            if et in (QEvent.Type.Show, QEvent.Type.Hide):
                self._sync_chat_bar_visibility()
        return super().eventFilter(obj, ev)

    def _toggle_settings_drawer(self) -> None:
        self._set_settings_open(not self._settings_open, animate=True)

    def _set_settings_open(self, open_flag: bool, animate: bool = True) -> None:
        open_flag = bool(open_flag)
        if open_flag == self._settings_open and self._settings_drawer.isVisible() == open_flag:
            return
        self._settings_open = open_flag
        self._settings_btn.set_active(open_flag)
        target_rect = self._minimal_panel_rect(308, side="left")
        off_rect = QRect(-target_rect.width() - 16, target_rect.y(), target_rect.width(), target_rect.height())

        if self._settings_anim is not None:
            try:
                self._settings_anim.stop()
            except Exception:
                pass

        if open_flag:
            self._settings_btn.hide()
            if not animate:
                self._settings_drawer.setGeometry(target_rect)
                self._settings_drawer.show()
                self._settings_drawer.raise_()
                return
            self._settings_drawer.setGeometry(off_rect)
            self._settings_drawer.show()
            self._settings_drawer.raise_()
            anim = QPropertyAnimation(self._settings_drawer, b"geometry", self)
            anim.setDuration(240)
            anim.setStartValue(off_rect)
            anim.setEndValue(target_rect)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._settings_anim = anim
            anim.start()
        else:
            def _after_close():
                if not self._settings_open:
                    self._settings_drawer.hide()
                    if not getattr(self, "_video_on", False):
                        self._settings_btn.move(self._PANEL_MARGIN_X, self._PANEL_TOP_Y)
                        self._settings_btn.show()
                        self._settings_btn.raise_()

            if not animate or not self._settings_drawer.isVisible():
                _after_close()
                return
            anim = QPropertyAnimation(self._settings_drawer, b"geometry", self)
            anim.setDuration(210)
            anim.setStartValue(self._settings_drawer.geometry())
            anim.setEndValue(off_rect)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.finished.connect(_after_close)
            self._settings_anim = anim
            anim.start()

    def _set_activity_minimized(self, minimized: bool, animate: bool = True) -> None:
        minimized = bool(minimized)
        if minimized == self._activity_minimized:
            return
        self._activity_minimized = minimized
        cw = self.centralWidget()
        W = cw.width()
        open_rect = self._minimal_panel_rect(308, side="right")
        off_rect = QRect(W + 16, open_rect.y(), open_rect.width(), open_rect.height())
        tab_pos = QPoint(W - self._activity_tab.width() - self._PANEL_MARGIN_X, self._PANEL_TOP_Y)

        if self._activity_anim is not None:
            try:
                self._activity_anim.stop()
            except Exception:
                pass

        if minimized:
            self._activity_tab.move(tab_pos)
            if not animate:
                self._activity_panel.hide()
                self._activity_tab.show()
                self._activity_tab.raise_()
                return
            anim = QPropertyAnimation(self._activity_panel, b"geometry", self)
            anim.setDuration(220)
            anim.setStartValue(self._activity_panel.geometry())
            anim.setEndValue(off_rect)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)

            def _after_min():
                if self._activity_minimized:
                    self._activity_panel.hide()
                    if not getattr(self, "_video_on", False):
                        self._activity_tab.move(
                            cw.width() - self._activity_tab.width() - self._PANEL_MARGIN_X,
                            self._PANEL_TOP_Y,
                        )
                        self._activity_tab.show()
                        self._activity_tab.raise_()

            anim.finished.connect(_after_min)
            self._activity_anim = anim
            anim.start()
        else:
            self._activity_tab.hide()
            if not animate:
                self._activity_panel.setGeometry(open_rect)
                self._activity_panel.show()
                self._activity_panel.raise_()
                return
            self._activity_panel.setGeometry(off_rect)
            self._activity_panel.show()
            self._activity_panel.raise_()
            anim = QPropertyAnimation(self._activity_panel, b"geometry", self)
            anim.setDuration(240)
            anim.setStartValue(off_rect)
            anim.setEndValue(open_rect)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._activity_anim = anim
            anim.start()

    def _apply_glass_theme(self, theme: str) -> None:
        t = "light" if theme == "light" else "dark"
        self._ui_theme = t
        self._settings_btn.set_theme(t)
        self._chat_bar.set_theme(t)
        self._activity_panel.set_theme(t)
        self._activity_tab.set_theme(t)
        self._settings_drawer.set_theme(t)

    def _on_glass_voice_changed(self, _voice_name: str) -> None:
        if self.on_voice_change:
            self.on_voice_change()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e: QDropEvent):
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if path and Path(path).is_file():
                self._on_file_selected(path)

    def _on_file_cleared(self) -> None:
        self._current_file = None

    def _send_text(self, txt: str) -> None:
        clean = (txt or "").strip()
        if not clean:
            return
        self._log.append_log(f"You: {clean}")
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(clean,), daemon=True).start()

    def _update_metrics(self):
        if not hasattr(self, "_bar_cpu"):
            return
        snap = _metrics.snapshot()

        # CPU
        cpu = snap["cpu"]
        self._bar_cpu.set_value(cpu, f"{cpu:.0f}%")

        # MEM
        mem = snap["mem"]
        self._bar_mem.set_value(mem, f"{mem:.0f}%")

        # NET
        net = snap["net"]
        if net < 1.0:
            net_str = f"{net*1024:.0f}KB/s"
        else:
            net_str = f"{net:.1f}MB/s"
        net_pct = min(100, net * 10)  # 10 MB/s = %100
        self._bar_net.set_value(net_pct, net_str)

        # GPU
        gpu = snap["gpu"]
        if gpu >= 0:
            self._bar_gpu.set_value(gpu, f"{gpu:.0f}%")
        else:
            self._bar_gpu.set_value(0, "N/A")

        # TMP
        tmp = snap["tmp"]
        if tmp >= 0:
            tmp_pct = min(100, (tmp / 100) * 100)
            self._bar_tmp.set_value(tmp_pct, f"{tmp:.0f}°C")
        else:
            self._bar_tmp.set_value(0, "N/A")

        try:
            boot_t  = psutil.boot_time()
            elapsed = time.time() - boot_t
            h = int(elapsed // 3600)
            m = int((elapsed % 3600) // 60)
            self._uptime_lbl.setText(f"UPTIME   <span style='color:#00ff88;'>{h:02d}:{m:02d}</span>")
        except Exception:
            self._uptime_lbl.setText("UPTIME   <span style='color:#00ff88;'>--:--</span>")

        ping_ms = snap.get("ping_ms", -1.0)
        if ping_ms >= 0:
            self._proc_lbl.setText(f"PING: <span style='color:#00f0ff;'>~{ping_ms:.0f}ms</span>")
        else:
            self._proc_lbl.setText("PING: <span style='color:#ffb800;'>N/A</span>")


    def _build_header(self) -> QWidget:
        w = _HeaderBannerWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(14, 6, 16, 6)
        lay.setSpacing(10)

        # Left brand cluster: A emblem + NIMO / AI ASSISTANT + action pills
        logo = _BrandLogoWidget()
        lay.addWidget(logo, alignment=Qt.AlignmentFlag.AlignVCenter)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(0)
        brand_col.setContentsMargins(0, 0, 0, 0)
        _disp = self._assistant_name.upper()
        self._title_lbl = QLabel(_disp)
        self._title_lbl.setFont(_hfont("brand", 16, bold=True, spacing=3.5))
        self._title_lbl.setStyleSheet(
            "color: #f4f9ff; background: transparent; border: none;"
        )
        brand_col.addWidget(self._title_lbl)

        self._sub_lbl = QLabel("AI ASSISTANT")
        self._sub_lbl.setFont(_hfont("head", 8, bold=True, spacing=2.6))
        self._sub_lbl.setStyleSheet(
            "color: #93c5fd; background: transparent; border: none;"
        )
        brand_col.addWidget(self._sub_lbl)
        lay.addLayout(brand_col)

        lay.addSpacing(8)
        _icon_btn_css = """
            QPushButton {
                background: rgba(12, 22, 54, 215);
                color: #dbeafe;
                border: 1.5px solid #2b6cb0;
                border-radius: 7px;
            }
            QPushButton:hover {
                background: rgba(20, 40, 88, 235);
                border: 1.5px solid #00f0ff;
                color: #ffffff;
            }
            QPushButton:checked {
                background: rgba(10, 42, 74, 240);
                border: 1.5px solid #00f0ff;
                color: #00f0ff;
            }
        """
        self._drawer_btn = QPushButton("⚙")
        self._drawer_btn.setFixedSize(32, 32)
        self._drawer_btn.setFont(QFont("Segoe UI", 12))
        self._drawer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_btn.setStyleSheet(_icon_btn_css)
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.setToolTip("Settings & Setup")
        self._drawer_btn.clicked.connect(self._toggle_drawer)
        lay.addWidget(self._drawer_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._ctrl_btn = QPushButton("⊞")
        self._ctrl_btn.setFixedSize(32, 32)
        self._ctrl_btn.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
        self._ctrl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ctrl_btn.setToolTip("Dashboard & Controls")
        self._ctrl_btn.setStyleSheet(_icon_btn_css)
        self._ctrl_btn.setCheckable(True)
        self._ctrl_btn.clicked.connect(self._toggle_controls)
        lay.addWidget(self._ctrl_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._voice_hdr_btn = QPushButton("ılı VOICE ON")
        self._voice_hdr_btn.setFixedHeight(32)
        self._voice_hdr_btn.setFont(_hfont("head", 9, bold=True, spacing=1.2))
        self._voice_hdr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._voice_hdr_btn.setToolTip("Voice Settings — NIMO voice profile & speed")
        self._voice_hdr_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #04391f, stop:1 #065f32);
                color: #ecfdf5;
                border: 1.5px solid #00ff88;
                border-radius: 7px;
                padding: 0 12px;
            }
            QPushButton:hover {
                background: #066e3c;
                color: #ffffff;
                border: 1.5px solid #6ee7b7;
            }
        """)
        self._voice_hdr_btn.clicked.connect(self._open_customize)
        lay.addWidget(self._voice_hdr_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        # Space for center tagline painted cleanly by _HeaderBannerWidget
        lay.addStretch(1)

        # Right digital clock card
        clock_box = QFrame()
        clock_box.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(0,38,98,242), stop:0.55 rgba(24,8,68,242), stop:1 rgba(0,48,110,242));
                border: 2px solid #00E5FF;
                border-radius: 9px;
            }
        """)
        right_col = QVBoxLayout(clock_box)
        right_col.setContentsMargins(14, 3, 14, 3)
        right_col.setSpacing(0)
        self._clock_lbl = QLabel("00:00:00")
        self._clock_lbl.setFont(_hfont("brand", 16, bold=True, spacing=1.8))
        self._clock_lbl.setStyleSheet("color: #00f0ff; background: transparent; border: none;")
        self._clock_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_col.addWidget(self._clock_lbl)

        self._date_lbl = QLabel("")
        self._date_lbl.setFont(_hfont("ui", 8, bold=True, spacing=0.6))
        self._date_lbl.setStyleSheet("color: #e2e8f0; background: transparent; border: none;")
        self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_col.addWidget(self._date_lbl)
        lay.addWidget(clock_box, alignment=Qt.AlignmentFlag.AlignVCenter)
        w.set_side_widgets(self._voice_hdr_btn, clock_box)
        return w

    def _tick_clock(self):
        if not hasattr(self, "_clock_lbl"):
            return
        self._clock_lbl.setText(time.strftime("%H:%M:%S"))
        self._date_lbl.setText(time.strftime("%a, %d %b %Y"))

    def _build_left_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_LEFT_W)
        w.setStyleSheet("background: #040614;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 6, 8)
        lay.setSpacing(8)

        # Primary live telemetry chamfered card
        card = _HoloCardFrame("SYSTEM STATUS", icon_kind="pulse",
                              c_left="#00E5FF", c_right="#FF00D4", chevrons=False)
        c_lay = card.body_layout()
        c_lay.setContentsMargins(10, 38, 10, 12)
        c_lay.setSpacing(10)

        self._bar_cpu = MetricBar("CPU", "#00E5FF", "#FF1744", icon_kind="cpu", show_bar=True)
        self._bar_mem = MetricBar("MEMORY", "#006BFF", "#8B00FF", icon_kind="mem", show_bar=True)
        self._bar_net = MetricBar("NET", "#00FF88", "#00E5FF", icon_kind="net", show_bar=False)
        self._bar_gpu = MetricBar("GPU", "#00E5FF", "#FF7A00", icon_kind="gpu", show_bar=False)
        self._bar_tmp = MetricBar("TEMP", "#006BFF", "#FF7A00", icon_kind="tmp", show_bar=False)

        for bar in (self._bar_cpu, self._bar_mem, self._bar_net, self._bar_gpu, self._bar_tmp):
            c_lay.addWidget(bar)

        c_lay.addStretch(1)

        div = QFrame()
        div.setFrameShape(QFrame.Shape.HLine)
        div.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #00e5ff, stop:1 #9b30ff); max-height: 1px; border: none; margin: 2px 2px;")
        c_lay.addWidget(div)

        # Bottom telemetry block: green up-arrow + UPTIME / PING / OS
        up_row = QHBoxLayout()
        up_row.setContentsMargins(2, 4, 2, 4)
        up_row.setSpacing(8)
        arrow_lbl = QLabel("▲")
        arrow_lbl.setFont(_hfont("brand", 20, bold=True))
        arrow_lbl.setStyleSheet("color: #00ff88; background: transparent; border: none;")
        up_row.addWidget(arrow_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        self._uptime_lbl = QLabel("UPTIME   <span style='color:#00ff88;'>--:--</span>")
        self._uptime_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._uptime_lbl.setFont(_hfont("mono", 8, bold=True))
        self._uptime_lbl.setStyleSheet("color: #e2e8f0; background: transparent; border: none;")
        info_col.addWidget(self._uptime_lbl)

        self._proc_lbl = QLabel("PING: <span style='color:#00f0ff;'>--</span>")
        self._proc_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._proc_lbl.setFont(_hfont("mono", 8, bold=True))
        self._proc_lbl.setStyleSheet("color: #cbd5e1; background: transparent; border: none;")
        info_col.addWidget(self._proc_lbl)

        os_badge = _os_badge()
        os_lbl = QLabel(f"OS: <span style='color:#00f0ff;'>{os_badge}</span>")
        os_lbl.setTextFormat(Qt.TextFormat.RichText)
        os_lbl.setFont(_hfont("mono", 8, bold=True))
        os_lbl.setStyleSheet("color: #cbd5e1; background: transparent; border: none;")
        info_col.addWidget(os_lbl)

        up_row.addLayout(info_col, stretch=1)
        c_lay.addLayout(up_row)

        lay.addWidget(card, stretch=1)

        # 3 glowing chamfered functional status modules
        lay.addWidget(_HoloStatusCard("AI CORE", "ONLINE", "#00FF88", "core", dots=True))
        lay.addWidget(_HoloStatusCard("TACTICAL", "SECURED", "#8B00FF", "shield", dots=False))
        lay.addWidget(_HoloStatusCard("PROTOCOL", APP_PROTOCOL, "#006BFF", "rocket", dots=False))

        return w

    def _build_right_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_RIGHT_W)
        w.setStyleSheet("background: #040614;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 8, 10, 8)
        lay.setSpacing(8)

        # 1. Activity Log chamfered holographic card
        log_card = _HoloCardFrame("ACTIVITY LOG", icon_kind="log",
                                  c_left="#00E5FF", c_right="#FF00D4",
                                  chevrons=True, watermark=True)
        self._log = LogWidget()
        log_card.body_layout().addWidget(self._log, stretch=1)
        lay.addWidget(log_card, stretch=1)

        # 2. File Upload chamfered holographic card
        up_card = _HoloCardFrame("FILE UPLOAD", icon_kind="upload",
                                 c_left="#8B00FF", c_right="#00E5FF",
                                 chevrons=True, watermark=False)
        up_lay = up_card.body_layout()
        self._drop_zone = FileDropZone()
        self._drop_zone.setFixedHeight(96)
        self._drop_zone.file_selected.connect(self._on_file_selected)
        up_lay.addWidget(self._drop_zone)

        self._file_hint = QLabel("No file loaded — drop or click above to upload")
        self._file_hint.setFont(_hfont("ui", 8))
        self._file_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._file_hint.setStyleSheet("color: #dbeafe; background: transparent; border: none;")
        self._file_hint.setWordWrap(True)
        up_lay.addWidget(self._file_hint)
        lay.addWidget(up_card)

        # 3. Command Input chamfered holographic card
        cmd_card = _HoloCardFrame("COMMAND INPUT", icon_kind="keyboard",
                                  c_left="#00E5FF", c_right="#FF00D4",
                                  chevrons=False, watermark=False)
        cmd_lay = cmd_card.body_layout()
        cmd_lay.setContentsMargins(10, 32, 10, 10)
        cmd_lay.addLayout(self._build_input_row())
        lay.addWidget(cmd_card)

        # 4. Prominent Red Glowing INTERRUPT [ESC] Button
        self._interrupt_btn = _HoloInterruptButton()
        self._interrupt_btn.clicked.connect(self._do_interrupt)
        lay.addWidget(self._interrupt_btn)

        # 5. Prominent Green Glowing MICROPHONE ACTIVE Waveform Button
        self._mute_btn = _HoloWaveButton("MICROPHONE ACTIVE")
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        lay.addWidget(self._mute_btn)

        return w

    def _build_quick_drawer(self) -> QWidget:
        """Floating overlay panel shown when the ⚙ header button is toggled."""
        _BTN_STYLE_PRI = f"""
            QPushButton {{
                background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_B}; border-radius: 5px;
                text-align: left; padding: 0 10px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; color: {C.WHITE}; }}
        """
        _BTN_STYLE_DIM = f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 5px;
                text-align: left; padding: 0 10px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; background: {C.PANEL}; }}
        """

        self._BTN_PRI, self._BTN_DIM = _BTN_STYLE_PRI, _BTN_STYLE_DIM
        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(f"""
            QWidget#QuickDrawer {{
                background: {C.DARK};
                border: 1px solid {C.BORDER_B};
                border-top: none;
                border-radius: 0 0 6px 6px;
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ SETUP")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)

        ai_btn = QPushButton("🤖  AI PROVIDER & MODEL")
        ai_btn.setFixedHeight(30)
        ai_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        ai_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ai_btn.setStyleSheet(_BTN_STYLE_PRI)
        ai_btn.clicked.connect(self._open_ai_setup)
        lay.addWidget(ai_btn)

        voice_btn = QPushButton("🎙  VOICE & SPEECH SETTINGS")
        voice_btn.setFixedHeight(30)
        voice_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        voice_btn.setStyleSheet(_BTN_STYLE_PRI)
        voice_btn.clicked.connect(self._open_customize)
        lay.addWidget(voice_btn)

        remote_btn = QPushButton("◉  REMOTE CONTROL")
        remote_btn.setFixedHeight(30)
        remote_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        remote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remote_btn.setStyleSheet(_BTN_STYLE_PRI)
        remote_btn.clicked.connect(self._open_remote)
        lay.addWidget(remote_btn)

        telegram_btn = QPushButton("✈  TELEGRAM REMOTE BOT")
        telegram_btn.setFixedHeight(30)
        telegram_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        telegram_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        telegram_btn.setStyleSheet(_BTN_STYLE_PRI)
        telegram_btn.clicked.connect(self._open_telegram_setup)
        lay.addWidget(telegram_btn)

        sc_btn = QPushButton("⊞  CREATE DESKTOP SHORTCUT")
        sc_btn.setFixedHeight(26)
        sc_btn.setFont(QFont("Courier New", 7))
        sc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sc_btn.setStyleSheet(_BTN_STYLE_DIM)
        sc_btn.clicked.connect(self._create_desktop_shortcut)
        lay.addWidget(sc_btn)

        self._autostart_btn = QPushButton("◉  AUTO-START: OFF")
        self._autostart_btn.setFixedHeight(26)
        self._autostart_btn.setFont(QFont("Courier New", 7))
        self._autostart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._autostart_btn.clicked.connect(self._toggle_autostart)
        lay.addWidget(self._autostart_btn)

        cust_btn = QPushButton("🎨  NAME & THEME CUSTOMIZE")
        cust_btn.setFixedHeight(26)
        cust_btn.setFont(QFont("Courier New", 7))
        cust_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cust_btn.setStyleSheet(_BTN_STYLE_DIM)
        cust_btn.clicked.connect(self._open_customize)
        lay.addWidget(cust_btn)

        audio_btn = QPushButton("🎧  AUDIO DEVICES")
        audio_btn.setFixedHeight(26)
        audio_btn.setFont(QFont("Courier New", 7))
        audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        audio_btn.setStyleSheet(_BTN_STYLE_DIM)
        audio_btn.clicked.connect(self._open_audio_devices)
        lay.addWidget(audio_btn)

        mem_btn = QPushButton("🧠  MEMORY")
        mem_btn.setFixedHeight(26)
        mem_btn.setFont(QFont("Courier New", 7))
        mem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mem_btn.setStyleSheet(_BTN_STYLE_DIM)
        mem_btn.clicked.connect(self._open_memory_panel)
        lay.addWidget(mem_btn)

        plugin_btn = QPushButton("🧩  PLUGINS")
        plugin_btn.setFixedHeight(26)
        plugin_btn.setFont(QFont("Courier New", 7))
        plugin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        plugin_btn.setStyleSheet(_BTN_STYLE_DIM)
        plugin_btn.clicked.connect(self._open_plugin_manager)
        lay.addWidget(plugin_btn)

        settings_btn = QPushButton("⚙  PLUGIN SETTINGS")
        settings_btn.setFixedHeight(26)
        settings_btn.setFont(QFont("Courier New", 7))
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setStyleSheet(_BTN_STYLE_DIM)
        settings_btn.clicked.connect(self._open_plugin_settings)
        lay.addWidget(settings_btn)

        w.adjustSize()
        return w

    def _build_controls_drawer(self) -> QWidget:
        """The switches that get flicked every day, in their own panel."""
        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(self._quick_drawer.styleSheet())
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ CONTROLS")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)

        def _row(button, style=None, height=26):
            button.setFixedHeight(height)
            button.setFont(QFont("Courier New", 7))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if style:
                button.setStyleSheet(style)
            lay.addWidget(button)
            return button

        fs_btn = _row(QPushButton("⛶  FULLSCREEN  [F11]"), self._BTN_DIM)
        fs_btn.clicked.connect(self._toggle_fullscreen)

        self._brief_btn = _row(QPushButton())
        self._brief_btn.clicked.connect(self._toggle_brief)

        self._wake_btn = _row(QPushButton())
        self._wake_btn.clicked.connect(self._toggle_wake_word)
        self._wake_sleep_btn = _row(QPushButton())
        self._wake_sleep_btn.clicked.connect(self._tap_wake_manual)
        # Neutral until the real state lands from the background warm-up.
        self._wake_btn.setText("🎙  WAKE WORD")
        self._wake_btn.setStyleSheet(self._BTN_DIM)
        self._wake_sleep_btn.hide()

        self._ptt_btn = _row(QPushButton())
        self._ptt_btn.clicked.connect(self._toggle_ptt)
        self._refresh_talk_btns()

        self._hud_btn = _row(QPushButton())
        self._hud_btn.clicked.connect(self._toggle_hud_style)
        self._refresh_hud_btn()

        self._gesture_btn = _row(QPushButton())
        self._gesture_btn.clicked.connect(self._toggle_gesture)
        self._refresh_gesture_btn()

        self._gesture_cal_btn = _row(QPushButton("⚙  GESTURE CALIBRATION"), self._BTN_DIM)
        self._gesture_cal_btn.clicked.connect(self._open_gesture_calibration)

        w.adjustSize()
        return w

    def _warm_wake_state(self) -> None:
        """Work out the wake-word state off the UI thread, once.

        It used to be resolved when the drawer opened, and that made opening the
        drawer take two seconds the first time — measured at 2.10s, all of it
        `import openwakeword` dragging in onnxruntime behind it. The button
        count had nothing to do with it; the Qt thread was simply waiting on an
        import. Afterwards the same check costs about a millisecond, so it only
        ever needed to happen somewhere other than in front of the user.
        """
        def work():
            try:
                self._wake_state()
            except Exception:
                pass
            try:
                self._wake_btns_sig.emit()
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True, name="wake-state-warm").start()

    def _toggle_drawer(self, checked: bool):
        if checked:
            self._close_controls()
            self._position_quick_drawer()
            self._quick_drawer.show()
            self._quick_drawer.raise_()
        else:
            self._quick_drawer.hide()

    def _toggle_controls(self, checked: bool):
        if checked:
            self._close_setup()
            self._refresh_wake_btns()   # cheap now: the state was warmed at boot
            self._position_ctrl_drawer()
            self._ctrl_drawer.show()
            self._ctrl_drawer.raise_()
        else:
            self._ctrl_drawer.hide()

    def _close_setup(self):
        if hasattr(self, "_quick_drawer"):
            self._quick_drawer.hide()
        if hasattr(self, "_drawer_btn"):
            self._drawer_btn.setChecked(False)

    def _close_controls(self):
        if hasattr(self, "_ctrl_drawer"):
            self._ctrl_drawer.hide()
        if hasattr(self, "_ctrl_btn"):
            self._ctrl_btn.setChecked(False)

    def _place_drawer(self, drawer, left: int):
        _W = 220
        drawer.setFixedWidth(_W)
        drawer.adjustSize()
        drawer.setGeometry(left, 54, _W, drawer.sizeHint().height())

    def _position_quick_drawer(self):
        if hasattr(self, "_quick_drawer"):
            self._place_drawer(self._quick_drawer, 12)

    def _position_ctrl_drawer(self):
        # Under its own header button rather than under the other one's.
        if hasattr(self, "_ctrl_drawer"):
            left = 12
            try:
                left = max(12, self._ctrl_btn.mapTo(self.centralWidget(),
                                                    QPoint(0, 0)).x() - 8)
            except Exception:
                pass
            self._place_drawer(self._ctrl_drawer, left)

    def _build_input_row(self) -> QHBoxLayout:
        row = QHBoxLayout(); row.setSpacing(6)
        self._input = QLineEdit()
        self._input.setPlaceholderText("Command (NIMO or ask anything...)")
        self._input.setFont(_hfont("ui", 9))
        self._input.setFixedHeight(34)
        self._input.setStyleSheet("""
            QLineEdit {
                background: rgba(8, 12, 34, 230);
                color: #f8fafc;
                border: 1.4px solid #2b4c8c;
                border-radius: 6px;
                padding: 4px 10px;
            }
            QLineEdit:focus {
                border: 1.6px solid #00f0ff;
                background: rgba(10, 18, 48, 245);
            }
        """)
        self._input.returnPressed.connect(self._send)
        row.addWidget(self._input)

        send = QPushButton("➤")
        send.setFixedSize(40, 34)
        send.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #8B00FF, stop:1 #FF00D4);
                color: #FFFFFF;
                border: 2px solid #FF00D4;
                border-radius: 7px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #006BFF, stop:1 #FF00D4);
                border: 2px solid #00E5FF;
            }
            QPushButton:pressed { background: #6B00CC; }
        """)
        send.clicked.connect(self._send)
        row.addWidget(send)
        return row

    def _build_content_panel(self) -> QWidget:
        """
        Collapsible panel below the HUD — shows search results, news, briefings.
        Hidden by default; appears when show_content() is called.
        """
        w = QWidget()
        w.setObjectName("ContentPanel")
        w.setStyleSheet(f"""
            QWidget#ContentPanel {{
                background: {C.PANEL};
                border-top: 1px solid {C.BORDER_B};
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 7, 12, 8)
        lay.setSpacing(5)

        # ── header row ───────────────────────────────────────────────────────
        hdr = QHBoxLayout(); hdr.setSpacing(6)

        dot = QLabel("◈")
        dot.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._content_dot_lbl = dot
        hdr.addWidget(dot)

        self._content_title_lbl = QLabel("BRIEFING")
        self._content_title_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._content_title_lbl.setStyleSheet(
            f"color: {C.PRI}; background: transparent; letter-spacing: 1px;"
        )
        hdr.addWidget(self._content_title_lbl, stretch=1)

        self._content_ts_lbl = QLabel("")
        self._content_ts_lbl.setFont(QFont("Courier New", 7))
        self._content_ts_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._content_ts_lbl)

        self._content_in_fullscreen = False
        self._content_fs_btn = QPushButton("⛶  FULLSCREEN")
        self._content_fs_btn.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self._content_fs_btn.setFixedHeight(22)
        self._content_fs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._content_fs_btn.setStyleSheet("""
            QPushButton {
                background: #EFF6FF; color: #1D4ED8;
                border: 1px solid #93C5FD; border-radius: 5px; padding: 0 9px;
            }
            QPushButton:hover { background: #DBEAFE; border-color: #2563EB; }
        """)
        self._content_fs_btn.clicked.connect(self._toggle_content_fullscreen)
        hdr.addWidget(self._content_fs_btn)

        dismiss = QPushButton("DISMISS  ✕")
        dismiss.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        dismiss.setFixedHeight(22)
        dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        dismiss.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 5px; padding: 0 8px;
            }}
            QPushButton:hover {{ color: #FFFFFF; background: rgba(239,68,68,0.25); border-color: #EF4444; }}
        """)
        dismiss.clicked.connect(self._dismiss_content_panel)
        self._content_dismiss_btn = dismiss
        hdr.addWidget(dismiss)
        lay.addLayout(hdr)

        # ── separator ─────────────────────────────────────────────────────────
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};")
        self._content_sep = sep
        lay.addWidget(sep)

        # ── text display ──────────────────────────────────────────────────────
        self._content_display = QTextEdit()
        self._content_display.setReadOnly(True)
        self._content_display.setFont(QFont("Courier New", 8))
        self._content_display.setMinimumHeight(60)
        self._content_display.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._content_display.setStyleSheet(f"""
            QTextEdit {{
                background: {C.DARK};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
                padding: 6px 8px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: {C.BG}; width: 6px; border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B}; border-radius: 3px; min-height: 16px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0; border: none;
            }}
        """)
        from core.unified_media_panel import UnifiedMediaPanel
        self._media_panel = UnifiedMediaPanel(
            text_display=self._content_display,
            on_play_video=lambda src, title, muted, audio: self._video_open_sig.emit(src, title, muted, audio),
            on_before_music_play=lambda: self._video_close_sig.emit(),
            on_title_update=lambda t: self._content_title_lbl.setText(t.upper()[:120]),
            on_log=lambda m: self._log_sig.emit(m),
            on_followup_query=self._run_search_followup,
            on_toggle_fullscreen=self._toggle_content_fullscreen,
            parent=w,
        )
        lay.addWidget(self._media_panel)

        return w

    def _toggle_content_fullscreen(self) -> None:
        """Expand or restore the Search Results / Media panel cleanly inside NIMO."""
        if not hasattr(self, "_content_panel") or self._content_panel.isHidden():
            return
        self._content_in_fullscreen = not getattr(self, "_content_in_fullscreen", False)
        if self._content_in_fullscreen:
            self._hud_cam_stack.hide()
            self._content_fs_btn.setText("↙  EXIT FULLSCREEN")
            self._content_fs_btn.setStyleSheet("""
                QPushButton {
                    background: #1D4ED8; color: #FFFFFF;
                    border: 1px solid #1E40AF; border-radius: 5px; padding: 0 10px;
                }
                QPushButton:hover { background: #1E40AF; }
            """)
        else:
            self._hud_cam_stack.show()
            self._content_fs_btn.setText("⛶  FULLSCREEN")
            self._content_fs_btn.setStyleSheet("""
                QPushButton {
                    background: #EFF6FF; color: #1D4ED8;
                    border: 1px solid #93C5FD; border-radius: 5px; padding: 0 9px;
                }
                QPushButton:hover { background: #DBEAFE; border-color: #2563EB; }
            """)
            total = self._center_split.height()
            h = min(380, max(total - 200, 260))
            self._center_split.setSizes([max(total - h, 180), h])
        if hasattr(self, "_media_panel") and self._media_panel is not None:
            self._media_panel.set_fullscreen_state(self._content_in_fullscreen)
        self._sync_chat_bar_visibility()

    def _dismiss_content_panel(self) -> None:
        if getattr(self, "_content_in_fullscreen", False):
            self._content_in_fullscreen = False
            self._hud_cam_stack.show()
            self._content_fs_btn.setText("⛶  FULLSCREEN")
            self._content_fs_btn.setStyleSheet("""
                QPushButton {
                    background: #EFF6FF; color: #1D4ED8;
                    border: 1px solid #93C5FD; border-radius: 5px; padding: 0 9px;
                }
                QPushButton:hover { background: #DBEAFE; border-color: #2563EB; }
            """)
        if hasattr(self, "_media_panel") and self._media_panel is not None:
            self._media_panel.set_fullscreen_state(False)
        self._media_panel.stop_music()
        self._content_panel.hide()

    def _on_media_ctrl_sig(self, action: str, req: object) -> None:
        """GUI-thread verified playback control for NIMO's internal Music & Video players."""
        ev = req.get("done") if isinstance(req, dict) else None
        try:
            act = (action or "").strip().lower()
            handled = False
            msg = ""

            # 1. Check Mini Music Player first when active or visible
            mp = getattr(self, "_media_panel", None)
            if mp is not None:
                handled, msg = mp.control_music(act)

            # 2. Otherwise check active HUD Video Player
            if not handled and getattr(self, "_video_on", False) and getattr(self, "_video_player", None) is not None:
                vp = self._video_player
                vtitle = str(getattr(self, "_video_base_title", "") or "video")
                playing = vp.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                if act == "pause":
                    if not playing:
                        handled, msg = True, f"'{vtitle}' is already paused inside NIMO."
                    else:
                        self._toggle_video_play()
                        still_playing = vp.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                        handled = True
                        msg = (
                            f"Paused '{vtitle}' inside NIMO."
                            if not still_playing
                            else f"Tried to pause '{vtitle}', but state is still {vp.playbackState()}."
                        )
                elif act in ("play", "resume"):
                    if playing:
                        handled, msg = True, f"'{vtitle}' is already playing inside NIMO."
                    else:
                        self._toggle_video_play()
                        now_playing = vp.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                        handled = True
                        msg = (
                            f"Playing '{vtitle}' inside NIMO."
                            if now_playing
                            else f"Could not resume '{vtitle}' inside NIMO (state={vp.playbackState()})."
                        )
                elif act in ("play_pause", "toggle"):
                    self._toggle_video_play()
                    now_playing = vp.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                    handled = True
                    msg = f"{'Resumed' if now_playing else 'Paused'} '{vtitle}' inside NIMO."
                elif act == "stop":
                    self._on_video_close()
                    handled, msg = True, f"Stopped '{vtitle}' inside NIMO."
                elif act in ("next", "next_track", "skip") and mp is not None and mp.has_video_playlist():
                    mp.play_next_video()
                    handled, msg = True, "Switched to next video inside NIMO."
                elif act in ("prev", "previous", "previous_track", "back") and mp is not None and mp.has_video_playlist():
                    mp.play_prev_video()
                    handled, msg = True, "Switched to previous video inside NIMO."

            if isinstance(req, dict):
                req["handled"] = bool(handled)
                req["message"] = str(msg or "")
        except Exception as e:
            if isinstance(req, dict):
                req["handled"] = False
                req["message"] = f"Internal media control error: {e}"
        finally:
            if ev is not None:
                ev.set()

    def _run_search_followup(self, refined_query: str) -> None:
        """Run a live follow-up search from the interactive ChatGPT question card right inside the panel."""
        q = (refined_query or "").strip()
        if not q:
            return
        self._media_loading_sig.emit(f"Searching '{q}'…")
        def _worker():
            try:
                from core.smart_media_engine import search_info_and_news
                res = search_info_and_news(q, mode="info")
                self._media_info_sig.emit(f"SEARCH — {q}", res)
            except Exception as e:
                self._log_sig.emit(f"ERR: Follow-up search failed — {e}")
        threading.Thread(target=_worker, daemon=True, name="nimo-search-followup").start()

    def _expand_media_panel(self, target_h: int = 300):
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if not getattr(self, "_content_in_fullscreen", False) and (first_show or self._content_panel.height() < 180):
            total = self._center_split.height()
            h = min(max(target_h, 240), max(total - 180, 240))
            self._center_split.setSizes([max(total - h, 160), h])

    def _on_media_loading(self, label: str):
        import time as _time
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_loading(label)
        self._expand_media_panel(260)

    def _on_media_images(self, query: str, items: list, error: str):
        import time as _time
        self.hud.glance(0.0, -0.85, hold=1.2)
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_images(query, items, error=error)
        self._expand_media_panel(310)

    def _on_media_info(self, title: str, payload: dict):
        import time as _time
        self.hud.glance(0.0, -0.85, hold=1.2)
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_info(title, payload)
        self._expand_media_panel(385)

    def _on_media_videos(self, query: str, items: list, error: str):
        import time as _time
        self.hud.glance(0.0, -0.85, hold=1.2)
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_videos(query, items, error=error)
        self._expand_media_panel(310)

    def _on_media_music(self, query: str, items: list, auto_play: bool, error: str):
        import time as _time
        self.hud.glance(0.0, -0.85, hold=1.2)
        self._apply_content_panel_theme(light=False)
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_music(query, items, auto_play=auto_play, error=error)
        self._expand_media_panel(370)

    @staticmethod
    def _is_camera_instruction_content(title: str, text: str) -> bool:
        t_up = (title or "").upper()
        x_up = (text or "").upper()
        if any(k in t_up for k in ("GESTURE CONTROL", "CAMERA TRACKING", "HAND TRACKING", "FACE TRACKING", "EYE TRACKING")):
            return True
        return "[MINORITY]" in x_up and "TRACKING" in x_up

    @staticmethod
    def _detect_instruction_mode(title: str, text: str) -> str:
        first_line = next((ln.strip().lower() for ln in (text or "").splitlines() if ln.strip()), "")
        header = f"{(title or '').lower()} {first_line}"
        if any(k in header for k in ("hand tracking", "hand camera", "hand gesture", "mode=hand")):
            return "hand"
        if any(k in header for k in ("face tracking", "face camera", "head tracking", "mode=face")):
            return "face"
        if any(k in header for k in ("eye tracking", "eye camera", "iris eye", "gaze tracking", "mode=eye")):
            return "eye"
        try:
            from core.camera_tracking_manager import get_camera_tracking_manager
            live = get_camera_tracking_manager().active_mode()
            if live in ("hand", "face", "eye"):
                return live
        except Exception:
            pass
        return "hand"

    @staticmethod
    def _build_camera_instruction_html(active_mode: str = "hand") -> str:
        def _badge(mode: str, label: str, fg: str, bg: str, border: str) -> str:
            if active_mode == mode:
                return (
                    f"<span style='background:{fg}; color:#FFFFFF; font-weight:700; "
                    f"padding:2px 9px; font-size:9pt;'>&nbsp;● {label} (ACTIVE)&nbsp;</span>"
                )
            return (
                f"<span style='background:{bg}; color:{fg}; font-weight:600; "
                f"border:1px solid {border}; padding:2px 8px; font-size:9pt;'>&nbsp;{label}&nbsp;</span>"
            )

        def _card_style(mode: str, border_active: str) -> str:
            if active_mode == mode:
                return f"background:#F8FAFC; border:2px solid {border_active};"
            return "background:#FFFFFF; border:1px solid #E2E8F0;"

        return (
            "<html><body style='font-family:Segoe UI, Arial, sans-serif; background:#FFFFFF; color:#0F172A; margin:0; padding:0;'>"
            "<table width='100%' cellspacing='0' cellpadding='0' style='margin-bottom:5px;'>"
            "<tr>"
            "<td style='vertical-align:middle;'>"
            "<span style='font-size:11.5pt; font-weight:700; color:#0F172A;'>Camera Control Guide</span>"
            "&nbsp;&nbsp;<span style='font-size:8.5pt; color:#64748B;'>Hand &bull; Face &bull; Eye Tracking</span>"
            "</td>"
            "<td align='right' style='vertical-align:middle;'>"
            + _badge("hand", "HAND", "#2563EB", "#EFF6FF", "#BFDBFE") + "&nbsp;&nbsp;"
            + _badge("face", "FACE", "#0D9488", "#F0FDFA", "#99F6E4") + "&nbsp;&nbsp;"
            + _badge("eye", "EYE", "#7C3AED", "#F5F3FF", "#DDD6FE") +
            "</td>"
            "</tr>"
            "</table>"
            "<table width='100%' cellspacing='6' cellpadding='0'>"
            "<tr>"
            # ── Hand Control Card ──
            f"<td width='34%' valign='top' style='{_card_style('hand', '#2563EB')} padding:7px 9px;'>"
            "<div style='font-size:9.8pt; font-weight:700; color:#1D4ED8; margin-bottom:4px;'>&#9679;&nbsp; Hand Control</div>"
            "<table width='100%' cellspacing='0' cellpadding='2' style='font-size:8.4pt; color:#334155;'>"
            "<tr><td style='font-weight:600; color:#0F172A; width:43%;'>Index Finger</td><td>Smooth 60 Hz cursor</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Hold 0.50s</td><td>Click <span style='color:#1D4ED8; font-weight:600;'>(2&times; desktop apps)</span></td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>2 Fingers (in)</td><td>Hold 0.3s double-click</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>2 Fingers + Thumb</td><td>Vertical scroll</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Open Palm / Fist</td><td>Desktop / Lock PC</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Thumb / Swipes</td><td>Volume / Next &amp; Prev</td></tr>"
            "</table>"
            "</td>"
            # ── Face Control Card ──
            f"<td width='33%' valign='top' style='{_card_style('face', '#0D9488')} padding:7px 9px;'>"
            "<div style='font-size:9.8pt; font-weight:700; color:#0F766E; margin-bottom:4px;'>&#9679;&nbsp; Face Control</div>"
            "<table width='100%' cellspacing='0' cellpadding='2' style='font-size:8.4pt; color:#334155;'>"
            "<tr><td style='font-weight:600; color:#0F172A; width:44%;'>Move / Turn Head</td><td>Smooth 60 Hz cursor</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Hold 0.60s</td><td>Click <span style='color:#0F766E; font-weight:600;'>(2&times; desktop apps)</span></td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Blink Both Eyes</td><td>~0.20s &rarr; Show Desktop</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Click Auto-Lock</td><td>Steady on Close/Max/Min</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Neutral Look</td><td>Auto-calibrates on open</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>&ldquo;Recalibrate&rdquo;</td><td>Re-center anytime</td></tr>"
            "</table>"
            "</td>"
            # ── Eye Control Card ──
            f"<td width='33%' valign='top' style='{_card_style('eye', '#7C3AED')} padding:7px 9px;'>"
            "<div style='font-size:9.8pt; font-weight:700; color:#6D28D9; margin-bottom:4px;'>&#9679;&nbsp; Eye Control</div>"
            "<table width='100%' cellspacing='0' cellpadding='2' style='font-size:8.4pt; color:#334155;'>"
            "<tr><td style='font-weight:600; color:#0F172A; width:44%;'>Look / Gaze</td><td>Smooth 60 Hz cursor</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Hold 0.75s</td><td>Click <span style='color:#6D28D9; font-weight:600;'>(2&times; desktop apps)</span></td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Blink Both Eyes</td><td>~0.20s &rarr; Show Desktop</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Quick Blink</td><td>Ignored (stays steady)</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>Neutral Gaze</td><td>Auto-calibrates on open</td></tr>"
            "<tr><td style='font-weight:600; color:#0F172A;'>&ldquo;Recalibrate&rdquo;</td><td>Re-center anytime</td></tr>"
            "</table>"
            "</td>"
            "</tr>"
            "</table>"
            "<div style='margin-top:4px; padding:4px 9px; background:#F1F5F9; border:1px solid #E2E8F0; "
            "font-size:8.2pt; color:#475569;'>"
            "<b style='color:#0F172A;'>Note:</b> Desktop app icons auto <b>double-click</b> &nbsp;&bull;&nbsp; "
            "Taskbar, wallpaper &amp; open apps stay <b>single-click</b> &nbsp;&bull;&nbsp; "
            "Say <b>&ldquo;Stop camera control&rdquo;</b> or press <b>Esc &times; 2</b> to stop."
            "</div>"
            "</body></html>"
        )

    def _apply_content_panel_theme(self, light: bool) -> None:
        if light:
            self._content_panel.setStyleSheet("""
                QWidget#ContentPanel {
                    background: #FFFFFF;
                    border-top: 2px solid #2563EB;
                }
            """)
            self._content_dot_lbl.setStyleSheet("color: #2563EB; background: transparent;")
            self._content_title_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            self._content_title_lbl.setStyleSheet("color: #0F172A; background: transparent; letter-spacing: 0.6px;")
            self._content_ts_lbl.setFont(QFont("Segoe UI", 8))
            self._content_ts_lbl.setStyleSheet("color: #64748B; background: transparent;")
            self._content_sep.setStyleSheet("color: #E2E8F0;")
            self._content_dismiss_btn.setStyleSheet("""
                QPushButton {
                    background: #F8FAFC; color: #334155;
                    border: 1px solid #CBD5E1; border-radius: 5px; padding: 0 9px;
                }
                QPushButton:hover { color: #FFFFFF; background: #EF4444; border-color: #DC2626; }
            """)
            self._content_display.setFont(QFont("Segoe UI", 9))
            self._content_display.setStyleSheet("""
                QTextEdit {
                    background: #FFFFFF;
                    color: #0F172A;
                    border: 1px solid #E2E8F0;
                    border-radius: 8px;
                    padding: 8px 10px;
                    selection-background-color: #DBEAFE;
                }
                QScrollBar:vertical { background: #F8FAFC; width: 7px; border: none; }
                QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 3px; min-height: 18px; }
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; border: none; }
            """)
        else:
            self._content_panel.setStyleSheet(f"""
                QWidget#ContentPanel {{
                    background: {C.PANEL};
                    border-top: 1px solid {C.BORDER_B};
                }}
            """)
            self._content_dot_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
            self._content_title_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            self._content_title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; letter-spacing: 1px;")
            self._content_ts_lbl.setFont(QFont("Courier New", 7))
            self._content_ts_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._content_sep.setStyleSheet(f"color: {C.BORDER};")
            self._content_dismiss_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 5px; padding: 0 8px;
                }}
                QPushButton:hover {{ color: #FFFFFF; background: rgba(239,68,68,0.25); border-color: #EF4444; }}
            """)
            self._content_display.setFont(QFont("Courier New", 8))
            self._content_display.setStyleSheet(f"""
                QTextEdit {{
                    background: {C.DARK};
                    color: {C.TEXT};
                    border: 1px solid {C.BORDER};
                    border-radius: 3px;
                    padding: 6px 8px;
                    selection-background-color: {C.PRI_GHO};
                }}
                QScrollBar:vertical {{ background: {C.BG}; width: 6px; border: none; }}
                QScrollBar::handle:vertical {{ background: {C.BORDER_B}; border-radius: 3px; min-height: 16px; }}
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
            """)

    def _show_content(self, title: str, text: str):
        """Slot — runs on Qt main thread. Updates and shows the content panel."""
        import time as _time
        # The panel opens below the head, so the head looks down at it. It is a
        # tiny thing that answers "did that land?" before you read a word.
        self.hud.glance(0.0, -0.85, hold=1.3)
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_text_mode("BRIEFING")
        if self._is_camera_instruction_content(title, text):
            active_mode = self._detect_instruction_mode(title, text)
            self._apply_content_panel_theme(light=True)
            self._content_title_lbl.setText(f"{active_mode.upper()} & CAMERA CONTROL GUIDE")
            self._content_display.setHtml(self._build_camera_instruction_html(active_mode))
            target_h = 310
        else:
            self._apply_content_panel_theme(light=False)
            self._content_title_lbl.setText(title.upper()[:48])
            self._content_display.setPlainText(text)
            target_h = 220
        self._content_display.moveCursor(
            self._content_display.textCursor().MoveOperation.Start
        )
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if first_show or (self._is_camera_instruction_content(title, text) and self._content_panel.height() < 260):
            total = self._center_split.height()
            self._center_split.setSizes([max(total - target_h, 120), target_h])

    # ── document review ──────────────────────────────────────────────────────
    # Rendered as rich text into the content panel that already exists, rather
    # than into a panel of its own. A review is read, not clicked, so QTextEdit
    # gives scrolling, selection and copy for nothing, and the HUD gains no
    # widget it has to lay out. Severity decides colour and order here because
    # that is presentation; the plugin supplies no styling and knows no palette,
    # which is also what lets a re-theme repaint a review correctly.

    # Severity is marked by a symbol and a colour, not by a word. The findings
    # themselves are in the user's language, and "[SERIOUS]" sitting inside a
    # Turkish sentence is the kind of seam this project tries not to have —
    # while translating the tag would mean a table per language, which is worse.
    # A shape carries it in every language, and shape plus colour still reads
    # for someone who cannot separate red from amber. What the marks mean
    # arrives the way everything else does: JARVIS says it out loud.
    _REVIEW_MARKS = {"serious": ("RED", "▲"), "caution": ("ACC2", "●"), "note": ("PRI_DIM", "·")}

    @staticmethod
    def _esc(s) -> str:
        return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace("\n", "<br>"))

    def _show_review(self, title: str, summary: str, findings, unclear):
        """Slot — Qt main thread. Lays a document review into the content panel."""
        e = self._esc
        parts = [f'<div style="color:{C.TEXT}; font-family:Courier New;">']

        if summary:
            parts.append(
                f'<div style="color:{C.WHITE}; border-left:2px solid {C.PRI};'
                f' padding-left:8px; margin-bottom:10px;">{e(summary)}</div>')

        for f in (findings or []):
            key, mark = self._REVIEW_MARKS.get(f.get("severity"), ("PRI_DIM", "·"))
            colour = getattr(C, key)
            parts.append(f'<div style="margin-bottom:11px;">')
            parts.append(
                f'<span style="color:{colour}; font-weight:bold;">{mark}</span> '
                f'<span style="color:{C.WHITE}; font-weight:bold;">'
                f'{e(f.get("heading"))}</span>')
            if f.get("detail"):
                parts.append(f'<div style="margin-left:12px;">{e(f["detail"])}</div>')
            if f.get("quote"):
                # The document's own wording, visually separated from the
                # explanation so the two are never mistaken for each other.
                parts.append(
                    f'<div style="margin-left:12px; color:{C.TEXT_DIM};'
                    f' border-left:1px solid {C.BORDER}; padding-left:7px;">'
                    f'&ldquo;{e(f["quote"])}&rdquo;</div>')
            if f.get("suggestion"):
                parts.append(
                    f'<div style="margin-left:12px; color:{C.PRI};">'
                    f'&rarr; {e(f["suggestion"])}</div>')
            parts.append('</div>')

        if unclear:
            parts.append(
                f'<div style="margin-top:6px; border-top:1px solid {C.BORDER};'
                f' padding-top:7px; color:{C.TEXT_MED};">'
                'The document does not settle:</div>')
            for u in unclear:
                parts.append(
                    f'<div style="margin-left:12px; color:{C.TEXT_MED};">'
                    f'&middot; {e(u)}</div>')
        parts.append('</div>')

        import time as _time
        self.hud.glance(0.0, -0.85, hold=1.3)
        # Left as written, not upper-cased. The other content-panel titles are
        # the app's own English labels, but this one is the document's name in
        # the user's language, and str.upper() applies English casing rules to
        # it: Turkish "Sözleşmesi" comes back "SÖZLEŞMESI", having lost the
        # dotted capital İ. Python has no locale-aware upper to reach for, and
        # imposing one language's rules on all of them is the bug, not the fix.
        self._content_title_lbl.setText((title or "Document")[:48])
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._media_panel.show_text_mode("REVIEW")
        self._content_display.setHtml("".join(parts))
        self._content_display.moveCursor(
            self._content_display.textCursor().MoveOperation.Start)
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 260, 120), 260, 0])

    # ── quiz panel ───────────────────────────────────────────────────────────
    # An interactive twin of the content panel. The plugin only ever hands over
    # questions; everything about asking, marking and reporting happens here,
    # and the finished result is pushed back into the conversation the same way
    # a dropped file is — as a message JARVIS reads and responds to. That keeps
    # the tool call short (it returns the moment the board is up) and leaves the
    # talking to the assistant, in the user's own language.

    def _quiz_btn(self, text: str, primary: bool = False) -> QPushButton:
        b = QPushButton(text)
        b.setFont(QFont("Courier New", 8))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setMinimumHeight(24)
        edge = C.BORDER_B if primary else C.BORDER
        col = C.PRI if primary else C.TEXT_MED
        b.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL2}; color: {col};
                border: 1px solid {edge}; border-radius: 2px;
                padding: 3px 9px; text-align: left;
            }}
            QPushButton:hover {{ color: {C.WHITE}; border-color: {C.PRI_DIM}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}
        """)
        return b

    def _build_quiz_panel(self) -> QWidget:
        w = QWidget()
        w.setObjectName("QuizPanel")
        w.setStyleSheet(f"""
            QWidget#QuizPanel {{
                background: {C.PANEL};
                border-top: 1px solid {C.BORDER_B};
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 7, 12, 8)
        lay.setSpacing(6)

        hdr = QHBoxLayout(); hdr.setSpacing(6)
        dot = QLabel("◈")
        dot.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(dot)

        self._quiz_title_lbl = QLabel("QUIZ")
        self._quiz_title_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._quiz_title_lbl.setStyleSheet(
            f"color: {C.PRI}; background: transparent; letter-spacing: 1px;")
        hdr.addWidget(self._quiz_title_lbl)
        hdr.addStretch()

        self._quiz_count_lbl = QLabel("")
        self._quiz_count_lbl.setFont(QFont("Courier New", 7))
        self._quiz_count_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._quiz_count_lbl)

        quit_btn = QPushButton("DISMISS  ✕")
        quit_btn.setFont(QFont("Courier New", 7))
        quit_btn.setFixedHeight(18)
        quit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        quit_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 2px; padding: 0 5px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        quit_btn.clicked.connect(self._hide_quiz)
        hdr.addWidget(quit_btn)
        lay.addLayout(hdr)

        rule = QFrame(); rule.setFixedHeight(1)
        rule.setStyleSheet(f"background: {C.BORDER};")
        lay.addWidget(rule)

        self._quiz_q_lbl = QLabel("")
        self._quiz_q_lbl.setWordWrap(True)
        self._quiz_q_lbl.setFont(QFont("Courier New", 9))
        self._quiz_q_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        lay.addWidget(self._quiz_q_lbl)

        self._quiz_answers = QWidget()
        self._quiz_answers.setStyleSheet("background: transparent;")
        self._quiz_answers_lay = QVBoxLayout(self._quiz_answers)
        self._quiz_answers_lay.setContentsMargins(0, 2, 0, 0)
        self._quiz_answers_lay.setSpacing(4)
        lay.addWidget(self._quiz_answers)

        self._quiz_note_lbl = QLabel("")
        self._quiz_note_lbl.setWordWrap(True)
        self._quiz_note_lbl.setFont(QFont("Courier New", 8))
        self._quiz_note_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._quiz_note_lbl.hide()
        lay.addWidget(self._quiz_note_lbl)

        foot = QHBoxLayout()
        foot.addStretch()
        self._quiz_next_btn = self._quiz_btn("NEXT  →", primary=True)
        self._quiz_next_btn.setFixedWidth(110)
        self._quiz_next_btn.clicked.connect(self._quiz_next)
        self._quiz_next_btn.hide()
        foot.addWidget(self._quiz_next_btn)
        lay.addLayout(foot)

        self._quiz = None
        return w

    def _show_quiz(self, topic: str, questions, grader=None):
        """Slot — Qt main thread. Puts a fresh quiz on the board."""
        if not questions:
            return
        self._quiz = {
            "topic": topic or "",
            "questions": list(questions),
            "grader": grader,
            "i": 0,
            "results": [],
            "answered": False,
        }
        self._quiz_title_lbl.setText((topic or "quiz").upper()[:48])
        self.hud.glance(0.0, -0.85, hold=1.3)
        first_show = not self._quiz_panel.isVisible()
        self._quiz_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 250, 120), 0, 250])
        self._quiz_render()

    def _hide_quiz(self):
        self._quiz = None
        self._quiz_panel.hide()

    def _quiz_clear_answers(self):
        while self._quiz_answers_lay.count():
            item = self._quiz_answers_lay.takeAt(0)
            child = item.widget()
            if child is not None:
                child.setParent(None)
                child.deleteLater()

    def _quiz_render(self):
        q = self._quiz["questions"][self._quiz["i"]]
        n, total = self._quiz["i"] + 1, len(self._quiz["questions"])
        self._quiz_count_lbl.setText(f"{n} / {total}")
        self._quiz_q_lbl.setText(q.get("question", ""))
        self._quiz_note_lbl.hide()
        self._quiz_next_btn.hide()
        self._quiz["answered"] = False
        self._quiz_clear_answers()

        opts = q.get("options") or []
        if opts:
            for text in opts:
                b = self._quiz_btn("   " + text)
                b.clicked.connect(lambda _=False, t=text: self._quiz_submit(t))
                self._quiz_answers_lay.addWidget(b)
        else:
            row = QWidget(); row.setStyleSheet("background: transparent;")
            h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6)
            field = QLineEdit()
            field.setFont(QFont("Courier New", 9))
            field.setPlaceholderText("your answer")
            field.setStyleSheet(f"""
                QLineEdit {{
                    background: {C.PANEL2}; color: {C.WHITE};
                    border: 1px solid {C.BORDER}; border-radius: 2px; padding: 4px 7px;
                }}
                QLineEdit:focus {{ border-color: {C.PRI_DIM}; }}
            """)
            send = self._quiz_btn("ANSWER", primary=True)
            send.setFixedWidth(90)
            field.returnPressed.connect(lambda: self._quiz_submit(field.text()))
            send.clicked.connect(lambda: self._quiz_submit(field.text()))
            h.addWidget(field, stretch=1)
            h.addWidget(send)
            self._quiz_answers_lay.addWidget(row)
            field.setFocus()

    def _quiz_submit(self, given: str):
        if self._quiz is None or self._quiz["answered"]:
            return
        self._quiz["answered"] = True
        q = self._quiz["questions"][self._quiz["i"]]
        grader = self._quiz.get("grader")
        verdict = None
        if callable(grader):
            try:
                verdict = grader(q, given)
            except Exception:
                verdict = None
        self._quiz["results"].append({
            "question": q.get("question", ""),
            "type": q.get("type", ""),
            "given": str(given or "").strip(),
            "answer": q.get("answer", ""),
            "correct": verdict,
        })

        for i in range(self._quiz_answers_lay.count()):
            wdg = self._quiz_answers_lay.itemAt(i).widget()
            if wdg is not None:
                wdg.setEnabled(False)

        if verdict is True:
            mark, colour = "✓  correct", C.GREEN
        elif verdict is False:
            mark, colour = "✕  " + str(q.get("answer", "")), C.RED
        else:
            # Open answers and near-miss gap-fills are JARVIS's to judge. Saying
            # so is honest; marking it wrong here would be a guess.
            mark, colour = "…  noted — I'll go over this one with you", C.ACC2
        note = q.get("note") or ""
        self._quiz_note_lbl.setText(mark + (("\n" + note) if note else ""))
        self._quiz_note_lbl.setStyleSheet(f"color: {colour}; background: transparent;")
        self._quiz_note_lbl.show()

        last = self._quiz["i"] >= len(self._quiz["questions"]) - 1
        self._quiz_next_btn.setText("FINISH  →" if last else "NEXT  →")
        self._quiz_next_btn.show()
        self._quiz_next_btn.setFocus()

    def _quiz_next(self):
        if self._quiz is None:
            return
        if self._quiz["i"] >= len(self._quiz["questions"]) - 1:
            self._quiz_finish()
        else:
            self._quiz["i"] += 1
            self._quiz_render()

    def _quiz_finish(self):
        if self._quiz is None:
            return
        topic = self._quiz["topic"]
        results = self._quiz["results"]
        right = sum(1 for r in results if r["correct"] is True)
        unsure = sum(1 for r in results if r["correct"] is None)
        total = len(results)
        self._quiz_panel.hide()
        self._quiz = None

        self._log.append_log(f"QUIZ: {topic or 'quiz'} — {right}/{total} correct")

        # Hand it back to JARVIS as a message, not as a tool return: the tool
        # call ended minutes ago. This is the same channel a dropped file uses.
        lines = [f"[QUIZ_DONE] topic={topic or 'general'} | "
                 f"auto-marked {right}/{total} correct"
                 + (f", {unsure} still need your marking" if unsure else "")]
        for i, r in enumerate(results, 1):
            state = ("correct" if r["correct"] is True
                     else "wrong" if r["correct"] is False else "NEEDS MARKING")
            lines.append(
                f"{i}. [{r['type']}] {r['question']} | they answered: "
                f"{r['given'] or '(blank)'} | expected: {r['answer']} | {state}")
        lines.append(
            "Mark every question flagged NEEDS MARKING yourself — accept an answer "
            "that means the same thing. Then tell them how they did in their own "
            "language: the score, what they got wrong and why, in a couple of "
            "sentences. Offer another round only if it fits. "
            "Remember something only if it would still matter next week — that they "
            "are working through a subject, or keep missing the same thing. A score "
            "from one session is not worth a memory, and a memory per quiz would "
            "bury the things that are.")
        msg = "\n".join(lines)
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    def _build_footer(self) -> QWidget:
        w = _HoloFooterWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(16, 0, 16, 0)
        hint = QLabel("[F4] Mute  ·  [F11] Fullscreen")
        hint.setFont(_hfont("mono", 7))
        hint.setStyleSheet("color: #6c84ad; background: transparent; border: none;")
        lay.addWidget(hint)
        lay.addStretch(1)
        return w

    def _on_file_selected(self, path: str):
        self._current_file = path
        p    = Path(path)
        cat  = _file_category(p)
        icon, _ = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size = _fmt_size(p.stat().st_size)
        if getattr(self, "_file_hint", None) is not None:
            self._file_hint.setText(f"{icon}  {p.name}  ·  {size}  ·  Tell {self._assistant_name} what to do with it")
        if hasattr(self, "_chat_bar") and self._chat_bar is not None:
            self._chat_bar.set_attachment(path, f"{icon}  {p.name}  ({size})")
        self._log.append_log(f"FILE: {p.name} ({size}) attached")
        if self.on_text_command:
            msg = (
                f"[FILE_UPLOADED] path={path} | name={p.name} | "
                f"type={p.suffix.lstrip('.')} | size={size} | "
                f"Briefly tell the user you can see the file '{p.name}' "
                f"({size}) has been uploaded and ask what they'd like to do with it."
            )
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    def notify_phone_connected(self) -> None:
        if self._remote_overlay and self._remote_overlay.isVisible():
            self._remote_overlay.mark_connected()

    def _open_ai_setup(self):
        self._close_setup()
        self._show_setup()

    def _open_remote(self):
        if not self.on_remote_clicked:
            self._log.append_log("SYS: Dashboard not running — remote unavailable.")
            return
        result = self.on_remote_clicked()
        if not result:
            self._log.append_log("SYS: Could not generate remote key.")
            return
        url    = result[0]
        key    = result[1]
        auto   = result[2] if len(result) >= 3 else ""
        manual = result[3] if len(result) >= 4 else url
        if self._remote_overlay:
            self._remote_overlay._do_close()
        cw  = self.centralWidget()
        ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
        ov  = RemoteKeyOverlay(url, key, auto_login_url=auto, manual_url=manual,
                               expiry_secs=600, parent=self._overlay_host())
        ov.set_new_key_callback(self.on_remote_clicked)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.closed.connect(lambda: setattr(self, '_remote_overlay', None))
        ov.show()
        self._remote_overlay = ov
        self._log.append_log(f"SYS: Remote key generated — manual: {manual or url}")

    def _open_telegram_setup(self):
        self._close_setup()
        ov = TelegramOverlay(parent=self._overlay_host(), on_update=self.on_telegram_update)
        self._centre_overlay(ov)
        self._telegram_overlay = ov

    # ── Auto-start ──────────────────────────────────────────────────────────────

    def _check_autostart(self) -> bool:
        """Returns True if auto-start is currently registered on this OS."""
        try:
            if _OS == "Windows":
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
                try:
                    winreg.QueryValueEx(key, "JARVIS_AI")
                    return True
                except FileNotFoundError:
                    return False
                finally:
                    winreg.CloseKey(key)
            elif _OS == "Darwin":
                return (Path.home() / "Library" / "LaunchAgents"
                        / "com.jarvis.assistant.plist").exists()
            else:
                return (Path.home() / ".config" / "autostart" / "jarvis.desktop").exists()
        except Exception:
            return False

    def _toggle_autostart(self):
        currently_on = self._check_autostart()
        try:
            script = str(Path(__file__).resolve().parent / "main.py")
            if _OS == "Windows":
                import winreg
                reg = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_ALL_ACCESS)
                if currently_on:
                    winreg.DeleteValue(reg, "JARVIS_AI")
                else:
                    pythonw = Path(sys.executable).parent / "pythonw.exe"
                    exe = str(pythonw if pythonw.exists() else sys.executable)
                    winreg.SetValueEx(reg, "JARVIS_AI", 0, winreg.REG_SZ,
                                      f'"{exe}" "{script}"')
                winreg.CloseKey(reg)
            elif _OS == "Darwin":
                plist_dir = Path.home() / "Library" / "LaunchAgents"
                plist_dir.mkdir(parents=True, exist_ok=True)
                plist = plist_dir / "com.jarvis.assistant.plist"
                if currently_on:
                    plist.unlink(missing_ok=True)
                else:
                    plist.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                        '<plist version="1.0"><dict>\n'
                        '  <key>Label</key><string>com.jarvis.assistant</string>\n'
                        '  <key>ProgramArguments</key><array>\n'
                        f'    <string>{sys.executable}</string>\n'
                        f'    <string>{script}</string>\n'
                        '  </array>\n'
                        '  <key>RunAtLoad</key><true/>\n'
                        '</dict></plist>\n'
                    )
            else:
                desk_dir = Path.home() / ".config" / "autostart"
                desk_dir.mkdir(parents=True, exist_ok=True)
                desk = desk_dir / "jarvis.desktop"
                if currently_on:
                    desk.unlink(missing_ok=True)
                else:
                    desk.write_text(
                        "[Desktop Entry]\n"
                        f"Name={self._assistant_name}\n"
                        f"Exec={sys.executable} {script}\n"
                        "Type=Application\nTerminal=false\n"
                        "X-GNOME-Autostart-enabled=true\n"
                    )
            enabled = not currently_on
            self._update_autostart_btn(enabled)
            self._log.append_log(
                f"SYS: Auto-start {'enabled' if enabled else 'disabled'}.")
        except Exception as e:
            self._log.append_log(f"ERR: Auto-start failed — {e}")

    def _update_autostart_btn(self, enabled: bool):
        if not hasattr(self, '_autostart_btn'):
            return
        if enabled:
            self._autostart_btn.setText("◉  AUTO-START: ON")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._autostart_btn.setText("◉  AUTO-START: OFF")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    def _toggle_brief(self):
        from memory.config_manager import get_brief_enabled, save_brief_enabled
        new_val = not get_brief_enabled()
        save_brief_enabled(new_val)
        self._update_brief_btn(new_val)

    # ── Wake word settings ───────────────────────────────────────────────────

    def _wake_state(self) -> dict:
        """Combined state for the two wake-word buttons. Readiness is a cheap,
        deterministic on-disk check now (see core.wake_word.is_ready), so there
        is nothing to cache — the button never flickers to a stale value."""
        if self.wake_get_state:
            try:
                s = self.wake_get_state()
                return {"ready": bool(s.get("ready")),
                        "enabled": bool(s.get("enabled")),
                        "awake": bool(s.get("awake"))}
            except Exception:
                pass
        # Before JarvisLive has wired its callback (drawer built at startup).
        ready, enabled = False, False
        try:
            from core.wake_word import is_ready
            from memory.config_manager import get_wake_word_enabled
            ready, enabled = is_ready(), get_wake_word_enabled()
        except Exception:
            pass
        return {"ready": ready, "enabled": enabled, "awake": True}

    def _refresh_wake_btns(self):
        if not hasattr(self, '_wake_btn'):
            return
        st = self._wake_state()
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""
        self._wake_btn.setEnabled(True)
        if not st["ready"]:
            self._wake_btn.setText("⬇  WAKE WORD: DOWNLOAD")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()
        elif st["enabled"]:
            self._wake_btn.setText("🎙  WAKE WORD: ON")
            self._wake_btn.setStyleSheet(_on)
            self._wake_sleep_btn.show()
            self._wake_sleep_btn.setText("😴  SLEEP NOW" if st["awake"] else "👂  WAKE NOW")
            self._wake_sleep_btn.setStyleSheet(_off)
        else:
            self._wake_btn.setText("🎙  WAKE WORD: OFF")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()

    def _refresh_talk_btns(self):
        """Repaint the push-to-talk row from the saved setting."""
        if not hasattr(self, "_ptt_btn"):
            return
        from core.hotkey import chord_label
        from memory.config_manager import get_push_to_talk_enabled
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""

        ptt = get_push_to_talk_enabled()
        self._ptt_btn.setText(f"🎚  PUSH-TO-TALK: {chord_label()}" if ptt
                              else "🎚  PUSH-TO-TALK: OFF")
        self._ptt_btn.setStyleSheet(_on if ptt else _off)
        self._ptt_btn.setToolTip(
            "Microphone stays closed until you hold the key — nothing is sent "
            "while you are not holding it." if ptt
            else "Hold a key to talk instead of streaming the mic continuously.")


    def _refresh_hud_btn(self):
        from memory.config_manager import get_hud_style
        face = get_hud_style() == "face"
        # Neither state is "off", so both read as active — this is a choice
        # between two things, not a switch with a disabled side.
        style = f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_A}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.WHITE}; border: 1px solid {C.BORDER_B}; }}"""
        self._hud_btn.setText("🧑  HUD: ANIMATED FACE" if face
                              else "◉  HUD: REACTOR CORE")
        self._hud_btn.setStyleSheet(style)
        self._hud_btn.setToolTip(
            "An animated head that speaks your words and shows what JARVIS is "
            "doing. Tap to switch to the reactor core."
            if face else
            "A reactor core that turns with the state and moves with your voice. "
            "Tap to switch to the animated head.")

    def _toggle_hud_style(self):
        """Swap the centrepiece. Both objects stay in memory, so the change is
        instant and switching back costs nothing."""
        from memory.config_manager import get_hud_style, save_hud_style
        want = "core" if get_hud_style() == "face" else "face"
        save_hud_style(want)
        try:
            self.hud.hud_style = want
            self.hud.update()
        except Exception:
            pass
        self._refresh_hud_btn()
        self._log.append_log(
            "SYS: HUD switched to the animated face." if want == "face"
            else "SYS: HUD switched to the reactor core.")

    def _toggle_ptt(self):
        from memory.config_manager import (get_push_to_talk_enabled,
                                           save_push_to_talk_enabled)
        want = not get_push_to_talk_enabled()
        save_push_to_talk_enabled(want)
        scope = None
        if self.on_push_to_talk:
            try:
                scope = self.on_push_to_talk(want)
            except Exception as e:
                self._log.append_log(f"ERR: Push-to-talk failed — {e}")
                save_push_to_talk_enabled(False)
                want = False
        self._apply_ptt_shortcut(want and scope != "global")
        self._refresh_talk_btns()

    def _refresh_gesture_btn(self):
        if not hasattr(self, "_gesture_btn"):
            return
        active = False
        try:
            from actions.gesture_control import is_gesture_running
            active = is_gesture_running()
        except Exception:
            active = bool(getattr(self.hud, "gesture_active", False))
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""
        self._gesture_btn.setText("🖐  HAND GESTURES: ON" if active else "🖐  HAND GESTURES: OFF")
        self._gesture_btn.setStyleSheet(_on if active else _off)
        self._gesture_btn.setToolTip(
            "MediaPipe hand cursor & spatial gestures active. Click to stop."
            if active else
            "Enable MediaPipe Minority hand tracking & smooth cursor control."
        )

    def _open_gesture_calibration(self):
        self._close_controls()
        cw = self.centralWidget()
        if not hasattr(self, "_gesture_cal_overlay") or self._gesture_cal_overlay is None:
            def _ensure():
                try:
                    from actions.gesture_control import is_gesture_running
                    if not is_gesture_running() and self.on_gesture_toggle:
                        self.on_gesture_toggle(True)
                        self._refresh_gesture_btn()
                except Exception:
                    pass
            self._gesture_cal_overlay = GestureCalibrationOverlay(on_ensure_running=_ensure, parent=self._overlay_host())
        ov = self._gesture_cal_overlay
        ow = GestureCalibrationOverlay._OW
        oh = min(560, cw.height() - 16)
        ov.setGeometry((cw.width() - ow) // 2, (cw.height() - oh) // 2, ow, oh)
        ov.show()
        ov.raise_()

    def _toggle_gesture(self):
        try:
            from actions.gesture_control import is_gesture_running
            want = not is_gesture_running()
        except Exception:
            want = not bool(getattr(self.hud, "gesture_active", False))
        if self.on_gesture_toggle:
            try:
                self.on_gesture_toggle(want)
            except Exception as e:
                self._log.append_log(f"ERR: Hand gestures failed — {e}")
        self._refresh_gesture_btn()

    def _apply_ptt_shortcut(self, needed: bool):
        """Bind the chord inside the window when no global hook is available.

        On macOS and Linux there is no dependency-free way to read global key
        state, so the chord is at least live whenever this window has focus.
        Qt gives no key-release for a QShortcut, so a press latches the mic open
        and a short timer closes it; held down, auto-repeat keeps pushing that
        timer out, which behaves like holding a key.
        """
        from PyQt6.QtGui import QKeySequence, QShortcut
        from core.hotkey import qt_sequence

        if not needed:
            sc = getattr(self, "_ptt_sc", None)
            if sc is not None:
                sc.setEnabled(False)
                self._ptt_sc = None
            self._ptt_hold(False)
            return
        if getattr(self, "_ptt_sc", None) is not None:
            return

        self._ptt_release = QTimer(self)
        self._ptt_release.setSingleShot(True)
        self._ptt_release.setInterval(420)
        self._ptt_release.timeout.connect(lambda: self._ptt_hold(False))

        def _press():
            self._ptt_hold(True)
            self._ptt_release.start()

        self._ptt_sc = QShortcut(QKeySequence(qt_sequence()), self)
        self._ptt_sc.setAutoRepeat(True)
        self._ptt_sc.activated.connect(_press)

    def _ptt_hold(self, held: bool):
        """Report a windowed press/release to whoever owns the microphone."""
        cb = getattr(self, "ptt_hold", None)
        if cb:
            try:
                cb(bool(held))
            except Exception:
                pass

    def _toggle_wake_word(self):
        st = self._wake_state()
        if not st["ready"]:
            # First time: download openwakeword + model in a worker thread.
            self._wake_btn.setText("⬇  DOWNLOADING… (one-time)")
            self._wake_btn.setEnabled(False)
            def _work():
                try:
                    from core.wake_word import install_and_download
                    ok, msg = install_and_download(
                        logger=lambda m: self._log_sig.emit(f"SYS: {m}"))
                except Exception as e:
                    ok, msg = False, str(e)
                if ok and self.on_wake_toggle:
                    try:
                        self.on_wake_toggle(True)   # auto-enable after a successful download
                    except Exception:
                        pass
                self._wake_dl_sig.emit(ok, msg)
            threading.Thread(target=_work, daemon=True).start()
            return
        # Already downloaded → just flip enabled/disabled through JarvisLive.
        if self.on_wake_toggle:
            try:
                self.on_wake_toggle(not st["enabled"])
            except Exception:
                pass
        self._refresh_wake_btns()

    def _on_wake_install_done(self, ok: bool, msg: str):
        self._log_sig.emit(f"SYS: {'Wake word ready.' if ok else 'Wake word setup failed: ' + msg}")
        self._refresh_wake_btns()

    def _tap_wake_manual(self):
        if self.on_wake_manual:
            try:
                self.on_wake_manual()
            except Exception:
                pass
        self._refresh_wake_btns()

    def _update_brief_btn(self, enabled: bool):
        if not hasattr(self, '_brief_btn'):
            return
        if enabled:
            self._brief_btn.setText("☀  MORNING BRIEF: ON")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._brief_btn.setText("☀  MORNING BRIEF: OFF")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    # ── Customization ────────────────────────────────────────────────────────────

    def _open_customize(self):
        cfg = _read_full_config()
        if self._customize_overlay:
            self._customize_overlay.hide()
        cw = self.centralWidget()
        ov = CustomizeOverlay(
            cfg.get("assistant_name", "JARVIS") or "JARVIS",
            cfg.get("user_name", ""),
            cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
            cfg.get("voice_name", ""),
            parent=self._overlay_host(),
        )
        ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
        oh = min(oh, cw.height() - 16)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.on_preview = self._preview_ui_color
        ov.saved.connect(self._apply_name_update)
        ov.show()
        self._customize_overlay = ov

    def _preview_ui_color(self, hex_color: str):
        """Live preview — paints the whole interface the new colour (does NOT write to config)."""
        old = current_palette()
        if apply_ui_accent(hex_color):
            retheme_all_widgets(old, current_palette())

    def _apply_name_update(self, name: str, user_name: str, ui_color: str = "",
                           voice: str = ""):
        """Update all name/theme-dependent UI elements and persist to config."""
        self._assistant_name = name.strip() or "NIMO"
        display = self._assistant_name.upper()
        self.setWindowTitle(f"{display} — Your Intelligent AI Companion")
        self._title_lbl.setText(display)
        self._sub_lbl.setText("AI ASSISTANT")
        self._log._ai_name_lc = self._assistant_name.lower()
        self.hud._assistant_name = display

        color_changed = False
        if ui_color:
            old = current_palette()
            if apply_ui_accent(ui_color):
                # Live-paint the whole interface (panels, buttons, borders, HUD)
                retheme_all_widgets(old, current_palette())
                color_changed = old["PRI"] != C.PRI

        # Voice change → persist and, if it actually changed, rebuild the Live
        # session so the new voice takes effect (it's fixed at connect time).
        voice_changed = False
        if voice:
            from memory.config_manager import get_voice, save_voice
            if voice != get_voice():
                save_voice(voice)
                voice_changed = True

        try:
            data = _read_full_config()
            data["assistant_name"] = self._assistant_name
            data["user_name"] = user_name.strip()
            if ui_color:
                data["ui_color"] = ui_color.strip().lower()
            if voice:
                data["voice_name"] = voice
            API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
            self._log.append_log(f"SYS: Identity updated — {display}")
            if color_changed:
                self._log.append_log(f"SYS: UI colour applied — {ui_color}")
            if voice_changed:
                self._log.append_log(f"SYS: Voice set — {voice}")
        except Exception as e:
            self._log.append_log(f"ERR: Config save failed — {e}")

        if voice_changed and self.on_voice_change:
            self.on_voice_change()

    def _centre_overlay(self, ov) -> None:
        """Place a floating overlay in the middle of the HUD and show it."""
        cw = self.centralWidget()
        ov.adjustSize()
        ov.setGeometry(
            max(0, (cw.width()  - ov.width())  // 2),
            max(0, (cw.height() - ov.height()) // 2),
            ov.width(), ov.height(),
        )
        ov.show()
        ov.raise_()

    # ── Audio devices ────────────────────────────────────────────────────────

    def _open_audio_devices(self):
        ov = AudioDeviceOverlay(parent=self._overlay_host())
        ov.picked.connect(self._on_audio_devices_applied)
        self._centre_overlay(ov)
        self._audio_overlay = ov            # keep a reference so it isn't GC'd

    def _on_audio_devices_applied(self):
        self._log.append_log("SYS: Audio devices updated.")
        if self.on_audio_device_change:
            self.on_audio_device_change()

    # ── Memory panel ─────────────────────────────────────────────────────────

    def _open_memory_panel(self):
        ov = MemoryOverlay(parent=self._overlay_host())
        self._centre_overlay(ov)
        self._memory_overlay = ov

    # ── Irreversible-action confirmation ─────────────────────────────────────

    def _show_confirm_banner(
        self,
        title: str,
        detail: str,
        confirm_label: str = "▸  CONFIRM",
        cancel_label: str = "CANCEL",
        confirmation_id: str = "",
    ):
        self._hide_confirm_banner()
        self._active_confirm_id = confirmation_id or ""
        ov = ConfirmBanner(
            title,
            detail,
            parent=self._overlay_host(),
            confirm_label=confirm_label or "▸  CONFIRM",
            cancel_label=cancel_label or "CANCEL",
            confirmation_id=confirmation_id or "",
        )
        ov.answered.connect(self._on_confirm_answered)
        self._centre_overlay(ov)
        ov.raise_()
        try:
            self.raise_()
            self.activateWindow()
        except Exception:
            pass
        self._confirm_overlay = ov

    def _hide_confirm_banner(self):
        ov = getattr(self, "_confirm_overlay", None)
        if ov is not None:
            ov.hide()
            ov.deleteLater()
            self._confirm_overlay = None
        self._active_confirm_id = ""

    def _on_confirm_answered(self, accepted: bool):
        # Tear the banner down first: core.confirm.resolve() may be about to
        # shut the machine down, and a live widget mid-callback is not where you
        # want to be when that happens.
        cid = getattr(self, "_active_confirm_id", "") or None
        self._hide_confirm_banner()
        try:
            from core.confirm import resolve
            resolve(bool(accepted), source="mouse", confirmation_id=cid)
        except Exception as e:
            self._log.append_log(f"ERR: Confirmation failed — {e}")

    def _open_plugin_manager(self):
        plugins = self.get_plugins() if self.get_plugins else []
        cw = self.centralWidget()
        ov = PluginManagerOverlay(plugins, parent=self._overlay_host())
        ov.adjustSize()
        ov.setGeometry(
            (cw.width()  - ov.width())  // 2,
            (cw.height() - ov.height()) // 2,
            ov.width(), ov.height(),
        )
        ov.show()
        ov.raise_()
        self._plugin_manager_overlay = ov   # keep a reference so it isn't GC'd

    def _open_plugin_settings(self):
        sections = self.get_plugin_settings() if self.get_plugin_settings else []
        cw = self.centralWidget()
        ov = PluginSettingsOverlay(sections, parent=self._overlay_host())
        ow = PluginSettingsOverlay._OW
        oh = min(560, cw.height() - 16)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.show()
        ov.raise_()
        self._plugin_settings_overlay = ov   # keep a reference so it isn't GC'd

    # ── Clipboard intelligence ───────────────────────────────────────────────────

    def _on_clipboard_changed(self):
        try:
            text = QApplication.clipboard().text().strip()
            if len(text) >= 10:
                self._clipboard_sig.emit(text)
        except Exception:
            pass

    def _show_clipboard_panel(self, text: str):
        self._clipboard_panel.show_clipboard(text)
        self._position_clipboard_panel()

    def _position_clipboard_panel(self):
        cw = self.centralWidget()
        pw = ClipboardPanel._W
        ph = self._clipboard_panel.sizeHint().height() or ClipboardPanel._H
        x = (cw.width() - pw) // 2
        y = cw.height() - ph - 94
        self._clipboard_panel.setGeometry(x, y, pw, ph)
        self._clipboard_panel.raise_()

    def _on_clipboard_action(self, cmd: str):
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(cmd,), daemon=True).start()

    # ────────────────────────────────────────────────────────────────────────────

    def _do_interrupt(self):
        if self._expr_showcase_timer is not None and self._expr_showcase_timer.isActive():
            self._expr_showcase_timer.stop()
            self._expr_showcase_idx = -1
        if getattr(self, "_video_in_fullscreen", False):
            self._toggle_video_fullscreen()
            return
        if getattr(self, "_content_in_fullscreen", False):
            self._toggle_content_fullscreen()
            return
        if hasattr(self, "_chat_bar") and self._chat_bar is not None:
            self._chat_bar.flash_interrupt()
        if self.on_interrupt:
            self.on_interrupt()
        if not self._muted:
            self._apply_state("LISTENING")

    def _toggle_mute(self):
        # A deliberate press settles the question: whatever the video did, or is
        # about to do, the user has now said what they want.
        self._video_auto_muted = False
        self._set_muted(not self._muted)

    def _set_muted(self, muted: bool, note: str = ""):
        muted = bool(muted)
        if muted == self._muted:
            return
        self._muted = muted
        self.hud.muted = muted
        self._style_mute_btn()
        if muted:
            self._apply_state("MUTED")
            self._log.append_log("SYS: Microphone muted." + (f" {note}" if note else ""))
        else:
            self._apply_state("LISTENING")
            self._log.append_log("SYS: Microphone active." + (f" {note}" if note else ""))

    def _style_mute_btn(self):
        if hasattr(self._mute_btn, "set_muted_state"):
            self._mute_btn.set_muted_state(self._muted)
        if hasattr(self, "_voice_hdr_btn") and self._voice_hdr_btn is not None:
            if self._muted:
                self._voice_hdr_btn.setText("🔇 VOICE OFF")
                self._voice_hdr_btn.setStyleSheet("""
                    QPushButton {
                        background: #2b0a14; color: #fda4af;
                        border: 1.5px solid #ff2a55; border-radius: 7px; padding: 0 12px;
                    }
                    QPushButton:hover { background: #3f101f; color: #ffffff; }
                """)
            else:
                self._voice_hdr_btn.setText("ılı VOICE ON")
                self._voice_hdr_btn.setStyleSheet("""
                    QPushButton {
                        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #04391f, stop:1 #065f32);
                        color: #ecfdf5; border: 1.5px solid #00ff88;
                        border-radius: 7px; padding: 0 12px;
                    }
                    QPushButton:hover { background: #066e3c; color: #ffffff; border: 1.5px solid #6ee7b7; }
                """)

    def _send(self):
        txt = self._input.text().strip()
        if not txt:
            return
        self._input.clear()
        self._send_text(txt)

    def _on_conn_state_sig(self, state: str, detail: str):
        st = (state or "OFFLINE").upper()
        hud_st = "LISTENING" if st == "ONLINE" else st
        self._apply_state(hud_st)
        if hasattr(self, "_settings_drawer") and self._settings_drawer is not None:
            self._settings_drawer.update_connection_status(st, detail)

    def _apply_state(self, state: str):
        st = (state or "OFFLINE").upper()
        self.hud.state    = st
        self.hud.speaking = (st == "SPEAKING")
        if hasattr(self, "_chat_bar") and self._chat_bar is not None:
            self._chat_bar.set_speaking_state(st == "SPEAKING")
        self.hud.update()

    def _on_task_sig(self, task_name: str, label: str, details: str):
        self.hud.set_active_task(task_name, label, details)

    def _on_task_clear_sig(self, success: bool):
        self.hud.clear_active_task(success)

    def _on_gesture_sig(self, gesture: str, detail: str, active: bool):
        prev = bool(getattr(self.hud, "gesture_active", False))
        self.hud.set_gesture_status(gesture, detail, active)
        if prev != bool(active):
            self._refresh_gesture_btn()

    def _on_dwell_sig(self, sx: int, sy: int, progress: float, remaining_s: float, status: str, visible: bool):
        try:
            self._dwell_overlay.update_dwell(sx, sy, progress, remaining_s, status, visible)
        except Exception:
            pass

    def _check_config(self) -> bool:
        if not API_FILE.exists(): return False
        try:
            d = json.loads(API_FILE.read_text(encoding="utf-8"))
            if not d.get("os_system"):
                return False
            provider = d.get("ai_provider", "").strip().lower()
            if not provider:
                return False
            if provider == "ollama":
                return True
            key = (
                d.get(f"{provider}_api_key") or
                d.get(f"{provider}_key") or
                d.get("api_key") or
                (d.get("gemini_api_key") if provider == "gemini" else "") or
                (d.get("openai_api_key") if provider == "gpt" else "")
            )
            return bool(key and len(str(key).strip()) > 3)
        except Exception:
            return False

    def _show_setup(self):
        if self._overlay and self._overlay.isVisible():
            self._overlay.raise_()
            return
        cw = self.centralWidget()
        ov = SetupOverlay(self._overlay_host())
        ow, oh = min(500, cw.width() - 30), min(540, cw.height() - 30)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.done.connect(self._on_setup_done)
        ov.show()
        ov.raise_()
        self._overlay = ov

    def _on_setup_done(self, config_data: dict):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        current = _read_full_config()
        current.update(config_data)

        provider = config_data.get("provider", "gemini")
        model = config_data.get("model", "")
        key = config_data.get("api_key", "")
        url = config_data.get("base_url", "")
        os_name = config_data.get("os_system", "windows")

        current["ai_provider"] = provider
        current["ai_model"] = model
        current["os_system"] = os_name
        current["assistant_name"] = current.get("assistant_name") or "NIMO"

        if provider == "gemini":
            current["gemini_api_key"] = key
        elif provider == "ollama":
            current["llm_url"] = url or "http://localhost:11434"
            current["llm_model"] = model
        elif provider == "gpt":
            current["openai_api_key"] = key
            if url: current["openai_base_url"] = url
        elif provider == "nvidia_nim":
            current["nvidia_api_key"] = key
            current["nvidia_base_url"] = url or "https://integrate.api.nvidia.com/v1"
        elif provider == "opencode_zen":
            current["opencode_api_key"] = key
            current["opencode_base_url"] = url or "https://api.opencode.zen/v1"
        elif provider == "claude":
            current["anthropic_api_key"] = key
        elif provider == "deepseek":
            current["deepseek_api_key"] = key
            current["deepseek_base_url"] = url or "https://api.deepseek.com"
        elif provider == "groq":
            current["groq_api_key"] = key
        elif provider == "openrouter":
            current["openrouter_api_key"] = key
            current["openrouter_base_url"] = url or "https://openrouter.ai/api/v1"

        API_FILE.write_text(
            json.dumps(current, indent=4),
            encoding="utf-8",
        )
        self._ready = True
        if self._overlay:
            self._overlay.hide()
            self._overlay = None
        self._apply_state("LISTENING")
        self._assistant_name = current.get("assistant_name", "NIMO") or "NIMO"
        self._log.append_log(f"SYS: Initialised. Provider={provider.upper()} ({model}). OS={os_name.upper()}. {self._assistant_name} online.")
        if getattr(self, "on_ai_provider_change", None):
            self.on_ai_provider_change()


class _RootShim:
    def __init__(self, app: QApplication):
        self._app = app
    def mainloop(self):
        self._app.exec()
    def protocol(self, *_):
        pass


class JarvisUI:
    def __init__(self, face_path: str, size=None):
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setStyle("Fusion")
        self._win = MainWindow(face_path)
        self.root = _RootShim(self._app)
        self._win.show()

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if v != self._win._muted:
            self._win._toggle_mute()

    @property
    def current_file(self) -> str | None:
        if hasattr(self._win, "_drop_zone") and self._win._drop_zone is not None:
            return self._win._drop_zone.current_file()
        return self._win._current_file

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_remote_clicked(self):
        return self._win.on_remote_clicked

    @on_remote_clicked.setter
    def on_remote_clicked(self, cb):
        self._win.on_remote_clicked = cb

    @property
    def on_telegram_update(self):
        return self._win.on_telegram_update

    @on_telegram_update.setter
    def on_telegram_update(self, cb):
        self._win.on_telegram_update = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_voice_change(self):
        return self._win.on_voice_change

    @on_voice_change.setter
    def on_voice_change(self, cb):
        self._win.on_voice_change = cb

    @property
    def on_audio_device_change(self):
        return self._win.on_audio_device_change

    @on_audio_device_change.setter
    def on_audio_device_change(self, cb):
        self._win.on_audio_device_change = cb

    @property
    def on_ai_provider_change(self):
        return self._win.on_ai_provider_change

    @on_ai_provider_change.setter
    def on_ai_provider_change(self, cb):
        self._win.on_ai_provider_change = cb

    @property
    def on_activate_nimo(self):
        return self._win.on_activate_nimo

    @on_activate_nimo.setter
    def on_activate_nimo(self, cb):
        self._win.on_activate_nimo = cb

    @property
    def on_deactivate_nimo(self):
        return self._win.on_deactivate_nimo

    @on_deactivate_nimo.setter
    def on_deactivate_nimo(self, cb):
        self._win.on_deactivate_nimo = cb

    def set_connection_state(self, state: str, detail: str = "") -> None:
        """Thread-safe synchronized update for OFFLINE / CONNECTING / ONLINE / ERROR / DISCONNECTING."""
        self._safe_emit("_conn_state_sig", str(state or "OFFLINE"), str(detail or ""))

    def show_confirm(
        self,
        title: str,
        detail: str,
        confirm_label: str = "▸  CONFIRM",
        cancel_label: str = "CANCEL",
        confirmation_id: str = "",
    ) -> None:
        """Thread-safe: raise the unified Voice + Manual confirmation gate. Called from action
        handlers running in executor threads, so it goes through a signal."""
        self._safe_emit(
            "_confirm_sig",
            str(title)[:120],
            str(detail)[:380],
            str(confirm_label or "▸  CONFIRM")[:40],
            str(cancel_label or "CANCEL")[:30],
            str(confirmation_id or "")[:40],
        )

    def hide_confirm(self) -> None:
        """Thread-safe: take the gate down."""
        self._safe_emit("_confirm_hide_sig")

    @property
    def get_plugins(self):
        return self._win.get_plugins

    @get_plugins.setter
    def get_plugins(self, cb):
        self._win.get_plugins = cb

    @property
    def get_plugin_settings(self):
        return self._win.get_plugin_settings

    @get_plugin_settings.setter
    def get_plugin_settings(self, cb):
        self._win.get_plugin_settings = cb

    @property
    def on_wake_toggle(self):
        return self._win.on_wake_toggle

    @on_wake_toggle.setter
    def on_wake_toggle(self, cb):
        self._win.on_wake_toggle = cb

    @property
    def on_wake_manual(self):
        return self._win.on_wake_manual

    @on_wake_manual.setter
    def on_wake_manual(self, cb):
        self._win.on_wake_manual = cb

    @property
    def wake_get_state(self):
        return self._win.wake_get_state

    @wake_get_state.setter
    def wake_get_state(self, cb):
        self._win.wake_get_state = cb

    def set_audio_level(self, level: float) -> None:
        """Thread-safe: feed a 0.0–1.0 live audio level to the HUD waveform.
        Called from the audio threads; a plain float store is atomic under the
        GIL, so no signal/lock is needed for this cosmetic value."""
        try:
            self._win.hud.set_audio_level(level)
            if hasattr(self._win._mute_btn, "set_level"):
                self._win._mute_btn.set_level(level)
        except Exception:
            pass

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        """Ask the avatar to look somewhere for a moment (see HoloAvatar.glance)."""
        try:
            if self._avatar is not None:
                self._avatar.glance(dx, dy, hold)
        except Exception:
            pass

    @property
    def ptt_hold(self):
        return self._win.ptt_hold

    @ptt_hold.setter
    def ptt_hold(self, cb):
        self._win.ptt_hold = cb

    @property
    def on_push_to_talk(self):
        return self._win.on_push_to_talk

    @on_push_to_talk.setter
    def on_push_to_talk(self, cb):
        self._win.on_push_to_talk = cb

    @property
    def on_gesture_toggle(self):
        return self._win.on_gesture_toggle

    @on_gesture_toggle.setter
    def on_gesture_toggle(self, cb):
        self._win.on_gesture_toggle = cb

    def set_gesture_status(self, gesture: str, detail: str = "", active: bool = True) -> None:
        """Thread-safe: display recognized Minority hand gesture on the HUD."""
        try:
            self._win._gesture_sig.emit(str(gesture or ""), str(detail or ""), bool(active))
        except Exception:
            pass

    def set_dwell_status(
        self,
        sx: int,
        sy: int,
        progress: float,
        remaining_s: float,
        status: str,
        visible: bool = True,
    ) -> None:
        """Thread-safe: update floating circular dwell-click progress ring around cursor."""
        try:
            self._win._dwell_sig.emit(int(sx), int(sy), float(progress), float(remaining_s), str(status), bool(visible))
        except Exception:
            pass

    def push_visemes(self, frames, hop: float, at: float) -> None:
        """Thread-safe: post a schedule of (level, openness, width) mouth frames
        for JARVIS's own speech. `at` is the wall-clock time the batch begins to
        sound, not the time of the call. See HudCanvas.push_visemes()."""
        try:
            self._win.hud.push_visemes(frames, hop, at)
        except Exception:
            pass

    def clear_visemes(self) -> None:
        """Thread-safe: immediately clear any queued viseme schedule on interrupt or speech end."""
        try:
            self._win.hud.clear_visemes()
        except Exception:
            pass

    def _safe_emit(self, sig_name: str, *args) -> None:
        """Emit a Qt signal on MainWindow safely (never crashes if window is closing/destroyed)."""
        try:
            win = self._win
            if win is None:
                return
            sig = getattr(win, sig_name, None)
            if sig is not None:
                sig.emit(*args)
        except RuntimeError:
            pass
        except Exception:
            pass

    def notify_phone_connected(self) -> None:
        try:
            self._win.notify_phone_connected()
        except RuntimeError:
            pass

    def set_state(self, state: str):
        self._safe_emit("_state_sig", state)

    def set_emotion(self, emotion: str, hold: float = 4.8, trigger_blink: bool = False) -> bool:
        """Thread-safe: set the 3D Kawaii companion's facial expression smoothly."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "set_emotion"):
                return bool(av.set_emotion(emotion, hold=hold, trigger_blink=trigger_blink))
        except Exception:
            pass
        return False

    def clear_emotion(self) -> None:
        """Clear any held emotional override and ease back to base state."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "clear_emotion"):
                av.clear_emotion()
        except Exception:
            pass

    def trigger_body_animation(
        self,
        action: str,
        duration: Optional[float] = None,
        emotion: Optional[str] = None,
        repetitions: int = 1,
        speed: float = 1.0,
        clear_previous: bool = False,
    ) -> bool:
        """Thread-safe: trigger a direct bodyless cube animation (squeeze, bounce, stretch, float, dance, wave, etc.)."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "trigger_body_animation"):
                return bool(av.trigger_body_animation(
                    action,
                    duration=duration,
                    emotion=emotion,
                    repetitions=repetitions,
                    speed=speed,
                    clear_previous=clear_previous,
                ))
        except Exception:
            pass
        return False

    def start_expression_test_mode(self, interval_ms: int = 2600) -> None:
        """Thread-safe: cycle through all 30 Image-1 expressions & cube animations on the live character."""
        try:
            self._win._expr_showcase_sig.emit(max(1200, int(interval_ms)))
        except Exception:
            pass

    def stop_expression_test_mode(self) -> None:
        """Thread-safe: stop automated Expression Test Mode."""
        try:
            self._win._expr_showcase_sig.emit(0)
        except Exception:
            pass

    def stop_animation(self) -> None:
        """Thread-safe: stop active showcase, body animation & expression override and return smoothly to idle."""
        try:
            self._win._expr_showcase_sig.emit(0)
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "stop_animation"):
                av.stop_animation()
        except Exception:
            pass

    def handle_character_command(self, text: str) -> Optional[dict]:
        """Thread-safe: check & execute a direct Kawaii animation/expression command with priority."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "handle_user_command"):
                return av.handle_user_command(text)
        except Exception:
            pass
        return None

    def interrupt_speech_expression(self) -> None:
        """Stop lip-sync mouth movement immediately on speech interruption without erasing active emotion."""
        try:
            self._win.hud.clear_visemes()
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "interrupt_speech"):
                av.interrupt_speech()
        except Exception:
            pass

    def get_expression_state(self) -> dict:
        """Inspect live facial expression & tear FX state for diagnostics/testing."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "get_expression_state"):
                return av.get_expression_state()
        except Exception:
            pass
        return {}

    def react_to_text(self, text: str, role: str = "user") -> Optional[str]:
        """Thread-safe: react with a natural facial expression matching conversation context."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "react_to_text"):
                return av.react_to_text(text, role=role)
        except Exception:
            pass
        return None

    def enter_companion_sleep(self) -> bool:
        """Thread-safe: smoothly transition the 3D Kawaii companion into its adorable sleeping animation."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "enter_companion_sleep"):
                return bool(av.enter_companion_sleep())
        except Exception:
            pass
        return False

    def wake_companion(self, quick: bool = True) -> bool:
        """Thread-safe: wake the 3D Kawaii companion smoothly with a cute sleepy stretch/bounce back to listening."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "wake_companion"):
                return bool(av.wake_companion(quick=quick))
        except Exception:
            pass
        return False

    def is_companion_asleep(self) -> bool:
        """Inspect whether the 3D Kawaii companion is currently in auto-sleep or sleeping mode."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "is_companion_asleep"):
                return bool(av.is_companion_asleep())
        except Exception:
            pass
        return False

    def get_emotion_plan(self) -> dict:
        """Inspect the centralized EmotionEngine's latest structured EmotionPlan."""
        try:
            av = getattr(self._win.hud, "_avatar", None)
            if av is not None and hasattr(av, "get_emotion_plan"):
                return av.get_emotion_plan()
        except Exception:
            pass
        return {}

    def set_active_task(self, task_name: str, label: str = "", details: str = "") -> None:
        """Thread-safe: activate specialized Animated/NIMO procedural task animation."""
        try:
            self._win._task_sig.emit(task_name, label, details)
        except Exception:
            pass

    def clear_active_task(self, success: bool = True) -> None:
        """Thread-safe: complete and fade active task HUD animation."""
        try:
            self._win._task_clear_sig.emit(success)
        except Exception:
            pass

    def write_log(self, text: str):
        self._safe_emit("_log_sig", text)

    def update_live_message(self, role: str, text: str, final: bool = False) -> None:
        try:
            self._win.update_live_message(role, text, final=final)
        except RuntimeError:
            pass

    def notify_voice_applied(self, voice_name: str, ok: bool = True, detail: str = "") -> None:
        try:
            self._win.notify_voice_applied(voice_name, ok=ok, detail=detail)
        except RuntimeError:
            pass

    def wait_for_api_key(self):
        while True:
            try:
                if self._win._ready:
                    return
            except RuntimeError:
                return
            time.sleep(0.1)

    def show_content(self, title: str, text: str):
        """Thread-safe: display content in the panel below the HUD."""
        self._safe_emit("_content_sig", title[:48], text[:4000])

    def show_media_loading(self, label: str = "Searching…") -> None:
        self._safe_emit("_media_loading_sig", str(label or "Searching…"))

    def show_images(self, query: str, items: list, error: str = "") -> None:
        self._safe_emit("_media_images_sig", str(query or ""), list(items or []), str(error or ""))

    def show_info(self, title: str, payload: dict) -> None:
        self._safe_emit("_media_info_sig", str(title or ""), dict(payload or {}))

    def show_videos(self, query: str, items: list, error: str = "") -> None:
        self._safe_emit("_media_videos_sig", str(query or ""), list(items or []), str(error or ""))

    def show_music(self, query: str, items: list, auto_play: bool = True, error: str = "") -> None:
        self._safe_emit("_media_music_sig", str(query or ""), list(items or []), bool(auto_play), str(error or ""))

    def stop_music(self) -> None:
        if hasattr(self._win, "_media_panel"):
            self._win._media_panel.stop_music()

    def control_media(self, action: str, timeout: float = 2.0) -> tuple[bool, str]:
        """Thread-safe verified control for NIMO's internal Music & Video players."""
        req = {"done": threading.Event(), "handled": False, "message": ""}
        try:
            app = QApplication.instance()
            if app is not None and threading.current_thread() is threading.main_thread():
                self._win._on_media_ctrl_sig(str(action or ""), req)
                return (bool(req["handled"]), str(req["message"]))
            self._win._media_ctrl_sig.emit(str(action or ""), req)
            if req["done"].wait(timeout=max(0.2, float(timeout))):
                return (bool(req["handled"]), str(req["message"]))
            return (True, f"Timed out waiting for NIMO player to execute '{action}'.")
        except Exception as e:
            return (False, str(e))

    def cleanup_media(self) -> None:
        if hasattr(self._win, "cleanup_media"):
            self._win.cleanup_media()

    def show_quiz(self, topic: str, questions, grade=None) -> None:
        """Thread-safe: put an interactive quiz on the board.

        `grade(question, given)` decides each answer — the plugin supplies it so
        the marking rules live with the questions rather than being duplicated
        here. Returning None from it means "JARVIS should judge this one", which
        is how open answers and near-miss gap-fills are handled.

        Returns immediately: the user answers at their own pace and the finished
        result is delivered back through on_text_command.
        """
        self._safe_emit("_quiz_sig", str(topic or ""), list(questions or []), grade)

    def hide_quiz(self) -> None:
        """Thread-safe: clear any quiz currently on the board."""
        self._safe_emit("_quiz_hide_sig")

    def show_review(self, title: str, summary: str, findings, unclear=None) -> None:
        """Thread-safe: lay a document review into the panel below the HUD.

        `findings` is a list of {heading, detail, severity, quote, suggestion};
        severity is one of 'serious' / 'caution' / 'note' and decides colour and
        order here, so the caller supplies no styling of its own.
        """
        self._safe_emit("_review_sig", str(title or ""), str(summary or ""),
                        list(findings or []), list(unclear or []))

    def prompt_reconfig(self):
        """Thread-safe: show the API key setup overlay (e.g. after an auth error)."""
        try:
            self._win._ready = False
        except RuntimeError:
            return
        self._safe_emit("_reconfig_sig")

    def show_camera_frame(self, img_bytes: bytes):
        """Thread-safe: show a webcam frame in the small overlay (screen captures)."""
        self._safe_emit("_camera_sig", img_bytes)

    def show_video(self, source: str, title: str = "", muted: bool = True,
                   audio_source: str = "") -> None:
        """Thread-safe: play a video where the avatar normally is.

        `source` is a local path or a direct media URL. `audio_source` is for
        the case where the sound arrives as its own stream — YouTube serves no
        combined format any more — and when it is given the two are played
        together and kept in step.

        Muted by default, and that is a decision rather than a default: a
        soundtrack talking over JARVIS is the one way this could make the
        assistant worse. The user turns sound on from the header button or by
        asking, and closes it the same two ways.
        """
        self._safe_emit("_video_open_sig", str(source or ""), str(title or ""),
                        bool(muted), str(audio_source or ""))

    def stop_video(self) -> None:
        """Thread-safe: close the video and give the HUD back to the avatar."""
        self._safe_emit("_video_close_sig")

    def set_video_muted(self, muted: bool) -> None:
        """Thread-safe: silence or unsilence whatever is playing."""
        self._safe_emit("_video_mute_sig", bool(muted))

    def set_video_quality(self, height: int) -> None:
        """Thread-safe: switch video quality (0=Auto, 360, 480, 720, 1080, 1440, 2160)."""
        self._safe_emit("_video_quality_sig", int(height))

    def get_fps_stats(self) -> dict:
        return self._win.hud.get_fps_stats() if hasattr(self._win.hud, "get_fps_stats") else {}

    def get_active_media_stats(self) -> dict:
        return self._win.get_active_media_stats() if hasattr(self._win, "get_active_media_stats") else {}

    def video_is_playing(self) -> bool:
        return bool(self._win.video_is_playing())

    def start_camera_stream(self) -> None:
        """Thread-safe: start live camera feed in the full HUD area."""
        self._win.start_camera_stream()

    def stop_camera_stream(self) -> None:
        """Thread-safe: stop the live camera feed."""
        self._win.stop_camera_stream()

    def start_eye_calibration(self) -> None:
        """Thread-safe: show interactive 5-point eye calibration overlay."""
        self._win._eye_cal_sig.emit(True)

    def stop_eye_calibration(self) -> None:
        """Thread-safe: hide interactive 5-point eye calibration overlay."""
        self._win._eye_cal_sig.emit(False)

    def set_tracking_mode_status(self, mode: str, label: str, detail: str, active: bool = True, paused: bool = False) -> None:
        """Thread-safe: update HUD gesture/tracking badge."""
        tag = f"{label} [PAUSED]" if (active and paused and "PAUSED" not in label) else label
        self._win._gesture_sig.emit(tag if active else "", detail, bool(active))

    @property
    def assistant_name(self) -> str:
        return self._win._assistant_name

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")