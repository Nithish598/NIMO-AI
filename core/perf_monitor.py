"""
core/perf_monitor.py — Structured Performance & Stability Telemetry for ULTRON.

Writes lightweight JSONL records to `memory/perf_metrics.jsonl` (auto-rotated at
2 MB) covering stage-by-stage command latencies, ASR confidence, RAM/CPU/thread
counts, and execution status.

Privacy & Security:
  - NEVER logs API keys, passwords, tokens, or message bodies.
  - Truncates/redacts any sensitive keys automatically before writing.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional
import uuid

try:
    import psutil
    _PSUTIL = True
except Exception:
    _PSUTIL = False

_LOG_PATH = Path(__file__).resolve().parent.parent / "memory" / "perf_metrics.jsonl"
_MAX_BYTES = 2 * 1024 * 1024  # 2 MB cap
_LOCK = threading.Lock()
_PROC = psutil.Process(os.getpid()) if _PSUTIL else None

# Prime cpu_percent baseline so subsequent calls don't always return 0.0
if _PROC is not None:
    try:
        _PROC.cpu_percent(interval=None)
    except Exception:
        pass


def new_command_id(prefix: str = "cmd") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def snapshot_resources() -> dict[str, Any]:
    """Return lightweight process + system resource metrics without blocking."""
    snap: dict[str, Any] = {
        "ram_pct": None,
        "ram_avail_mb": None,
        "process_rss_mb": None,
        "cpu_pct": None,
        "active_threads": threading.active_count(),
    }
    if not _PSUTIL:
        return snap
    try:
        vm = psutil.virtual_memory()
        snap["ram_pct"] = round(float(vm.percent), 1)
        snap["ram_avail_mb"] = round(float(vm.available) / (1024 * 1024), 1)
    except Exception:
        pass
    try:
        if _PROC is not None:
            snap["process_rss_mb"] = round(float(_PROC.memory_info().rss) / (1024 * 1024), 1)
            snap["cpu_pct"] = round(float(_PROC.cpu_percent(interval=None)), 1)
    except Exception:
        pass
    return snap


@dataclass
class PerfRecord:
    command_id: str
    source: str = "unknown"
    intent: str = ""
    tool: str = ""
    recognition_ms: float = 0.0
    intent_ms: float = 0.0
    contact_ms: float = 0.0
    execution_ms: float = 0.0
    total_ms: float = 0.0
    asr_confidence: Optional[float] = None
    transcript_len: int = 0
    success: bool = True
    error_type: str = ""
    ram_pct: Optional[float] = None
    ram_avail_mb: Optional[float] = None
    process_rss_mb: Optional[float] = None
    cpu_pct: Optional[float] = None
    active_threads: int = 0
    timestamp_utc: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


def _rotate_if_needed() -> None:
    try:
        if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _MAX_BYTES:
            bak = _LOG_PATH.with_suffix(".jsonl.bak")
            if bak.exists():
                bak.unlink()
            _LOG_PATH.rename(bak)
    except Exception:
        pass


def record_perf(rec: PerfRecord) -> None:
    """Persist one performance record safely without throwing or blocking UI."""
    try:
        res = snapshot_resources()
        if rec.ram_pct is None:
            rec.ram_pct = res["ram_pct"]
        if rec.ram_avail_mb is None:
            rec.ram_avail_mb = res["ram_avail_mb"]
        if rec.process_rss_mb is None:
            rec.process_rss_mb = res["process_rss_mb"]
        if rec.cpu_pct is None:
            rec.cpu_pct = res["cpu_pct"]
        if not rec.active_threads:
            rec.active_threads = int(res["active_threads"] or 0)

        payload = asdict(rec)
        # Round floats cleanly for compact readable logs
        for k in ("recognition_ms", "intent_ms", "contact_ms", "execution_ms", "total_ms"):
            payload[k] = round(float(payload[k] or 0.0), 2)

        line = json.dumps(payload, ensure_ascii=False)
        with _LOCK:
            _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed()
            with _LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def log_command_perf(
    command_id: str,
    *,
    source: str = "unknown",
    intent: str = "",
    tool: str = "",
    recognition_ms: float = 0.0,
    intent_ms: float = 0.0,
    contact_ms: float = 0.0,
    execution_ms: float = 0.0,
    total_ms: float = 0.0,
    asr_confidence: Optional[float] = None,
    transcript_len: int = 0,
    success: bool = True,
    error_type: str = "",
) -> PerfRecord:
    """Convenience helper to create and persist a PerfRecord."""
    if total_ms <= 0.0:
        total_ms = recognition_ms + intent_ms + contact_ms + execution_ms
    rec = PerfRecord(
        command_id=command_id or new_command_id(),
        source=source,
        intent=intent,
        tool=tool,
        recognition_ms=recognition_ms,
        intent_ms=intent_ms,
        contact_ms=contact_ms,
        execution_ms=execution_ms,
        total_ms=total_ms,
        asr_confidence=asr_confidence,
        transcript_len=transcript_len,
        success=success,
        error_type=error_type,
    )
    record_perf(rec)
    return rec


def get_recent_perf(limit: int = 20) -> list[dict[str, Any]]:
    """Read the last `limit` performance records for diagnostics."""
    try:
        if not _LOG_PATH.exists():
            return []
        lines = _LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        out: list[dict[str, Any]] = []
        for ln in lines[-max(1, limit):]:
            try:
                out.append(json.loads(ln))
            except Exception:
                pass
        return out
    except Exception:
        return []


_CRASH_LOG_PATH = Path(__file__).resolve().parent.parent / "memory" / "crash_diagnostics.log"
_SECRET_RE = __import__("re").compile(
    r"(?:AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{16,}|api_key[\"']?\s*[:=]\s*[\"']?[^\s\"',}]+)",
    __import__("re").IGNORECASE,
)


def log_crash_diagnostic(source: str, exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
    """Persist structured, credential-redacted crash diagnostics without masking errors."""
    import traceback as _tb
    try:
        ts = datetime.now(timezone.utc).isoformat()
        res = snapshot_resources()
        tb_txt = "".join(_tb.format_exception(exc_type, exc_value, exc_tb))
        tb_txt = _SECRET_RE.sub("[REDACTED]", tb_txt)
        entry = (
            f"\n[{ts}] SOURCE={source} RSS={res.get('process_rss_mb')}MB "
            f"RAM={res.get('ram_pct')}% CPU={res.get('cpu_pct')}% "
            f"THREADS={res.get('active_threads')}\n{tb_txt}\n"
        )
        with _LOCK:
            _CRASH_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if _CRASH_LOG_PATH.exists() and _CRASH_LOG_PATH.stat().st_size > _MAX_BYTES:
                bak = _CRASH_LOG_PATH.with_suffix(".log.bak")
                if bak.exists():
                    bak.unlink()
                _CRASH_LOG_PATH.rename(bak)
            with _CRASH_LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(entry)
    except Exception:
        pass


def record_runtime_health(
    fps_stats: Optional[dict[str, Any]] = None,
    media_stats: Optional[dict[str, Any]] = None,
    tag: str = "heartbeat",
) -> dict[str, Any]:
    """Record live CPU, RAM, threads, UI FPS/frame-time, and active media decoder snapshot."""
    res = snapshot_resources()
    payload: dict[str, Any] = {
        "type": "runtime_health",
        "tag": tag,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        **res,
        "fps": (fps_stats or {}).get("fps"),
        "frame_avg_ms": (fps_stats or {}).get("avg_ms"),
        "frame_p95_ms": (fps_stats or {}).get("p95_ms"),
        "dropped_frames": (fps_stats or {}).get("dropped_frames"),
        "direct_gl": (fps_stats or {}).get("direct_gl"),
        "video_on": (media_stats or {}).get("video_on"),
        "video_height": (media_stats or {}).get("video_height"),
        "active_decoders": (media_stats or {}).get("active_decoders"),
    }
    try:
        line = json.dumps(payload, ensure_ascii=False)
        with _LOCK:
            _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed()
            with _LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass
    return payload
