# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/hardware_profiler.py — Cross-Device Windows Hardware Detection & Adaptive Profiles.

Zero CUDA requirement, subprocess-free on Windows (reads CIM/Registry/psutil safely).
Supports Intel UHD/Iris, NVIDIA GTX/RTX, AMD integrated/dedicated, and CPU-only systems.
"""
from __future__ import annotations

import ctypes
import platform
import re
import sqlite3
import sys
import threading
from dataclasses import asdict, dataclass
from typing import Any, Optional

PROFILE_LOW_END = "low_end"
PROFILE_BALANCED = "balanced"
PROFILE_HIGH_PERFORMANCE = "high_performance"
VALID_PROFILES = ("auto", PROFILE_LOW_END, PROFILE_BALANCED, PROFILE_HIGH_PERFORMANCE)

PROFILE_LABELS = {
    PROFILE_LOW_END: "LOW-END MODE",
    PROFILE_BALANCED: "BALANCED MODE",
    PROFILE_HIGH_PERFORMANCE: "HIGH-PERFORMANCE MODE",
}

PROFILE_KNOBS: dict[str, dict[str, Any]] = {
    PROFILE_LOW_END: {
        "target_fps": 30,
        "min_fps": 24,
        "allow_60fps_chain": False,
        "msaa_samples": 0,
        "bg_poll_interval_s": 2.0,
        "camera_max_width": 640,
        "use_gpu_acceleration": False,
        "reduce_visual_effects": True,
    },
    PROFILE_BALANCED: {
        "target_fps": 45,
        "min_fps": 30,
        "allow_60fps_chain": True,
        "msaa_samples": 2,
        "bg_poll_interval_s": 1.0,
        "camera_max_width": 640,
        "use_gpu_acceleration": True,
        "reduce_visual_effects": False,
    },
    PROFILE_HIGH_PERFORMANCE: {
        "target_fps": 60,
        "min_fps": 30,
        "allow_60fps_chain": True,
        "msaa_samples": 4,
        "bg_poll_interval_s": 0.5,
        "camera_max_width": 1280,
        "use_gpu_acceleration": True,
        "reduce_visual_effects": False,
    },
}


@dataclass
class HardwareProfile:
    os_name: str
    os_version: str
    cpu_model: str
    cpu_arch: str
    cpu_physical_cores: int
    cpu_logical_cores: int
    ram_total_gb: float
    ram_available_gb: float
    gpu_name: str
    gpu_vendor: str
    gpu_dedicated: bool
    gpu_vram_mb: int
    opengl_available: bool
    display_resolution: str
    display_dpi_scale: float
    mic_count: int
    speaker_count: int
    camera_available: Optional[bool]
    python_version: str
    sqlite_version: str
    fts5_available: bool
    recommended_profile: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _classify_gpu(name: str) -> tuple[str, bool]:
    low = (name or "").lower()
    if any(k in low for k in ("nvidia", "geforce", "rtx", "gtx", "quadro")):
        return "nvidia", True
    if any(k in low for k in ("radeon rx", "radeon pro", "amd radeon(tm) rx")):
        return "amd", True
    if "amd" in low or "radeon" in low:
        return "amd", False
    if "intel" in low:
        if "arc" in low:
            return "intel_dedicated", True
        return "intel_integrated", False
    if not low or "microsoft basic" in low or "software" in low:
        return "cpu_only", False
    return "unknown", False


def _detect_windows_gpu_from_registry() -> tuple[str, int]:
    """Fast subprocess-free GPU detection via Windows Display Adapter registry class."""
    if sys.platform != "win32":
        return "Generic Display Adapter", 0
    try:
        import winreg
        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        best_name = ""
        best_vram = 0
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            for idx in range(0, 16):
                try:
                    sub = winreg.EnumKey(root, idx)
                    if not sub.isdigit():
                        continue
                    with winreg.OpenKey(root, sub) as k:
                        name, _ = winreg.QueryValueEx(k, "DriverDesc")
                        vram_mb = 0
                        for vkey in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                            try:
                                raw_v, _ = winreg.QueryValueEx(k, vkey)
                                if isinstance(raw_v, int) and raw_v > 0:
                                    vram_mb = int(raw_v // (1024 * 1024))
                                    break
                                if isinstance(raw_v, (bytes, bytearray)) and len(raw_v) >= 4:
                                    val_i = int.from_bytes(raw_v[:8], "little", signed=False)
                                    if val_i > 0:
                                        vram_mb = int(val_i // (1024 * 1024))
                                        break
                            except OSError:
                                continue
                        cand = str(name or "").strip()
                        if cand and (not best_name or vram_mb > best_vram):
                            best_name = cand
                            best_vram = vram_mb
                except OSError:
                    continue
        if best_name:
            return best_name, best_vram
    except Exception:
        pass
    return "CPU / Unknown Graphics", 0


def _detect_cpu_model() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                val, _ = winreg.QueryValueEx(k, "ProcessorNameString")
                if val:
                    return re.sub(r"\s+", " ", str(val)).strip()
        except Exception:
            pass
    return platform.processor() or "Unknown CPU"


def recommend_performance_profile(hw: dict[str, Any]) -> str:
    """Choose the best adaptive profile honestly from detected RAM, CPU, and GPU."""
    ram_gb = float(hw.get("ram_total_gb", 8.0))
    cores = int(hw.get("cpu_logical_cores", 4))
    gpu_name = str(hw.get("gpu_name") or "").lower()
    gpu_vendor = str(hw.get("gpu_vendor") or "").lower()
    dedicated = bool(hw.get("gpu_dedicated", False))

    high_gpu = any(k in gpu_name for k in ("rtx", "gtx 1660", "gtx 1070", "gtx 1080", "rx 6", "rx 7", "rx 5"))
    if ram_gb >= 24.0 or (ram_gb >= 15.0 and high_gpu):
        return PROFILE_HIGH_PERFORMANCE
    if ram_gb >= 11.5 or (dedicated and ram_gb >= 9.5) or ("iris" in gpu_name and ram_gb >= 11.0):
        return PROFILE_BALANCED
    if gpu_vendor == "cpu_only" or ram_gb <= 10.0 or cores <= 4:
        return PROFILE_LOW_END
    return PROFILE_BALANCED


def get_profile_settings(profile_name: str) -> dict[str, Any]:
    """Return concrete runtime tuning knobs for a profile."""
    key = (profile_name or PROFILE_LOW_END).strip().lower()
    if key not in PROFILE_KNOBS:
        key = PROFILE_LOW_END
    return {"profile": key, "label": PROFILE_LABELS[key], **PROFILE_KNOBS[key]}


_CACHED_HW: Optional[dict[str, Any]] = None
_HW_LOCK = threading.Lock()


def detect_hardware_capabilities(
    *,
    force_refresh: bool = False,
    probe_camera: bool = False,
) -> dict[str, Any]:
    """Detect real CPU, RAM, GPU, OpenGL, display, audio, and SQLite/FTS5 capabilities."""
    global _CACHED_HW
    with _HW_LOCK:
        if _CACHED_HW is not None and not force_refresh:
            return dict(_CACHED_HW)

    ram_total_gb = 8.0
    ram_avail_gb = 2.0
    phys_cores = 2
    log_cores = 4
    try:
        import psutil
        vm = psutil.virtual_memory()
        ram_total_gb = round(vm.total / (1024 ** 3), 2)
        ram_avail_gb = round(vm.available / (1024 ** 3), 2)
        phys_cores = int(psutil.cpu_count(logical=False) or 2)
        log_cores = int(psutil.cpu_count(logical=True) or 4)
    except Exception:
        pass

    gpu_name, gpu_vram_mb = _detect_windows_gpu_from_registry()
    gpu_vendor, gpu_dedicated = _classify_gpu(gpu_name)

    opengl_ok = False
    try:
        if sys.platform == "win32":
            ctypes.WinDLL("opengl32")
            opengl_ok = True
        else:
            opengl_ok = True
    except Exception:
        opengl_ok = False

    disp_res = "unknown"
    disp_scale = 1.0
    try:
        from core.display_calibration import detect_display_configuration
        fp = detect_display_configuration()
        disp_res = f"{fp.width}x{fp.height}"
        disp_scale = float(fp.scale)
    except Exception:
        pass

    mic_cnt = 0
    spk_cnt = 0
    try:
        from core import audio_devices
        mic_cnt = len(audio_devices.list_devices("input"))
        spk_cnt = len(audio_devices.list_devices("output"))
    except Exception:
        pass

    cam_ok: Optional[bool] = None
    if probe_camera:
        try:
            import cv2
            cap = cv2.VideoCapture(0, cv2.CAP_DSHOW if sys.platform == "win32" else 0)
            cam_ok = bool(cap.isOpened())
            cap.release()
        except Exception:
            cam_ok = False

    fts5_ok = False
    try:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
        con.close()
        fts5_ok = True
    except Exception:
        fts5_ok = False

    base = {
        "os_name": platform.system(),
        "os_version": platform.platform(),
        "cpu_model": _detect_cpu_model(),
        "cpu_arch": platform.machine() or "AMD64",
        "cpu_physical_cores": phys_cores,
        "cpu_logical_cores": log_cores,
        "ram_total_gb": ram_total_gb,
        "ram_available_gb": ram_avail_gb,
        "gpu_name": gpu_name,
        "gpu_vendor": gpu_vendor,
        "gpu_dedicated": gpu_dedicated,
        "gpu_vram_mb": gpu_vram_mb,
        "opengl_available": opengl_ok,
        "display_resolution": disp_res,
        "display_dpi_scale": disp_scale,
        "mic_count": mic_cnt,
        "speaker_count": spk_cnt,
        "camera_available": cam_ok,
        "python_version": platform.python_version(),
        "sqlite_version": sqlite3.sqlite_version,
        "fts5_available": fts5_ok,
    }
    rec = recommend_performance_profile(base)
    prof = HardwareProfile(**base, recommended_profile=rec).to_dict()
    with _HW_LOCK:
        _CACHED_HW = dict(prof)
    return dict(prof)


def get_active_performance_profile(override: str | None = None) -> dict[str, Any]:
    """Resolve user override ('auto' or explicit profile) against live hardware."""
    hw = detect_hardware_capabilities()
    choice = (override or "").strip().lower()
    if not choice:
        try:
            from memory.config_manager import get_performance_profile
            choice = get_performance_profile()
        except Exception:
            choice = "auto"
    resolved = hw["recommended_profile"] if choice in ("", "auto") or choice not in PROFILE_KNOBS else choice
    settings = get_profile_settings(resolved)
    settings["user_setting"] = choice or "auto"
    settings["recommended"] = hw["recommended_profile"]
    return settings
