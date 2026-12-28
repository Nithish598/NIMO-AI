"""
core/paint_task_controller.py — Single-Task Paint Drawing Lifecycle & Cross-Process Priority Emergency Stop.

Enforces:
  1. ONE REQUEST = ONE DRAWING TASK:
     IDLE -> UNDERSTANDING -> PLANNING -> DRAWING -> FINAL_CHECK -> COMPLETED | CANCELLED | FAILED -> IDLE
     Every user drawing request creates one unique `paint-<hex8>` task ID.
  2. NO INFINITE ERASE-AND-REDRAW LOOP:
     - Single-flight draw mutex + cross-process active state (`memory/paint_active_task.json`).
     - Bounded additive-only correction budget (`MAX_CORRECTIONS_PER_TASK = 1`, NEVER auto-erase/redraw).
     - Completion & cancellation guards block duplicate retries while immediately allowing new explicit requests.
  3. CROSS-PROCESS HIGH-PRIORITY EMERGENCY STOP:
     - Atomic signal file (`memory/paint_stop.signal`) + in-process Event + EmergencyStopController
       + immediate Win32 `release_all_inputs()`. Preserves the canvas untouched on Stop.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

_ROOT = Path(__file__).resolve().parent.parent
_MEM_DIR = _ROOT / "memory"
_STOP_SIGNAL_PATH = _MEM_DIR / "paint_stop.signal"
_ACTIVE_STATE_PATH = _MEM_DIR / "paint_active_task.json"

MAX_CORRECTIONS_PER_TASK = 1


class PaintTaskState(str, Enum):
    IDLE = "IDLE"
    UNDERSTANDING = "UNDERSTANDING"
    PLANNING = "PLANNING"
    DRAWING = "DRAWING"
    FINAL_CHECK = "FINAL_CHECK"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class PaintVerificationStatus(str, Enum):
    COMPLETED_AND_VERIFIED = "COMPLETED_AND_VERIFIED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    UNVERIFIED = "UNVERIFIED"


_STOP_COMMAND_RE = re.compile(
    r"^(?:please\s+|hey\s+|ultron\s+|boss\s+)*"
    r"(?:"
    r"stop(?:\s+(?:it|now|drawing|painting|paint|this|that|everything|immediately|right\s+now))?"
    r"|cancel(?:\s+(?:drawing|painting|paint|current\s+task|task|this|it))?"
    r"|enough(?:\s+(?:drawing|stop))?"
    r"|halt(?:\s+(?:drawing|now|task))?"
    r"|abort(?:\s+(?:current\s+task|drawing|task|now))?"
    r"|don'?t\s+draw(?:\s+anymore)?"
    r"|நிறுத்து(?:ங்கள்|ங்க)?"
    r"|போதும்"
    r"|வரைவதை\s*நிறுத்து"
    r")\s*[.!?]*$",
    re.IGNORECASE,
)


def is_stop_command_text(text: str) -> bool:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s or len(s) > 48:
        return False
    return bool(_STOP_COMMAND_RE.match(s))


def normalize_subject_key(subject: str) -> str:
    s = re.sub(r"[^a-z0-9\u0B80-\u0BFF\s]", " ", (subject or "").strip().lower())
    s = re.sub(r"\b(?:draw|paint|sketch|a|an|the|in|ms|microsoft|please|me)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


@dataclass
class PaintTaskRecord:
    task_id: str
    subject: str
    subject_key: str
    request_id: str = ""
    state: PaintTaskState = PaintTaskState.UNDERSTANDING
    phase_detail: str = "understanding"
    started_mono: float = field(default_factory=time.monotonic)
    started_wall: float = field(default_factory=time.time)
    finished_mono: Optional[float] = None
    elapsed_ms: float = 0.0
    corrections_used: int = 0
    cancelled: bool = False
    cancel_reason: str = ""
    canvas_preserved: bool = True
    verification_status: PaintVerificationStatus = PaintVerificationStatus.UNVERIFIED
    strokes_drawn: int = 0
    fills_applied: int = 0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "subject": self.subject,
            "subject_key": self.subject_key,
            "request_id": self.request_id,
            "state": self.state.value,
            "phase_detail": self.phase_detail,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "corrections_used": self.corrections_used,
            "max_corrections": MAX_CORRECTIONS_PER_TASK,
            "cancelled": self.cancelled,
            "cancel_reason": self.cancel_reason,
            "canvas_preserved": self.canvas_preserved,
            "verification_status": self.verification_status.value,
            "strokes_drawn": self.strokes_drawn,
            "fills_applied": self.fills_applied,
            "note": self.note[:240],
        }


_LOCAL_STOP_LOCK = threading.Lock()
_LOCAL_STOP_EVENT = threading.Event()
_LOCAL_STOP_REASON: str = ""
_LOCAL_STOP_WALL_TS: float = 0.0
_STOP_FILE_CACHE_MTIME: float = -1.0
_STOP_FILE_CACHE_DATA: dict[str, Any] = {}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception:
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def _read_stop_signal_fast() -> dict[str, Any]:
    global _STOP_FILE_CACHE_MTIME, _STOP_FILE_CACHE_DATA
    try:
        st = _STOP_SIGNAL_PATH.stat()
        mtime = float(st.st_mtime)
        if mtime != _STOP_FILE_CACHE_MTIME:
            raw = _STOP_SIGNAL_PATH.read_text(encoding="utf-8")
            data = json.loads(raw) if raw.strip() else {}
            if isinstance(data, dict):
                _STOP_FILE_CACHE_DATA = data
                _STOP_FILE_CACHE_MTIME = mtime
        return _STOP_FILE_CACHE_DATA
    except FileNotFoundError:
        _STOP_FILE_CACHE_MTIME = -1.0
        _STOP_FILE_CACHE_DATA = {}
        return {}
    except Exception:
        return _STOP_FILE_CACHE_DATA


def _read_active_state_file() -> dict[str, Any]:
    try:
        if not _ACTIVE_STATE_PATH.exists():
            return {}
        data = json.loads(_ACTIVE_STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_active_state_file(data: dict[str, Any]) -> None:
    _atomic_write_json(_ACTIVE_STATE_PATH, data)


def trigger_paint_emergency_stop(
    reason: str = "User requested emergency stop",
    *,
    release_inputs: bool = True,
) -> dict[str, Any]:
    global _LOCAL_STOP_REASON, _LOCAL_STOP_WALL_TS
    now_w = time.time()
    with _LOCAL_STOP_LOCK:
        _LOCAL_STOP_REASON = reason
        _LOCAL_STOP_WALL_TS = now_w
        _LOCAL_STOP_EVENT.set()

    _atomic_write_json(_STOP_SIGNAL_PATH, {"stopped": True, "ts": now_w, "reason": reason, "pid": os.getpid()})

    try:
        from core.safety_gate import get_emergency_stop
        get_emergency_stop().trigger_stop(reason)
    except Exception:
        pass

    released: dict[str, Any] = {}
    if release_inputs:
        try:
            from core.input_control_agent import get_input_control_agent
            released = get_input_control_agent().release_all_inputs()
        except Exception:
            try:
                from core.autonomous_computer_use import Win32InputExecutor
                Win32InputExecutor().release_all_inputs()
                released = {"ok": True, "via": "win32_executor"}
            except Exception:
                pass

    return {"ok": True, "stopped": True, "reason": reason, "ts": now_w, "canvas_preserved": True, "released_inputs": released}


def clear_paint_stop_for_explicit_task(task_id: str = "") -> None:
    global _LOCAL_STOP_REASON, _LOCAL_STOP_WALL_TS
    now_w = time.time()
    with _LOCAL_STOP_LOCK:
        _LOCAL_STOP_EVENT.clear()
        _LOCAL_STOP_REASON = ""
        _LOCAL_STOP_WALL_TS = 0.0
    _atomic_write_json(_STOP_SIGNAL_PATH, {"stopped": False, "ts": now_w, "cleared_by_task": task_id, "pid": os.getpid()})
    try:
        from core.safety_gate import get_emergency_stop
        get_emergency_stop().clear_stop()
    except Exception:
        pass


def is_paint_stop_requested(task_started_wall_ts: float = 0.0) -> tuple[bool, str]:
    if _LOCAL_STOP_EVENT.is_set():
        with _LOCAL_STOP_LOCK:
            return True, _LOCAL_STOP_REASON or "Emergency stop triggered"
    sig = _read_stop_signal_fast()
    if sig.get("stopped"):
        sig_ts = float(sig.get("ts") or 0.0)
        if task_started_wall_ts <= 0.0 or sig_ts >= (task_started_wall_ts - 0.15):
            return True, str(sig.get("reason") or "Emergency stop signal active")
    try:
        from core.safety_gate import get_emergency_stop
        estop = get_emergency_stop()
        if estop.is_stopped():
            return True, estop.stop_reason or "Emergency stop active"
    except Exception:
        pass
    return False, ""


def is_paint_task_currently_active() -> bool:
    st = _read_active_state_file()
    state = str(st.get("state") or "IDLE")
    if state in ("UNDERSTANDING", "PLANNING", "DRAWING", "FINAL_CHECK"):
        updated = float(st.get("updated_ts") or 0.0)
        if (time.time() - updated) < 120.0:
            return True
    return False


def get_paint_controller_status() -> dict[str, Any]:
    st = _read_active_state_file()
    stopped, reason = is_paint_stop_requested()
    return {
        "active": is_paint_task_currently_active(),
        "state": str(st.get("state") or "IDLE"),
        "task_id": str(st.get("task_id") or ""),
        "subject": str(st.get("subject") or ""),
        "phase_detail": str(st.get("phase_detail") or ""),
        "last_status": str(st.get("verification_status") or ""),
        "stopped": stopped,
        "stop_reason": reason,
    }


class PaintTaskController:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._draw_mutex = threading.Lock()
        self._state: PaintTaskState = PaintTaskState.IDLE
        self._current: Optional[PaintTaskRecord] = None
        self._history: list[PaintTaskRecord] = []
        self._last_completed_key: str = ""
        self._last_completed_mono: float = 0.0
        self._last_completed_request_id: str = ""
        self._last_completed_task_id: str = ""
        self._last_cancelled_mono: float = 0.0

    @property
    def current_state(self) -> PaintTaskState:
        with self._lock:
            return self._state

    @property
    def state(self) -> PaintTaskState:
        return self.current_state

    def is_active(self) -> bool:
        with self._lock:
            if self._state in (
                PaintTaskState.UNDERSTANDING,
                PaintTaskState.PLANNING,
                PaintTaskState.DRAWING,
                PaintTaskState.FINAL_CHECK,
            ):
                return True
        return is_paint_task_currently_active()

    @property
    def current_task(self) -> Optional[PaintTaskRecord]:
        with self._lock:
            return self._current

    def was_recently_completed_or_cancelled(self, window_s: float = 25.0) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._state in (PaintTaskState.UNDERSTANDING, PaintTaskState.PLANNING, PaintTaskState.DRAWING, PaintTaskState.FINAL_CHECK):
                return True
            if self._last_completed_mono > 0.0 and (now - self._last_completed_mono) <= window_s:
                return True
            if self._last_cancelled_mono > 0.0 and (now - self._last_cancelled_mono) <= window_s:
                return True
        st = _read_active_state_file()
        updated = float(st.get("updated_ts") or 0.0)
        if st.get("state") in ("UNDERSTANDING", "PLANNING", "DRAWING", "FINAL_CHECK") and (time.time() - updated) < 120.0:
            return True
        if st.get("state") in ("COMPLETED", "CANCELLED") and (time.time() - updated) <= window_s:
            return True
        return False

    def try_begin_task(
        self,
        subject: str,
        *,
        request_id: str = "",
        explicit_new_request: bool = False,
        dedupe_window_s: float = 20.0,
    ) -> tuple[Optional[PaintTaskRecord], Optional[dict[str, Any]]]:
        raw = (subject or "").strip()
        skey = normalize_subject_key(raw)

        if not self._draw_mutex.acquire(blocking=False):
            active_id = self._current.task_id if self._current else "active"
            active_sub = self._current.subject if self._current else raw
            return None, {
                "ok": False,
                "already_in_progress": True,
                "do_not_retry": True,
                "task_id": active_id,
                "state": self.current_state.value,
                "verification_status": PaintVerificationStatus.UNVERIFIED.value,
                "note": f"Drawing task {active_id} ('{active_sub}') is already running. Wait for it to finish or say 'Stop'.",
            }

        try:
            now_m = time.monotonic()
            with self._lock:
                if request_id and request_id == self._last_completed_request_id:
                    self._draw_mutex.release()
                    return None, {
                        "ok": True,
                        "verified": True,
                        "deduped": True,
                        "do_not_retry": True,
                        "task_id": self._last_completed_task_id,
                        "state": PaintTaskState.COMPLETED.value,
                        "verification_status": PaintVerificationStatus.COMPLETED_AND_VERIFIED.value,
                        "note": f"Drawing request '{raw}' (task {self._last_completed_task_id}) already completed. Do NOT redraw.",
                    }

                if (
                    not explicit_new_request
                    and skey
                    and skey == self._last_completed_key
                    and self._last_completed_mono > 0.0
                    and (now_m - self._last_completed_mono) <= dedupe_window_s
                ):
                    self._draw_mutex.release()
                    return None, {
                        "ok": True,
                        "verified": True,
                        "deduped": True,
                        "do_not_retry": True,
                        "task_id": self._last_completed_task_id,
                        "state": PaintTaskState.COMPLETED.value,
                        "verification_status": PaintVerificationStatus.COMPLETED_AND_VERIFIED.value,
                        "note": f"Already completed drawing '{raw}' (task {self._last_completed_task_id}) just now. Do NOT redraw unless explicitly requested.",
                    }

                if (
                    not explicit_new_request
                    and self._last_cancelled_mono > 0.0
                    and (now_m - self._last_cancelled_mono) <= 15.0
                ):
                    self._draw_mutex.release()
                    return None, {
                        "ok": False,
                        "cancelled": True,
                        "do_not_retry": True,
                        "state": PaintTaskState.CANCELLED.value,
                        "verification_status": PaintVerificationStatus.CANCELLED.value,
                        "canvas_preserved": True,
                        "note": "Drawing was stopped by user. Waiting for a new explicit drawing request.",
                    }

                tid = f"paint-{uuid.uuid4().hex[:8]}"
                clear_paint_stop_for_explicit_task(tid)
                rec = PaintTaskRecord(
                    task_id=tid,
                    subject=raw,
                    subject_key=skey,
                    request_id=request_id or tid,
                    state=PaintTaskState.UNDERSTANDING,
                    phase_detail="understanding",
                )
                self._current = rec
                self._state = PaintTaskState.UNDERSTANDING
                self._persist_state(rec)
                return rec, None
        except Exception:
            if self._draw_mutex.locked():
                self._draw_mutex.release()
            raise

    def transition(self, rec: PaintTaskRecord, new_state: PaintTaskState, phase_detail: str = "") -> None:
        with self._lock:
            rec.state = new_state
            if phase_detail:
                rec.phase_detail = phase_detail
            self._state = new_state
            self._persist_state(rec)

    def check_cancelled(self, rec: PaintTaskRecord) -> bool:
        stopped, reason = is_paint_stop_requested(rec.started_wall)
        if stopped:
            rec.cancelled = True
            rec.cancel_reason = reason or "Emergency stop triggered"
            return True
        return False

    def can_apply_correction(self, rec: PaintTaskRecord) -> bool:
        if self.check_cancelled(rec):
            return False
        return rec.corrections_used < MAX_CORRECTIONS_PER_TASK

    def note_correction_used(self, rec: PaintTaskRecord) -> None:
        rec.corrections_used += 1

    def finish_task(
        self,
        rec: PaintTaskRecord,
        *,
        final_state: PaintTaskState,
        verification_status: PaintVerificationStatus,
        strokes_drawn: int = 0,
        fills_applied: int = 0,
        note: str = "",
    ) -> PaintTaskRecord:
        now_m = time.monotonic()
        rec.finished_mono = now_m
        rec.elapsed_ms = (now_m - rec.started_mono) * 1000.0
        rec.state = final_state
        rec.verification_status = verification_status
        rec.strokes_drawn = int(strokes_drawn)
        rec.fills_applied = int(fills_applied)
        rec.note = note

        try:
            from core.input_control_agent import get_input_control_agent
            get_input_control_agent().release_all_inputs()
        except Exception:
            pass

        with self._lock:
            if final_state == PaintTaskState.CANCELLED:
                rec.cancelled = True
                rec.canvas_preserved = True
                self._last_cancelled_mono = now_m
                # Paint has cleanly halted and released inputs; clear global EmergencyStop
                # so subsequent non-Paint user commands (Chrome/YouTube/mouse) are NOT blocked!
                try:
                    from core.safety_gate import get_emergency_stop
                    get_emergency_stop().clear_stop()
                except Exception:
                    pass
            elif final_state == PaintTaskState.COMPLETED:
                self._last_completed_key = rec.subject_key
                self._last_completed_mono = now_m
                self._last_completed_request_id = rec.request_id
                self._last_completed_task_id = rec.task_id

            self._persist_state(rec)
            self._history.append(rec)
            if len(self._history) > 50:
                del self._history[:-50]
            if self._current and self._current.task_id == rec.task_id:
                self._current = None
            self._state = PaintTaskState.IDLE

        if self._draw_mutex.locked():
            try:
                self._draw_mutex.release()
            except RuntimeError:
                pass
        return rec

    def _persist_state(self, rec: PaintTaskRecord) -> None:
        _write_active_state_file({
            "task_id": rec.task_id,
            "subject": rec.subject,
            "subject_key": rec.subject_key,
            "state": rec.state.value,
            "phase_detail": rec.phase_detail,
            "verification_status": rec.verification_status.value,
            "cancelled": rec.cancelled,
            "cancel_reason": rec.cancel_reason,
            "updated_ts": time.time(),
            "pid": os.getpid(),
        })


_controller_singleton: Optional[PaintTaskController] = None


def get_paint_task_controller() -> PaintTaskController:
    global _controller_singleton
    if _controller_singleton is None:
        _controller_singleton = PaintTaskController()
    return _controller_singleton


# Convenience alias used by main.py and tests
request_paint_stop = trigger_paint_emergency_stop
