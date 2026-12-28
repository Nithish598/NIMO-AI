"""
core/task_understanding_agent.py — PHASE 34: Accurate Task Understanding & Command Differentiation.

Creates an explicit, structured `CommandSpec` dynamically from natural-language user
requests BEFORE execution so ULTRON NEVER confuses:
  - Absolute values ("Set volume to 50", "Half volume", "Brightness 100") vs
    Relative changes ("Increase volume by 10", "Decrease brightness a little")
  - ON vs OFF, Enable vs Disable, Mute vs Unmute, Open vs Close, Minimize vs Maximize
  - Save vs Save As, Refresh vs Restart, Delete vs Cancel
  - Scroll vs Browser Zoom vs Windows Display Scaling vs Desktop Magnification
  - Chrome Type ("type What is Python") vs Append ("add What is OpenAI") vs Search ("search ...")
  - Ambiguous instructions (returns `ambiguous=True` with one short clarification — never guesses opposite!)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from core.windows_settings_navigator import resolve_settings_destination


@dataclass
class CommandSpec:
    domain: str
    operation: str
    target: str = ""
    value: Any = None
    value_type: str = "none"  # absolute_percent | relative_delta | boolean_state | enum | text | none
    submit_mode: str = "none"  # type_only | append | replace | submit | none
    expected_result: str = ""
    verification_method: str = ""
    ambiguous: bool = False
    clarification_prompt: str = ""
    raw_text: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "operation": self.operation,
            "target": self.target,
            "value": self.value,
            "value_type": self.value_type,
            "submit_mode": self.submit_mode,
            "expected_result": self.expected_result,
            "verification_method": self.verification_method,
            "ambiguous": self.ambiguous,
            "clarification_prompt": self.clarification_prompt,
            "raw_text": self.raw_text,
            "extra": self.extra,
        }


_WORD_NUMBERS: dict[str, int] = {
    "zero": 0, "minimum": 0, "min": 0, "lowest": 0, "silent": 0,
    "quarter": 25,
    "half": 50, "mid": 50, "middle": 50,
    "full": 100, "maximum": 100, "max": 100, "highest": 100, "hundred": 100,
}


def _extract_number(text: str) -> Optional[int]:
    m = re.search(r"\b(\d{1,3})\s*%?", text)
    if m:
        return int(m.group(1))
    low = text.lower()
    for word, val in _WORD_NUMBERS.items():
        if re.search(rf"\b{word}\b", low):
            return val
    return None


def _is_question_status(low: str) -> bool:
    return bool(
        low.endswith("?")
        or re.search(r"^(?:is|are|check|what(?:'s|\s+is)|get|current|show\s+current)\b", low)
        or "status" in low
    )


def _detect_on_off(low: str) -> Optional[bool]:
    # Check explicit OFF/DISABLE first to avoid substring pitfalls
    if re.search(r"\b(?:turn\s+off|switch\s+off|disable|deactivate|off)\b", low) and not re.search(r"\b(?:turn\s+on|switch\s+on|enable)\b", low):
        return False
    if re.search(r"\b(?:turn\s+on|switch\s+on|enable|activate|on)\b", low) and not re.search(r"\b(?:turn\s+off|switch\s+off|disable)\b", low):
        return True
    # Handle phrasing like "turn wi-fi off" / "turn wi-fi on"
    if re.search(r"\b(?:off|disable)\s*$", low):
        return False
    if re.search(r"\b(?:on|enable)\s*$", low):
        return True
    return None


def parse_command_spec(raw_text: str) -> Optional[CommandSpec]:
    """Dynamically parse a natural-language command into an unambiguous CommandSpec."""
    text = (raw_text or "").strip()
    if not text:
        return None
    low = re.sub(r"\s+", " ", text.lower()).strip()

    # ── 0. IMMEDIATE EMERGENCY INTERRUPT (Phase 12) ──────────────────────────
    if re.match(r"^(?:stop|cancel|halt|enough|abort(?:\s+current\s+task)?|stop\s+automation)\s*[.!?]*$", low):
        return CommandSpec(
            domain="emergency_stop", operation="stop_all", target="Active automation",
            expected_result="Immediately stopped active automation and released held inputs",
            verification_method="EmergencyStop + release_all_inputs", raw_text=text,
        )

    # ── 1. AUDIO & VOLUME (Phase 3 & 27 — English + Tamil + Tanglish!) ───────
    # Strictly exclude YouTube/video volume & YouTube search microphone (Section 12)!
    if re.search(r"(?:\b(?:volume|sound|audio|speaker|speakers|microphone|mic|mute|unmute)\b|வால்யூம்|சவுண்ட்|மியூட்)", low) and not re.search(r"\b(?:youtube|video|search\s+bar)\b", low):
        # Settings open?
        if re.search(r"\b(?:open|show|go\s+to)\b", low) and re.search(r"\b(?:sound|audio|microphone|mic|speaker)\s+settings?\b", low):
            sec = "microphone" if re.search(r"\b(?:microphone|mic)\b", low) else ("speakers" if "speaker" in low else "sound")
            return CommandSpec(
                domain="windows_settings", operation="open_settings", target=sec, value="sound",
                value_type="enum", expected_result="Windows Sound settings visible",
                verification_method="Settings window UIA + OCR heading check", raw_text=text,
            )

        flow = "input" if re.search(r"\b(?:microphone|mic)\b", low) else "output"
        target_label = "Default input device (microphone)" if flow == "input" else "Default output device (speakers)"

        if re.search(r"\b(?:list|identify|show|what)\b.*\b(?:output|input|audio|speaker|microphone)\s+devices?\b", low):
            return CommandSpec(
                domain="windows_audio", operation="list_devices", target="audio_devices",
                expected_result="Active output and input audio devices enumerated",
                verification_method="Core Audio device enumeration", raw_text=text,
            )

        # Unmute MUST be checked before mute (substring!)
        if re.search(r"\bunmute\b|மியூட்\s*எடு", low):
            return CommandSpec(
                domain="windows_audio", operation="set_mute", target=target_label, value=False,
                value_type="boolean_state", expected_result=f"{target_label} is unmuted",
                verification_method="Core Audio GetMute() == False", raw_text=text, extra={"flow": flow},
            )
        if re.search(r"\bmute\b|மியூட்", low):
            return CommandSpec(
                domain="windows_audio", operation="set_mute", target=target_label, value=True,
                value_type="boolean_state", expected_result=f"{target_label} is muted",
                verification_method="Core Audio GetMute() == True", raw_text=text, extra={"flow": flow},
            )

        if _is_question_status(low) and ("volume" in low or "வால்யூம்" in low):
            return CommandSpec(
                domain="windows_audio", operation="get_volume", target=target_label,
                expected_result="Current exact volume percentage read",
                verification_method="Core Audio GetMasterVolumeLevelScalar()", raw_text=text, extra={"flow": flow},
            )

        # Relative increase/decrease vs absolute set (English + Tamil + Tanglish)!
        is_inc = bool(re.search(r"(?:\b(?:increase|raise|turn\s+up|volume\s+up|louder|boost|higher|kootu|athigam|ethu|jaasthi)\b|கூட்டு|அதிகம்|ஏத்து)", low))
        is_dec = bool(re.search(r"(?:\b(?:decrease|lower|reduce|turn\s+down|volume\s+down|quieter|softer|kammi|kurai|korai)\b|குறை|கம்மி)", low))
        num = _extract_number(low)

        if is_inc and not is_dec:
            delta = num if (num is not None and re.search(r"\bby\s+\d+|\+\s*\d+|\d+\s*%?", low)) else (5 if "little" in low else (20 if "lot" in low else 10))
            return CommandSpec(
                domain="windows_audio", operation="change_volume", target=target_label, value=abs(delta),
                value_type="relative_delta", expected_result=f"{target_label} increased by {abs(delta)}%",
                verification_method="Core Audio scalar readback", raw_text=text, extra={"flow": flow},
            )
        if is_dec and not is_inc:
            delta = num if (num is not None and re.search(r"\bby\s+\d+|-\s*\d+|\d+\s*%?", low)) else (5 if "little" in low else (20 if "lot" in low else 10))
            return CommandSpec(
                domain="windows_audio", operation="change_volume", target=target_label, value=-abs(delta),
                value_type="relative_delta", expected_result=f"{target_label} decreased by {abs(delta)}%",
                verification_method="Core Audio scalar readback", raw_text=text, extra={"flow": flow},
            )
        if num is not None and ("volume" in low or "வால்யூம்" in low or "sound" in low or "சவுண்ட்" in low):
            pct = max(0, min(100, int(num)))
            return CommandSpec(
                domain="windows_audio", operation="set_volume", target=target_label, value=pct,
                value_type="absolute_percent", expected_result=f"{target_label} equals {pct}%",
                verification_method="Core Audio GetMasterVolumeLevelScalar() == target", raw_text=text, extra={"flow": flow},
            )
        if low in ("volume", "change volume", "adjust volume"):
            return CommandSpec(
                domain="windows_audio", operation="ambiguous", target=target_label,
                ambiguous=True, clarification_prompt="What volume level (0–100%) or adjustment (increase/decrease/mute) would you like?",
                raw_text=text,
            )

    # ── 1C. WINDOWS 11 BATTERY SAVER / ENERGY SAVER (Phase 2 Upgrade) ────────
    if re.search(r"\b(?:battery\s*saver|energy\s*saver|power\s*saver)\b", low):
        if _is_question_status(low):
            return CommandSpec(
                domain="windows_battery_saver", operation="get_battery_saver", target="Battery Saver",
                expected_result="Live Windows Battery Saver state read",
                verification_method="Win32 GetSystemPowerStatus()", raw_text=text,
            )
        st_bs = _detect_on_off(low)
        if st_bs is not None:
            return CommandSpec(
                domain="windows_battery_saver", operation="set_battery_saver", target="Battery Saver",
                value=st_bs, value_type="boolean_state",
                expected_result=f"Battery Saver turned {'On' if st_bs else 'Off'}",
                verification_method="Energy Saver ToggleSwitch + Win32 GetSystemPowerStatus()", raw_text=text,
            )

    # ── 1E. TARGETED NOTEPAD REPLACE / DELETE (Phase 3 & 4) ──────────────────
    m_np_rep = re.match(r"^(?:please\s+)?replace\s+(?:only\s+)?['\"]?(.+?)['\"]?\s+with\s+['\"]?(.+?)['\"]?(?:\s+in\s+notepad)?\s*[.!?]*$", text, re.I)
    if (
        m_np_rep
        and not re.search(r"\bin\s+(?:google\s+)?chrome\b", low)
        and not re.search(r"\b(?:all|existing|everything|previous\s+sentence|last\s+sentence|search\s+text|search\s+bar|search)\b", m_np_rep.group(1).lower())
    ):
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_replace_text",
            target=m_np_rep.group(1).strip(), value=m_np_rep.group(2).strip(), value_type="text",
            expected_result=f"Replaced only '{m_np_rep.group(1).strip()}' with '{m_np_rep.group(2).strip()}'",
            verification_method="Notepad buffer readback verified", raw_text=text,
        )
    m_np_del = re.match(r"^(?:please\s+)?delete\s+only\s+['\"]?(.+?)['\"]?(?:\s+in\s+notepad|\s+from\s+notepad)?\s*[.!?]*$", text, re.I)
    if m_np_del:
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_delete_text",
            target=m_np_del.group(1).strip(), value=m_np_del.group(1).strip(), value_type="text",
            expected_result=f"Deleted only '{m_np_del.group(1).strip()}'",
            verification_method="Notepad buffer readback verified", raw_text=text,
        )

    # ── 1B. MOBILE HOTSPOT (Phase 6 — English + Tamil + Tanglish!) ───────────
    if re.search(r"(?:\b(?:mobile\s+)?hot\s*spot\b|\bhospot\b|ஹாட்ஸ்பாட்)", low):
        if "settings" in low and re.search(r"\b(?:open|show|go\s+to)\b", low):
            return CommandSpec(
                domain="windows_hotspot", operation="open_hotspot_settings", target="Mobile Hotspot settings",
                value="mobile_hotspot", value_type="enum", expected_result="Mobile Hotspot settings opened",
                verification_method="Settings page check", raw_text=text,
            )
        if _is_question_status(low):
            return CommandSpec(
                domain="windows_hotspot", operation="get_hotspot", target="Mobile Hotspot",
                expected_result="Live Mobile Hotspot operational state read",
                verification_method="WinRT NetworkOperatorTetheringManager state", raw_text=text,
            )
        st = _detect_on_off(low)
        if st is None:
            if re.search(r"\b(?:off\s+pannu|stop|close|bandh)\b|ஆஃப்", low):
                st = False
            elif re.search(r"\b(?:on\s+pannu|start|podu)\b|ஆன்", low):
                st = True
        if st is not None:
            return CommandSpec(
                domain="windows_hotspot", operation="set_hotspot", target="Mobile Hotspot", value=st,
                value_type="boolean_state", expected_result=f"Mobile Hotspot is {'On' if st else 'Off'}",
                verification_method="WinRT TetheringOperationalState readback", raw_text=text,
            )
        return CommandSpec(
            domain="windows_hotspot", operation="ambiguous", target="Mobile Hotspot",
            ambiguous=True, clarification_prompt="Should I turn Mobile Hotspot ON, OFF, or check its status?", raw_text=text,
        )

    # ── 1B-2. COMPLETE PRECISION YOUTUBE, SHORTS, SEARCH COMPOSITION & CHAINS ──
    # MUST run BEFORE generic `m_click` and generic Chrome search!

    # 0) Section 17: Natural Multi-Command YouTube/Player Chains
    # e.g. "Open YouTube, search GTA 6, and play the second video"
    # e.g. "Pause the video, set speed to 2x, change quality to 1080p and make it fullscreen"
    if ("," in text or re.search(r"\b(?:and\s+then|then)\b", low) or (re.search(r"\band\b", low) and re.search(r"\b(?:open\s+youtube|search|play|pause|speed|quality|resolution|fullscreen|like|skip)\b", low))):
        _raw_clauses = [c.strip(" .!?") for c in re.split(r"\s*(?:,\s*(?:and\s+)?|\band\s+then\b|\bthen\b|\band\b)\s*", text, flags=re.I) if c.strip(" .!?")]
        if len(_raw_clauses) >= 2:
            from core.youtube_video_clicker import parse_ordinal_number as _p_ord
            _chain_steps: list[dict[str, Any]] = []
            _all_yt_clause = True
            for _cl in _raw_clauses:
                _cl_l = _cl.lower().strip()
                if re.match(r"^(?:open|go\s+to)\s+youtube(?:\s+in\s+chrome)?$", _cl_l):
                    _chain_steps.append({"action": "open"})
                elif re.match(r"^search\s+(?:for\s+)?['\"]?(.+?)['\"]?(?:\s+(?:on|in)\s+youtube)?$", _cl_l):
                    _q_c = re.match(r"^search\s+(?:for\s+)?['\"]?(.+?)['\"]?(?:\s+(?:on|in)\s+youtube)?$", _cl, re.I).group(1).strip()
                    _chain_steps.append({"action": "search", "query": _q_c})
                elif re.match(r"^(?:play|open|click)\s+(?:the\s+)?(first|second|third|fourth|fifth|\d+(?:st|nd|rd|th)?)\s+(?:visible\s+)?video$", _cl_l):
                    _n_c = _p_ord(re.match(r"^(?:play|open|click)\s+(?:the\s+)?(\w+)\s+", _cl_l).group(1))
                    if _n_c:
                        _chain_steps.append({"action": "click_video_number", "number": _n_c})
                    else:
                        _all_yt_clause = False
                elif re.match(r"^(pause|play|resume|stop|replay|restart)(?:\s+(?:the\s+)?(?:youtube\s+)?video)?$", _cl_l):
                    _chain_steps.append({"action": re.match(r"^(\w+)", _cl_l).group(1)})
                elif re.match(r"^(?:set|change)\s+(?:video\s+|playback\s+)?speed\s+(?:to\s+)?(normal|\d+(?:\.\d+)?)\s*x?$", _cl_l):
                    _sp_c = re.match(r"^(?:set|change)\s+(?:video\s+|playback\s+)?speed\s+(?:to\s+)?(normal|\d+(?:\.\d+)?)\s*x?$", _cl_l).group(1)
                    _chain_steps.append({"action": "set_speed", "value": _sp_c})
                elif re.match(r"^(?:set|change|switch)\s+(?:the\s+|this\s+)?(?:youtube\s+)?(?:video\s+)?(?:quality|resolution)\s+(?:to\s+)?(144p?|240p?|360p?|480p?|640p?|720p?|1080p?|1440p?|2160p?|4320p?|8k|4k|2k|auto)(?:\s+premium)?$", _cl_l):
                    _rq_c = re.match(r"^(?:set|change|switch)\s+(?:the\s+|this\s+)?(?:youtube\s+)?(?:video\s+)?(?:quality|resolution)\s+(?:to\s+)?(.+)$", _cl_l).group(1).strip()
                    _chain_steps.append({"action": "set_resolution", "resolution": _rq_c})
                elif re.match(r"^(?:make\s+(?:it|the\s+video)\s+|enter\s+)?full\s*screen$", _cl_l):
                    _chain_steps.append({"action": "fullscreen"})
                elif re.match(r"^(?:exit|leave)\s+full\s*screen$", _cl_l):
                    _chain_steps.append({"action": "exit_fullscreen"})
                elif re.match(r"^(?:like|unlike)(?:\s+(?:this|the)\s+(?:video|short))?$", _cl_l):
                    _chain_steps.append({"action": "unlike" if _cl_l.startswith("unlike") else "like"})
                elif re.match(r"^(?:forward|backward|rewind)(?:\s+(\d+))?\s*(?:seconds?|secs?|s)?$", _cl_l):
                    _m_fb = re.match(r"^(forward|backward|rewind)(?:\s+(\d+))?", _cl_l)
                    _chain_steps.append({"action": _m_fb.group(1), "seconds": float(_m_fb.group(2) or 10)})
                elif re.match(r"^(?:mute|unmute)(?:\s+(?:the\s+)?video)?$", _cl_l):
                    _chain_steps.append({"action": "unmute" if _cl_l.startswith("unmute") else "mute"})
                else:
                    _all_yt_clause = False
                    break
            if _all_yt_clause and len(_chain_steps) >= 2:
                return CommandSpec(
                    domain="youtube_video", operation="yt_chain", target="YouTube multi-command chain",
                    value=_chain_steps, value_type="list",
                    expected_result=f"Executed {len(_chain_steps)} chained YouTube steps",
                    verification_method="Per-step dependency-aware verification", raw_text=text,
                )

    # 0B) Phase 2 SEARCH_READY & Section 5 Search Composition State
    # Direct YouTube Search Bar Click / Prepare / Open-and-Wait (English + Tamil/Tanglish — NEVER types hardcoded text!)
    if re.search(
        r"(?:\b(?:click|focus|press|tap|select|open)\s+(?:the\s+)?(?:youtube\s+)?search\s*(?:bar|box|field|input)\b|"
        r"\byoutube\s+search\s*(?:bar|box|field)\s*(?:click|focus|la\s+naan\s+sol\w*|la\s+na\s+sol\w*|click\s+panni|wait)|"
        r"\bsearch\s*(?:bar|box|button)\s*(?:click\s+panni|press\s+na\w*\s+sol\w*|click\s+pannu|la\s+naan\s+sol\w*|la\s+na\s+sol\w*)|"
        r"\b(?:chrome[\s\-]*la\s+)?youtube\s+(?:app\s+)?open\s+panni\s+na\w*\s+sol\w*|"
        r"\bopen\s+youtube(?:\s+in\s+chrome|\s+app)?\s+and\s+(?:search|type)\s+what\s+i\s+(?:am\s+)?say(?:ing)?\b|"
        r"\btype\s+what\s+i\s+(?:am\s+)?say(?:ing)?\s+(?:in(?:to)?\s+)?(?:the\s+)?(?:youtube\s+)?search\s*(?:bar|box)\b|"
        r"(?:சர்ச்\s*(?:பார்|பாக்ஸ்).*(?:கிளிக்|டைப்|வெயிட்))|(?:நான்\s+சொல்\S*.*(?:டைப்|சர்ச்)))",
        low,
    ):
        _t_app = "chrome" if ("chrome" in low) else ("pwa" if ("youtube app" in low or "app open" in low) else "auto")
        _want_open = bool(re.search(r"\bopen\b", low))
        _want_clear = bool(re.search(r"\b(?:clear|erase|clean)\b", low))
        return CommandSpec(
            domain="search_composition",
            operation="focus_search_bar",
            target="YouTube search bar",
            value="",
            value_type="enum",
            expected_result="Focused YouTube search bar and waiting in SEARCH_READY (nothing typed)",
            verification_method="UIA keyboard focus verified",
            raw_text=text,
            extra={"explicit_target": "youtube", "target_app": _t_app, "open_youtube": _want_open or True, "clear_first": _want_clear},
        )

    # Active SEARCH_READY direct dictation (User Decision 2: type-only by default; auto-submit ONLY if user says 'search'/'submit'!)
    try:
        from core.search_composition import get_search_composition_manager as _get_scm_ready
        _scm_r = _get_scm_ready()
        if _scm_r.is_search_ready() and _scm_r.is_active_for_current_tab():
            _is_control_word = bool(re.search(
                r"^(?:please\s+)?(?:cancel|stop|clear|close|scroll|pause|play|resume|mute|unmute|fullscreen|exit\s+fullscreen|volume|speed|quality|like|unlike|switch\s+tab|open\s+chrome|open\s+settings)\b",
                low,
            ))
            if not _is_control_word and not re.match(r"^(?:please\s+)?(?:submit\s+(?:the\s+)?search|search\s+now|search|search\s+pannu)\s*[.!?]*$", low):
                _m_tail_search = re.search(r"\s+(?:search\s+pannu|search\s+panu|search\s+it|and\s+search|search)\s*[.!?]*$", text, re.I)
                _dictated = text[:_m_tail_search.start()].strip() if _m_tail_search else text.strip()
                if _dictated:
                    return CommandSpec(
                        domain="search_composition",
                        operation="compose_type_and_submit" if _m_tail_search else "compose_type",
                        target="YouTube search bar",
                        value=_dictated,
                        value_type="text",
                        expected_result=f"{'Typed and searched' if _m_tail_search else 'Typed verbatim'} '{_dictated}'",
                        verification_method="Search box verified",
                        raw_text=text,
                        extra={"explicit_target": "youtube", "clear_first": True, "submit": bool(_m_tail_search)},
                    )
    except Exception:
        pass

    # Phase 5: Chrome Tab & Window Control ('Close this YouTube tab', 'Close that Chrome tab', 'Close all tabs', 'Minimize/Restore Chrome')
    if re.search(r"\bclose\s+all\s+(?:chrome\s+)?tabs\b|\bellam\s+tabs?\s+close\b", low):
        return CommandSpec(domain="chrome_tabs", operation="close_all_tabs", target="Chrome active window tabs", value="", value_type="enum", expected_result="Closed all tabs in active Chrome window", verification_method="Window closed verified", raw_text=text)
    if re.search(r"\bclose\s+(?:this|the|that)\s+youtube\s+tab\b|\byoutube\s+tab\s+close\b", low):
        return CommandSpec(domain="chrome_tabs", operation="close_website", target="YouTube tab", value="youtube", value_type="text", expected_result="Closed only the YouTube tab", verification_method="Remaining tabs verified", raw_text=text)
    _m_close_site_tab = re.search(r"\bclose\s+(?:this|the|that)\s+([a-z0-9._\-\s]{2,24}?)\s+tab\b", low)
    if _m_close_site_tab:
        _site_nm = _m_close_site_tab.group(1).strip()
        if _site_nm in ("chrome", "current", "active", "browser"):
            return CommandSpec(domain="chrome_tabs", operation="close_tab", target="active Chrome tab", value="", value_type="enum", expected_result="Closed current Chrome tab", verification_method="Tab count decreased", raw_text=text)
        return CommandSpec(domain="chrome_tabs", operation="close_website", target=f"{_site_nm} tab", value=_site_nm, value_type="text", expected_result=f"Closed {_site_nm} tab", verification_method="Tab closed verified", raw_text=text)
    if re.search(r"\b(?:minimize|minimise)\s+chrome\b", low):
        return CommandSpec(domain="chrome_tabs", operation="minimize_chrome", target="Chrome", value="", value_type="enum", expected_result="Minimized Chrome", verification_method="Window state verified", raw_text=text)
    if re.search(r"\b(?:restore|unminimize)\s+chrome\b", low):
        return CommandSpec(domain="chrome_tabs", operation="restore_chrome", target="Chrome", value="", value_type="enum", expected_result="Restored Chrome", verification_method="Window state verified", raw_text=text)
    if re.search(r"\bswitch\s+(?:to\s+)?(?:the\s+)?(?:other|next)\s+chrome\s+window\b|\bswitch\s+between\s+chrome\s+windows\b", low):
        return CommandSpec(domain="chrome_tabs", operation="switch_chrome_window", target="Chrome window", value="", value_type="enum", expected_result="Switched Chrome window", verification_method="Foreground HWND changed", raw_text=text)

    if re.match(r"^(?:please\s+)?cancel\s+(?:the\s+)?search(?:\s+composition)?\s*[.!?]*$", low):
        return CommandSpec(domain="search_composition", operation="compose_cancel", target="search composition", value="", value_type="enum", expected_result="Cancelled search composition", verification_method="Composition state cleared", raw_text=text)
    if re.match(r"^(?:please\s+)?clear\s+(?:the\s+)?(?:youtube\s+)?search(?:\s+(?:bar|box|text|field))?\s*[.!?]*$", low):
        return CommandSpec(domain="search_composition", operation="compose_clear", target="search bar", value="", value_type="enum", expected_result="Cleared search bar", verification_method="Search bar cleared", raw_text=text)
    m_rep_srch = re.match(r"^(?:please\s+)?replace\s+search(?:\s+text)?\s+(?:with\s+)?['\"]?(.+?)['\"]?\s*[.!?]*$", text, re.I)
    if m_rep_srch:
        return CommandSpec(domain="search_composition", operation="compose_replace", target="search bar", value=m_rep_srch.group(1).strip(), value_type="text", expected_result=f"Replaced search text with '{m_rep_srch.group(1).strip()}'", verification_method="Search box verified", raw_text=text)
    if re.match(r"^(?:please\s+)?(?:submit\s+(?:the\s+)?search|search\s+now|search|search\s+pannu|search\s+this)\s*[.!?]*$", low):
        try:
            from core.search_composition import get_search_composition_manager
            if get_search_composition_manager().is_active_for_current_tab():
                return CommandSpec(domain="search_composition", operation="compose_submit", target="active search bar", value="", value_type="enum", expected_result="Submitted composed search query", verification_method="Navigation verified", raw_text=text)
        except Exception:
            pass
    m_comp_cont = re.match(r"^(?:and|or|for)\s+(.+)$", text, re.I)
    if m_comp_cont and not re.search(r"\b(?:scroll|pause|play|stop|close|volume|fullscreen|speed|quality|like|unlike|short)\b", low):
        try:
            from core.search_composition import get_search_composition_manager
            if get_search_composition_manager().is_active_for_current_tab():
                return CommandSpec(domain="search_composition", operation="compose_append", target="active search bar", value=text.strip(), value_type="text", expected_result=f"Appended '{text.strip()}' without submitting", verification_method="Search box text verified", raw_text=text)
        except Exception:
            pass
    m_comp_add = re.match(r"^(?:please\s+)?(?:type|add|append|continue\s+(?:typing|writing))\s+['\"]?(.+?)['\"]?(?:\s+in(?:to)?\s+(?:the\s+)?(youtube\s+search(?:\s+bar)?|address\s+bar|chrome\s+address\s+bar))?\s*[.!?]*$", text, re.I)
    if m_comp_add and not re.search(r"\b(?:notepad|comment|chatgpt|whatsapp|email)\b", low):
        _c_txt = m_comp_add.group(1).strip()
        _c_tgt = (m_comp_add.group(2) or "").strip().lower()
        _exp_t = "chrome_omnibox" if "address" in _c_tgt else ("youtube" if "youtube" in _c_tgt else "")
        try:
            from core.autonomous_computer_use import get_foreground_window_info
            _fg_title = str(get_foreground_window_info().get("title") or "").lower()
            if "chrome" in _fg_title or _exp_t:
                _op_c = "compose_append" if re.match(r"^(?:please\s+)?(?:add|append|continue)\b", low) else "compose_type"
                return CommandSpec(domain="search_composition", operation=_op_c, target=_exp_t or "active search bar", value=_c_txt, value_type="text", expected_result=f"Composed '{_c_txt}' without submitting", verification_method="Search box verified", raw_text=text, extra={"explicit_target": _exp_t})
        except Exception:
            pass

    # 0C) Section 12: YouTube Search Microphone Button
    if re.search(r"\b(?:youtube\s+(?:search\s+)?(?:microphone|mic|voice\s+search)|(?:microphone|mic)\s+(?:icon\s+)?(?:next\s+to|beside)\s+(?:the\s+)?(?:youtube\s+)?search\s+bar|activate\s+youtube\s+voice\s+search)\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_click_microphone", target="YouTube search microphone", value="click_microphone", value_type="enum", expected_result="Clicked YouTube search microphone button", verification_method="Voice search dialog or permission prompt checked", raw_text=text)

    # 0D) Section 15: YouTube Like & Unlike (Normal Videos & Shorts)
    if re.match(r"^(?:please\s+)?(?:remove\s+(?:my\s+)?like(?:\s+from\s+(?:this|the)\s+(?:video|short))?|unlike\s+(?:this|the)\s+(?:youtube\s+)?(?:video|short))\s*[.!?]*$", low):
        return CommandSpec(domain="youtube_video", operation="yt_unlike", target="YouTube Like button", value=False, value_type="boolean_state", expected_result="Removed like from YouTube video/Short", verification_method="Like button state verified", raw_text=text)
    if re.match(r"^(?:please\s+)?like\s+(?:this|the)\s+(?:youtube\s+)?(?:video|short)\s*[.!?]*$", low):
        return CommandSpec(domain="youtube_video", operation="yt_like", target="YouTube Like button", value=True, value_type="boolean_state", expected_result="Liked YouTube video/Short", verification_method="Like button state verified", raw_text=text)

    # 0E) Section 16: Dedicated YouTube Shorts Intelligence
    if re.match(r"^(?:please\s+)?(?:open|play|go\s+to)\s+(?:youtube\s+)?shorts?\s*[.!?]*$", low):
        return CommandSpec(domain="youtube_video", operation="yt_open_shorts", target="YouTube Shorts", value=1, value_type="absolute_percent", expected_result="Opened YouTube Shorts", verification_method="Shorts URL verified", raw_text=text)
    if re.search(r"\b(?:next\s+short|scroll\s+down\s+to\s+(?:the\s+)?next\s+short)\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_shorts_next", target="Next YouTube Short", value="next", value_type="enum", expected_result="Navigated to next YouTube Short", verification_method="Shorts URL changed", raw_text=text)
    if re.search(r"\b(?:previous\s+short|prev\s+short|scroll\s+up\s+to\s+(?:the\s+)?previous\s+short)\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_shorts_previous", target="Previous YouTube Short", value="previous", value_type="enum", expected_result="Navigated to previous YouTube Short", verification_method="Shorts URL changed", raw_text=text)
    if re.match(r"^(?:please\s+)?(pause|play|resume)\s+(?:this|the)\s+short\s*[.!?]*$", low):
        _sh_p = re.match(r"^(?:please\s+)?(pause|play|resume)\b", low).group(1)
        return CommandSpec(domain="youtube_video", operation=f"yt_shorts_{_sh_p}", target="YouTube Short player", value=_sh_p, value_type="enum", expected_result=f"{_sh_p} YouTube Short", verification_method="Short playback state verified", raw_text=text)
    if re.search(r"\b(?:open|show)\s+shorts?\s+comments?\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_shorts_open_comments", target="Shorts comments", value="open_comments", value_type="enum", expected_result="Opened Shorts comments", verification_method="Shorts comments drawer verified", raw_text=text)
    if re.search(r"\bread\s+shorts?\s+comments?\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_shorts_read_comments", target="Shorts comments", value="read_comments", value_type="enum", expected_result="Read Shorts comments", verification_method="Comments extracted", raw_text=text)
    if re.search(r"\b(?:open|click)\s+(?:the\s+)?(?:visible\s+)?shorts?\s+creator(?:\s+profile)?\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_shorts_open_creator", target="Shorts creator profile", value="open_creator", value_type="enum", expected_result="Opened Shorts creator profile", verification_method="Creator profile URL verified", raw_text=text)

    # 0F) Section 13: Right-Hand Recommended Videos on YouTube (ZERO scrolling when visible!)
    if re.search(r"\b(?:right[\s\-]*side|on\s+the\s+right|right\s+hand|right\s+column)\b", low) and re.search(r"\b(?:video|thumbnail|recommended|recommendation)\b", low):
        from core.youtube_video_clicker import parse_ordinal_number as _p_ord2
        _m_ord_r = re.search(r"\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th)\b", low)
        _r_num = _p_ord2(_m_ord_r.group(1)) if _m_ord_r else None
        _clean_r = re.sub(r"\b(?:look\s+at\s+the\s+right\s+side\.?|there\s+is\s+(?:a|an)\s+|open\s+that\s+video\.?|click\s+(?:on\s+)?(?:the\s+|that\s+)?|play\s+(?:the\s+|that\s+)?|on\s+the\s+right(?:\s+side)?|in\s+the\s+right\s+(?:side|column)|right[\s\-]*side|first|1st|second|2nd|third|3rd|fourth|4th|thumbnail|video|recommended|recommendation)\b", " ", text, flags=re.I)
        _clean_r = " ".join(_clean_r.split()).strip(" .!?,;:")
        return CommandSpec(
            domain="youtube_video", operation="yt_click_right_recommendation",
            target=_clean_r or f"right recommendation #{_r_num or 1}",
            value=_clean_r, value_type="text",
            expected_result="Opened visible right-side recommended video directly without scrolling",
            verification_method="Right-column match + watch page change verified", raw_text=text,
            extra={"number": _r_num, "part": "thumbnail"},
        )

    # 1) Explicit YouTube search OR "Search <X>" while active Chrome tab is YouTube!
    m_yt_search_exp = re.match(
        r"^(?:please\s+)?search\s+(?:for\s+)?['\"]?(.+?)['\"]?\s+(?:on|in)\s+youtube\s*[.!?]*$",
        text, re.I,
    )
    if m_yt_search_exp:
        q_yt = m_yt_search_exp.group(1).strip()
        if q_yt:
            return CommandSpec(
                domain="youtube_video", operation="yt_search", target="YouTube search bar",
                value=q_yt, value_type="text",
                expected_result=f"Searched '{q_yt}' inside YouTube search bar",
                verification_method="YouTube results page verified", raw_text=text,
            )

    m_plain_search = re.match(r"^(?:please\s+)?search\s+(?:for\s+)?['\"]?(.+?)['\"]?\s*[.!?]*$", text, re.I)
    if m_plain_search and not re.search(r"\b(?:in\s+chrome|on\s+google|pannu|panu|it|that|this|now)\b", low):
        try:
            from core.autonomous_computer_use import get_foreground_window_info
            _fg_t = str(get_foreground_window_info().get("title") or "").lower()
            if "youtube" in _fg_t:
                q_yt = m_plain_search.group(1).strip()
                if q_yt:
                    return CommandSpec(
                        domain="youtube_video", operation="yt_search", target="YouTube search bar",
                        value=q_yt, value_type="text",
                        expected_result=f"Searched '{q_yt}' inside YouTube search bar (active YouTube tab)",
                        verification_method="YouTube results page verified", raw_text=text,
                    )
        except Exception:
            pass

    # 2) YouTube thumbnail / video title / visual description selection
    m_yt_thumb = re.match(
        r"^(?:please\s+)?(?:click|open|play|select)\s+(?:on\s+)?(?:the\s+)?(.+?)\s+thumbnail\s*[.!?]*$",
        text, re.I,
    )
    if m_yt_thumb:
        tq = m_yt_thumb.group(1).strip()
        if re.search(r"\b(?:video\s+with|with\s+the)\b", tq, re.I):
            return CommandSpec(domain="youtube_video", operation="click_video_description", target=tq, value=tq, value_type="text", expected_result=f"Clicked video matching thumbnail '{tq}'", verification_method="Thumbnail match + watch page verified", raw_text=text, extra={"part": "thumbnail"})
        return CommandSpec(domain="youtube_video", operation="click_thumbnail", target=tq, value=tq, value_type="text", expected_result=f"Clicked '{tq}' YouTube thumbnail", verification_method="Thumbnail click + watch page verified", raw_text=text, extra={"part": "thumbnail"})

    m_yt_vtitle = re.match(
        r"^(?:please\s+)?(?:click|open|play|select)\s+(?:on\s+)?(?:the\s+)?(.+?)\s+video\s+title\s*[.!?]*$",
        text, re.I,
    )
    if m_yt_vtitle:
        tq = m_yt_vtitle.group(1).strip()
        return CommandSpec(domain="youtube_video", operation="click_video_title", target=tq, value=tq, value_type="text", expected_result=f"Clicked '{tq}' video title", verification_method="Title click + watch page verified", raw_text=text, extra={"part": "title"})

    # 3) YouTube playback, seek, speed, resolution, fullscreen, theater, miniplayer, captions, settings, comments
    if re.match(r"^(?:please\s+)?(pause|play|resume|stop|replay|restart)\s+(?:the\s+)?(?:youtube\s+)?video\s*[.!?]*$", low) or low in ("restart video", "pause video", "resume video"):
        _p_act = re.match(r"^(?:please\s+)?(pause|play|resume|stop|replay|restart)\b", low).group(1)
        return CommandSpec(domain="youtube_video", operation=f"yt_{_p_act}", target="YouTube player", value=_p_act, value_type="enum", expected_result=f"YouTube video {_p_act}", verification_method="Player state verified", raw_text=text)

    if re.match(r"^(?:please\s+)?(increase|decrease)\s+(?:the\s+)?(?:youtube\s+)?video\s+volume\s*[.!?]*$", low):
        _v_op = "yt_volume_up" if "increase" in low else "yt_volume_down"
        return CommandSpec(domain="youtube_video", operation=_v_op, target="YouTube player volume", value=_v_op, value_type="enum", expected_result=f"Adjusted YouTube player volume ({_v_op})", verification_method="YouTube volume slider verified", raw_text=text)

    if re.match(r"^(?:please\s+)?(mute|unmute)\s+(?:the\s+)?(?:youtube\s+)?video\s*[.!?]*$", low):
        _m_op = "yt_unmute" if low.startswith(("unmute", "please unmute")) else "yt_mute"
        return CommandSpec(domain="youtube_video", operation=_m_op, target="YouTube player mute", value=_m_op, value_type="enum", expected_result=f"YouTube video {_m_op}", verification_method="YouTube mute button state verified", raw_text=text)

    m_yt_rw_fw = re.match(r"^(?:please\s+)?(rewind|backward|go\s+back(?:ward)?|forward|skip\s+forward|skip\s+back(?:ward)?|fast\s+forward)(?:\s+(?:by\s+)?(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)?)?\s*[.!?]*$", low)
    if m_yt_rw_fw:
        _op = "yt_rewind" if any(k in m_yt_rw_fw.group(1) for k in ("rewind", "back")) else "yt_forward"
        _sec_v = float(m_yt_rw_fw.group(2)) if m_yt_rw_fw.group(2) else 10.0
        return CommandSpec(domain="youtube_video", operation=_op, target="YouTube player", value=_sec_v, value_type="relative_delta", expected_result=f"YouTube {_op} {_sec_v}s", verification_method="Seek slider / currentTime verified", raw_text=text)

    m_yt_seek = re.match(r"^(?:please\s+)?seek\s+(?:video\s+)?to\s+(.+?)\s*[.!?]*$", low)
    if m_yt_seek:
        return CommandSpec(domain="youtube_video", operation="yt_seek", target="YouTube player", value=m_yt_seek.group(1).strip(), value_type="text", expected_result=f"Seeked YouTube video to {m_yt_seek.group(1).strip()}", verification_method="Seek slider / currentTime verified", raw_text=text)

    m_yt_spd = re.match(r"^(?:please\s+)?(?:set|change)\s+(?:youtube\s+)?(?:video\s+|playback\s+)?speed\s+(?:to\s+)?(normal|\d+(?:\.\d+)?)\s*x?\s*[.!?]*$", low) or re.match(r"^(?:please\s+)?(?:playback\s+)?speed\s+(?:to\s+)?(normal|\d+(?:\.\d+)?)\s*x?\s*[.!?]*$", low)
    if m_yt_spd or low in ("normal speed", "normal playback speed"):
        _sv = "normal" if low.startswith("normal") else m_yt_spd.group(1)
        return CommandSpec(domain="youtube_video", operation="yt_set_speed", target="YouTube playback speed", value=_sv, value_type="enum", expected_result=f"Set YouTube playback speed to {_sv}", verification_method="Settings menu / playbackRate verified", raw_text=text)

    m_yt_res = (
        re.match(r"^(?:please\s+)?(?:set|change|switch)\s+(?:the\s+|this\s+)?(?:youtube\s+)?(?:video\s+)?(?:resolution|quality)\s+(?:to\s+)?(144p?|240p?|360p?|480p?|640p?|720p?|1080p?|1440p?|2160p?|4320p?|8k|4k|2k|auto)(?:\s+premium)?\s*[.!?]*$", low)
        or re.match(r"^(?:indha\s+)?(?:video\s+)?(?:quality|resolution)\s+(144p?|240p?|360p?|480p?|640p?|720p?|1080p?|1440p?|2160p?|4320p?|8k|4k|2k|auto)\s*(?:ku|la)?\s*(?:vei|vai|maathu|change\s+pannu|set\s+pannu)?\s*[.!?]*$", low)
    )
    if m_yt_res:
        _res_val = (m_yt_res.group(1) or "").strip() + (" premium" if "premium" in low else "")
        return CommandSpec(domain="youtube_video", operation="yt_set_resolution", target="YouTube quality", value=_res_val, value_type="enum", expected_result=f"Set YouTube resolution to {_res_val}", verification_method="Quality menu verified", raw_text=text)

    if re.match(r"^(?:please\s+)?(?:make\s+(?:the\s+)?video\s+|(enter|exit|leave|toggle)\s+(?:the\s+)?(?:video\s+)?)full\s*screen\s*[.!?]*$", low):
        _fs_st = "exit" if ("exit" in low or "leave" in low) else ("toggle" if "toggle" in low else "enter")
        return CommandSpec(domain="youtube_video", operation="yt_fullscreen", target="YouTube video fullscreen", value=_fs_st, value_type="enum", expected_result=f"YouTube video fullscreen {_fs_st}", verification_method="Player fullscreen button / fullscreenElement verified", raw_text=text)

    if re.match(r"^(?:please\s+)?(?:toggle\s+|enable\s+|disable\s+|exit\s+)?(theater\s+mode|miniplayer)\s*[.!?]*$", low):
        _pm = "theater" if "theater" in low else "miniplayer"
        return CommandSpec(domain="youtube_video", operation=f"yt_{_pm}", target=f"YouTube {_pm}", value="toggle", value_type="enum", expected_result=f"Toggled YouTube {_pm}", verification_method="Player UIA state verified", raw_text=text)

    if re.match(r"^(?:please\s+)?(?:turn\s+(on|off)\s+|enable\s+|disable\s+|toggle\s+)?(?:captions|subtitles)(?:\s+(on|off))?\s*[.!?]*$", low):
        _cs = "on" if ("on" in low or "enable" in low) else ("off" if ("off" in low or "disable" in low) else "toggle")
        return CommandSpec(domain="youtube_video", operation="yt_captions", target="YouTube captions", value=_cs, value_type="enum", expected_result=f"YouTube captions {_cs}", verification_method="Captions button state verified", raw_text=text)

    if re.match(r"^(?:please\s+)?open\s+(?:the\s+)?(?:video\s+)?player\s+settings\s*[.!?]*$", low):
        return CommandSpec(domain="youtube_video", operation="yt_player_settings", target="YouTube player settings", value="open", value_type="enum", expected_result="Opened YouTube player settings menu", verification_method="Settings menu items verified", raw_text=text)

    if re.match(r"^(?:please\s+)?(?:open|scroll\s+(?:down\s+)?to|click|go\s+to)\s+(?:the\s+)?comments?(?:\s+section)?\s*[.!?]*$", low):
        return CommandSpec(domain="youtube_video", operation="yt_open_comments", target="YouTube comments", value="open", value_type="enum", expected_result="Scrolled to YouTube comments section", verification_method="Comments section visible", raw_text=text)

    if re.match(r"^(?:please\s+)?read\s+(?:the\s+)?(?:visible\s+)?comments?\s*[.!?]*$", low):
        return CommandSpec(domain="youtube_video", operation="yt_read_comments", target="YouTube comments", value="read", value_type="enum", expected_result="Read visible YouTube comments", verification_method="Comments extracted", raw_text=text)

    m_yt_comm = re.match(r"^(?:please\s+)?(?:type|write|draft)\s+(?:a\s+)?comment\s+['\"]?(.+?)['\"]?\s*[.!?]*$", text, re.I)
    if m_yt_comm:
        return CommandSpec(domain="youtube_video", operation="yt_type_comment", target="YouTube comment input", value=m_yt_comm.group(1).strip(), value_type="text", expected_result="Typed comment draft without submitting", verification_method="Comment input focused and typed (not submitted)", raw_text=text)

    if re.match(r"^(?:please\s+)?(?:click\s+)?(?:the\s+)?skip(?:\s+(?:the\s+|this\s+)?(?:ad|ads|advertisement))?(?:\s+button)?\s*[.!?]*$", low) or re.search(r"\bskip\s+button\s+is\s+visible\b", low):
        return CommandSpec(domain="youtube_video", operation="yt_skip_ad", target="YouTube Skip button", value="skip_ad", value_type="enum", expected_result="Clicked Skip Ad button", verification_method="Skip button clicked", raw_text=text)

    # 4) Open/switch to N-th Chrome tab ("open the third tab", "switch to second tab")
    m_nth_tab = re.match(r"^(?:please\s+)?(?:open|switch\s+to|go\s+to|select)\s+(?:the\s+)?(first|second|third|fourth|fifth|sixth|seventh|eighth|\d+(?:st|nd|rd|th)?)\s+tab\s*[.!?]*$", low)
    if m_nth_tab:
        from core.youtube_video_clicker import parse_ordinal_number
        t_idx = parse_ordinal_number(m_nth_tab.group(1))
        if t_idx is not None:
            return CommandSpec(domain="chrome_browser", operation="chrome_switch_tab_index", target=f"Chrome tab #{t_idx}", value=t_idx, value_type="absolute_percent", expected_result=f"Switched to Chrome tab #{t_idx}", verification_method="Chrome tab selected", raw_text=text)

    if re.match(
        r"^(?:please\s+)?(?:click|open|play|select)\s+(?:on\s+)?(?:this|that|the\s+pointed)\s+video\s*[.!?]*$",
        low,
    ):
        return CommandSpec(
            domain="youtube_video", operation="click_pointed_video", target="pointed YouTube video",
            value="pointed", value_type="enum",
            expected_result="Clicked exact YouTube video under live mouse cursor and verified watch page",
            verification_method="Cursor bounds containment + post-click video ID / title verification",
            raw_text=text,
        )

    m_yt_num = re.match(
        r"^(?:please\s+)?(?:click|open|play|select)\s+(?:on\s+)?(?:the\s+)?(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th)?)\s+(?:youtube\s+)?video(?:\s+(?:on\s+youtube|in\s+chrome))?\s*[.!?]*$",
        low,
    )
    if m_yt_num:
        from core.youtube_video_clicker import parse_ordinal_number
        vid_num = parse_ordinal_number(m_yt_num.group(1))
        if vid_num is not None:
            return CommandSpec(
                domain="youtube_video", operation="click_video_number", target=f"YouTube video #{vid_num}",
                value=vid_num, value_type="absolute_percent",
                expected_result=f"Clicked visible non-ad/non-Shorts YouTube video #{vid_num} and verified watch page",
                verification_method="Fresh viewport reading order + post-click video ID / title verification",
                raw_text=text,
            )

    m_yt_title = (
        re.match(
            r"^(?:please\s+)?(?:click|open|play|select)\s+(?:on\s+)?(?:the\s+)?(?:youtube\s+)?video\s+(?:titled\s+|called\s+|named\s+)?['\"]?(.+?)['\"]?\s*[.!?]*$",
            text, re.I,
        )
        or re.match(
            r"^(?:please\s+)?(?:click|open|select)\s+(?:on\s+)?['\"](.+?)['\"]\s+(?:youtube\s+)?video\s*[.!?]*$",
            text, re.I,
        )
    )
    if m_yt_title:
        vtitle = m_yt_title.group(1).strip(" \"'.!?")
        if vtitle and vtitle.lower() not in ("this", "that", "next", "previous", "prev", "player"):
            return CommandSpec(
                domain="youtube_video", operation="click_video_title", target=vtitle,
                value=vtitle, value_type="text",
                expected_result=f"Clicked YouTube video matching '{vtitle}' and verified watch page",
                verification_method="Normalized title match + ambiguity guard + post-click verification",
                raw_text=text,
            )

    # ── 1C. REAL-TIME CURSOR MOVEMENT & CLICKING (Phase 5) ───────────────────
    m_move_click = re.search(
        r"\bmove\s+(?:the\s+)?(?:mouse|cursor)\s+(?:to\s+(.+?)\s+)?and\s+(?:(double|right|middle)\s+)?click\s+(?:on\s+)?(?:the\s+)?(.+?)(?:\s+button)?$",
        text, re.I,
    )
    if m_move_click:
        tgt = (m_move_click.group(3) or m_move_click.group(1) or "").strip(" .!?")
        kind = (m_move_click.group(2) or "left").lower()
        if tgt:
            return CommandSpec(
                domain="cursor_control", operation="cursor_click", target=tgt, value=tgt,
                value_type="text", expected_result=f"Cursor moved to and clicked '{tgt}'",
                verification_method="Real cursor arrival + post-click screen change", raw_text=text,
                extra={"button": "right" if kind == "right" else ("middle" if kind == "middle" else "left"), "clicks": 2 if kind == "double" else 1},
            )

    m_move_xy = re.search(
        r"\bmove(?:\s+(?:the\s+)?(?:mouse|cursor))?\s+to\s+(?:coordinates?\s+|position\s+)?\(?(-?\d{1,5})\s*[,\s]\s*(-?\d{1,5})\)?\b",
        low,
    )
    if m_move_xy:
        return CommandSpec(
            domain="cursor_control", operation="cursor_move", target="coordinates",
            value=[int(m_move_xy.group(1)), int(m_move_xy.group(2))], value_type="text",
            expected_result=f"Cursor moved to ({m_move_xy.group(1)}, {m_move_xy.group(2)})",
            verification_method="Win32 GetCursorPos() verification", raw_text=text,
        )

    m_move_to = re.search(
        r"\bmove\s+(?:the\s+)?(?:mouse|cursor)\s+to\s+(?:the\s+)?(.+)$",
        text, re.I,
    ) or re.match(
        r"^(?:please\s+)?move\s+to\s+(?:the\s+)?((?:center|centre|middle)(?:\s+of\s+(?:the\s+)?(?:screen|active\s+window|window|monitor\s*\d*))?|(?:top|bottom|upper|lower)[\s\-]*(?:left|right)(?:\s+corner)?|(?:active\s+window|window|screen)\s+(?:center|centre|middle)|taskbar)\s*[.!?]*$",
        text, re.I,
    )
    if m_move_to:
        tgt = m_move_to.group(1).strip(" .!?")
        if tgt:
            return CommandSpec(
                domain="cursor_control", operation="cursor_move", target=tgt, value=tgt,
                value_type="text", expected_result=f"Cursor moved to '{tgt}'",
                verification_method="Win32 GetCursorPos() verification", raw_text=text,
            )

    m_click = re.match(
        r"^(?:please\s+)?(?:(double|right|middle)[-\s]+)?click\s+(?:on\s+)?(?:the\s+)?(.+?)(?:\s+(?:button|icon|toggle))?\s*[.!?]*$",
        text, re.I,
    )
    if m_click:
        kind = (m_click.group(1) or "left").lower()
        tgt = m_click.group(2).strip(" \"'.!?")
        if tgt:
            return CommandSpec(
                domain="cursor_control", operation="cursor_click", target=tgt, value=tgt,
                value_type="text", expected_result=f"{kind} clicked '{tgt}'",
                verification_method="Real cursor click + post-click screen change", raw_text=text,
                extra={"button": "right" if kind == "right" else ("middle" if kind == "middle" else "left"), "clicks": 2 if kind == "double" else 1},
            )

    # ── 2. AIRPLANE MODE, WI-FI, BLUETOOTH (Phase 26) ────────────────────────
    if re.search(r"\bairplane\s*mode\b", low):
        if "settings" in low and re.search(r"\b(?:open|show)\b", low):
            return CommandSpec(domain="windows_settings", operation="open_settings", target="airplane_mode", value="airplane_mode", value_type="enum", expected_result="Airplane mode settings visible", verification_method="Settings page check", raw_text=text)
        if _is_question_status(low):
            return CommandSpec(domain="windows_radio", operation="get_airplane_mode", target="Airplane Mode", expected_result="Airplane Mode status read", verification_method="SystemRadioState registry readback", raw_text=text)
        st = _detect_on_off(low)
        if st is not None:
            return CommandSpec(domain="windows_radio", operation="set_airplane_mode", target="Airplane Mode", value=st, value_type="boolean_state", expected_result=f"Airplane Mode is {'On' if st else 'Off'}", verification_method="SystemRadioState registry readback", raw_text=text)
        return CommandSpec(domain="windows_radio", operation="ambiguous", target="Airplane Mode", ambiguous=True, clarification_prompt="Should I turn Airplane Mode ON, OFF, or check its status?", raw_text=text)

    if re.search(r"\bwi-?fi\b", low):
        if "settings" in low and re.search(r"\b(?:open|show)\b", low):
            return CommandSpec(domain="windows_settings", operation="open_settings", target="wifi", value="wifi", value_type="enum", expected_result="Wi-Fi settings visible", verification_method="Settings page check", raw_text=text)
        if _is_question_status(low):
            return CommandSpec(domain="windows_radio", operation="get_wifi", target="Wi-Fi adapter", expected_result="Wi-Fi radio status read", verification_method="WinRT Radio.State readback", raw_text=text)
        st = _detect_on_off(low)
        if st is not None:
            return CommandSpec(domain="windows_radio", operation="set_wifi", target="Wi-Fi adapter", value=st, value_type="boolean_state", expected_result=f"Wi-Fi radio is {'On' if st else 'Off'}", verification_method="WinRT Radio.State readback", raw_text=text)
        return CommandSpec(domain="windows_radio", operation="ambiguous", target="Wi-Fi", ambiguous=True, clarification_prompt="Should I turn Wi-Fi ON, OFF, or check Wi-Fi status?", raw_text=text)

    if re.search(r"\bbluetooth\b", low):
        if "settings" in low and re.search(r"\b(?:open|show)\b", low):
            return CommandSpec(domain="windows_settings", operation="open_settings", target="bluetooth", value="bluetooth", value_type="enum", expected_result="Bluetooth settings visible", verification_method="Settings page check", raw_text=text)
        if _is_question_status(low) or re.search(r"\b(?:devices?|available|paired)\b", low):
            return CommandSpec(domain="windows_radio", operation="get_bluetooth", target="Bluetooth radio", expected_result="Bluetooth radio status and devices read", verification_method="WinRT Radio.State + PnP device list", raw_text=text)
        st = _detect_on_off(low)
        if st is not None:
            return CommandSpec(domain="windows_radio", operation="set_bluetooth", target="Bluetooth radio", value=st, value_type="boolean_state", expected_result=f"Bluetooth radio is {'On' if st else 'Off'}", verification_method="WinRT Radio.State readback", raw_text=text)
        return CommandSpec(domain="windows_radio", operation="ambiguous", target="Bluetooth", ambiguous=True, clarification_prompt="Should I turn Bluetooth ON, OFF, or check its status?", raw_text=text)

    # ── 3. NIGHT LIGHT & DARK/LIGHT MODE (Phase 29) ──────────────────────────
    if re.search(r"\b(?:night\s*light|eye\s*comfort)\b", low):
        if "settings" in low and re.search(r"\b(?:open|show)\b", low):
            return CommandSpec(domain="windows_settings", operation="open_settings", target="night_light", value="night_light", value_type="enum", expected_result="Night Light settings visible", verification_method="Settings page check", raw_text=text)
        if _is_question_status(low):
            return CommandSpec(domain="windows_display", operation="get_night_light", target="Night Light", expected_result="Night Light status read", verification_method="CloudStore state readback", raw_text=text)
        st = _detect_on_off(low)
        if st is not None:
            return CommandSpec(domain="windows_display", operation="set_night_light", target="Night Light", value=st, value_type="boolean_state", expected_result=f"Night Light is {'On' if st else 'Off'}", verification_method="CloudStore / Quick Settings state readback", raw_text=text)

    if re.search(r"\b(?:dark\s*mode|light\s*mode)\b", low) and "settings" not in low:
        if "light mode" in low:
            want_mode = "dark" if re.search(r"\b(?:turn\s+off|disable|off)\b", low) else "light"
        else:
            want_mode = "light" if re.search(r"\b(?:turn\s+off|disable|off)\b", low) else "dark"
        return CommandSpec(
            domain="windows_display", operation="set_theme", target="Windows Personalization", value=want_mode,
            value_type="enum", expected_result=f"Windows theme is {want_mode} mode",
            verification_method="HKCU Personalize AppsUseLightTheme & SystemUsesLightTheme readback", raw_text=text,
        )

    # ── 4. BRIGHTNESS (Phase 28) ─────────────────────────────────────────────
    if re.search(r"\b(?:brightness|பிரைட்னஸ்)\b", low):
        if _is_question_status(low):
            return CommandSpec(domain="windows_display", operation="get_brightness", target="Display brightness", expected_result="Current brightness read", verification_method="WmiMonitorBrightness readback", raw_text=text)
        is_inc = bool(re.search(r"\b(?:increase|raise|turn\s+up|brighter|higher|up)\b", low))
        is_dec = bool(re.search(r"\b(?:decrease|lower|reduce|dim|turn\s+down|darker|down)\b", low))
        num = _extract_number(low)
        if is_inc and not is_dec:
            delta = num if (num is not None and re.search(r"\bby\s+\d+|\+\s*\d+|\d+\s*%?", low)) else (5 if "little" in low else (20 if "lot" in low else 10))
            return CommandSpec(domain="windows_display", operation="change_brightness", target="Display brightness", value=abs(delta), value_type="relative_delta", expected_result=f"Brightness increased by {abs(delta)}%", verification_method="WmiMonitorBrightness readback", raw_text=text)
        if is_dec and not is_inc:
            delta = num if (num is not None and re.search(r"\bby\s+\d+|-\s*\d+|\d+\s*%?", low)) else (5 if "little" in low else (20 if "lot" in low else 10))
            return CommandSpec(domain="windows_display", operation="change_brightness", target="Display brightness", value=-abs(delta), value_type="relative_delta", expected_result=f"Brightness decreased by {abs(delta)}%", verification_method="WmiMonitorBrightness readback", raw_text=text)
        if num is not None:
            pct = max(0, min(100, int(num)))
            return CommandSpec(domain="windows_display", operation="set_brightness", target="Display brightness", value=pct, value_type="absolute_percent", expected_result=f"Display brightness equals {pct}%", verification_method="WmiMonitorBrightness readback", raw_text=text)

    # ── 5. BROWSER ZOOM vs WINDOWS DISPLAY SCALING (Phase 33.4 & 34) ─────────
    if re.search(r"\b(?:display\s+scal(?:e|ing)|screen\s+scal(?:e|ing)|windows\s+scal(?:e|ing)|dpi\s+scale)\b", low):
        num = _extract_number(low)
        if num is not None:
            return CommandSpec(domain="windows_display", operation="set_display_scale", target="Windows Display Scaling", value=num, value_type="absolute_percent", expected_result=f"Display scale equals {num}%", verification_method="Win32 DisplayConfig DPI readback", raw_text=text)

    # Universal Zoom across Paint, File Manager, VS Code, Antigravity, Chrome, Chrome tabs, YouTube, ChatGPT & ANY app!
    if (re.search(r"\bzoom\b", low) or re.search(r"\bfit\s+to\s+window\b", low)) and not re.search(r"\b(?:display\s+scale|magnifier)\b", low):
        _explicit_paint = bool(re.search(r"\bpaint\b", low))
        _explicit_browser = bool(re.search(r"\b(?:chrome|browser|page|web|tab|youtube|chatgpt|instagram|whatsapp)\b", low))
        _explicit_other_app = bool(re.search(r"\b(?:file\s*(?:manager|explorer)|explorer|vs\s*code|vscode|antigravity|desktop)\b", low))
        _fg_proc = ""
        _fg_title = ""
        try:
            from core.autonomous_computer_use import get_foreground_window_info
            _fg = get_foreground_window_info()
            _fg_proc = str(_fg.get("process") or "").lower()
            _fg_title = str(_fg.get("title") or "").lower()
        except Exception:
            pass

        _use_paint_zoom = _explicit_paint
        _use_browser_zoom = _explicit_browser
        if not (_explicit_paint or _explicit_browser or _explicit_other_app):
            if "mspaint" in _fg_proc:
                _use_paint_zoom = True
            elif "chrome" in _fg_proc or "msedge" in _fg_proc or "firefox" in _fg_proc:
                _use_browser_zoom = True
            elif "python" in _fg_proc or "ultron" in _fg_title:
                try:
                    from core.app_readiness import wait_for_window_ready
                    if wait_for_window_ready("Paint", process_names=("mspaint.exe",), title_patterns=("paint",), timeout_s=0.06, focus=False).ready:
                        _use_paint_zoom = True
                except Exception:
                    pass

        _is_zoom_reset = bool(re.search(r"\b(?:reset\s+zoom|normal\s+zoom|default\s+zoom)\b", low))
        _is_zoom_in = bool(re.search(r"\bzoom\s+(?:in|up|plus|scroll\s+up)\b", low))
        _is_zoom_out = bool(re.search(r"\bzoom\s+(?:out|down|minus|scroll\s+down)\b", low))
        _m_z_pct = re.search(r"\bzoom\s+(?:to\s+)?(\d{2,3})\s*%?", low)

        if _use_paint_zoom:
            if re.search(r"\bfit\s+to\s+window\b", low):
                return CommandSpec(domain="paint_lifecycle", operation="paint_zoom_fit", target="Paint zoom", value=100, value_type="absolute_percent", expected_result="Paint fitted to window", verification_method="Paint status-bar Zoom readback", raw_text=text)
            if _is_zoom_reset:
                return CommandSpec(domain="paint_lifecycle", operation="paint_zoom_reset", target="Paint zoom", value=100, value_type="absolute_percent", expected_result="Paint zoom reset to 100%", verification_method="Paint status-bar Zoom readback", raw_text=text)
            if _m_z_pct:
                pct = max(12, min(800, int(_m_z_pct.group(1))))
                return CommandSpec(domain="paint_lifecycle", operation="paint_zoom_set", target="Paint zoom", value=pct, value_type="absolute_percent", expected_result=f"Paint zoom set to {pct}%", verification_method="Paint status-bar Zoom readback", raw_text=text)
            if _is_zoom_in:
                steps = 2 if re.search(r"\b(?:twice|2\s*times)\b", low) else (3 if "lot" in low else 1)
                return CommandSpec(domain="paint_lifecycle", operation="paint_zoom_in", target="Paint zoom", value=steps, value_type="relative_delta", expected_result="Paint zoomed in", verification_method="Paint status-bar Zoom readback", raw_text=text)
            if _is_zoom_out:
                steps = 2 if re.search(r"\b(?:twice|2\s*times)\b", low) else (3 if "lot" in low else 1)
                return CommandSpec(domain="paint_lifecycle", operation="paint_zoom_out", target="Paint zoom", value=steps, value_type="relative_delta", expected_result="Paint zoomed out", verification_method="Paint status-bar Zoom readback", raw_text=text)

        if _use_browser_zoom and re.search(r"\bzoom\b", low):
            if _is_zoom_reset:
                return CommandSpec(domain="chrome_browser", operation="chrome_zoom", target="Chrome page zoom", value=100, value_type="absolute_percent", expected_result="Chrome page zoom reset to 100%", verification_method="Chrome zoom state", raw_text=text)
            if _m_z_pct:
                pct = int(_m_z_pct.group(1))
                return CommandSpec(domain="chrome_browser", operation="chrome_zoom", target="Chrome page zoom", value=pct, value_type="absolute_percent", expected_result=f"Chrome page zoom equals {pct}%", verification_method="Chrome zoom step calibration", raw_text=text)
            if _is_zoom_in:
                steps = 1 if "little" in low else (3 if "lot" in low else 1)
                return CommandSpec(domain="chrome_browser", operation="chrome_zoom_in", target="Chrome page zoom", value=steps, value_type="relative_delta", expected_result="Chrome zoomed in", verification_method="Chrome zoom shortcut + change", raw_text=text)
            if _is_zoom_out:
                steps = 1 if "little" in low else (3 if "lot" in low else 1)
                return CommandSpec(domain="chrome_browser", operation="chrome_zoom_out", target="Chrome page zoom", value=-steps, value_type="relative_delta", expected_result="Chrome zoomed out", verification_method="Chrome zoom shortcut + change", raw_text=text)

        # Universal Ctrl+Wheel / Ctrl+0 zoom for File Explorer, VS Code, Antigravity, Desktop, and ANY other app!
        _steps_u = 2 if re.search(r"\b(?:twice|2\s*times)\b", low) else (4 if "lot" in low else 2)
        if _is_zoom_reset:
            return CommandSpec(domain="universal_input", operation="universal_zoom", target="Active app", value="reset", value_type="enum", expected_result="Active app zoom reset", verification_method="Ctrl+0 dispatched", raw_text=text, extra={"steps": 1})
        if _is_zoom_in:
            return CommandSpec(domain="universal_input", operation="universal_zoom", target="Active app", value="in", value_type="relative_delta", expected_result="Active app zoomed in", verification_method="Ctrl+Wheel dispatched", raw_text=text, extra={"steps": _steps_u})
        if _is_zoom_out:
            return CommandSpec(domain="universal_input", operation="universal_zoom", target="Active app", value="out", value_type="relative_delta", expected_result="Active app zoomed out", verification_method="Ctrl+Wheel dispatched", raw_text=text, extra={"steps": _steps_u})
        if _m_z_pct:
            pct = max(25, min(400, int(_m_z_pct.group(1))))
            _mode_u = "reset" if pct == 100 else ("in" if pct > 100 else "out")
            _steps_p = max(1, min(8, abs(pct - 100) // 25))
            return CommandSpec(domain="universal_input", operation="universal_zoom", target="Active app", value=_mode_u, value_type="relative_delta", expected_result=f"Zoom adjusted toward {pct}%", verification_method="Ctrl+Wheel dispatched", raw_text=text, extra={"steps": _steps_p})

    # Universal Scroll Up / Down across ALL apps (File Explorer, VS Code, Antigravity, Paint, Chrome, YouTube, ChatGPT, Desktop!)
    if re.search(r"\bscroll\s+(up|down)\b", low) and not re.search(r"\bzoom\b", low):
        _s_dir = "up" if "up" in low else "down"
        _s_amt = 12 if "lot" in low else 6
        return CommandSpec(domain="universal_input", operation="universal_scroll", target="Active app", value=_s_dir, value_type="enum", expected_result=f"Scrolled {_s_dir}", verification_method="Win32 MouseWheel dispatched", raw_text=text, extra={"amount": _s_amt})

    # ── 6. CHROME DICTATION / APPEND / SUBMIT / CLEAR / SEARCH (Phase 33.2 & 33.3) ──
    # 6a. Submit existing Chrome search bar ("search pannu", "search it", "submit", "press enter")
    if re.match(
        r"^(?:please\s+)?(?:search\s+(?:pannu|panu|it|that|now|this)|google\s+pannu|submit(?:\s+it|\s+now)?|press\s+enter|enter\s+(?:pannu|press\s+pannu)|தேடு|சர்ச்\s*பண்ணு|இதை\s*தேடு)\s*[.!?]*$",
        low,
    ):
        return CommandSpec(
            domain="chrome_browser", operation="chrome_submit", target="Active Chrome search bar",
            value="", value_type="none", submit_mode="submit",
            expected_result="Submitted existing text in Chrome search bar",
            verification_method="Chrome tab title updated", raw_text=text,
        )

    # 6b. Explicit clear/erase ONLY when the user explicitly asks to delete/erase previous Chrome text!
    if re.search(
        r"\b(?:(?:delete|erase|clear)\s+(?:the\s+)?(?:previous|old|last)\s+(?:text|msg|message|query|search)|clear\s+(?:chrome\s+)?(?:search|address)\s*bar|erase\s+chrome\s+text)\b",
        low,
    ):
        return CommandSpec(
            domain="chrome_browser", operation="chrome_clear", target="Active Chrome search bar",
            value="", value_type="none", submit_mode="none",
            expected_result="Cleared Chrome search bar explicitly",
            verification_method="Search bar empty", raw_text=text,
        )

    # 6c. Targeted single-word/phrase replace in Chrome
    m_ch_rep = re.match(
        r"^(?:please\s+)?replace\s+(?:only\s+)?['\"]?(.+?)['\"]?\s+with\s+['\"]?(.+?)['\"]?\s+in\s+(?:google\s+)?chrome\s*[.!?]*$",
        text, re.I,
    )
    if m_ch_rep:
        return CommandSpec(
            domain="chrome_browser", operation="chrome_replace",
            target=m_ch_rep.group(1).strip(), value=m_ch_rep.group(2).strip(), value_type="text",
            submit_mode="replace",
            expected_result=f"Replaced only '{m_ch_rep.group(1).strip()}' with '{m_ch_rep.group(2).strip()}' in Chrome",
            verification_method="Omnibox readback verified", raw_text=text,
        )

    # 6d. Continuation / append phrases (English + Tanglish + Tamil!) — DEFAULT: NEVER ERASE!
    m_append_chrome = (
        re.match(
            r"^(?:please\s+)?(?:continue\s+(?:writing|typing)|keep\s+(?:writing|typing)|write\s+more|type\s+more|"
            r"also\s+(?:write|type|add)|then\s+(?:write|type|add)|next\s+(?:write|type)|add|append|"
            r"continue\s+pannu|thodarnthu\s+(?:type\s+pannu|write\s+pannu|ezhuthu)|serthu\s+type\s+pannu)\s+(.+)$",
            text, re.I,
        )
        or re.match(
            r"^(?:please\s+)?(?:apdiye\s+)?(.+?)\s+(?:serthu\s+type\s+pannu|add\s+pannu|append\s+pannu)\s*[.!?]*$",
            text, re.I,
        )
    )
    if m_append_chrome and not re.search(r"\b(?:to\s+calendar|reminder|contact|task|extension|folder|file|at\s+the\s+end|this\s+text|notepad)\b", low):
        _fg_is_notepad = False
        try:
            from core.autonomous_computer_use import get_foreground_window_info
            _fg_p = str(get_foreground_window_info().get("process") or "").lower()
            _fg_is_notepad = ("notepad" in _fg_p)
        except Exception:
            pass
        phrase = m_append_chrome.group(1).strip(" \"'")
        want_sub = False
        m_sub_tail = re.match(r"^(.+?)\s+(?:and\s+search|nu\s+search\s+pannu|search\s+pannu)\s*[.!?]*$", phrase, re.I)
        if m_sub_tail:
            phrase = m_sub_tail.group(1).strip(" \"'")
            want_sub = True
        if phrase and not _fg_is_notepad:
            return CommandSpec(
                domain="chrome_browser", operation="chrome_append", target="Active Chrome input",
                value=phrase, value_type="text", submit_mode="append",
                expected_result=f"Appended '{phrase}' without clearing existing text",
                verification_method="Input readback contains previous + appended text", raw_text=text,
                extra={"submit": want_sub},
            )

    if "chrome" in low:
        m_ct = re.search(r"\bchrome\b.*?\btype\s+(.+)$", text, re.I)
        if m_ct and "search" not in low:
            phrase = m_ct.group(1).strip(" \"'")
            # "open chrome and type what I am saying" -> focus only without typing literal words!
            if re.match(r"^what\s+i(?:'m|\s+am)?\s+(?:saying|speaking|telling)$", phrase, re.I):
                phrase = ""
            return CommandSpec(
                domain="chrome_browser", operation="chrome_type", target="Chrome address/search field",
                value=phrase, value_type="text", submit_mode="type_only",
                expected_result=f"Typed '{phrase}' without erasing existing draft or submitting",
                verification_method="Field readback preserves existing + typed text", raw_text=text,
            )
        m_cs = re.search(r"\bchrome\b.*?\bsearch\s+(?:for\s+)?(.+)$", text, re.I)
        if m_cs:
            phrase = m_cs.group(1).strip(" \"'")
            return CommandSpec(
                domain="chrome_browser", operation="chrome_search", target="Chrome address/search field",
                value=phrase, value_type="text", submit_mode="submit",
                expected_result=f"Searched '{phrase}' in Chrome",
                verification_method="Chrome results page loaded", raw_text=text,
            )

    # ── 6B. CHROME MULTI-TAB OPENING, EXACT TAB SWITCHING & REUSE (Phase 3) ──
    _SITES = r"(youtube|chatgpt|instagram|gmail|github|google|facebook|linkedin|reddit|netflix|amazon|flipkart|claude|gemini|whatsapp(?:\s+web)?|twitter|x|spotify|canva|notion|wikipedia)"

    # 6B-1. Multi-website concurrent tab opening:
    # e.g. "Open YouTube, WhatsApp, Instagram and ChatGPT in Chrome"
    m_multi_sites = re.match(
        r"^(?:please\s+)?(?:open|launch|load)\s+(.+?)(?:\s+in\s+(?:separate|different|new)\s+tabs?)?(?:\s+(?:in|on)\s+(?:google\s+)?chrome)?\s*[.!?]*$",
        text, re.I,
    )
    if m_multi_sites and ("," in m_multi_sites.group(1) or re.search(r"\band\b|&", m_multi_sites.group(1), re.I)):
        raw_chunk = m_multi_sites.group(1).strip()
        if not re.search(r"\b(?:type|search|write|click|draw|save|close|delete|create|send)\b", raw_chunk, re.I):
            try:
                from core.chrome_browser_agent import parse_website_list, _CHROME_SITE_CATALOG
                parsed_sites = parse_website_list(raw_chunk)
                # Ensure at least 2 recognized websites (or explicit domains) so normal phrases aren't misrouted
                recognized = [
                    sp for sp in parsed_sites
                    if sp["site_key"] in _CHROME_SITE_CATALOG or "." in sp.get("display_name", "")
                ]
                if len(recognized) >= 2:
                    return CommandSpec(
                        domain="chrome_browser", operation="chrome_open_multiple",
                        target=", ".join(sp["display_name"] for sp in recognized),
                        value=[sp["site_key"] for sp in recognized],
                        value_type="text",
                        expected_result=f"Opened {len(recognized)} websites in separate Chrome tabs",
                        verification_method="Live Chrome UIA tab count & title verification",
                        raw_text=text,
                    )
            except Exception:
                pass

    # 6B-2. Exact Chrome tab switching (NEVER creates a duplicate tab!):
    # e.g. "Switch to YouTube tab", "Switch to Instagram", "Go to WhatsApp tab"
    m_switch_tab = (
        re.match(
            r"^(?:please\s+)?(?:switch\s+to|go\s+to|focus|select|activate)\s+(?:the\s+)?(.+?)\s+tab(?:\s+(?:in|on)\s+(?:google\s+)?chrome)?\s*[.!?]*$",
            low,
        )
        or re.match(
            rf"^(?:please\s+)?switch\s+to\s+(?:the\s+)?{_SITES}(?:\s+tab)?(?:\s+(?:in|on)\s+(?:google\s+)?chrome)?\s*[.!?]*$",
            low,
        )
    )
    if m_switch_tab:
        tgt_tab = m_switch_tab.group(1).strip()
        if tgt_tab and tgt_tab not in ("next", "previous", "prev", "new"):
            return CommandSpec(
                domain="chrome_browser", operation="chrome_switch_tab",
                target=tgt_tab, value=tgt_tab, value_type="text",
                expected_result=f"Switched to existing '{tgt_tab}' tab in Chrome without creating a duplicate tab",
                verification_method="Live Chrome UIA active tab & constant tab count verification",
                raw_text=text,
            )

    m_new_tab_site = re.search(
        rf"(?:(?:open|press\s+(?:the\s+)?plus\s+button\s+and\s+open)\s+{_SITES}\s+in\s+(?:a\s+)?new\s+tab|"
        rf"(?:open\s+(?:a\s+)?new\s+tab|press\s+(?:the\s+)?plus\s+button)\s+and\s+(?:open|go\s+to)\s+{_SITES})",
        low,
    )
    if m_new_tab_site:
        site = (m_new_tab_site.group(1) or m_new_tab_site.group(2) or "").strip()
        if site:
            return CommandSpec(
                domain="chrome_browser", operation="chrome_navigate", target=site, value=site,
                value_type="text", expected_result=f"Opened {site} in a NEW Chrome tab",
                verification_method="Chrome tab count increased + site title loaded", raw_text=text,
                extra={"new_tab": True},
            )
    if re.match(r"^(?:please\s+)?open\s+(?:a\s+)?new\s+tab(?:\s+in\s+chrome)?\s*[.!?]*$", low):
        return CommandSpec(
            domain="chrome_browser", operation="chrome_new_tab", target="Chrome", value="",
            expected_result="Opened a new tab in Chrome", verification_method="Chrome tab count increased", raw_text=text,
        )
    m_reuse_site = re.match(
        rf"^(?:please\s+)?(?:open|go\s+to)\s+{_SITES}(?:\s+in\s+chrome)?\s*[.!?]*$",
        low,
    )
    if m_reuse_site:
        site = m_reuse_site.group(1).strip()
        if site != "whatsapp":  # "Open WhatsApp" opens WhatsApp Desktop via fast_app_launch; "Open WhatsApp Web" opens web!
            return CommandSpec(
                domain="chrome_browser", operation="chrome_navigate", target=site, value=site,
                value_type="text", expected_result=f"Reused existing Chrome tab for {site}",
                verification_method="Existing Chrome tab reused without opening unwanted new tab", raw_text=text,
                extra={"new_tab": False},
            )

    # ── 6B-3. INSTANT SINGLE-APP LAUNCH FAST PATH (Phase 2) ──────────────────
    m_fast_app = re.match(
        r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(google\s+chrome|chrome|paint|ms\s*paint|whatsapp(?:\s+desktop)?|file\s+explorer|file\s+manager|explorer|calculator|vs\s*code|visual\s+studio\s+code|settings)(?:\s+in\s+(?:a\s+)?(new\s+window))?\s*[.!?]*$",
        low,
    )
    if m_fast_app:
        app_tok = re.sub(r"\s+", " ", m_fast_app.group(1).strip())
        want_new_win = bool(m_fast_app.group(2))
        return CommandSpec(
            domain="fast_app_launch", operation="open_app", target=app_tok, value=app_tok,
            value_type="text",
            expected_result=f"Opened or focused {app_tok} immediately and released task controller",
            verification_method="Fast Win32 HWND readiness verification",
            raw_text=text,
            extra={"new_window": want_new_win},
        )

    # ── 6C. NOTEPAD OPEN / ERASE / CLEAR / REPLACE / APPEND / INSERT / SAVE / CLOSE (Phase 1 & 7) ──
    if re.match(r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?notepad\s*[.!?]*$", low):
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_open", target="Notepad", value="",
            expected_result="Notepad opened/activated and task controller immediately released",
            verification_method="Win32 HWND visible + editor focus verified", raw_text=text,
        )

    if re.match(
        r"^(?:please\s+)?(?:erase|clear|delete|remove)\s+(?:the\s+)?(?:all\s+)?(?:existing\s+|current\s+|this\s+)?(?:text|content|everything)(?:\s+in\s+notepad)?\s*[.!?]*$|"
        r"^(?:please\s+)?clear\s+notepad\s*[.!?]*$",
        low,
    ):
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_clear", target="Notepad", value="",
            submit_mode="replace", expected_result="All existing text in Notepad cleared",
            verification_method="Notepad buffer verified empty", raw_text=text,
        )

    if re.match(r"^(?:please\s+)?(?:delete|erase|remove)\s+(?:the\s+)?selected\s+text\s*[.!?]*$", low):
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_delete_selected", target="Notepad", value="",
            expected_result="Selected text deleted in Notepad",
            verification_method="Notepad delete action verified", raw_text=text,
        )

    m_np_ins = re.match(r"^(?:please\s+)?insert\s+(?:the\s+text\s+)?[:,\-]?\s*(.+)$", text, re.I | re.DOTALL)
    if m_np_ins and not re.search(r"\b(?:image|picture|photo|shape|table|chart|usb|disk)\b", low):
        ins_txt = m_np_ins.group(1).strip(" \"'")
        if ins_txt:
            return CommandSpec(
                domain="notepad_lifecycle", operation="notepad_insert", target="Notepad", value=ins_txt,
                value_type="text", submit_mode="append", expected_result="Inserted text at Notepad caret",
                verification_method="Notepad buffer readback contains inserted text", raw_text=text,
            )

    m_np_rep = re.match(
        r"^(?:please\s+)?(?:clear\s+everything\s+and\s+(?:type|write)|replace\s+(?:the\s+)?(?:existing\s+|all\s+)?text\s+with|select\s+all\s+and\s+replace(?:\s+with)?)\s*[:,\-]?\s*(.+)$",
        text, re.I | re.DOTALL,
    )
    if m_np_rep:
        new_txt = m_np_rep.group(1).strip(" \"'")
        if new_txt:
            return CommandSpec(
                domain="notepad_lifecycle", operation="notepad_replace", target="Notepad", value=new_txt,
                value_type="text", submit_mode="replace", expected_result="Replaced all existing Notepad text",
                verification_method="Notepad buffer readback equals new text", raw_text=text,
            )

    m_np_app = re.match(
        r"^(?:please\s+)?(?:append\s+(?:this\s+text\s*)?|add\s+(?:this\s+)?at\s+the\s+end\s*)\s*[:,\-]?\s*(.+)$",
        text, re.I | re.DOTALL,
    )
    if m_np_app and "chrome" not in low:
        add_txt = m_np_app.group(1).strip(" \"'")
        if add_txt:
            return CommandSpec(
                domain="notepad_lifecycle", operation="notepad_append", target="Notepad", value=add_txt,
                value_type="text", submit_mode="append", expected_result="Appended text at end of Notepad",
                verification_method="Existing + appended text preserved", raw_text=text,
            )

    m_np_save_as = re.match(
        r"^(?:please\s+)?save\s+(?:(?:the\s+|this\s+)?(?:notepad|document|file)\s+)?as\s+([A-Za-z0-9_.\-\\:/ ]+)\s*[.!?]*$",
        text, re.I,
    )
    if m_np_save_as and "paint" not in low and "drawing" not in low and "close" not in low:
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_save_as", target="Notepad",
            value=m_np_save_as.group(1).strip(" \"'"), expected_result="Notepad saved as specified filename",
            verification_method="File exists with exact text", raw_text=text,
        )

    if re.match(r"^(?:please\s+)?save\s+(?:the\s+|this\s+)?(?:drawing|painting|artwork|paint)(?:\s+in\s+paint)?\s*[.!?]*$", low):
        return CommandSpec(
            domain="paint_lifecycle", operation="paint_save", target="Paint", value="",
            expected_result="Paint drawing saved to Pictures/Ultron Drawings without closing Paint",
            verification_method="Disk PNG verified via Pillow", raw_text=text,
        )

    # Tanglish Paint Save & Close / Close without saving (ZERO confirmation box!)
    if re.search(r"\b(?:idha\s+|itha\s+)?save\s+pannitu\s+close\s+(?:pannidu|pannu)\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_save_and_close", target="Paint", expected_result="Paint drawing saved, verified, and Paint closed", verification_method="Disk PNG verified + Paint closed", raw_text=text)
    if re.search(r"\b(?:idha\s+|itha\s+)?(?:close\s+(?:pannidu|pannu)\s+save\s+pannadha|save\s+pannama\s+close\s+(?:pannidu|pannu)|save\s+pannadha\s+close\s+(?:pannidu|pannu))\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_close_without_saving", target="Paint", expected_result="Paint closed completely without saving and no confirmation popup", verification_method="Paint window closed verified", raw_text=text)
    if re.search(r"\b(?:erase\s+all(?:\s+(?:images?|drawings?|pictures?))?|clear\s+all(?:\s+(?:images?|drawings?|pictures?))?|ella\s+image\w*\s+erase\s+pannu)\b", low) and not re.search(r"\band\s+draw\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_clear", target="Paint", expected_result="All drawings erased from Paint canvas (Paint stays open)", verification_method="Canvas >= 90% white", raw_text=text)

    if re.search(r"\b(?:save\s+(?:the\s+|this\s+)?(?:drawing|painting|paint|changes)?\s*and\s+close(?:\s+paint)?|save\s+and\s+close\s+paint)\b", low):
        if "paint" in low or "drawing" in low or "painting" in low:
            return CommandSpec(domain="paint_lifecycle", operation="paint_save_and_close", target="Paint", expected_result="Paint drawing saved, verified, and Paint closed", verification_method="Disk PNG verified + Paint closed", raw_text=text)

    if re.search(r"\b(?:discard\s+(?:the\s+|all\s+)?changes(?:\s+and\s+close(?:\s+paint)?)?|close\s+(?:ms\s+)?paint\s+without\s+saving)\b", low):
        if "notepad" not in low:
            return CommandSpec(domain="paint_lifecycle", operation="paint_close_without_saving", target="Paint", expected_result="Changes discarded and Paint closed cleanly", verification_method="Don't save clicked + Paint closed", raw_text=text)

    if re.match(r"^(?:please\s+)?close\s+(?:the\s+)?(?:ms\s+|microsoft\s+)?paint(?:\s+app(?:lication)?|\s+window)?\s*[.!?]*$", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_close", target="Paint", expected_result="Paint closed immediately with no confirmation box", verification_method="Paint window closed verified", raw_text=text)

    # Compound Paint Erase + Draw (e.g. "Erase it and draw cat", "Erase the rose and draw a butterfly", "Erase previous image and draw dog")
    m_erase_draw = re.match(
        r"^(?:please\s+)?(?:erase|remove|delete|clear)\s+(?:the\s+|a\s+|an\s+)?(.+?)\s+and\s+(?:(?:start\s+to\s+)?(?:draw|paint|sketch))\s+(?:a\s+|an\s+|the\s+)?(.+?)(?:\s+in\s+(?:ms\s+)?paint)?\s*[.!?]*$",
        text, re.I,
    )
    if m_erase_draw and not re.search(r"\b(?:text|notepad|file|folder)\b", low):
        er_tgt = m_erase_draw.group(1).strip(" .!?")
        dr_tgt = m_erase_draw.group(2).strip(" .!?")
        if er_tgt and dr_tgt:
            return CommandSpec(
                domain="paint_lifecycle", operation="paint_erase_and_draw",
                target=er_tgt, value=dr_tgt, value_type="text",
                expected_result=f"Erased '{er_tgt}' and drew '{dr_tgt}' in Paint immediately",
                verification_method="Previous drawing erased + new drawing verified on canvas", raw_text=text,
            )

    # Single Paint Object / Drawing Erase (e.g. "Erase the cat", "Erase this", "Erase it", "Clear the drawing", "Erase")
    m_erase_obj = re.match(
        r"^(?:please\s+)?(?:erase|remove|delete|clear)(?:\s+(?:the\s+|a\s+|an\s+)?(.+?))?(?:\s+(?:from|in)\s+(?:ms\s+)?paint)?\s*[.!?]*$",
        text, re.I,
    )
    if m_erase_obj and not re.search(r"\b(?:text|content|notepad|file|folder|selected|line|word|email|mail|message|tab|history|cache|cookie)\b", low):
        er_tgt = (m_erase_obj.group(1) or "this").strip(" .!?")
        if er_tgt and len(er_tgt) <= 60:
            return CommandSpec(
                domain="paint_lifecycle", operation="paint_erase_object",
                target=er_tgt, value=er_tgt, value_type="text",
                expected_result=f"Erased '{er_tgt}' cleanly in Paint",
                verification_method="Target region / canvas whitened >= 90%", raw_text=text,
            )

    if re.match(r"^(?:please\s+)?save\s+(?:the\s+|this\s+)?(?:notepad|document|file)\s*[.!?]*$", low):
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_save", target="Notepad", value="",
            expected_result="Notepad document saved", verification_method="Disk file verified", raw_text=text,
        )

    if re.search(r"\b(?:save\s+and\s+close)\b", low):
        if "paint" in low or "drawing" in low:
            return CommandSpec(domain="paint_lifecycle", operation="paint_save_and_close", target="Paint", expected_result="Paint drawing saved and closed", verification_method="File verified + Paint closed", raw_text=text)
        m_fn = re.search(r"\bas\s+([A-Za-z0-9_.\-]+)", text, re.I)
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_save_and_close", target="Notepad",
            value=m_fn.group(1) if m_fn else "", expected_result="Notepad saved, verified, and closed",
            verification_method="File exists with exact text + Notepad closed", raw_text=text,
        )

    if re.search(r"\bclose\s+(?:(?:notepad|paint|this|document|drawing)\s+)?without\s+saving\b", low):
        if "paint" in low or "drawing" in low:
            return CommandSpec(domain="paint_lifecycle", operation="paint_close_without_saving", target="Paint", expected_result="Paint closed without saving", verification_method="Paint window closed", raw_text=text)
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_close_without_saving", target="Notepad",
            expected_result="Notepad closed without saving", verification_method="Notepad window closed without creating file", raw_text=text,
        )

    if re.search(r"\bcancel\s+closing\b", low):
        return CommandSpec(
            domain="notepad_lifecycle", operation="notepad_cancel_close", target="Notepad",
            expected_result="Closing cancelled and document kept open", verification_method="Window remains open", raw_text=text,
        )

    # ── 7. WINDOWS SETTINGS NAVIGATION (Phase 29 & 30) ───────────────────────
    if re.search(r"\b(?:open|go\s+to|show|navigate\s+to)\b", low):
        cleaned = re.sub(r"^(?:please\s+)?(?:open|go\s+to|show|navigate\s+to)\s+(?:windows\s+)?", "", low).strip()
        if any(k in low for k in ("settings", "about your", "about pc", "about this pc", "about", "notifications", "accessibility", "multitasking", "nearby sharing", "windows update", "personalization", "privacy and security", "troubleshoot", "recovery", "activation", "storage", "focus")):
            dest = resolve_settings_destination(cleaned)
            if dest is not None:
                return CommandSpec(
                    domain="windows_settings", operation="open_settings", target=dest.display_name,
                    value=dest.key, value_type="enum", expected_result=f"Windows Settings showing {dest.display_name}",
                    verification_method="Settings window UIA + OCR heading verification", raw_text=text,
                )

    # ── 8. WINDOW MANAGEMENT (Phase 36) ──────────────────────────────────────
    if re.search(r"\bminimize\s+all(?:\s+(?:apps?|applications?|windows?))?\b", low):
        return CommandSpec(domain="window_management", operation="minimize_all", target="All eligible windows", expected_result="Eligible windows minimized without terminating processes", verification_method="Win32 IsIconic() check", raw_text=text)
    if re.search(r"\brestore\s+all(?:\s+(?:apps?|applications?|windows?))?\b", low):
        return CommandSpec(domain="window_management", operation="restore_all", target="Previously minimized windows", expected_result="Windows restored", verification_method="Win32 IsIconic() == False", raw_text=text)
    m_win = re.match(r"^(?:please\s+)?(minimize|maximize|maximum|restore|close|switch\s+to|focus)\s+(?:the\s+)?(.+?)(?:\s+window|\s+app|\s+application)?\s*[.!?]*$", low)
    if m_win:
        verb = m_win.group(1).replace(" ", "_")
        if verb == "maximum":
            verb = "maximize"
        tgt = m_win.group(2).strip()
        if tgt and tgt not in ("all", "everything"):
            op_map = {"minimize": "window_minimize", "maximize": "window_maximize", "restore": "window_restore", "close": "window_close", "switch_to": "window_switch", "focus": "window_switch"}
            return CommandSpec(
                domain="window_management", operation=op_map[verb], target=tgt, value=tgt,
                value_type="text", expected_result=f"Window '{tgt}' {verb} completed",
                verification_method="Win32 IsIconic/IsZoomed/IsWindow/Foreground check", raw_text=text,
            )

    # ── 9. PAINT DRAWING & DOCUMENT LIFECYCLE (Phases 4 & 8 — EN + Tamil + Tanglish!) ──
    if re.search(r"\b(?:stop|cancel|abort|halt)\s+(?:the\s+)?(?:drawing|painting|paint)\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_stop", target="Paint", expected_result="Active Paint drawing cancelled immediately preserving canvas", verification_method="PaintTaskController state CANCELLED/IDLE", raw_text=text)
    if re.search(r"\binvert\s+colors?\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_invert_colors", target="Paint", expected_result="Paint canvas colors inverted", verification_method="Canvas BGR pixel inversion delta", raw_text=text)
    if re.search(r"\b(?:new\s+canvas|new\s+page)\b", low) and ("paint" in low or low in ("new canvas", "new page")) and not re.search(r"\b(?:draw|paint\s+a|sketch)\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_new_canvas", target="Paint", expected_result="Clean white Paint canvas", verification_method="Canvas >= 90% white", raw_text=text)
    if re.search(r"\bclear\s+(?:the\s+)?canvas\b", low) and not re.search(r"\b(?:draw|paint|sketch)\b", low):
        return CommandSpec(domain="paint_lifecycle", operation="paint_clear", target="Paint", expected_result="Paint canvas cleared", verification_method="Canvas >= 90% white", raw_text=text)
    m_bs = re.search(r"\b(?:change\s+)?brush\s+size(?:\s+to)?\s+(\d{1,3})\b", low)
    if m_bs:
        return CommandSpec(domain="paint_lifecycle", operation="paint_brush_size", target="Paint", value=int(m_bs.group(1)), value_type="absolute_percent", expected_result=f"Paint brush size set to {m_bs.group(1)}", verification_method="Paint Size control updated", raw_text=text)

    m_draw = (
        re.search(r"\bdraw\s+(?:me\s+)?(?:a\s+|an\s+|the\s+)?(?:professional\s+|detailed\s+|realistic\s+|cute\s+)?(.+?)(?:\s+in\s+(?:ms\s+)?paint)?$", text, re.I)
        or re.search(r"(?:paint(?:-?la|\s+la|\s+in)?\s+)?(.+?)\s+(?:draw\s+pannu|varai|வரை)(?:\s+pannu)?$", text, re.I)
    )
    if m_draw:
        subj = re.sub(r"^(?:paint(?:\s+open\s+panni|\s+la|-la)?\s+|oru\s+)", "", m_draw.group(1).strip(" .!?"), flags=re.I).strip()
        if subj and len(subj) <= 120:
            explicit_clear = True if re.search(r"\b(?:clear|new|replace|open\s+paint\s+and)\b", low) else None
            return CommandSpec(
                domain="paint_drawing", operation="paint_draw", target=subj, value=subj,
                value_type="text", expected_result=f"Recognizable '{subj}' artwork drawn with real Paint cursor",
                verification_method="Subject identity check + Paint real-cursor canvas verification",
                raw_text=text, extra={"professional": "professional" in low or "detailed" in low or "realistic" in low, "clear_canvas": explicit_clear},
            )

    return None
