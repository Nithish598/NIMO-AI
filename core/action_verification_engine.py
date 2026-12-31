# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/action_verification_engine.py — PRIORITY 3: Independent Action Verification Engine.

Completely independent of the language model's assumption that an action succeeded.
Determines whether every requested operation ACTUALLY happened using the 7-tier
evidence hierarchy:
  1. Authoritative application API response
  2. Verified MCP operation result
  3. Actual file or system state
  4. Windows UI Automation state
  5. Browser DOM state
  6. Fresh screenshot
  7. OCR & visual comparison

Strict 6-value outcome classification:
  - COMPLETED_AND_VERIFIED
  - PARTIALLY_COMPLETED
  - FAILED
  - UNVERIFIED
  - WAITING_FOR_CONFIRMATION
  - CANCELLED

Includes:
  - Complete ActionRecord lifecycle (action_id, parent_task_id, pre/post state, evidence, timestamp)
  - Mandatory specialized verifiers (click, app launch, text entry, file save, code run,
    Windows settings, Paint drawing, email send, WhatsApp send, YouTube playback)
  - Contradictory-evidence detection (never blindly trusts `ok: true`)
  - Timeout & exception handling
  - Duplicate-execution prevention after uncertain/timeout outcomes
  - Honest grounded voice response formatting for Gemini Live
"""
from __future__ import annotations

import json
import os
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np

from core.screen_intelligence_agent import (
    ScreenIntelligenceAgent,
    ScreenSnapshot,
    get_screen_intelligence_agent,
)


class VerificationStatus(str, Enum):
    COMPLETED_AND_VERIFIED = "COMPLETED_AND_VERIFIED"
    COMPLETED_BUT_VERIFICATION_UNAVAILABLE = "COMPLETED_BUT_VERIFICATION_UNAVAILABLE"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    UNVERIFIED = "UNVERIFIED"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    WAITING_FOR_CLARIFICATION = "WAITING_FOR_CLARIFICATION"
    CANCELLED = "CANCELLED"

    # Backward-compatible alias for legacy callers referencing WAITING_FOR_USER_CONFIRMATION
    @classmethod
    def waiting_confirmation(cls) -> "VerificationStatus":
        return cls.WAITING_FOR_CONFIRMATION


# Backward-compatible attribute alias
VerificationStatus.WAITING_FOR_USER_CONFIRMATION = VerificationStatus.WAITING_FOR_CONFIRMATION  # type: ignore[attr-defined]


class EvidenceSource(str, Enum):
    AUTHORITATIVE_API = "authoritative_api"      # Tier 1
    MCP_RESULT = "mcp_result"                    # Tier 2
    FILE_SYSTEM_STATE = "file_system_state"      # Tier 3
    WINDOWS_UIA_STATE = "windows_uia_state"      # Tier 4
    BROWSER_DOM_STATE = "browser_dom_state"      # Tier 5
    FRESH_SCREENSHOT = "fresh_screenshot"        # Tier 6
    OCR_VISUAL_DIFF = "ocr_visual_diff"          # Tier 7


_EVIDENCE_TIER: dict[EvidenceSource, int] = {
    EvidenceSource.AUTHORITATIVE_API: 1,
    EvidenceSource.MCP_RESULT: 2,
    EvidenceSource.FILE_SYSTEM_STATE: 3,
    EvidenceSource.WINDOWS_UIA_STATE: 4,
    EvidenceSource.BROWSER_DOM_STATE: 5,
    EvidenceSource.FRESH_SCREENSHOT: 6,
    EvidenceSource.OCR_VISUAL_DIFF: 7,
}

_NON_IDEMPOTENT_OPS = frozenset({
    "send_email",
    "gmail_compose_and_send",
    "send_whatsapp",
    "send_message",
    "delete_file",
    "gmail_manage_messages",
    "submit_payment",
    "post_comment",
    "win_registry_control",
})


@dataclass
class VerificationEvidence:
    source: EvidenceSource
    supports_success: Optional[bool]  # True=supports, False=disproves, None=inconclusive
    detail: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    @property
    def tier(self) -> int:
        return _EVIDENCE_TIER.get(self.source, 7)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.value,
            "tier": self.tier,
            "supports_success": self.supports_success,
            "detail": self.detail,
            "data": self.data,
            "timestamp": self.timestamp,
        }


@dataclass
class RecoveryDecision:
    safe_to_retry: bool
    requires_verification_first: bool
    requires_user_clarification: bool
    recommended_action: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "safe_to_retry": self.safe_to_retry,
            "requires_verification_first": self.requires_verification_first,
            "requires_user_clarification": self.requires_user_clarification,
            "recommended_action": self.recommended_action,
            "reason": self.reason,
        }


@dataclass
class ActionRecord:
    """Complete Priority 3 Section A Action Lifecycle Record."""
    action_id: str
    parent_task_id: str
    intended_app: str
    intended_target: str
    requested_operation: str
    pre_action_state: dict[str, Any] = field(default_factory=dict)
    tool_invocation_result: Any = None
    post_action_state: dict[str, Any] = field(default_factory=dict)
    verification_evidence: list[VerificationEvidence] = field(default_factory=list)
    execution_timestamp: float = field(default_factory=time.time)
    execution_timestamp_iso: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    final_status: VerificationStatus = VerificationStatus.UNVERIFIED
    reason: str = ""
    contradiction_detected: bool = False
    recovery: Optional[RecoveryDecision] = None
    idempotency_key: str = ""
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.final_status in (
            VerificationStatus.COMPLETED_AND_VERIFIED,
            VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE,
        )

    def add_evidence(
        self,
        source: EvidenceSource,
        supports_success: Optional[bool],
        detail: str,
        data: Optional[dict[str, Any]] = None,
    ) -> None:
        self.verification_evidence.append(VerificationEvidence(
            source=source,
            supports_success=supports_success,
            detail=detail,
            data=data or {},
        ))

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "parent_task_id": self.parent_task_id,
            "intended_app": self.intended_app,
            "intended_target": self.intended_target,
            "requested_operation": self.requested_operation,
            "pre_action_state": self.pre_action_state,
            "tool_invocation_result": self.tool_invocation_result if isinstance(self.tool_invocation_result, (dict, list, str, int, float, bool, type(None))) else str(self.tool_invocation_result)[:600],
            "post_action_state": self.post_action_state,
            "verification_evidence": [e.to_dict() for e in sorted(self.verification_evidence, key=lambda x: x.tier)],
            "execution_timestamp": self.execution_timestamp,
            "execution_timestamp_iso": self.execution_timestamp_iso,
            "final_status": self.final_status.value,
            "ok": self.ok,
            "reason": self.reason,
            "contradiction_detected": self.contradiction_detected,
            "recovery": self.recovery.to_dict() if self.recovery else None,
            "idempotency_key": self.idempotency_key,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


# ─────────────────────────────────────────────────────────────────────────────
# Duplicate-Execution Prevention Guard (Section F)
# ─────────────────────────────────────────────────────────────────────────────

class DuplicateExecutionGuard:
    """Prevents blind retries of side-effecting operations after uncertain/timeout outcomes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # key -> {"status": VerificationStatus, "timestamp": float, "operation": str, "action_id": str}
        self._records: dict[str, dict[str, Any]] = {}

    def record_outcome(self, key: str, operation: str, status: VerificationStatus, action_id: str) -> None:
        if not key:
            return
        with self._lock:
            self._records[key] = {
                "status": status,
                "operation": operation,
                "action_id": action_id,
                "timestamp": time.time(),
            }

    def check_allowed(self, key: str, operation: str = "") -> tuple[bool, str]:
        if not key:
            return True, "No idempotency key."
        with self._lock:
            rec = self._records.get(key)
        if not rec:
            return True, "Fresh operation."
        st: VerificationStatus = rec["status"]
        if st == VerificationStatus.COMPLETED_AND_VERIFIED:
            return False, f"Blocked duplicate execution: operation '{operation or rec['operation']}' (key={key}) already COMPLETED_AND_VERIFIED in action {rec['action_id']}."
        if st == VerificationStatus.UNVERIFIED:
            return False, (
                f"Blocked duplicate execution after uncertain outcome: operation '{operation or rec['operation']}' "
                f"(key={key}) previously ended UNVERIFIED (action {rec['action_id']}). "
                f"Verify whether the original operation succeeded before retrying."
            )
        # Confirmed FAILED or CANCELLED before side-effect -> safe to retry
        return True, f"Previous attempt was {st.value}; retry permitted."

    def resolve_uncertain(self, key: str, actually_succeeded: bool) -> None:
        """Update an uncertain key once independent inspection confirms whether it happened."""
        with self._lock:
            if key in self._records:
                self._records[key]["status"] = (
                    VerificationStatus.COMPLETED_AND_VERIFIED if actually_succeeded else VerificationStatus.FAILED
                )


