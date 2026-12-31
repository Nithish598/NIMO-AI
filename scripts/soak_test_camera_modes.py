"""
scripts/soak_test_camera_modes.py — Standalone Long-Run Leak & Stability Soak Utility.

Run unattended 10-minute-per-mode soak verification anytime:
    C:\\Python314\\python.exe scripts/soak_test_camera_modes.py --seconds 600

Or run a quick 60-second-per-mode check:
    C:\\Python314\\python.exe scripts/soak_test_camera_modes.py --seconds 60
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.camera_tracking_manager import get_camera_tracking_manager


def run_mode_soak(mode: str, seconds: int, sample_interval: float = 2.0) -> dict:
    mgr = get_camera_tracking_manager()
    proc = psutil.Process(os.getpid())
    gc.collect()
    rss_before = proc.memory_info().rss / (1024 * 1024)

    res = mgr.start_mode(mode, show_preview=False)
    if not res.get("ok"):
        return {"mode": mode, "ok": False, "error": res.get("message")}

    # Warm-up 2s
    time.sleep(2.0)
    proc.cpu_percent(interval=None)
    rss_samples: list[float] = []
    cpu_samples: list[float] = []
    cap_fps_samples: list[float] = []
    inf_fps_samples: list[float] = []
    lat_samples: list[float] = []

    deadline = time.monotonic() + max(5, int(seconds))
    while time.monotonic() < deadline:
        time.sleep(sample_interval)
        # Poll preview periodically to measure real render throughput too
        mgr.get_latest_rgb_preview(max_age_s=1.0)
        t = mgr.get_telemetry()
        cpu_samples.append(proc.cpu_percent(interval=None))
        rss_samples.append(proc.memory_info().rss / (1024 * 1024))
        cap_fps_samples.append(float(t.get("capture_fps", 0.0)))
        inf_fps_samples.append(float(t.get("inference_fps", 0.0)))
        lat_samples.append(float(t.get("latency_ms", 0.0)))

    mgr.stop_mode(mode)
    time.sleep(0.6)
    gc.collect()
    rss_after = proc.memory_info().rss / (1024 * 1024)

    n = max(1, len(rss_samples))
    first_third = sum(rss_samples[: max(1, n // 3)]) / max(1, n // 3)
    last_third = sum(rss_samples[-max(1, n // 3) :]) / max(1, n // 3)

    return {
        "mode": mode,
        "ok": True,
        "duration_s": seconds,
        "samples": n,
        "rss_before_mb": round(rss_before, 1),
        "rss_avg_mb": round(sum(rss_samples) / n, 1),
        "rss_peak_mb": round(max(rss_samples), 1),
        "rss_after_stop_mb": round(rss_after, 1),
        "rss_drift_mb": round(last_third - first_third, 2),
        "cpu_avg_pct_single_core": round(sum(cpu_samples) / n, 1),
        "cpu_avg_pct_total_8t": round((sum(cpu_samples) / n) / max(1, os.cpu_count() or 8), 1),
        "capture_fps_avg": round(sum(cap_fps_samples) / n, 1),
        "inference_fps_avg": round(sum(inf_fps_samples) / n, 1),
        "latency_ms_avg": round(sum(lat_samples) / n, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="ULTRON Independent Camera Modes Soak & Leak Benchmark")
    parser.add_argument("--seconds", type=int, default=600, help="Soak duration per mode in seconds (default: 600 = 10 min)")
    parser.add_argument("--modes", nargs="+", default=["hand", "face", "eye"], choices=["hand", "face", "eye"])
    args = parser.parse_args()

    results = []
    for m in args.modes:
        print(f"[Soak] Running {m.upper()} mode for {args.seconds}s...", flush=True)
        r = run_mode_soak(m, args.seconds)
        results.append(r)
        print(json.dumps(r, indent=2), flush=True)

    out_path = ROOT / "memory" / "camera_soak_report.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"[Soak] Saved report -> {out_path}")


if __name__ == "__main__":
    main()
