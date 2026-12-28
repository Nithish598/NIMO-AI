"""
core/confirm.py — Unified Voice + Manual Confirmation Manager for ULTRON.

Authoritative, race-safe gate for all irreversible or sensitive actions:
  - Windows Shutdown (`power_shutdown`)
  - Windows Restart (`power_restart`)
  - Windows Sleep (`power_sleep`)
  - Gmail Send (`gmail_send`)
  - Recycle Bin / destructive MCP / future confirmed actions (`generic`)

Supports BOTH:
  1. Manual mouse-click confirmation via ULTRON's HUD `ConfirmBanner`.
  2. Strict voice-command confirmation/cancellation matched ONLY to the active
     pending action (never triggered by casual "yes" in unrelated conversation).

Explicit State Machine:
  IDLE -> CONFIRMATION_PENDING -> CONFIRMED -> EXECUTING -> COMPLETED_AND_VERIFIED (or FAILED)
  IDLE -> CONFIRMATION_PENDING -> CANCELLED (permanent; can NEVER transition back)
  IDLE -> CONFIRMATION_PENDING -> EXPIRED
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

TIMEOUT_SECONDS = 90.0


class ConfirmationState(str, Enum):
    IDLE = "IDLE"
    CONFIRMATION_PENDING = "CONFIRMATION_PENDING"
    CONFIRMED = "CONFIRMED"
    EXECUTING = "EXECUTING"
    COMPLETED_AND_VERIFIED = "COMPLETED_AND_VERIFIED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


@dataclass
class ConfirmationRequest:
    confirmation_id: str
    task_id: str
    key: str
    category: str           # "power_shutdown" | "power_restart" | "power_sleep" | "gmail_send" | "generic"
    title: str
    detail: str
    run: Callable[[], Any]
    at: float
    expires_at: float
    confirm_label: str = "▸  CONFIRM"
    cancel_label: str = "CANCEL"
    payload_fingerprint: str = ""
    announce_before_run: str = ""
    state: ConfirmationState = ConfirmationState.CONFIRMATION_PENDING
    resolved_by: str = ""   # "mouse" | "voice" | "system"
    resolved_at: Optional[float] = None
    result_text: str = ""
    verified: Optional[bool] = None
    created_turn_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    done_event: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict[str, Any]:
        return {
            "confirmation_id": self.confirmation_id,
            "task_id": self.task_id,
            "key": self.key,
            "category": self.category,
            "title": self.title,
            "detail": self.detail,
            "confirm_label": self.confirm_label,
            "cancel_label": self.cancel_label,
            "state": self.state.value,
            "resolved_by": self.resolved_by,
            "result_text": self.result_text,
            "verified": self.verified,
            "age_s": round(max(0.0, time.monotonic() - self.at), 2),
        }


@dataclass(frozen=True)
class VoiceConfirmDecision:
    decision: str          # "confirm" | "cancel" | "ambiguous" | "unrelated" | "no_pending"
    confirmation_id: str = ""
    category: str = ""
    reason: str = ""
    clarification_prompt: str = ""


_pending: Optional[ConfirmationRequest] = None
_history: list[ConfirmationRequest] = []
_cancelled_ids: set[str] = set()
_lock = threading.RLock()

# Bound once at startup by main.py.
# show signature: (title, detail) OR (title, detail, confirm_label, cancel_label, confirmation_id)
_show_cb: Optional[Callable[..., None]] = None
_hide_cb: Optional[Callable[[], None]] = None
_log_cb: Optional[Callable[[str], None]] = None
_speak_cb: Optional[Callable[[str], None]] = None
_on_resolved_cb: Optional[Callable[[ConfirmationRequest], None]] = None


def bind(show, hide, log=None, speak=None, on_resolved=None) -> None:
    """Wire this manager to the HUD, Activity Log, and single voice output."""
    global _show_cb, _hide_cb, _log_cb, _speak_cb, _on_resolved_cb
    _show_cb = show
    _hide_cb = hide
    _log_cb = log
    _speak_cb = speak
    _on_resolved_cb = on_resolved


def _log(msg: str) -> None:
    if _log_cb:
        try:
            _log_cb(msg)
        except Exception:
            pass


def _speak(msg: str) -> None:
    if _speak_cb and msg:
        try:
            _speak_cb(msg)
        except Exception:
            pass


def _hide_banner() -> None:
    if _hide_cb:
        try:
            _hide_cb()
        except Exception:
            pass


def _show_banner(req: ConfirmationRequest) -> None:
    if _show_cb is None:
        raise RuntimeError("Confirmation UI is not bound.")
    try:
        _show_cb(req.title, req.detail, req.confirm_label, req.cancel_label, req.confirmation_id)
    except TypeError:
        # Backward compatibility for simple 2-arg mocks/callbacks
        _show_cb(req.title, req.detail)


def _infer_category(key: str, title: str = "") -> str:
    kl = f"{key} {title}".lower()
    if "shutdown" in kl or "shut down" in kl or "shut this computer down" in kl:
        return "power_shutdown"
    if "restart" in kl or "reboot" in kl:
        return "power_restart"
    if "sleep" in kl or "suspend" in kl:
        return "power_sleep"
    if "gmail" in kl or "send email" in kl or "email" in kl:
        return "gmail_send"
    return "generic"


def _archive_locked(req: ConfirmationRequest) -> None:
    _history.append(req)
    if len(_history) > 100:
        del _history[:-100]


def _expire_if_stale_locked() -> Optional[ConfirmationRequest]:
    global _pending
    if _pending is None:
        return None
    if time.monotonic() > _pending.expires_at:
        stale = _pending
        _pending = None
        stale.state = ConfirmationState.EXPIRED
        stale.resolved_by = "system"
        stale.resolved_at = time.monotonic()
        stale.result_text = f"Confirmation expired: {stale.title}"
        _cancelled_ids.add(stale.confirmation_id)
        stale.done_event.set()
        _archive_locked(stale)
        return stale
    return None


def _localized_phrase(kind: str, category: str = "", title: str = "") -> str:
    try:
        from memory.config_manager import get_response_language
        lang = get_response_language() or "ta"
    except Exception:
        lang = "ta"

    if kind == "cancelled":
        if lang == "ta":
            if category == "power_shutdown":
                return "சரி நிதீஷ், ஷட்டவுன் ரத்து செய்துவிட்டேன்."
            if category == "power_restart":
                return "சரி நிதீஷ், ரீஸ்டார்ட் ரத்து செய்துவிட்டேன்."
            if category == "power_sleep":
                return "சரி நிதீஷ், ஸ்லீப் மோட் ரத்து செய்துவிட்டேன். கணினி விழித்தே இருக்கும்."
            if category == "gmail_send":
                return "சரி நிதீஷ், மின்னஞ்சல் அனுப்புவதை ரத்து செய்துவிட்டேன்."
            return "சரி நிதீஷ், அதை ரத்து செய்துவிட்டேன்."
        if category == "power_shutdown":
            return "Okay Nithish, I cancelled the shutdown."
        if category == "power_restart":
            return "Okay Nithish, I cancelled the restart."
        if category == "power_sleep":
            return "Okay Nithish, I cancelled sleep mode. The system will stay awake."
        if category == "gmail_send":
            return "Okay Nithish, I cancelled sending the email."
        return "Okay Nithish, cancelled."

    if kind == "ambiguous":
        if lang == "ta":
            return f"நிதீஷ், '{title}' செயலைத் தொடர 'Confirm' என்றோ, நிறுத்த 'Cancel' என்றோ தெளிவாகச் சொல்லுங்கள்."
        return f"Nithish, please clearly say Confirm or Cancel for '{title}'."

    if kind == "expired":
        if lang == "ta":
            return "நிதீஷ், அந்த உறுதிப்படுத்தல் நேரம் முடிந்துவிட்டது. எதுவும் செய்யவில்லை."
        return "That confirmation expired, Nithish. Nothing was executed."

    return ""


def get_pending() -> Optional[ConfirmationRequest]:
    """Return the active pending ConfirmationRequest, expiring it cleanly if stale."""
    stale = None
    with _lock:
        stale = _expire_if_stale_locked()
        cur = _pending
    if stale is not None:
        _hide_banner()
        _log(f"SYS: Confirmation expired — {stale.title}")
    return cur


def is_pending() -> bool:
    return get_pending() is not None


def get_state() -> ConfirmationState:
    cur = get_pending()
    if cur is not None:
        return cur.state
    with _lock:
        if _history:
            return _history[-1].state
    return ConfirmationState.IDLE


def pending_title() -> str:
    """'' when nothing is waiting. Backward-compatible helper."""
    cur = get_pending()
    return cur.title if cur is not None else ""


def recent_history(limit: int = 15) -> list[dict[str, Any]]:
    with _lock:
        return [r.to_dict() for r in _history[-limit:]]


def get_recent_resolved(
    category: str = "",
    *,
    within_s: float = 25.0,
    states: Optional[tuple[ConfirmationState, ...]] = None,
) -> Optional[ConfirmationRequest]:
    """Return the most recent ConfirmationRequest for `category` resolved within `within_s` seconds."""
    now = time.monotonic()
    allowed = states or (
        ConfirmationState.CONFIRMED,
        ConfirmationState.EXECUTING,
        ConfirmationState.COMPLETED_AND_VERIFIED,
        ConfirmationState.FAILED,
    )
    cat = (category or "").strip().lower()
    with _lock:
        for req in reversed(_history):
            if cat and req.category != cat:
                continue
            if req.state not in allowed:
                continue
            ref_t = req.resolved_at if req.resolved_at is not None else req.at
            if (now - ref_t) <= within_s:
                return req
    return None


def wait_for_completion(req: ConfirmationRequest, timeout_s: float = 12.0) -> ConfirmationRequest:
    """Block briefly until an active CONFIRMED/EXECUTING request finishes its worker."""
    if req.state in (ConfirmationState.CONFIRMED, ConfirmationState.EXECUTING):
        req.done_event.wait(timeout=max(0.5, float(timeout_s)))
    return req


def cancel_active(reason: str = "cancelled") -> bool:
    """Cancel any currently pending confirmation cleanly (e.g. superseded by a new task or app close)."""
    global _pending
    with _lock:
        p = _pending
        if p is None:
            return False
        _pending = None
        p.state = ConfirmationState.CANCELLED
        p.resolved_by = "system"
        p.resolved_at = time.monotonic()
        p.result_text = f"Cancelled ({reason})."
        _cancelled_ids.add(p.confirmation_id)
        p.done_event.set()
        _archive_locked(p)
    _hide_banner()
    _log(f"SYS: Cancelled pending confirmation — {p.title} ({reason})")
    return True


def invalidate_stale_power_on_new_task(new_task_name: str = "") -> bool:
    """Phase 2 safety: Do not leave an old pending Shutdown/Restart/Sleep confirmation alive
    after the user moves on to a brand-new unrelated task."""
    cur = get_pending()
    if cur is None:
        return False
    if cur.category in ("power_shutdown", "power_restart", "power_sleep"):
        return cancel_active(reason=f"new_task:{new_task_name or 'unrelated'}")
    return False


def request(
    key: str,
    title: str,
    detail: str,
    run: Callable[[], Any],
    *,
    category: str = "",
    task_id: str = "",
    confirm_label: str = "▸  CONFIRM",
    cancel_label: str = "CANCEL",
    payload_fingerprint: str = "",
    timeout_s: float = TIMEOUT_SECONDS,
    announce_before_run: str = "",
    metadata: Optional[dict[str, Any]] = None,
) -> str:
    """Park a sensitive/irreversible action behind the unified Voice + Manual confirmation gate.

    Returns a structured `[CONFIRMATION_PENDING]` instruction for the model to ask the user
    naturally in their active language (confirmable by voice OR by clicking the popup button).
    """
    global _pending

    if _show_cb is None:
        return (
            f"I cannot confirm '{title}' right now because the confirmation dialog is "
            f"not available, so nothing was executed."
        )

    cat = (category or _infer_category(key, title)).strip().lower()
    now = time.monotonic()
    cid = f"cfm_{uuid.uuid4().hex[:10]}"
    tid = (task_id or f"task_{uuid.uuid4().hex[:8]}").strip()

    replaced_old: Optional[ConfirmationRequest] = None
    with _lock:
        _expire_if_stale_locked()
        if _pending is not None:
            # Same category with changed payload (e.g. user modified email before confirming) ->
            # invalidate the old confirmation cleanly so the stale email can NEVER be sent!
            if _pending.category == cat:
                replaced_old = _pending
                replaced_old.state = ConfirmationState.CANCELLED
                replaced_old.resolved_by = "system"
                replaced_old.resolved_at = now
                replaced_old.result_text = "Invalidated because a newer request replaced it."
                _cancelled_ids.add(replaced_old.confirmation_id)
                _archive_locked(replaced_old)
                _pending = None
            else:
                # Two different categories cannot share a single voice confirmation!
                other = _pending
                return (
                    f"[CONFIRMATION_PENDING] Another confirmation is already waiting on screen "
                    f"('{other.title}'). Ask Nithish to Confirm or Cancel '{other.title}' first "
                    f"before starting '{title}'."
                )

        req = ConfirmationRequest(
            confirmation_id=cid,
            task_id=tid,
            key=key,
            category=cat,
            title=title,
            detail=detail,
            run=run,
            at=now,
            expires_at=now + max(10.0, float(timeout_s)),
            confirm_label=confirm_label or "▸  CONFIRM",
            cancel_label=cancel_label or "CANCEL",
            payload_fingerprint=payload_fingerprint,
            announce_before_run=announce_before_run,
            state=ConfirmationState.CONFIRMATION_PENDING,
            metadata=dict(metadata or {}),
        )
        _pending = req

    if replaced_old is not None:
        _log(f"SYS: Invalidated previous confirmation ({replaced_old.confirmation_id}) — replaced by updated request.")

    try:
        _show_banner(req)
    except Exception as e:
        with _lock:
            if _pending is req:
                _pending = None
            req.state = ConfirmationState.FAILED
            req.result_text = f"UI error: {e}"
            _archive_locked(req)
        return f"Failed to show confirmation popup: {e}. Nothing was executed."

    _log(f"SYS: [CONFIRMATION_PENDING] ({cid}) {title} — say 'Confirm'/'Cancel' or click the popup button.")
    try:
        from memory.config_manager import get_response_language_info
        _li = get_response_language_info()
        _lang_req = f"STRICTLY in {_li['name']} ({_li['code']})"
    except Exception:
        _lang_req = "STRICTLY in Tamil (ta-IN)"

    prompt_hint = {
        "power_shutdown": "Ask Nithish naturally in ONE short sentence if they really want to shut down the system (they can say 'Confirm shutdown' or click Confirm, or say 'Cancel').",
        "power_restart": "Ask Nithish naturally in ONE short sentence if they really want to restart the system (they can say 'Confirm restart' or click Confirm, or say 'Cancel').",
        "power_sleep": "Ask Nithish naturally in ONE short sentence if they really want to put the system to sleep (they can say 'Confirm sleep' or click Confirm, or say 'Cancel').",
        "gmail_send": f"Read the recipient/subject briefly and ask Nithish in ONE short sentence whether to send this email (they can say 'Confirm send' / 'Send it' or click Confirm Send, or say 'Don't send').",
    }.get(
        cat,
        f"Ask Nithish in ONE short sentence to confirm '{title}' by voice ('Confirm' / 'Cancel') or by clicking the popup button.",
    )
    return (
        f"[CONFIRMATION_PENDING] Confirmation dialog ({cid}) is now open on screen for: {title}. "
        f"{detail[:240]} "
        f"{prompt_hint} Speak {_lang_req}. Do NOT claim the action is already done."
    )


# ── Strict Voice Confirmation Matcher (Phase 1, 2, 5, 6) ─────────────────────

_CANCEL_RE = re.compile(
    r"(?:^|\b)(?:"
    r"cancel(?:\s+(?:it|that|this|sending|send|email|mail|shutdown|shut\s+down|restart|reboot|sleep|pannu|pannidu|pannunga|panu|panidu))?|"
    r"no(?:\s+(?:thanks|thank\s+you|cancel|don'?t|do\s+not|stop|never\s*mind))?|"
    r"nope|nah|abort|never\s*mind|nevermind|"
    r"(?:don'?t|do\s+not)\s+(?:do\s+it|proceed|confirm|send(?:\s+it)?|shutdown|shut\s+down|restart|reboot|sleep|put\s+(?:the\s+)?(?:system|pc|computer)\s+to\s+sleep)|"
    r"keep\s+(?:it|the\s+system)\s+awake|"
    r"stop\s+(?:shutdown|restart|sleep|sending)|"
    r"(?:send|mail|email|shutdown|restart|sleep)\s+(?:pannadha|panadha|panna\s*vendam|panna\s*venam|vendam|venam|vena)|"
    r"anuppadha|anuppa\s*(?:vendam|venam|vena)|vendam|venam|pannadha"
    r")(?:\b|$)|"
    r"(?:வேண்டாம்|வேணாம்|வேணா|கேன்சல்(?:\s*(?:பண்ணு|பண்ணிடு|பண்ணுங்க))?|ரத்து\s*செய்|ரத்து\s*பண்ணு|"
    r"அனுப்பாத(?:ே)?|அனுப்ப\s*வேண்டாம்|சென்ட்\s*பண்ணாத(?:ே)?|சென்ட்\s*வேண்டாம்|"
    r"ஷட்டவுன்\s*பண்ணாத(?:ே)?|ஷட்டவுன்\s*வேண்டாம்|ரீஸ்டார்ட்\s*பண்ணாத(?:ே)?|ரீஸ்டார்ட்\s*வேண்டாம்|"
    r"ஸ்லீப்\s*பண்ணாத(?:ே)?|ஸ்லீப்\s*வேண்டாம்|செய்யாத(?:ே)?|பண்ணாத(?:ே)?)",
    re.I,
)

_AMBIGUOUS_RE = re.compile(
    r"^(?:maybe|wait|hold\s+on|one\s+second|just\s+a\s+second|not\s+sure|let\s+me\s+check|hmm+|uh+|um+|"
    r"ஒரு\s+நிமிஷம்|ஒரு\s+நிமிடம்|கொஞ்சம்\s+வெயிட்|வெயிட்\s+பண்ணு|தெரியல)$",
    re.I,
)

_GENERIC_CONFIRM_RE = re.compile(
    r"^(?:"
    r"(?:yes[\s,]+|ok(?:ay)?[\s,]+|please[\s,]+|சரி[\s,]*|ஆமாம்[\s,]*)?"
    r"(?:"
    r"confirm(?:\s+(?:it|that|this|please|now|pannu|pannidu|pannunga|panu|panidu|panni\s*vidu|panni\s*du))?|"
    r"proceed(?:\s+(?:please|now))?|"
    r"go\s+ahead(?:\s+and\s+do\s+it)?|"
    r"do\s+it(?:\s+now)?|"
    r"approve(?:\s+(?:it|that|this))?|"
    r"உறுதிப்படுத்து(?:ங்கள்)?|உறுதி\s*செய்கிறேன்|"
    r"(?:கன்ஃபர்ம்|கன்ஃபார்ம்|கன்பார்ம்|கன்பர்ம்)(?:\s*(?:பண்ணு(?:ங்கள்|ங்க)?|பண்ணிடு|செய்(?:யுங்கள்)?))?|"
    r"(?:சரி|ஆமாம்)[\s,]*(?:கன்ஃபர்ம்|கன்பார்ம்|கன்பர்ம்|உறுதிப்படுத்து|செய்(?:யுங்கள்)?|பண்ணு(?:ங்கள்|ங்க)?|பண்ணிடு)"
    r"))$",
    re.I,
)

_CATEGORY_CONFIRM_PATTERNS: dict[str, re.Pattern] = {
    "power_shutdown": re.compile(
        r"(?:^|\b)(?:"
        r"(?:confirm|proceed(?:\s+with)?)\s+(?:the\s+)?(?:shut\s*down|power\s*off)|"
        r"(?:yes|okay|ok|please|seri|sari)[\s,]+(?:shut\s*down|power\s*off)(?:\s+(?:now|the\s+system|the\s+computer|the\s+pc|pannu|pannidu|pannunga))?|"
        r"(?:shut\s*down|power\s*off)\s+(?:confirm|now|pannidu|pannunga|panidu|panni\s*vidu)"
        r")(?:\b|$)|"
        r"(?:கன்ஃபர்ம்|கன்பார்ம்|கன்பர்ம்|சரி|ஆமாம்)[\s,]*ஷட்டவுன்(?:\s*(?:பண்ணு(?:ங்கள்|ங்க)?|பண்ணிடு|செய்(?:யுங்கள்)?))?|"
        r"ஷட்டவுன்\s*(?:பண்ணிடு|கன்ஃபர்ம்|கன்பார்ம்)",
        re.I,
    ),
    "power_restart": re.compile(
        r"(?:^|\b)(?:"
        r"(?:confirm|proceed(?:\s+with)?)\s+(?:the\s+)?(?:restart|reboot)|"
        r"(?:yes|okay|ok|please|seri|sari)[\s,]+(?:restart|reboot)(?:\s+(?:now|the\s+system|the\s+computer|the\s+pc|pannu|pannidu|pannunga))?|"
        r"(?:restart|reboot)\s+(?:confirm|now|pannidu|pannunga|panidu|panni\s*vidu)"
        r")(?:\b|$)|"
        r"(?:கன்ஃபர்ம்|கன்பார்ம்|கன்பர்ம்|சரி|ஆமாம்)[\s,]*ரீஸ்டார்ட்(?:\s*(?:பண்ணு(?:ங்கள்|ங்க)?|பண்ணிடு|செய்(?:யுங்கள்)?))?|"
        r"ரீஸ்டார்ட்\s*(?:பண்ணிடு|கன்ஃபர்ம்|கன்பார்ம்)",
        re.I,
    ),
    "power_sleep": re.compile(
        r"(?:^|\b)(?:"
        r"(?:confirm|proceed(?:\s+with)?)\s+(?:the\s+)?sleep(?:\s+mode)?|"
        r"(?:yes|okay|ok|please|seri|sari)[\s,]+(?:put\s+(?:the\s+)?(?:system|computer|pc)\s+to\s+)?sleep(?:\s+(?:now|mode|pannu|pannidu))?|"
        r"put\s+(?:the\s+)?(?:system|computer|pc)\s+to\s+sleep(?:\s+now)?|"
        r"sleep(?:\s+mode)?\s+(?:confirm|now|pannidu|pannunga|pottudu)"
        r")(?:\b|$)|"
        r"(?:கன்ஃபர்ம்|கன்பார்ம்|கன்பர்ம்|சரி|ஆமாம்)[\s,]*ஸ்லீப்(?:\s*(?:மோடு|மோட்))?(?:\s*(?:பண்ணு(?:ங்கள்|ங்க)?|பண்ணிடு|போடு|செய்(?:யுங்கள்)?))?|"
        r"ஸ்லீப்(?:\s*(?:மோடு|மோட்))?\s*(?:பண்ணிடு|கன்ஃபர்ம்|கன்பார்ம்)",
        re.I,
    ),
    "gmail_send": re.compile(
        r"(?:^|\b)(?:"
        r"(?:confirm\s+)?(?:(?:the|this|that)\s+)?(?:e?mail|message)\s+(?:send|anuppu|anuppidu|anupidu|anupunga|confirm)(?:\s+(?:it|now|pannu|pannidu|pannunga|panu|panidu|panni\s*vidu|panni\s*du))?|"
        r"(?:confirm\s+)?send(?:\s+(?:it|that|this|the\s+e?mail|e?mail|now|pannu|pannidu|pannunga|panu|panidu|panni\s*vidu|panni\s*du))|"
        r"confirm(?:\s+(?:the\s+)?(?:e?mail|sending|send))(?:\s+(?:pannu|pannidu|pannunga|panu|panidu|it|now))?|"
        r"(?:mail|email)\s+(?:anuppu|anuppidu|anupidu|anupunga)|"
        r"^(?:(?:yes|okay|ok|please|seri|sari)[\s,]*)?(?:send|anuppu|anuppidu|send\s+pannu|send\s+pannidu)$"
        r")(?:\b|$)|"
        r"(?:(?:கன்ஃபர்ம்|கன்ஃபார்ம்|கன்பார்ம்|கன்பர்ம்)[\s,]*)?(?:மெயில்|மின்னஞ்சல்|இமெயில்|மெயிலை)?\s*(?:அனுப்பிடு|அனுப்பு(?:ங்கள்|ங்க)?|சென்ட்\s*(?:பண்ணிடு|பண்ணு(?:ங்கள்|ங்க)?))",
        re.I,
    ),
}


def evaluate_voice_confirmation(
    utterance: str,
    *,
    turn_id: str = "",
    min_confirm_age_s: float = 1.8,
) -> VoiceConfirmDecision:
    """Strictly match a user voice utterance against the currently active pending confirmation.

    Safety guarantees:
      - Returns `no_pending` when no confirmation popup is open.
      - NEVER allows the SAME voice turn that opened the popup to confirm it!
      - NEVER allows voice confirmation within `min_confirm_age_s` seconds of opening the popup
        (prevents the request turn's delayed turn_complete from self-confirming Shutdown/Restart/Sleep!).
      - NEVER accepts casual 'yes' inside unrelated conversation (e.g. 'yes I like movies').
      - ALWAYS checks cancellation/negation BEFORE confirmation ('don't shutdown' -> cancel!).
      - Cross-checks action verbs so 'confirm restart' can NEVER confirm a pending shutdown!
      - Keeps popup open and asks for clarification on ambiguous utterances.
    """
    cur = get_pending()
    if cur is None:
        return VoiceConfirmDecision(decision="no_pending")

    # HARD GUARD 1: The voice turn that created this confirmation popup can NEVER confirm/cancel it!
    if turn_id and cur.created_turn_id and turn_id == cur.created_turn_id:
        return VoiceConfirmDecision(
            decision="unrelated",
            confirmation_id=cur.confirmation_id,
            category=cur.category,
            reason="Same turn that opened this confirmation popup cannot confirm it.",
        )

    raw = (utterance or "").strip()
    if not raw:
        return VoiceConfirmDecision(decision="unrelated", confirmation_id=cur.confirmation_id, category=cur.category)

    norm = re.sub(r"\s+", " ", raw).strip(" .!?,;:\"'")
    low = norm.lower()
    words = norm.split()
    age_s = max(0.0, time.monotonic() - cur.at)

    # 1. Explicit cancellation / negation ALWAYS wins first (and must be short/direct, not a huge unrelated story)
    if _CANCEL_RE.search(norm) and len(words) <= 9:
        # Avoid false cancel on unrelated statements like "no I was asking about Python"
        if low.startswith(("no ", "no,")) and len(words) >= 5 and not any(
            k in low for k in ("cancel", "don't", "dont", "do not", "stop", "send", "shutdown", "shut down", "restart", "sleep", "abort")
        ):
            return VoiceConfirmDecision(
                decision="unrelated",
                confirmation_id=cur.confirmation_id,
                category=cur.category,
                reason="Unrelated sentence starting with 'no'.",
            )
        return VoiceConfirmDecision(
            decision="cancel",
            confirmation_id=cur.confirmation_id,
            category=cur.category,
            reason=f"Matched voice cancellation: {norm!r}",
        )

    # HARD GUARD 2: A confirmation popup that JUST opened (< min_confirm_age_s) cannot be
    # auto-confirmed by trailing voice audio from the initial request turn!
    if min_confirm_age_s > 0.0 and age_s < min_confirm_age_s:
        return VoiceConfirmDecision(
            decision="unrelated",
            confirmation_id=cur.confirmation_id,
            category=cur.category,
            reason=f"Popup opened {age_s:.2f}s ago (< {min_confirm_age_s:.1f}s cooldown); waiting for fresh user confirmation.",
        )

    # 2. Ambiguous hesitation while popup is open
    if _AMBIGUOUS_RE.match(norm):
        return VoiceConfirmDecision(
            decision="ambiguous",
            confirmation_id=cur.confirmation_id,
            category=cur.category,
            reason=f"Ambiguous response: {norm!r}",
            clarification_prompt=_localized_phrase("ambiguous", cur.category, cur.title),
        )

    # 3. Cross-category mismatch check (e.g. saying "confirm restart" while Shutdown popup is open!)
    if len(words) <= 10:
        for other_cat, pat in _CATEGORY_CONFIRM_PATTERNS.items():
            if other_cat != cur.category and pat.search(norm):
                return VoiceConfirmDecision(
                    decision="ambiguous",
                    confirmation_id=cur.confirmation_id,
                    category=cur.category,
                    reason=f"Utterance matched {other_cat}, but active popup is {cur.category}.",
                    clarification_prompt=_localized_phrase("ambiguous", cur.category, cur.title),
                )

        # 4. Exact category-specific confirmation match (English, Tamil & Tanglish phrases like "confirm mail send pannidu")
        cat_pat = _CATEGORY_CONFIRM_PATTERNS.get(cur.category)
        if cat_pat is not None and cat_pat.search(norm):
            return VoiceConfirmDecision(
                decision="confirm",
                confirmation_id=cur.confirmation_id,
                category=cur.category,
                reason=f"Matched {cur.category} voice confirmation: {norm!r}",
            )

    # 5. Generic explicit confirmation ("Confirm", "Yes, confirm", "Proceed", "Confirm pannidu", "உறுதிப்படுத்து")
    if _GENERIC_CONFIRM_RE.match(norm):
        return VoiceConfirmDecision(
            decision="confirm",
            confirmation_id=cur.confirmation_id,
            category=cur.category,
            reason=f"Matched generic voice confirmation: {norm!r}",
        )

    # 6. Bare standalone "yes" / "ok" / "sure" is deliberately treated as AMBIGUOUS (not silent confirm!)
    #    so an accidental "yes" NEVER triggers shutdown/restart/sleep/email send!
    if low in ("yes", "yeah", "yep", "ok", "okay", "sure", "fine", "ஆமாம்", "ஆமா", "சரி"):
        return VoiceConfirmDecision(
            decision="ambiguous",
            confirmation_id=cur.confirmation_id,
            category=cur.category,
            reason=f"Bare '{norm}' is too ambiguous for irreversible confirmation.",
            clarification_prompt=_localized_phrase("ambiguous", cur.category, cur.title),
        )

    return VoiceConfirmDecision(
        decision="unrelated",
        confirmation_id=cur.confirmation_id,
        category=cur.category,
        reason="Unrelated speech while confirmation popup is open.",
    )


def resolve(
    accepted: bool,
    *,
    source: str = "mouse",
    confirmation_id: Optional[str] = None,
    sync: bool = False,
    silent_speak: bool = False,
) -> dict[str, Any]:
    """Atomically resolve the active pending confirmation from EITHER mouse click OR voice command.

    - Race-safe: if mouse & voice arrive simultaneously, ONLY the first executes; the second returns `already_resolved=True`.
    - Permanently locks cancelled IDs so a cancelled action can NEVER execute afterward.
    - Runs the stored action on a worker thread (or synchronously when `sync=True` in tests) and
      reports consistent status to UI, Activity Log, and voice callback.
    """
    global _pending

    with _lock:
        if confirmation_id and confirmation_id in _cancelled_ids:
            return {
                "ok": False,
                "already_resolved": True,
                "state": ConfirmationState.CANCELLED.value,
                "error": "This confirmation was already cancelled and cannot be executed.",
            }

        stale = _expire_if_stale_locked()
        if stale is not None:
            _hide_banner()
            _log(f"SYS: Confirmation expired — {stale.title}")
            _speak(_localized_phrase("expired", stale.category, stale.title))
            return {
                "ok": False,
                "expired": True,
                "state": ConfirmationState.EXPIRED.value,
                "confirmation_id": stale.confirmation_id,
                "message": stale.result_text,
            }

        p = _pending
        if p is None or p.state != ConfirmationState.CONFIRMATION_PENDING:
            return {
                "ok": False,
                "already_resolved": True,
                "state": ConfirmationState.IDLE.value,
                "message": "No active confirmation is waiting.",
            }

        if confirmation_id and p.confirmation_id != confirmation_id:
            return {
                "ok": False,
                "id_mismatch": True,
                "state": p.state.value,
                "active_confirmation_id": p.confirmation_id,
                "message": f"Confirmation ID mismatch (active={p.confirmation_id}, got={confirmation_id}).",
            }

        # Atomically claim & clear _pending so NO duplicate execution can ever occur!
        _pending = None
        p.resolved_by = source
        p.resolved_at = time.monotonic()

        if not accepted:
            p.state = ConfirmationState.CANCELLED
            p.verified = True
            p.result_text = f"Cancelled ({source}): {p.title}"
            _cancelled_ids.add(p.confirmation_id)
            p.done_event.set()
            _archive_locked(p)
        else:
            p.state = ConfirmationState.CONFIRMED
            _archive_locked(p)

    # Always tear down the HUD banner immediately regardless of source (voice OR mouse!)
    _hide_banner()

    if not accepted:
        _log(f"SYS: [CANCELLED] ({p.confirmation_id}, via {source}) — {p.title}")
        _speak(_localized_phrase("cancelled", p.category, p.title))
        if _on_resolved_cb:
            try:
                _on_resolved_cb(p)
            except Exception:
                pass
        return {
            "ok": True,
            "accepted": False,
            "state": ConfirmationState.CANCELLED.value,
            "confirmation_id": p.confirmation_id,
            "task_id": p.task_id,
            "category": p.category,
            "resolved_by": source,
            "message": p.result_text,
        }

    # Accepted -> transition CONFIRMED -> EXECUTING -> COMPLETED_AND_VERIFIED / FAILED
    def _worker() -> dict[str, Any]:
        with _lock:
            p.state = ConfirmationState.EXECUTING
        _log(f"SYS: [EXECUTING] ({p.confirmation_id}, confirmed via {source}) — {p.title}")
        if p.announce_before_run and not silent_speak:
            _speak(p.announce_before_run)
        try:
            raw_res = p.run()
            ok_exec = True
            msg_exec = ""
            if isinstance(raw_res, dict):
                ok_exec = bool(raw_res.get("ok", True))
                msg_exec = str(raw_res.get("message") or raw_res.get("error") or ("Done." if ok_exec else "Failed."))
            else:
                msg_exec = str(raw_res or "Done.").strip()
                if msg_exec.lower().startswith(("failed", "error:", "could not", "duplicate send prevented")):
                    ok_exec = False
            with _lock:
                p.state = ConfirmationState.COMPLETED_AND_VERIFIED if ok_exec else ConfirmationState.FAILED
                p.verified = ok_exec
                p.result_text = msg_exec
            p.done_event.set()
            tag = "COMPLETED_AND_VERIFIED" if ok_exec else "FAILED"
            _log(f"SYS: [{tag}] ({p.confirmation_id}) {p.title} — {msg_exec[:200]}")
            if not silent_speak:
                if not ok_exec:
                    _speak(f"Failed: {msg_exec}")
                elif not p.announce_before_run:
                    _speak(msg_exec)
            if _on_resolved_cb:
                try:
                    _on_resolved_cb(p)
                except Exception:
                    pass
            return {
                "ok": ok_exec,
                "accepted": True,
                "state": p.state.value,
                "confirmation_id": p.confirmation_id,
                "task_id": p.task_id,
                "category": p.category,
                "resolved_by": source,
                "result": raw_res,
                "message": msg_exec,
            }
        except Exception as exc:
            with _lock:
                p.state = ConfirmationState.FAILED
                p.verified = False
                p.result_text = f"{p.title} failed: {exc}"
            p.done_event.set()
            _log(f"ERR: [FAILED] ({p.confirmation_id}) {p.title} — {exc}")
            if not silent_speak:
                _speak(f"Failed: {p.title} — {exc}")
            if _on_resolved_cb:
                try:
                    _on_resolved_cb(p)
                except Exception:
                    pass
            return {
                "ok": False,
                "accepted": True,
                "state": ConfirmationState.FAILED.value,
                "confirmation_id": p.confirmation_id,
                "task_id": p.task_id,
                "error": str(exc),
            }

    if sync:
        return _worker()

    threading.Thread(
        target=_worker,
        daemon=True,
        name=f"confirm-{p.key}",
    ).start()
    return {
        "ok": True,
        "accepted": True,
        "state": ConfirmationState.CONFIRMED.value,
        "confirmation_id": p.confirmation_id,
        "task_id": p.task_id,
        "category": p.category,
        "resolved_by": source,
        "message": f"Confirmed '{p.title}' via {source}; executing now.",
    }
