"""
core/task_state_machine.py — PHASE 1D: Deterministic Task Lifecycle State Machine.

Guarantees ULTRON NEVER gets stuck in 'Executing Control', 'Thinking', or 'Processing'
after launching an app (like Notepad) or running any tool:

    IDLE -> UNDERSTANDING -> EXECUTING -> VERIFYING -> COMPLETED | FAILED | TIMED_OUT -> IDLE

Features:
  - Unique `task_id` (`task-<hex8>`) per command/tool invocation.
  - Idempotent duplicate-call guard (stops Gemini Live repeating `notepad_control(open)` 3x in 2s).
  - Hard per-tool timeout policy so no synchronous/Win32 call can hang forever.
  - Guaranteed resource release in `finish()` so the next voice command is immediately accepted.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class TaskState(str, Enum):
    IDLE = "IDLE"
    UNDERSTANDING = "UNDERSTANDING"
    OBSERVING = "OBSERVING"
    TARGET_IDENTIFICATION = "TARGET_IDENTIFICATION"
    IDENTIFYING_TARGET = "IDENTIFYING_TARGET"
    FOCUSING = "FOCUSING"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    UNVERIFIED = "UNVERIFIED"
    WAITING_FOR_CLARIFICATION = "WAITING_FOR_CLARIFICATION"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"


@dataclass
class TaskExecutionRecord:
    task_id: str
    tool_name: str
    args_summary: str
    state: TaskState = TaskState.UNDERSTANDING
    started_at: float = field(default_factory=time.perf_counter)
    finished_at: Optional[float] = None
    elapsed_ms: float = 0.0
    result_preview: str = ""
    error: str = ""
    deduped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "tool_name": self.tool_name,
            "args_summary": self.args_summary,
            "state": self.state.value,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "result_preview": self.result_preview[:160],
            "error": self.error[:160],
            "deduped": self.deduped,
        }


# Idempotent operations safe to dedupe if Gemini Live emits duplicate rapid calls within window
_IDEMPOTENT_DEDUPE_PAIRS: set[tuple[str, str]] = {
    ("notepad_control", "open"),
    ("open_app", "open"),
    ("open_app", "focus"),
    ("open_app", "close"),
    ("browser_control", "open_chatgpt"),
}

# Safe execution timeouts per tool class (prevents infinite hanging futures!)
_TOOL_TIMEOUTS_S: dict[str, float] = {
    "notepad_control": 18.0,
    "universal_text_control": 25.0,
    "computer_settings": 18.0,
    "computer_control": 20.0,
    "autonomous_computer_use": 22.0,
    "open_app": 22.0,
    "browser_control": 25.0,
    "file_controller": 20.0,
    "send_message": 35.0,
    "mcp_paint_draw": 95.0,
    "mcp_srv_ultron_dev_apps": 95.0,
    "mcp_srv_ultron_windows_system": 35.0,
    "mcp_srv_ultron_desktop": 25.0,
    "mcp_srv_ultron_workspace": 45.0,
    "mcp_srv_ultron_comms_research": 35.0,
    "autonomous_task": 90.0,
    "autonomous_browser": 75.0,
}


def get_tool_timeout(tool_name: str) -> float:
    return float(_TOOL_TIMEOUTS_S.get((tool_name or "").strip().lower(), 35.0))


class TaskStateMachine:
    """Thread-safe lifecycle tracker ensuring every task completes and releases cleanly."""

    def __init__(self, dedupe_window_s: float = 2.4) -> None:
        self._lock = threading.RLock()
        self._state: TaskState = TaskState.IDLE
        self._active: Optional[TaskExecutionRecord] = None
        self._history: list[TaskExecutionRecord] = []
        self._dedupe_window_s = float(dedupe_window_s)
        self._recent_idempotent: dict[str, tuple[float, str]] = {}
        self._in_flight_paint: bool = False
        self._last_paint_ts: float = 0.0
        self._last_paint_subject: str = ""
        self._last_paint_request_id: str = ""

    @staticmethod
    def _is_paint_draw_call(tool_name: str, args: dict[str, Any]) -> bool:
        tl = (tool_name or "").strip().lower()
        a = args or {}
        if tl == "mcp_paint_draw":
            return str(a.get("action") or "draw").strip().lower() in ("draw", "erase_and_draw")
        if tl == "mcp_srv_ultron_dev_apps" and str(a.get("tool") or "").strip().lower() == "paint_draw":
            return str(a.get("action") or "draw").strip().lower() in ("draw", "erase_and_draw")
        return False

    @staticmethod
    def _paint_subject_key(args: dict[str, Any]) -> str:
        import re as _re
        a = args or {}
        s = str(
            a.get("subject")
            or a.get("goal")
            or a.get("query")
            or a.get("target")
            or a.get("text")
            or ""
        ).strip().lower()
        if not s and isinstance(a.get("args_json"), str):
            try:
                jd = json.loads(a["args_json"])
                s = str(jd.get("subject") or jd.get("goal") or jd.get("query") or "").strip().lower()
            except Exception:
                pass
        s = _re.sub(r"^(?:draw|paint|sketch)\s+(?:a\s+|an\s+|the\s+)?", "", s).strip()
        return " ".join(s.split())

    def is_paint_active_or_recent(self, window_s: float = 30.0) -> bool:
        with self._lock:
            if self._in_flight_paint:
                return True
            return self._last_paint_ts > 0.0 and (time.monotonic() - self._last_paint_ts) <= float(window_s)

    @property
    def current_state(self) -> TaskState:
        with self._lock:
            return self._state

    @property
    def active_task(self) -> Optional[TaskExecutionRecord]:
        with self._lock:
            return self._active

    def _signature(self, tool_name: str, args: dict[str, Any]) -> str:
        try:
            canon = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            canon = str(args)
        return f"{tool_name.strip().lower()}::{canon}"

    def check_duplicate(self, tool_name: str, args: dict[str, Any]) -> Optional[str]:
        now = time.monotonic()
        if self._is_paint_draw_call(tool_name, args):
            subj = self._paint_subject_key(args)
            req_id = str((args or {}).get("request_id") or "")
            explicit_new = bool((args or {}).get("explicit_new_request", False))
            with self._lock:
                if self._in_flight_paint:
                    return f"[DRAWING_IN_PROGRESS — DO NOT CALL paint_draw AGAIN] Already drawing '{subj or self._last_paint_subject}'."
                if req_id and req_id == self._last_paint_request_id:
                    return f"[DRAWING_COMPLETED — DO NOT CALL paint_draw AGAIN] Already completed '{self._last_paint_subject}'."
                # Only dedupe identical non-empty subject repeats within 6s (NEVER block a different subject or failed empty subject!)
                if (
                    not explicit_new
                    and subj
                    and self._last_paint_subject
                    and subj == self._last_paint_subject
                    and self._last_paint_ts > 0.0
                    and (now - self._last_paint_ts) <= 6.0
                ):
                    return f"[DRAWING_COMPLETED — DO NOT CALL paint_draw AGAIN] Already finished '{self._last_paint_subject}' just now."
            return None

        act = str((args or {}).get("action") or "").strip().lower()
        if (tool_name.strip().lower(), act) not in _IDEMPOTENT_DEDUPE_PAIRS:
            return None
        sig = self._signature(tool_name, args)
        with self._lock:
            hit = self._recent_idempotent.get(sig)
            if hit and (now - hit[0]) <= self._dedupe_window_s:
                return hit[1]
        return None

    def begin(self, tool_name: str, args: dict[str, Any]) -> TaskExecutionRecord:
        tid = f"task-{uuid.uuid4().hex[:8]}"
        rec = TaskExecutionRecord(
            task_id=tid,
            tool_name=tool_name,
            args_summary=str(args)[:140],
            state=TaskState.UNDERSTANDING,
        )
        with self._lock:
            self._active = rec
            self._state = TaskState.UNDERSTANDING
            if self._is_paint_draw_call(tool_name, args):
                self._in_flight_paint = True
                self._last_paint_subject = self._paint_subject_key(args)
        return rec

    def transition(self, task_id: str, new_state: TaskState) -> None:
        with self._lock:
            if self._active and self._active.task_id == task_id:
                self._active.state = new_state
            self._state = new_state

    def finish(
        self,
        rec: TaskExecutionRecord,
        *,
        ok: bool,
        timed_out: bool = False,
        result_text: str = "",
        error: str = "",
        args: Optional[dict[str, Any]] = None,
    ) -> TaskExecutionRecord:
        now_p = time.perf_counter()
        rec.finished_at = now_p
        rec.elapsed_ms = (now_p - rec.started_at) * 1000.0
        rec.result_preview = str(result_text or "")[:200]
        rec.error = str(error or "")[:200]
        rec.state = TaskState.TIMED_OUT if timed_out else (TaskState.COMPLETED if ok else TaskState.FAILED)

        with self._lock:
            if args is not None and self._is_paint_draw_call(rec.tool_name, args):
                self._in_flight_paint = False
                # Only record completion timestamp/request_id when drawing actually SUCCEEDED!
                if ok and self._last_paint_subject:
                    self._last_paint_ts = time.monotonic()
                    rid = str(args.get("request_id") or "")
                    if rid:
                        self._last_paint_request_id = rid
                elif not ok:
                    self._last_paint_subject = ""
            if ok and args is not None:
                act = str(args.get("action") or "").strip().lower()
                if (rec.tool_name.strip().lower(), act) in _IDEMPOTENT_DEDUPE_PAIRS:
                    self._recent_idempotent[self._signature(rec.tool_name, args)] = (time.monotonic(), str(result_text or "Done."))
            self._history.append(rec)
            if len(self._history) > 80:
                del self._history[:-80]
            if self._active and self._active.task_id == rec.task_id:
                self._active = None
            # Always return controller to IDLE after terminal state so next command runs immediately!
            self._state = TaskState.IDLE
        return rec

    def cancel_active_task(self, reason: str = "Cancelled by user") -> dict[str, Any]:
        """Phase 12 Immediate Interrupt Path:
        Marks active task CANCELLED, triggers EmergencyStop, releases ALL held mouse/keyboard inputs,
        preserves current application state, and returns control to IDLE (never auto-resumes!)."""
        tid = ""
        with self._lock:
            if self._active is not None:
                rec = self._active
                tid = rec.task_id
                rec.finished_at = time.perf_counter()
                rec.elapsed_ms = (rec.finished_at - rec.started_at) * 1000.0
                rec.state = TaskState.CANCELLED
                rec.error = reason
                self._history.append(rec)
                if len(self._history) > 80:
                    del self._history[:-80]
                self._active = None
            self._in_flight_paint = False
            self._state = TaskState.IDLE
        released = {}
        try:
            from core.safety_gate import get_emergency_stop
            get_emergency_stop().trigger_stop(reason)
        except Exception:
            pass
        try:
            from core.input_control_agent import get_input_control_agent
            inp = get_input_control_agent()
            if tid:
                inp.cancel_task(tid)
            released = inp.release_all_inputs()
        except Exception:
            pass
        return {
            "ok": True,
            "cancelled": True,
            "task_id": tid,
            "status": TaskState.CANCELLED.value,
            "reason": reason,
            "inputs_released": bool(released.get("all_clear", True)),
        }

    def recent_history(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in self._history[-limit:]]


_global_tsm: Optional[TaskStateMachine] = None


def get_task_state_machine() -> TaskStateMachine:
    global _global_tsm
    if _global_tsm is None:
        _global_tsm = TaskStateMachine()
    return _global_tsm
