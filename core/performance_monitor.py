# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/performance_monitor.py — Real Measured FPS, Frame-Time, Latency & Adaptive Throttling.

Never fabricates 60 FPS — reports actual measured frame intervals, CPU, and RAM usage.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Optional

from core.hardware_profiler import detect_hardware_capabilities, get_active_performance_profile


class PerformanceMonitor:
    """Thread-safe real-time FPS, latency, CPU/RAM monitor and adaptive pacing governor."""

    def __init__(self, window_size: int = 120) -> None:
        self._lock = threading.Lock()
        self._frame_ts: deque[float] = deque(maxlen=window_size)
        self._frame_ms: deque[float] = deque(maxlen=window_size)
        self._action_ms: deque[float] = deque(maxlen=40)
        self._dropped_frames: int = 0
        self._min_fps_seen: float = 0.0
        self._throttled: bool = False
        self._cached_profile_t: float = 0.0
        self._cached_profile: dict[str, Any] = {}

    def _active_profile(self, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if force or not self._cached_profile or (now - self._cached_profile_t) >= 5.0:
            self._cached_profile = get_active_performance_profile()
            self._cached_profile_t = now
        return self._cached_profile

    def refresh_profile(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._active_profile(force=True))

    def allow_60fps_chain(self) -> bool:
        with self._lock:
            prof = self._active_profile()
            return bool(prof.get("allow_60fps_chain", False)) and (not self._throttled)

    def record_frame(self, draw_ms: float, ts: Optional[float] = None) -> None:
        now = time.monotonic() if ts is None else float(ts)
        with self._lock:
            prof = self._active_profile()
            target_fps = float(prof.get("target_fps", 30))
            if self._frame_ts:
                dt_ms = max(0.1, (now - self._frame_ts[-1]) * 1000.0)
                drop_thresh = max(28.0, (1000.0 / max(15.0, target_fps)) * 1.65)
                if dt_ms > drop_thresh:
                    self._dropped_frames += 1
                inst_fps = 1000.0 / dt_ms
                if self._min_fps_seen <= 0.0 or inst_fps < self._min_fps_seen:
                    self._min_fps_seen = inst_fps
            self._frame_ts.append(now)
            self._frame_ms.append(max(0.0, float(draw_ms)))

            # Adaptive governor: step down nonessential visual load when frames lag genuinely
            if len(self._frame_ts) >= 16:
                span = self._frame_ts[-1] - self._frame_ts[0]
                if span > 0.2:
                    avg_fps = (len(self._frame_ts) - 1) / span
                    s_ms = sorted(self._frame_ms)
                    p95 = s_ms[min(len(s_ms) - 1, int(0.95 * len(s_ms)))]
                    if avg_fps < target_fps * 0.72 or p95 > 38.0:
                        self._throttled = True
                    elif avg_fps >= target_fps * 0.90 and p95 < 24.0:
                        self._throttled = False

    def record_action_latency(self, latency_ms: float) -> None:
        with self._lock:
            self._action_ms.append(max(0.0, float(latency_ms)))

    def should_throttle_visuals(self) -> bool:
        with self._lock:
            return bool(self._throttled)

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            prof = dict(self._active_profile())
            ts = list(self._frame_ts)
            fms = list(self._frame_ms)
            ams = list(self._action_ms)
            dropped = int(self._dropped_frames)
            min_fps = round(float(self._min_fps_seen), 1)
            throttled = bool(self._throttled)

        avg_fps = 0.0
        cur_fps = 0.0
        if len(ts) >= 2:
            span = ts[-1] - ts[0]
            if span > 1e-4:
                avg_fps = (len(ts) - 1) / span
            dt_last = ts[-1] - ts[-2]
            if dt_last > 1e-4:
                cur_fps = 1.0 / dt_last

        avg_frame_ms = (sum(fms) / len(fms)) if fms else 0.0
        p95_frame_ms = 0.0
        stability_pct = 100.0
        if fms:
            sf = sorted(fms)
            p95_frame_ms = sf[min(len(sf) - 1, int(0.95 * len(sf)))]
            if len(ts) >= 3:
                dts = [(ts[i] - ts[i - 1]) * 1000.0 for i in range(1, len(ts))]
                mean_dt = sum(dts) / len(dts)
                if mean_dt > 1e-4:
                    var = sum((d - mean_dt) ** 2 for d in dts) / len(dts)
                    cv = (var ** 0.5) / mean_dt
                    stability_pct = max(0.0, min(100.0, (1.0 - min(1.0, cv)) * 100.0))

        cpu_pct = 0.0
        ram_used_mb = 0.0
        ram_total_mb = 0.0
        ram_pct = 0.0
        try:
            import psutil
            cpu_pct = float(psutil.cpu_percent(interval=None))
            vm = psutil.virtual_memory()
            ram_used_mb = round((vm.total - vm.available) / (1024 ** 2), 1)
            ram_total_mb = round(vm.total / (1024 ** 2), 1)
            ram_pct = float(vm.percent)
        except Exception:
            pass

        hw = detect_hardware_capabilities()
        return {
            "render_fps": round(cur_fps, 1),
            "avg_fps": round(avg_fps, 1),
            "min_fps": min_fps,
            "avg_frame_ms": round(avg_frame_ms, 2),
            "p95_frame_ms": round(p95_frame_ms, 2),
            "frame_stability_pct": round(stability_pct, 1),
            "dropped_frames": dropped,
            "avg_action_latency_ms": round(sum(ams) / len(ams), 1) if ams else 0.0,
            "cpu_percent": round(cpu_pct, 1),
            "ram_used_mb": ram_used_mb,
            "ram_total_mb": ram_total_mb,
            "ram_percent": round(ram_pct, 1),
            "gpu_name": hw.get("gpu_name", "Unknown"),
            "cpu_model": hw.get("cpu_model", "Unknown"),
            "active_profile": prof.get("profile", "low_end"),
            "active_profile_label": prof.get("label", "LOW-END MODE"),
            "target_fps": int(prof.get("target_fps", 30)),
            "adaptive_throttled": throttled,
        }


_PERF_SINGLETON: Optional[PerformanceMonitor] = None
_PERF_LOCK = threading.Lock()


def get_performance_monitor() -> PerformanceMonitor:
    global _PERF_SINGLETON
    if _PERF_SINGLETON is None:
        with _PERF_LOCK:
            if _PERF_SINGLETON is None:
                _PERF_SINGLETON = PerformanceMonitor()
    return _PERF_SINGLETON