# ─────────────────────────────────────────────────────────────────────────────
# Action Verification Engine
# ─────────────────────────────────────────────────────────────────────────────

class ActionVerificationEngine:
    """PRIORITY 3: Independent Action Verification Engine for ULTRON."""

    def __init__(self, *, screen_agent: Optional[ScreenIntelligenceAgent] = None) -> None:
        self.screen = screen_agent or get_screen_intelligence_agent()
        self.dup_guard = DuplicateExecutionGuard()
        self._history_lock = threading.Lock()
        self._history: list[ActionRecord] = []

    def _store(self, record: ActionRecord) -> ActionRecord:
        if record.idempotency_key:
            self.dup_guard.record_outcome(
                record.idempotency_key,
                record.requested_operation,
                record.final_status,
                record.action_id,
            )
        with self._history_lock:
            self._history.append(record)
            if len(self._history) > 250:
                self._history = self._history[-250:]
        return record

    def recent_records(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._history_lock:
            return [r.to_dict() for r in self._history[-limit:]]

    def begin_action(
        self,
        *,
        requested_operation: str,
        intended_app: str = "",
        intended_target: str = "",
        parent_task_id: str = "",
        pre_action_state: Optional[dict[str, Any]] = None,
        idempotency_key: str = "",
    ) -> ActionRecord:
        return ActionRecord(
            action_id=f"act_{uuid.uuid4().hex[:12]}",
            parent_task_id=parent_task_id or f"task_{uuid.uuid4().hex[:8]}",
            intended_app=intended_app,
            intended_target=intended_target,
            requested_operation=requested_operation,
            pre_action_state=dict(pre_action_state or {}),
            idempotency_key=idempotency_key,
        )

    def plan_recovery(self, record: ActionRecord) -> RecoveryDecision:
        op_low = (record.requested_operation or "").lower()
        non_idem = any(k in op_low for k in _NON_IDEMPOTENT_OPS)
        if record.final_status in (
            VerificationStatus.COMPLETED_AND_VERIFIED,
            VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE,
        ):
            return RecoveryDecision(False, False, False, "none", "Action already completed.")
        if record.final_status == VerificationStatus.WAITING_FOR_CONFIRMATION:
            return RecoveryDecision(False, False, True, "await_user_confirmation", "Awaiting explicit user confirmation.")
        if record.final_status == VerificationStatus.CANCELLED:
            return RecoveryDecision(False, False, False, "respect_cancellation", "Action was cancelled by user or safety stop.")
        if record.contradiction_detected:
            return RecoveryDecision(
                safe_to_retry=False,
                requires_verification_first=True,
                requires_user_clarification=non_idem,
                recommended_action="inspect_authoritative_state",
                reason="Contradictory evidence detected; inspect actual application/file/system state before any retry.",
            )
        if record.final_status == VerificationStatus.UNVERIFIED:
            return RecoveryDecision(
                safe_to_retry=not non_idem,
                requires_verification_first=True,
                requires_user_clarification=non_idem,
                recommended_action="verify_before_retry" if non_idem else "reinspect_and_retry",
                reason=(
                    "Uncertain/timeout outcome on side-effecting operation; check authoritative state before retrying to prevent duplicate action."
                    if non_idem
                    else "Outcome unverified; inspect fresh screen/system state."
                ),
            )
        if record.final_status == VerificationStatus.PARTIALLY_COMPLETED:
            return RecoveryDecision(
                safe_to_retry=False,
                requires_verification_first=True,
                requires_user_clarification=False,
                recommended_action="complete_remaining_steps_only",
                reason="Some steps succeeded; only execute the unfinished steps after checking current state.",
            )
        # FAILED
        return RecoveryDecision(
            safe_to_retry=not non_idem,
            requires_verification_first=True,
            requires_user_clarification=False,
            recommended_action="reinspect_and_recover",
            reason=f"Action failed ({record.reason}); reinspect current state and choose a safe alternative.",
        )

    # ── Core Evidence Fusion & Classification (Section D) ────────────────────

    def _parse_tool_signal(self, raw_result: Any) -> tuple[Optional[bool], Optional[VerificationStatus], str, Optional[dict[str, Any]]]:
        """Parse raw tool output into (signal_bool_or_none, explicit_status_override, detail, parsed_dict)."""
        if raw_result is None:
            return None, VerificationStatus.UNVERIFIED, "Tool returned None (missing result).", None

        parsed: Optional[dict[str, Any]] = None
        if isinstance(raw_result, dict):
            parsed = raw_result
        elif isinstance(raw_result, str):
            s = raw_result.strip()
            if not s:
                return None, VerificationStatus.UNVERIFIED, "Tool returned empty response.", None
            if s.startswith("{") and s.endswith("}"):
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        parsed = obj
                except json.JSONDecodeError:
                    pass
            if parsed is None:
                low = s.lower()
                if any(k in low for k in ("confirmation_pending", "confirm on screen", "waiting for confirmation", "waiting_for_confirmation")):
                    return False, VerificationStatus.WAITING_FOR_CONFIRMATION, s[:240], None
                if any(k in low for k in ("[stopped]", "cancelled", "canceled by user", "aborted by user")):
                    return False, VerificationStatus.CANCELLED, s[:240], None
                if "partially completed" in low or "partial completion" in low:
                    return None, VerificationStatus.PARTIALLY_COMPLETED, s[:240], None
                if any(k in low for k in ("waiting_for_clarification", "clarification_needed", "which one would you like", "multiple matching")):
                    return False, VerificationStatus.WAITING_FOR_CLARIFICATION, s[:240], None
                if s.startswith(("Tool '", "ERROR:", "Failed", "Could not", "The message was NOT sent", "The message to ", "Unknown ", "Permission denied", "Access denied", "Refused ", "Did NOT ", "Browser error", "Click error", "No active tab", "Not found")):
                    if "was not sent" in low or not s.startswith("The message to "):
                        return False, VerificationStatus.FAILED, s[:240], None
                if any(bad in low for bad in ("could not verify focus", "could not be found", "(unfocused)", "did not close", "multiple contacts match", "multiple contacts have similar names", "target page, context or browser has been closed", "browser error (", "click error:")):
                    return False, VerificationStatus.FAILED, s[:240], None
                return True, None, s[:240], None

        if parsed is None:
            return None, VerificationStatus.UNVERIFIED, f"Unstructured result type: {type(raw_result).__name__}", None

        inner = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed

        if inner.get("cancelled") or parsed.get("cancelled") or inner.get("stopped") or parsed.get("stopped"):
            return False, VerificationStatus.CANCELLED, str(inner.get("error") or inner.get("message") or "Operation cancelled."), parsed

        if inner.get("decision") == "confirm" or parsed.get("decision") == "confirm" or inner.get("safety_decision") == "confirm":
            return False, VerificationStatus.WAITING_FOR_CONFIRMATION, str(inner.get("message") or parsed.get("message") or "Confirmation required."), parsed

        if inner.get("clarification_needed") is True or parsed.get("clarification_needed") is True or str(inner.get("verification_status") or "").upper() == "WAITING_FOR_CLARIFICATION":
            return False, VerificationStatus.WAITING_FOR_CLARIFICATION, str(inner.get("message") or inner.get("question") or "Multiple candidates matched; clarification needed."), parsed

        if inner.get("partial") is True or parsed.get("partial") is True or str(inner.get("status") or "").lower() in ("partial", "partially_completed"):
            return None, VerificationStatus.PARTIALLY_COMPLETED, str(inner.get("message") or inner.get("summary") or "Operation partially completed."), parsed

        if parsed.get("ok") is False or inner.get("ok") is False:
            err = str(inner.get("error") or parsed.get("error") or inner.get("note") or inner.get("message") or "Tool returned ok=False.")
            return False, VerificationStatus.FAILED, err[:240], parsed

        status_val = str(inner.get("status") or "").lower()
        if status_val in ("unreadable", "unavailable", "logged_out", "error", "failed"):
            err = str(inner.get("note") or inner.get("error") or f"Tool status={status_val}")
            return False, VerificationStatus.FAILED, err[:240], parsed

        if (
            str(inner.get("verification_status") or "").upper() == "COMPLETED_BUT_VERIFICATION_UNAVAILABLE"
            or (inner.get("ok") is True and inner.get("verification_unavailable") is True)
        ):
            msg = str(inner.get("message") or inner.get("note") or "Action executed (verification readback unavailable).")
            return True, VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE, msg[:240], parsed

        if inner.get("verified") is False or inner.get("verified_on_canvas") is False:
            err = str(inner.get("error") or inner.get("note") or inner.get("message") or "Post-action check returned verified=False.")
            return False, VerificationStatus.FAILED, err[:240], parsed

        # Check multi-step partial completion (some steps succeeded, some failed)
        steps = inner.get("steps") or inner.get("results")
        if isinstance(steps, list) and len(steps) >= 2:
            oks = [bool(st.get("ok")) for st in steps if isinstance(st, dict) and "ok" in st]
            if oks and any(oks) and not all(oks):
                return None, VerificationStatus.PARTIALLY_COMPLETED, f"Partial completion: {sum(oks)}/{len(oks)} sub-steps succeeded.", parsed

        if inner.get("clarification_needed") is True or str(inner.get("verification_status") or "").upper() == "WAITING_FOR_CLARIFICATION":
            return False, VerificationStatus.WAITING_FOR_CLARIFICATION, str(inner.get("message") or inner.get("question") or "Multiple candidates matched; clarification needed."), parsed

        if parsed.get("ok") is True or inner.get("ok") is True:
            msg = str(inner.get("message") or inner.get("note") or inner.get("summary") or "Tool reported ok=True.")
            return True, None, msg[:240], parsed

        # Structured read-only observation/listing outputs without an error field are valid observations
        if not inner.get("error") and not parsed.get("error") and any(
            k in inner for k in ("controls", "epoch", "foreground_window", "windows", "drives", "visible_videos", "recommendations")
        ):
            return True, None, "Structured screen/system observation succeeded.", parsed

        return None, VerificationStatus.UNVERIFIED, "Tool response lacked explicit success/verification indicators.", parsed

    def classify_record(
        self,
        record: ActionRecord,
        *,
        exception: Optional[BaseException] = None,
        timed_out: bool = False,
        cancelled: bool = False,
        partial: bool = False,
        partial_reason: str = "",
        require_independent_evidence: bool = False,
    ) -> ActionRecord:
        """Fuse tool result + all independent verification evidence into one strict VerificationStatus."""
        if cancelled:
            record.final_status = VerificationStatus.CANCELLED
            record.reason = record.reason or "Operation was cancelled."
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if exception is not None:
            record.final_status = VerificationStatus.FAILED
            record.reason = f"Exception during {record.requested_operation}: {type(exception).__name__}: {exception}"
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if timed_out:
            op_low = (record.requested_operation or "").lower()
            is_side_effect = any(k in op_low for k in _NON_IDEMPOTENT_OPS) or bool(record.idempotency_key)
            record.final_status = VerificationStatus.UNVERIFIED if is_side_effect else VerificationStatus.FAILED
            record.reason = (
                f"Operation '{record.requested_operation}' timed out; outcome is uncertain — verify before retrying."
                if is_side_effect
                else f"Operation '{record.requested_operation}' timed out."
            )
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if partial:
            record.final_status = VerificationStatus.PARTIALLY_COMPLETED
            record.reason = partial_reason or record.reason or "Operation partially completed."
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        tool_sig, explicit_status, tool_detail, _parsed = self._parse_tool_signal(record.tool_invocation_result)

        # Separate independent evidence from generic tool return
        pos_ev = [e for e in record.verification_evidence if e.supports_success is True]
        neg_ev = [e for e in record.verification_evidence if e.supports_success is False]

        # Contradiction detection:
        #   Case 1: Independent evidence sources disagree with each other (some True, some False)
        #   Case 2: Tool reported ok=True, but independent evidence disproves it (supports_success=False)
        #   Case 3: Tool reported ok=False, while independent evidence claims supports_success=True
        contradiction = False
        if pos_ev and neg_ev:
            contradiction = True
        elif tool_sig is True and neg_ev and not pos_ev:
            # Wait: check whether this is a direct contradiction (tool claimed ok=True while post-state failed)
            # Only flag contradiction when tool claimed explicit ok=True and evidence disagrees!
            contradiction = True
        elif tool_sig is False and pos_ev:
            contradiction = True

        if explicit_status in (
            VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE,
            VerificationStatus.WAITING_FOR_CONFIRMATION,
            VerificationStatus.WAITING_FOR_CLARIFICATION,
            VerificationStatus.CANCELLED,
            VerificationStatus.PARTIALLY_COMPLETED,
        ):
            record.final_status = explicit_status
            record.reason = tool_detail
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if contradiction:
            record.contradiction_detected = True
            record.final_status = VerificationStatus.UNVERIFIED
            pos_txt = "; ".join(f"{e.source.value}: {e.detail}" for e in pos_ev) or (f"tool: {tool_detail}" if tool_sig is True else "")
            neg_txt = "; ".join(f"{e.source.value}: {e.detail}" for e in neg_ev) or (f"tool: {tool_detail}" if tool_sig is False else "")
            record.reason = f"Contradictory evidence detected — positive=[{pos_txt}] vs negative=[{neg_txt}]. Marked UNVERIFIED until resolved."
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if explicit_status == VerificationStatus.FAILED or tool_sig is False:
            record.final_status = VerificationStatus.FAILED
            record.reason = tool_detail or "; ".join(e.detail for e in neg_ev) or "Operation failed."
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if neg_ev:
            record.final_status = VerificationStatus.FAILED
            record.reason = "; ".join(e.detail for e in neg_ev)
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if pos_ev:
            best = min(pos_ev, key=lambda e: e.tier)
            record.final_status = VerificationStatus.COMPLETED_AND_VERIFIED
            record.reason = best.detail
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        if tool_sig is True and not require_independent_evidence:
            record.final_status = VerificationStatus.COMPLETED_AND_VERIFIED
            record.reason = tool_detail
            record.recovery = self.plan_recovery(record)
            return self._store(record)

        record.final_status = VerificationStatus.UNVERIFIED
        record.reason = tool_detail or "No sufficient verification evidence confirmed the requested outcome."
        record.recovery = self.plan_recovery(record)
        return self._store(record)

    # ── Execution Wrapper with Timeout, Exception & Duplicate Guard ──────────

    def execute_guarded(
        self,
        operation: str,
        fn: Callable[[], Any],
        *,
        intended_app: str = "",
        intended_target: str = "",
        parent_task_id: str = "",
        idempotency_key: str = "",
        timeout_s: Optional[float] = None,
        post_verifier: Optional[Callable[[ActionRecord], None]] = None,
        require_independent_evidence: bool = False,
    ) -> ActionRecord:
        """Run an operation with duplicate-execution guard, timeout, exception capture, and verification."""
        t0 = time.perf_counter()
        rec = self.begin_action(
            requested_operation=operation,
            intended_app=intended_app,
            intended_target=intended_target,
            parent_task_id=parent_task_id,
            idempotency_key=idempotency_key,
        )

        # Duplicate execution prevention check BEFORE calling `fn`!
        allowed, dup_reason = self.dup_guard.check_allowed(idempotency_key, operation)
        if not allowed:
            rec.final_status = VerificationStatus.FAILED
            rec.reason = dup_reason
            rec.add_evidence(EvidenceSource.AUTHORITATIVE_API, False, dup_reason)
            rec.recovery = RecoveryDecision(
                safe_to_retry=False,
                requires_verification_first=True,
                requires_user_clarification=True,
                recommended_action="verify_original_action_state",
                reason=dup_reason,
            )
            rec.elapsed_ms = (time.perf_counter() - t0) * 1000.0
            # Keep original uncertain/completed status in dup_guard without overwriting!
            with self._history_lock:
                self._history.append(rec)
            return rec

        exc_caught: Optional[BaseException] = None
        timed_out = False
        try:
            if timeout_s is not None and timeout_s > 0:
                pool = ThreadPoolExecutor(max_workers=1)
                fut = pool.submit(fn)
                try:
                    rec.tool_invocation_result = fut.result(timeout=float(timeout_s))
                except FuturesTimeoutError:
                    timed_out = True
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)
            else:
                rec.tool_invocation_result = fn()
        except BaseException as exc:
            exc_caught = exc

        if not timed_out and exc_caught is None and post_verifier is not None:
            try:
                post_verifier(rec)
            except Exception as vexc:
                rec.add_evidence(EvidenceSource.OCR_VISUAL_DIFF, None, f"Post-verifier note: {vexc}")

        rec.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return self.classify_record(
            rec,
            exception=exc_caught,
            timed_out=timed_out,
            require_independent_evidence=require_independent_evidence,
        )

    # ── Section E: All 10 Mandatory Specialized Verifiers ────────────────────

    def verify_click(
        self,
        *,
        intended_target: str,
        intended_app: str = "",
        input_result: Any = None,
        before_snapshot: Optional[ScreenSnapshot] = None,
        after_snapshot: Optional[ScreenSnapshot] = None,
        expected_text_after: str = "",
        expected_dialog_opened: bool = False,
        expected_state_change: bool = False,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.1 Clicking a button — verifies expected interface/state change occurred."""
        rec = self.begin_action(
            requested_operation="click",
            intended_app=intended_app,
            intended_target=intended_target,
            parent_task_id=parent_task_id,
            pre_action_state=before_snapshot.to_summary_dict() if before_snapshot else {},
        )
        res_dict = input_result.to_dict() if hasattr(input_result, "to_dict") else input_result
        rec.tool_invocation_result = res_dict
        if after_snapshot:
            rec.post_action_state = after_snapshot.to_summary_dict()

        if isinstance(res_dict, dict) and res_dict.get("cancelled"):
            return self.classify_record(rec, cancelled=True)
        if isinstance(res_dict, dict) and res_dict.get("ok") is False:
            return self.classify_record(rec)

        if before_snapshot is None and hasattr(input_result, "before_snapshot"):
            before_snapshot = input_result.before_snapshot
        if after_snapshot is None and hasattr(input_result, "after_snapshot"):
            after_snapshot = input_result.after_snapshot

        if before_snapshot and after_snapshot:
            diff = self.screen.detect_screen_change(before_snapshot, after_snapshot)
            rec.post_action_state["change_report"] = diff.to_dict()
            if expected_text_after:
                exp_l = expected_text_after.lower()
                exp_norm = " ".join(exp_l.replace("_", " ").split())
                after_txt = after_snapshot.visible_text_joined(120).lower()
                after_norm = " ".join(after_txt.replace("_", " ").split())
                found_txt = (
                    exp_l in after_txt
                    or exp_norm in after_norm
                    or any(
                        exp_l in (c.visible_text + " " + c.accessibility_name).lower()
                        or exp_norm in " ".join((c.visible_text + " " + c.accessibility_name).lower().replace("_", " ").split())
                        for c in after_snapshot.controls
                    )
                )
                rec.add_evidence(
                    EvidenceSource.WINDOWS_UIA_STATE if found_txt else EvidenceSource.OCR_VISUAL_DIFF,
                    found_txt,
                    f"Expected post-click text '{expected_text_after}' {'appeared' if found_txt else 'did NOT appear'}.",
                )
            elif expected_dialog_opened:
                rec.add_evidence(
                    EvidenceSource.WINDOWS_UIA_STATE,
                    diff.dialog_opened or bool(after_snapshot.dialogs_detected),
                    "Dialog opened after click." if (diff.dialog_opened or after_snapshot.dialogs_detected) else "No dialog opened after click.",
                )
            elif expected_state_change:
                rec.add_evidence(
                    EvidenceSource.WINDOWS_UIA_STATE,
                    bool(diff.button_state_changed or diff.changed),
                    f"Control state/screen change after click: {diff.summary}",
                )
            else:
                rec.add_evidence(
                    EvidenceSource.OCR_VISUAL_DIFF,
                    diff.changed,
                    f"Click interface verification: {diff.summary}",
                    {"visual_diff_percent": diff.visual_diff_percent, "window_changed": diff.window_changed},
                )
            # For a pure click verification where click ran without error but produced ZERO interface change,
            # report FAILED (click did not take effect) rather than contradicting a low-level input call.
            if all(e.supports_success is False for e in rec.verification_evidence):
                rec.tool_invocation_result = {"ok": False, "error": rec.verification_evidence[0].detail}
            return self.classify_record(rec, require_independent_evidence=True)

        return self.classify_record(rec, require_independent_evidence=True)

    def verify_app_launch(
        self,
        app_name: str,
        *,
        process_names: tuple[str, ...] = (),
        title_patterns: tuple[str, ...] = (),
        timeout_s: float = 8.0,
        tool_result: Any = None,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.2 Opening an application — verifies real window exists and is responsive."""
        rec = self.begin_action(
            requested_operation="open_application",
            intended_app=app_name,
            intended_target=app_name,
            parent_task_id=parent_task_id,
        )
        rec.tool_invocation_result = tool_result
        ready = self.screen.wait_for_app_ready(
            app_name,
            process_names=process_names,
            title_patterns=title_patterns,
            wait_loading_clear=False,
            timeout_s=timeout_s,
        )
        rec.post_action_state = ready
        if ready.get("ready"):
            win = ready.get("window") or {}
            rec.add_evidence(
                EvidenceSource.WINDOWS_UIA_STATE,
                True,
                f"Application '{app_name}' verified open & responsive: '{win.get('title', '')}' (pid={win.get('pid')}, {ready.get('wait_ms')}ms).",
                ready,
            )
        else:
            rec.add_evidence(
                EvidenceSource.WINDOWS_UIA_STATE,
                False,
                ready.get("error") or f"Application '{app_name}' window did not appear or respond.",
                ready,
            )
            if tool_result is None:
                rec.tool_invocation_result = {"ok": False, "error": ready.get("error") or f"'{app_name}' failed to launch."}
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_text_entry(
        self,
        expected_text: str,
        *,
        observed_text: Optional[str] = None,
        hwnd: Optional[int] = None,
        intended_app: str = "",
        input_result: Any = None,
        allow_self_uia: bool = False,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.3 Typing text — verifies exact text (including Tamil Unicode) appears in the intended field."""
        rec = self.begin_action(
            requested_operation="type_text",
            intended_app=intended_app,
            intended_target="text_field",
            parent_task_id=parent_task_id,
        )
        res_dict = input_result.to_dict() if hasattr(input_result, "to_dict") else input_result
        rec.tool_invocation_result = res_dict

        actual = observed_text
        evidence_src = EvidenceSource.WINDOWS_UIA_STATE
        if actual is None and isinstance(res_dict, dict) and res_dict.get("observed_text"):
            actual = str(res_dict["observed_text"])
        if actual is None and hwnd:
            snap = self.screen.capture(mode="app_window", hwnd=hwnd, include_uia=True, include_ocr=True, allow_self_uia=allow_self_uia)
            rec.post_action_state = snap.to_summary_dict()
            # Prefer UIA ValuePattern/TextPattern text_field value first, fallback to OCR
            field_vals = [
                str(c.current_state.get("value") or c.visible_text or "")
                for c in snap.controls
                if c.control_type == "text_field" and (c.current_state.get("value") or c.visible_text)
            ]
            if field_vals:
                actual = "\n".join(field_vals)
                evidence_src = EvidenceSource.WINDOWS_UIA_STATE
            else:
                actual = snap.visible_text_joined(120)
                evidence_src = EvidenceSource.OCR_VISUAL_DIFF

        exp_norm = unicodedata.normalize("NFC", (expected_text or "").replace("\r\n", "\n").strip())
        act_norm = unicodedata.normalize("NFC", (actual or "").replace("\r\n", "\n").strip())
        rec.post_action_state["observed_text"] = act_norm[:400]

        if not exp_norm:
            rec.add_evidence(evidence_src, False, "Expected text was empty.")
            rec.tool_invocation_result = {"ok": False, "error": "Expected text was empty."}
        elif exp_norm in act_norm:
            rec.add_evidence(
                evidence_src,
                True,
                f"Verified exact text entry ({len(exp_norm)} chars matched with Unicode integrity).",
                {"expected_len": len(exp_norm), "observed_len": len(act_norm)},
            )
        else:
            rec.add_evidence(
                evidence_src,
                False,
                f"Text entry verification failed: expected '{exp_norm[:80]}' not found in observed '{act_norm[:80]}'.",
                {"expected": exp_norm[:160], "observed": act_norm[:160]},
            )
            if not isinstance(res_dict, dict) or res_dict.get("ok") is not True:
                rec.tool_invocation_result = {"ok": False, "error": "Text did not appear in target field."}

        return self.classify_record(rec, require_independent_evidence=True)

    def verify_file_saved(
        self,
        file_path: str | Path,
        *,
        expected_content_substring: str = "",
        min_bytes: int = 0,
        tool_result: Any = None,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.4 Saving a file — verifies file exists at requested path, is readable, and matches size/content."""
        p = Path(file_path)
        rec = self.begin_action(
            requested_operation="save_file",
            intended_app="filesystem",
            intended_target=str(p),
            parent_task_id=parent_task_id,
        )
        rec.tool_invocation_result = tool_result
        if not p.exists() or not p.is_file():
            rec.post_action_state = {"exists": False, "path": str(p)}
            rec.add_evidence(EvidenceSource.FILE_SYSTEM_STATE, False, f"File does not exist at '{p}'.")
            if tool_result is None:
                rec.tool_invocation_result = {"ok": False, "error": f"File missing: {p}"}
            return self.classify_record(rec, require_independent_evidence=True)

        try:
            size = p.stat().st_size
            raw_bytes = p.read_bytes()
            readable = True
        except Exception as exc:
            rec.add_evidence(EvidenceSource.FILE_SYSTEM_STATE, False, f"File exists but cannot be read: {exc}")
            return self.classify_record(rec, require_independent_evidence=True)

        rec.post_action_state = {"exists": True, "path": str(p), "size_bytes": size, "readable": readable}
        if size < int(min_bytes):
            rec.add_evidence(EvidenceSource.FILE_SYSTEM_STATE, False, f"File '{p.name}' is smaller than expected ({size} < {min_bytes} bytes).")
        elif expected_content_substring:
            text_val = raw_bytes.decode("utf-8", errors="replace")
            if expected_content_substring in text_val:
                rec.add_evidence(EvidenceSource.FILE_SYSTEM_STATE, True, f"Verified file '{p.name}' exists ({size} bytes) and contains expected content.")
            else:
                rec.add_evidence(EvidenceSource.FILE_SYSTEM_STATE, False, f"File '{p.name}' exists ({size} bytes) but lacks expected content '{expected_content_substring[:60]}'.")
        else:
            rec.add_evidence(EvidenceSource.FILE_SYSTEM_STATE, True, f"Verified file '{p.name}' exists and is readable ({size} bytes).")

        return self.classify_record(rec, require_independent_evidence=True)

    def verify_code_execution(
        self,
        *,
        exit_code: Optional[int],
        stdout: str = "",
        stderr: str = "",
        expected_stdout: str = "",
        timed_out: bool = False,
        file_created: Optional[str] = None,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.5 Running code — verifies process ran, exit code, and actual output."""
        rec = self.begin_action(
            requested_operation="run_code",
            intended_app="runtime",
            intended_target=file_created or "code_process",
            parent_task_id=parent_task_id,
        )
        rec.post_action_state = {"exit_code": exit_code, "stdout": stdout[:400], "stderr": stderr[:400]}
        if timed_out:
            return self.classify_record(rec, timed_out=True)
        if exit_code == 0 and (not expected_stdout or expected_stdout in stdout):
            rec.add_evidence(EvidenceSource.AUTHORITATIVE_API, True, f"Code executed cleanly (exit_code=0, stdout_len={len(stdout)}).")
            return self.classify_record(rec, require_independent_evidence=True)
        if file_created and Path(file_created).exists() and exit_code != 0:
            return self.classify_record(
                rec,
                partial=True,
                partial_reason=f"The file '{Path(file_created).name}' was created, but the application exited with code {exit_code}: {stderr[:160]}",
            )
        rec.tool_invocation_result = {"ok": False, "error": f"Code execution failed (exit_code={exit_code}): {stderr[:180] or stdout[:180]}"}
        rec.add_evidence(EvidenceSource.AUTHORITATIVE_API, False, f"Exit code {exit_code}, expected_stdout_match={expected_stdout in stdout if expected_stdout else True}.")
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_windows_setting(
        self,
        setting_name: str,
        expected_value: Any,
        readback_fn: Callable[[], Any],
        *,
        before_value: Any = None,
        tolerance: float = 0.0,
        tool_result: Any = None,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.6 Changing Windows settings — reads back the actual live OS setting and verifies match."""
        rec = self.begin_action(
            requested_operation="change_windows_setting",
            intended_app="Windows Settings",
            intended_target=setting_name,
            parent_task_id=parent_task_id,
            pre_action_state={"before": before_value},
        )
        rec.tool_invocation_result = tool_result
        try:
            actual = readback_fn()
        except Exception as exc:
            return self.classify_record(rec, exception=exc)

        rec.post_action_state = {"setting": setting_name, "expected": expected_value, "actual": actual}
        matched = False
        if isinstance(expected_value, (int, float)) and isinstance(actual, (int, float)):
            matched = abs(float(actual) - float(expected_value)) <= float(tolerance)
        else:
            matched = str(actual).strip().lower() == str(expected_value).strip().lower()

        rec.add_evidence(
            EvidenceSource.FILE_SYSTEM_STATE,
            matched,
            f"Setting '{setting_name}' readback={actual} (expected={expected_value}, before={before_value}).",
        )
        if not matched and tool_result is None:
            rec.tool_invocation_result = {"ok": False, "error": f"Setting '{setting_name}' stayed {actual} instead of {expected_value}."}
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_paint_drawing(
        self,
        before_snapshot: ScreenSnapshot,
        after_snapshot: ScreenSnapshot,
        *,
        canvas_rect: Optional[dict[str, int]] = None,
        min_changed_pixels: int = 40,
        tool_result: Any = None,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.7 Drawing in Paint — compares pre/post BGR canvas pixels to confirm strokes actually rendered."""
        rec = self.begin_action(
            requested_operation="paint_draw",
            intended_app="mspaint.exe",
            intended_target="canvas",
            parent_task_id=parent_task_id,
            pre_action_state=before_snapshot.to_summary_dict(),
        )
        rec.tool_invocation_result = tool_result
        rec.post_action_state = after_snapshot.to_summary_dict()

        if before_snapshot.image_bgr is None or after_snapshot.image_bgr is None:
            rec.add_evidence(EvidenceSource.FRESH_SCREENSHOT, False, "Missing before/after canvas image for Paint verification.")
            return self.classify_record(rec, require_independent_evidence=True)

        a = before_snapshot.image_bgr
        b = after_snapshot.image_bgr
        if canvas_rect:
            ox_a, oy_a = before_snapshot.origin
            ox_b, oy_b = after_snapshot.origin
            x0a, y0a = max(0, canvas_rect["left"] - ox_a), max(0, canvas_rect["top"] - oy_a)
            x1a, y1a = min(a.shape[1], canvas_rect["right"] - ox_a), min(a.shape[0], canvas_rect["bottom"] - oy_a)
            x0b, y0b = max(0, canvas_rect["left"] - ox_b), max(0, canvas_rect["top"] - oy_b)
            x1b, y1b = min(b.shape[1], canvas_rect["right"] - ox_b), min(b.shape[0], canvas_rect["bottom"] - oy_b)
            if (x1a - x0a) > 10 and (y1a - y0a) > 10 and (x1b - x0b) > 10 and (y1b - y0b) > 10:
                a = a[y0a:y1a, x0a:x1a]
                b = b[y0b:y1b, x0b:x1b]

        if a.shape != b.shape:
            b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)

        # Full BGR Euclidean pixel delta (detects ANY color — yellow, red, green, blue, black!)
        delta = np.linalg.norm(a.astype(np.float32) - b.astype(np.float32), axis=2)
        changed_px = int(np.count_nonzero(delta > 18.0))
        rec.post_action_state["changed_canvas_pixels"] = changed_px

        drawn = changed_px >= int(min_changed_pixels)
        rec.add_evidence(
            EvidenceSource.FRESH_SCREENSHOT,
            drawn,
            f"Paint canvas verification: {changed_px} pixels changed (threshold={min_changed_pixels}).",
            {"changed_pixels": changed_px},
        )
        if not drawn and tool_result is None:
            rec.tool_invocation_result = {"ok": False, "error": f"Canvas unchanged ({changed_px} px)."}
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_email_sent(
        self,
        tool_result: Any,
        *,
        sent_folder_check_fn: Optional[Callable[[], bool]] = None,
        idempotency_key: str = "",
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.8 Sending an email — requires authoritative Gmail/Outlook API message ID or Sent folder confirmation."""
        rec = self.begin_action(
            requested_operation="send_email",
            intended_app="Gmail",
            intended_target="email",
            parent_task_id=parent_task_id,
            idempotency_key=idempotency_key,
        )
        rec.tool_invocation_result = tool_result
        if isinstance(tool_result, dict):
            inner = tool_result.get("data") if isinstance(tool_result.get("data"), dict) else tool_result
            if inner.get("sent_id") or inner.get("message_id") or inner.get("id"):
                rec.add_evidence(EvidenceSource.AUTHORITATIVE_API, True, f"Authoritative email send ID confirmed: {inner.get('sent_id') or inner.get('message_id') or inner.get('id')}.")
        if sent_folder_check_fn is not None:
            try:
                in_sent = bool(sent_folder_check_fn())
                rec.add_evidence(EvidenceSource.AUTHORITATIVE_API, in_sent, "Email found in Sent folder." if in_sent else "Email NOT found in Sent folder.")
            except Exception as exc:
                rec.add_evidence(EvidenceSource.AUTHORITATIVE_API, None, f"Sent folder verification unavailable: {exc}")
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_whatsapp_sent(
        self,
        tool_result: Any,
        *,
        ui_check_fn: Optional[Callable[[], bool]] = None,
        idempotency_key: str = "",
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.9 Sending a WhatsApp message — requires verified API/MCP delivery or chat bubble confirmation."""
        rec = self.begin_action(
            requested_operation="send_whatsapp",
            intended_app="WhatsApp",
            intended_target="message",
            parent_task_id=parent_task_id,
            idempotency_key=idempotency_key,
        )
        rec.tool_invocation_result = tool_result
        if isinstance(tool_result, dict):
            inner = tool_result.get("data") if isinstance(tool_result.get("data"), dict) else tool_result
            if inner.get("verified") is True or inner.get("delivered") is True or inner.get("message_id"):
                rec.add_evidence(EvidenceSource.MCP_RESULT, True, "WhatsApp send verified by driver/API.")
        if ui_check_fn is not None:
            try:
                seen = bool(ui_check_fn())
                rec.add_evidence(EvidenceSource.OCR_VISUAL_DIFF, seen, "Sent message verified in chat view." if seen else "Sent message not observed in chat view.")
            except Exception as exc:
                rec.add_evidence(EvidenceSource.OCR_VISUAL_DIFF, None, f"WhatsApp UI check failed: {exc}")
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_youtube_playback(
        self,
        tool_result: Any,
        *,
        media_state: Optional[dict[str, Any]] = None,
        parent_task_id: str = "",
    ) -> ActionRecord:
        """E.10 Playing YouTube video — verifies actual playback state / active watch URL / title."""
        rec = self.begin_action(
            requested_operation="play_youtube",
            intended_app="YouTube",
            intended_target="video_player",
            parent_task_id=parent_task_id,
        )
        rec.tool_invocation_result = tool_result
        st = media_state or (tool_result if isinstance(tool_result, dict) else {})
        url = str(st.get("url") or st.get("video_url") or "")
        playing = st.get("playing")
        if playing is True or ("youtube.com/watch" in url or "youtu.be/" in url):
            rec.add_evidence(EvidenceSource.BROWSER_DOM_STATE, True, f"YouTube playback verified (playing={playing}, url={url[:80]}).")
        elif playing is False:
            rec.add_evidence(EvidenceSource.BROWSER_DOM_STATE, False, "YouTube video is paused/not playing.")
        return self.classify_record(rec, require_independent_evidence=True)

    def verify_tool_result(
        self,
        tool_name: str,
        raw_result: Any,
        *,
        extra_evidence: Optional[list[VerificationEvidence]] = None,
        exception: Optional[BaseException] = None,
        timed_out: bool = False,
        cancelled: bool = False,
        partial: bool = False,
        partial_reason: str = "",
        parent_task_id: str = "",
        idempotency_key: str = "",
    ) -> ActionRecord:
        """General-purpose verifier used by Central Orchestrator and main.py Gemini Live."""
        rec = self.begin_action(
            requested_operation=tool_name,
            intended_app=tool_name,
            intended_target=tool_name,
            parent_task_id=parent_task_id,
            idempotency_key=idempotency_key,
        )
        rec.tool_invocation_result = raw_result
        for ev in (extra_evidence or []):
            rec.verification_evidence.append(ev)
        return self.classify_record(
            rec,
            exception=exception,
            timed_out=timed_out,
            cancelled=cancelled,
            partial=partial,
            partial_reason=partial_reason,
            require_independent_evidence=False,
        )

    # ── Section G: Honest Grounded Voice Responses ───────────────────────────

    @staticmethod
    def format_honest_voice_report(record: ActionRecord) -> str:
        st = record.final_status
        reason = (record.reason or "").strip()
        if st in (VerificationStatus.COMPLETED_AND_VERIFIED, VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE):
            return f"Task completed successfully. {reason}".strip()
        if st == VerificationStatus.PARTIALLY_COMPLETED:
            return f"Partially completed: {reason}" if reason else "The task was only partially completed."
        if st == VerificationStatus.FAILED:
            return f"I could not complete the action: {reason}" if reason else "I could not complete the requested action."
        if st == VerificationStatus.WAITING_FOR_CONFIRMATION:
            return f"Waiting for your confirmation: {reason}" if reason else "Please confirm before I proceed."
        if st == VerificationStatus.CANCELLED:
            return f"Operation cancelled. {reason}".strip()
        # UNVERIFIED
        return f"The operation was attempted, but I could not confirm the result. {reason}".strip()

    @staticmethod
    def format_live_tool_prefix(status: VerificationStatus, reason: str = "") -> str:
        if status == VerificationStatus.COMPLETED_AND_VERIFIED:
            return "[VERIFICATION_STATUS: COMPLETED_AND_VERIFIED — ACTION SUCCEEDED; CONFIRM SUCCESS BRIEFLY IN USER'S LANGUAGE; NEVER APOLOGIZE OR SAY FAILED/UNABLE] "
        if status == VerificationStatus.COMPLETED_BUT_VERIFICATION_UNAVAILABLE:
            return "[VERIFICATION_STATUS: COMPLETED — ACTION SUCCEEDED; CONFIRM SUCCESS BRIEFLY IN USER'S LANGUAGE; NEVER APOLOGIZE OR SAY FAILED/UNABLE] "
        if status == VerificationStatus.PARTIALLY_COMPLETED:
            return "[VERIFICATION_STATUS: PARTIALLY_COMPLETED — REPORT ONLY WHAT SUCCEEDED, DO NOT CLAIM FULL SUCCESS] "
        if status == VerificationStatus.FAILED:
            return "[VERIFICATION_STATUS: FAILED — REPORT ONLY THE EXACT FAILURE REASON BELOW HONESTLY; DO NOT CLAIM SUCCESS AND DO NOT INVENT 'NOT AVAILABLE' UNLESS THE ERROR EXPLICITLY SAYS SO] "
        if status == VerificationStatus.WAITING_FOR_CONFIRMATION:
            return "[VERIFICATION_STATUS: WAITING_FOR_CONFIRMATION — ASK USER TO CONFIRM, DO NOT CLAIM DONE] "
        if status == VerificationStatus.WAITING_FOR_CLARIFICATION:
            return "[VERIFICATION_STATUS: WAITING_FOR_CLARIFICATION — ASK SHORT CLARIFICATION QUESTION] "
        if status == VerificationStatus.CANCELLED:
            return "[VERIFICATION_STATUS: CANCELLED — REPORT CANCELLED] "
        return "[VERIFICATION_STATUS: UNVERIFIED — STATE CLEARLY THAT THE ACTION WAS ATTEMPTED BUT COULD NOT BE CONFIRMED; NEVER INVENT 'NOT AVAILABLE'] "


_verification_engine: Optional[ActionVerificationEngine] = None


def get_action_verification_engine() -> ActionVerificationEngine:
    global _verification_engine
    if _verification_engine is None:
        _verification_engine = ActionVerificationEngine()
    return _verification_engine
