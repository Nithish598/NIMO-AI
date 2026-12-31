"""
core/gmail_compose_editor.py — Deterministic Email State Machine, Exact Character/Word Editor,
Rich Gmail HTML Formatting Engine, Windows CF_HTML Clipboard Writer, and AI Professional Email Generator.

ADD-ONLY module for ULTRON Mode B (Gmail Browser Control in Chrome).
Does NOT modify or interfere with Mode A (core/gmail_agent.py Gmail API OAuth workflow).
"""
from __future__ import annotations

import ctypes
import html as html_lib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


# ── Phase 9: Dedicated Composition State Machine ─────────────────────────────

class GmailComposeState(str, Enum):
    IDLE = "IDLE"
    GMAIL_OPENING = "GMAIL_OPENING"
    GMAIL_READY = "GMAIL_READY"
    COMPOSE_OPENING = "COMPOSE_OPENING"
    COMPOSE_READY = "COMPOSE_READY"
    RECIPIENT_INPUT = "RECIPIENT_INPUT"
    RECIPIENT_VERIFIED = "RECIPIENT_VERIFIED"
    SUBJECT_INPUT = "SUBJECT_INPUT"
    SUBJECT_VERIFIED = "SUBJECT_VERIFIED"
    BODY_INPUT = "BODY_INPUT"
    BODY_VERIFIED = "BODY_VERIFIED"
    EMAIL_REVIEW = "EMAIL_REVIEW"
    DRAFT_SAVING = "DRAFT_SAVING"
    DRAFT_SAVED = "DRAFT_SAVED"
    SEND_CONFIRMATION = "SEND_CONFIRMATION"
    SEND_COMPLETED = "SEND_COMPLETED"


# ── Gmail Native Capability Tables (Phase 7) ─────────────────────────────────

GMAIL_SUPPORTED_FONTS: dict[str, str] = {
    "sans serif": "Arial, Helvetica, sans-serif",
    "sans-serif": "Arial, Helvetica, sans-serif",
    "arial": "Arial, Helvetica, sans-serif",
    "serif": "'Times New Roman', Times, serif",
    "times new roman": "'Times New Roman', Times, serif",
    "fixed width": "'Courier New', Courier, monospace",
    "monospace": "'Courier New', Courier, monospace",
    "courier": "'Courier New', Courier, monospace",
    "wide": "'Arial Black', Gadget, sans-serif",
    "narrow": "'Arial Narrow', sans-serif",
    "comic sans": "'Comic Sans MS', cursive, sans-serif",
    "comic sans ms": "'Comic Sans MS', cursive, sans-serif",
    "garamond": "Garamond, serif",
    "georgia": "Georgia, serif",
    "tahoma": "Tahoma, Geneva, sans-serif",
    "trebuchet": "'Trebuchet MS', Helvetica, sans-serif",
    "trebuchet ms": "'Trebuchet MS', Helvetica, sans-serif",
    "verdana": "Verdana, Geneva, sans-serif",
}

GMAIL_FONT_SIZES: dict[str, str] = {
    "small": "11px",
    "normal": "14px",
    "medium": "14px",
    "large": "18px",
    "larger": "18px",
    "big": "18px",
    "huge": "24px",
    "extra large": "24px",
    "heading": "20px",
}

GMAIL_NAMED_COLORS: dict[str, str] = {
    "black": "#000000",
    "white": "#ffffff",
    "red": "#cc0000",
    "dark red": "#990000",
    "light red": "#ea4335",
    "crimson": "#b71c1c",
    "maroon": "#800000",
    "blue": "#1155cc",
    "dark blue": "#0b3d91",
    "light blue": "#4a86e8",
    "navy": "#0b3d91",
    "sky blue": "#2196f3",
    "indigo": "#3949ab",
    "green": "#1e7e34",
    "dark green": "#145a32",
    "light green": "#34a853",
    "lime": "#689f38",
    "olive": "#808000",
    "mint": "#00897b",
    "orange": "#e65100",
    "amber": "#f57c00",
    "coral": "#e67c73",
    "peach": "#f6b26b",
    "salmon": "#e06666",
    "yellow": "#f9ab00",
    "gold": "#d4a017",
    "purple": "#6a1b9a",
    "violet": "#7b1fa2",
    "lavender": "#8e7cc3",
    "plum": "#741b47",
    "pink": "#c2185b",
    "magenta": "#ad1457",
    "gray": "#5f6368",
    "grey": "#5f6368",
    "dark gray": "#3c4043",
    "dark grey": "#3c4043",
    "light gray": "#9aa0a6",
    "light grey": "#9aa0a6",
    "silver": "#9aa0a6",
    "brown": "#5d4037",
    "tan": "#b45f06",
    "beige": "#a67c52",
    "teal": "#00695c",
    "cyan": "#00838f",
    "aqua": "#00acc1",
    "turquoise": "#00838f",
}

GMAIL_HIGHLIGHT_COLORS: dict[str, str] = {
    "yellow": "#fff59d",
    "green": "#c8e6c9",
    "blue": "#bbdefb",
    "cyan": "#b2ebf2",
    "pink": "#f8bbd0",
    "orange": "#ffe0b2",
    "purple": "#e1bee7",
    "red": "#ffcdd2",
    "gray": "#e0e0e0",
    "grey": "#e0e0e0",
    "none": "transparent",
}

_ORDINAL_MAP: dict[str, int] = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
    "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10,
    "eleventh": 11, "11th": 11,
    "twelfth": 12, "12th": 12,
    "thirteenth": 13, "13th": 13,
    "fourteenth": 14, "14th": 14,
    "fifteenth": 15, "15th": 15,
    "last": -1,
}

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def parse_ordinal(token: Any) -> Optional[int]:
    """Parse 1-based ordinal ('third', '7th', '5', 'last' -> -1)."""
    if isinstance(token, int):
        return token
    s = str(token or "").strip().lower()
    if not s:
        return None
    if s in _ORDINAL_MAP:
        return _ORDINAL_MAP[s]
    m = re.match(r"^(-?\d+)(?:st|nd|rd|th)?$", s)
    if m:
        return int(m.group(1))
    return None


def validate_email(address: str) -> tuple[bool, str]:
    """Strictly validate an email address without guessing ambiguous text."""
    addr = (address or "").strip()
    if not addr:
        return False, "Recipient email address is empty."
    if " " in addr:
        return False, f"Email address '{addr}' contains spaces. Please confirm the exact spelling."
    if "@" not in addr:
        return False, f"Email address '{addr}' is missing '@domain'. Please provide the complete email address."
    if not _EMAIL_RE.match(addr):
        return False, f"Email address '{addr}' does not appear to be a valid email format. Please check the spelling."
    return True, addr


# ── Phase 2: Exact Character & Substring Recipient Editor ────────────────────

def edit_recipient(
    current_email: str,
    *,
    op: str = "set",
    new_value: str = "",
    position: Any = None,
    old_char: str = "",
    new_char: str = "",
    old_text: str = "",
    new_text: str = "",
    instruction: str = "",
) -> dict[str, Any]:
    """Precisely modify ONLY the specified character/username/substring in a recipient email.

    Preserves `@domain.tld` and all unaffected characters unless explicitly cleared/replaced.
    """
    before = (current_email or "").strip()
    op_n = (op or "").strip().lower().replace("-", "_").replace(" ", "_")

    # Normalize common natural/LLM op aliases before dispatching
    _op_aliases = {
        "delete": "remove_substring",
        "remove": "remove_substring",
        "delete_text": "remove_substring",
        "remove_text": "remove_substring",
        "delete_word": "remove_substring",
        "remove_word": "remove_substring",
        "delete_char": "remove_char",
        "delete_letter": "remove_letter",
        "replace": "replace_substring",
        "change": "replace_substring",
        "replace_word": "replace_substring",
        "replace_text": "replace_substring",
        "correct_spelling": "replace_substring",
        "fix_spelling": "replace_substring",
        "correct_recipient": "auto",
        "fix_recipient": "auto",
        "edit_recipient": "auto",
        "update_recipient": "auto",
        "modify_recipient": "auto",
        "insert": "insert_char_after",
        "add": "insert_char_after",
    }
    if op_n in _op_aliases:
        mapped = _op_aliases[op_n]
        # If user passed a full email as new_value with no old_text/old_char/position -> full replacement
        if mapped == "replace_substring" and not (old_char or old_text) and position is None and "@" in (new_value or new_text or ""):
            op_n = "set"
        elif mapped == "remove_substring" and position is not None and not (old_char or old_text):
            op_n = "remove_char"
        elif mapped == "replace_substring" and position is not None and not (old_char or old_text):
            op_n = "replace_char"
        else:
            op_n = mapped

    # Smart whole-recipient clear detection (e.g. "remove example@gmail.com" or "remove wrong email id")
    _full_target = (old_text or old_char or "").strip()
    _instr_low = (instruction or "").strip().lower()
    _is_remove_verb = op_n in ("clear", "clear_all", "remove", "delete", "remove_all", "remove_substring") or (
        op_n in ("", "auto") and not (new_value or new_text or new_char) and position is None
    )
    if _is_remove_verb and not (new_value or new_text or new_char) and position is None:
        if before and _full_target and _full_target.lower() == before.lower():
            return {"ok": True, "op": "clear", "before": before, "after": "", "changed": True}
        if not _full_target and _instr_low and any(
            k in _instr_low for k in ("remove", "delete", "clear", "erase", "ரிமூவ்", "நீக்கு", "அழி")
        ):
            if before and before.lower() in _instr_low:
                return {"ok": True, "op": "clear", "before": before, "after": "", "changed": True}
            # Only treat as full clear when no partial substring/letter/position is named
            _mentions_generic_email = any(
                g in _instr_low for g in ("email id", "mail id", "recipient", "to field", "this email", "that email", "wrong email", "wrong mail", "அந்த மெயில்", "மெயில் ஐடி")
            )
            if _mentions_generic_email and not re.search(r"\b(letter|char|character|position|first|last|second|third|digit|number)\b", _instr_low):
                return {"ok": True, "op": "clear", "before": before, "after": "", "changed": True}

    # Smart auto-inference when caller omits `edit_op` (e.g. edit_recipient(target='nitish', replacement='nithish'))
    if not op_n or op_n == "auto":
        if instruction and not (old_text or old_char or position is not None):
            parsed = parse_recipient_edit_instruction(instruction)
            if parsed.get("ok"):
                op_n = parsed["op"]
                position = position if position is not None else parsed.get("position")
                old_char = old_char or parsed.get("old_char", "")
                new_char = new_char or parsed.get("new_char", "")
                old_text = old_text or parsed.get("old_text", "")
                new_text = new_text or parsed.get("new_text", "")
                new_value = new_value or parsed.get("new_value", "")
            else:
                return {
                    "ok": False,
                    "before": before,
                    "after": before,
                    "error": parsed.get("error") or "Could not unambiguously determine the recipient edit; please spell the change clearly.",
                }
        elif (old_text or old_char) and (new_text or new_char or new_value):
            op_n = "replace_substring"
        elif (old_text or old_char) and not (new_text or new_char or new_value):
            op_n = "remove_substring"
        elif position is not None and (new_char or new_text or new_value):
            op_n = "replace_char"
        elif position is not None:
            op_n = "remove_char"
        elif new_value and "@" in new_value:
            op_n = "set"
        elif new_value and before and "@" in before:
            op_n = "replace_username"
        elif instruction:
            parsed = parse_recipient_edit_instruction(instruction)
            if parsed.get("ok"):
                op_n = parsed["op"]
                position = position if position is not None else parsed.get("position")
                old_char = old_char or parsed.get("old_char", "")
                new_char = new_char or parsed.get("new_char", "")
                old_text = old_text or parsed.get("old_text", "")
                new_text = new_text or parsed.get("new_text", "")
                new_value = new_value or parsed.get("new_value", "")
            else:
                return {
                    "ok": False,
                    "before": before,
                    "after": before,
                    "error": parsed.get("error") or "Could not unambiguously determine the recipient edit; please spell the change clearly.",
                }

    # Optional natural-language instruction parsing when op is 'set' with an instruction and no new_value
    if instruction and op_n == "set" and not new_value:
        parsed = parse_recipient_edit_instruction(instruction)
        if parsed.get("ok"):
            op_n = parsed["op"]
            position = position if position is not None else parsed.get("position")
            old_char = old_char or parsed.get("old_char", "")
            new_char = new_char or parsed.get("new_char", "")
            old_text = old_text or parsed.get("old_text", "")
            new_text = new_text or parsed.get("new_text", "")
            new_value = new_value or parsed.get("new_value", "")
        else:
            return {
                "ok": False,
                "before": before,
                "after": before,
                "error": parsed.get("error") or "Could not unambiguously determine the recipient edit; please spell the change clearly.",
            }

    if op_n in ("clear", "clear_all"):
        return {"ok": True, "op": "clear", "before": before, "after": "", "changed": bool(before)}

    if op_n in ("set", "replace_all"):
        cand = (new_value or new_text or "").strip()
        ok_v, msg_v = validate_email(cand)
        if not ok_v:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": msg_v}
        return {"ok": True, "op": op_n, "before": before, "after": cand, "changed": cand != before}

    if not before:
        return {"ok": False, "op": op_n, "before": "", "after": "", "error": "No existing recipient email to edit."}

    # Split local part & domain so domain is strictly protected on local edits
    local_part, has_at, domain_part = before.partition("@")
    suffix = f"@{domain_part}" if has_at else ""

    if op_n == "replace_username":
        new_user = (new_value or new_text or "").strip()
        if "@" in new_user:
            cand = new_user
        else:
            cand = f"{new_user}{suffix}"
        ok_v, msg_v = validate_email(cand)
        if not ok_v:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": msg_v}
        return {"ok": True, "op": op_n, "before": before, "after": cand, "changed": cand != before}

    if op_n == "remove_char":
        idx = parse_ordinal(position)
        if idx is None:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify which character position to remove."}
        target_str = local_part if (has_at and (idx < 0 or idx <= len(local_part))) else before
        use_local = (target_str == local_part and has_at)
        real_i = (len(target_str) - 1) if idx == -1 else (idx - 1)
        if real_i < 0 or real_i >= len(target_str):
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"Position {idx} is out of range for '{before}'."}
        removed = target_str[real_i]
        updated = target_str[:real_i] + target_str[real_i + 1:]
        after = f"{updated}{suffix}" if use_local else updated
        ok_v, msg_v = validate_email(after)
        return {
            "ok": ok_v,
            "op": op_n,
            "before": before,
            "after": after if ok_v else before,
            "removed_char": removed,
            "position": idx,
            "changed": ok_v and (after != before),
            "error": "" if ok_v else msg_v,
        }

    if op_n == "replace_char":
        idx = parse_ordinal(position)
        repl = (new_char or new_value or new_text or "").strip()
        if idx is None or not repl:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify both the character position and replacement character."}
        target_str = local_part if (has_at and (idx < 0 or idx <= len(local_part))) else before
        use_local = (target_str == local_part and has_at)
        real_i = (len(target_str) - 1) if idx == -1 else (idx - 1)
        if real_i < 0 or real_i >= len(target_str):
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"Position {idx} is out of range for '{before}'."}
        prev_ch = target_str[real_i]
        # Preserve original case unless user gave uppercase explicitly
        repl_use = repl.lower() if (prev_ch.islower() and len(repl) == 1) else repl
        updated = target_str[:real_i] + repl_use + target_str[real_i + 1:]
        after = f"{updated}{suffix}" if use_local else updated
        ok_v, msg_v = validate_email(after)
        return {
            "ok": ok_v,
            "op": op_n,
            "before": before,
            "after": after if ok_v else before,
            "replaced": f"pos {idx}: '{prev_ch}' -> '{repl_use}'",
            "changed": ok_v and (after != before),
            "error": "" if ok_v else msg_v,
        }

    if op_n == "insert_char_after":
        idx = parse_ordinal(position)
        ins = (new_char or new_value or new_text or "").strip()
        if idx is None or not ins:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify both the position and character to insert."}
        target_str = local_part if has_at else before
        use_local = has_at
        if idx == 0:
            real_i = 0
        elif idx == -1:
            real_i = len(target_str)
        else:
            real_i = idx
        if real_i < 0 or real_i > len(target_str):
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"Position {idx} is out of range for '{local_part}'."}
        ins_use = ins.lower() if (local_part.islower() and len(ins) == 1) else ins
        updated = target_str[:real_i] + ins_use + target_str[real_i:]
        after = f"{updated}{suffix}" if use_local else updated
        ok_v, msg_v = validate_email(after)
        return {
            "ok": ok_v,
            "op": op_n,
            "before": before,
            "after": after if ok_v else before,
            "inserted": f"'{ins_use}' after pos {idx}",
            "changed": ok_v and (after != before),
            "error": "" if ok_v else msg_v,
        }

    if op_n in ("replace_letter", "replace_substring"):
        old_s = (old_char or old_text or "").strip()
        new_s = (new_char or new_text or new_value or "").strip()
        if not old_s:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify which letter or text to replace."}
        # Full-email match (e.g. Gemini Live sends edit_op='replace_text', target='old@gmail.com', text='' or 'new@gmail.com')
        if old_s.lower() == before.lower():
            if not new_s:
                return {"ok": True, "op": "clear", "before": before, "after": "", "changed": True}
            ok_v, msg_v = validate_email(new_s)
            if not ok_v:
                return {"ok": False, "op": op_n, "before": before, "after": before, "error": msg_v}
            return {"ok": True, "op": "set", "before": before, "after": msg_v, "changed": msg_v != before}
        # Search inside username/local part first so '@gmail.com' is protected;
        # fall back to domain_part ONLY if not in local_part (e.g. changing 'yahoo.com' -> 'gmail.com')!
        m = re.search(re.escape(old_s), local_part, re.I)
        if m:
            repl_use = new_s.lower() if (local_part.islower() and len(new_s) <= 2) else new_s
            updated = local_part[:m.start()] + repl_use + local_part[m.end():]
            after = f"{updated}{suffix}"
        elif has_at and re.search(re.escape(old_s), domain_part, re.I):
            md = re.search(re.escape(old_s), domain_part, re.I)
            updated_dom = domain_part[:md.start()] + new_s.lower() + domain_part[md.end():]
            after = f"{local_part}@{updated_dom}"
        else:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"'{old_s}' was not found in '{before}'."}
        ok_v, msg_v = validate_email(after)
        return {
            "ok": ok_v,
            "op": op_n,
            "before": before,
            "after": after if ok_v else before,
            "changed": ok_v and (after != before),
            "error": "" if ok_v else msg_v,
        }

    if op_n in ("remove_letter", "remove_extra_letter", "remove_substring"):
        ch = (old_char or old_text or "").strip()
        if not ch:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify which letter or text to remove."}
        if ch.lower() == before.lower():
            return {"ok": True, "op": "clear", "before": before, "after": "", "changed": True}
        # If removing an "extra" letter, prefer a duplicate occurrence (e.g. 'hh' -> 'h', or last occurrence)
        dup_m = re.search(re.escape(ch) + re.escape(ch), local_part, re.I) if len(ch) == 1 else None
        if dup_m and op_n in ("remove_extra_letter", "remove_letter"):
            updated = local_part[:dup_m.start() + len(ch)] + local_part[dup_m.end():]
        else:
            matches = list(re.finditer(re.escape(ch), local_part, re.I))
            if not matches:
                return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"'{ch}' was not found in '{local_part}'."}
            m = matches[-1] if op_n == "remove_extra_letter" else matches[0]
            updated = local_part[:m.start()] + local_part[m.end():]
        after = f"{updated}{suffix}"
        ok_v, msg_v = validate_email(after)
        return {
            "ok": ok_v,
            "op": op_n,
            "before": before,
            "after": after if ok_v else before,
            "changed": ok_v and (after != before),
            "error": "" if ok_v else msg_v,
        }

    if op_n == "insert_after_text":
        anchor = (old_text or old_char or "").strip()
        ins = (new_text or new_char or new_value or "").strip()
        if not anchor or not ins:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify both the anchor text and text to insert."}
        m = re.search(re.escape(anchor), local_part, re.I)
        if not m:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"'{anchor}' was not found in '{local_part}'."}
        ins_use = ins.lower() if (local_part.islower() and len(ins) <= 2) else ins
        updated = local_part[:m.end()] + ins_use + local_part[m.end():]
        after = f"{updated}{suffix}"
        ok_v, msg_v = validate_email(after)
        return {
            "ok": ok_v,
            "op": op_n,
            "before": before,
            "after": after if ok_v else before,
            "changed": ok_v and (after != before),
            "error": "" if ok_v else msg_v,
        }

    return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"Unsupported recipient edit operation '{op_n}'."}


def parse_recipient_edit_instruction(instruction: str) -> dict[str, Any]:
    """Parse natural recipient-editing commands without guessing ambiguous edits."""
    s = (instruction or "").strip()
    if not s:
        return {"ok": False, "error": "No edit instruction provided."}

    # "Remove the seventh character" / "Delete the 7th letter"
    m = re.search(r"\b(?:remove|delete)\s+(?:the\s+)?(\w+)\s+(?:character|letter|digit|char)\b", s, re.I)
    if m:
        pos = parse_ordinal(m.group(1))
        if pos is not None:
            return {"ok": True, "op": "remove_char", "position": pos}

    # "Replace the third letter with I" / "Change the 3rd character to i"
    m = re.search(
        r"\b(?:replace|change)\s+(?:the\s+)?(\w+)\s+(?:character|letter|digit|char)\s+(?:with|to)\s+['\"]?([A-Za-z0-9._%+\-])['\"]?\b",
        s, re.I,
    )
    if m:
        pos = parse_ordinal(m.group(1))
        if pos is not None:
            return {"ok": True, "op": "replace_char", "position": pos, "new_char": m.group(2)}

    # "Add an H after the fifth character" / "Insert h after 5th letter"
    m = re.search(
        r"\b(?:add|insert)\s+(?:an?\s+)?['\"]?([A-Za-z0-9._%+\-]+)['\"]?\s+after\s+(?:the\s+)?(\w+)\s+(?:character|letter|digit|char)\b",
        s, re.I,
    )
    if m:
        pos = parse_ordinal(m.group(2))
        if pos is not None:
            return {"ok": True, "op": "insert_char_after", "position": pos, "new_char": m.group(1)}

    # "The username is incorrect. Replace it with mithranithish067"
    m = re.search(r"\busername\b.*?\b(?:replace(?:\s+it)?\s+with|change(?:\s+it)?\s+to|set\s+to)\s+([A-Za-z0-9._%+\-@]+)", s, re.I)
    if m:
        return {"ok": True, "op": "replace_username", "new_value": m.group(1).strip(" .")}

    # "Add h after nit" / "Insert 06 after nithish"
    m = re.search(
        r"\b(?:add|insert)\s+(?:the\s+)?(?:letter|character|char|word|text|digit|number)?\s*['\"]?([A-Za-z0-9._%+\-]+)['\"]?\s+after\s+(?:the\s+)?(?:letter|character|char|word|text)?\s*['\"]?([A-Za-z0-9._%+\-]+)['\"]?\b",
        s, re.I,
    )
    if m and parse_ordinal(m.group(2)) is None:
        return {"ok": True, "op": "insert_after_text", "old_text": m.group(2), "new_text": m.group(1)}

    # "Remove the extra H" / "Delete the letter H" / "Delete 7" / "Remove nitish"
    m = re.search(r"\b(?:remove|delete)\s+(?:the\s+)?(extra\s+)?(?:letter|character|char|word|text|digit|number)?\s*['\"]?([A-Za-z0-9._%+\-]+)['\"]?\b", s, re.I)
    if m and m.group(2).lower() not in ("it", "this", "that", "recipient", "email", "address", "all", "entire"):
        tok = m.group(2)
        if len(tok) == 1:
            return {"ok": True, "op": "remove_extra_letter" if m.group(1) else "remove_letter", "old_char": tok}
        return {"ok": True, "op": "remove_substring", "old_text": tok}

    # "Change letter H to K" / "Replace nitish with nithish" / "Change 067 to 06"
    m = re.search(r"\b(?:change|replace)\s+(?:the\s+)?(?:letter|character|char|word|spelling|text|digit|number)?\s*['\"]?([A-Za-z0-9._%+\-]+)['\"]?\s+(?:with|to|as|into)\s+['\"]?([A-Za-z0-9._%+\-]+)['\"]?\b", s, re.I)
    if m:
        return {"ok": True, "op": "replace_substring", "old_text": m.group(1), "new_text": m.group(2)}

    # "Clear the entire recipient and type new@example.com"
    m = re.search(r"\bclear\b.*?([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", s, re.I)
    if m:
        return {"ok": True, "op": "set", "new_value": m.group(1)}

    if re.search(r"\bclear\b", s, re.I):
        return {"ok": True, "op": "clear"}

    return {
        "ok": False,
        "error": "The recipient edit is ambiguous (e.g., missing replacement letter). Please specify the exact character or spelling.",
    }


# ── Phase 3: Exact Subject Editor ────────────────────────────────────────────

def edit_subject(
    current_subject: str,
    *,
    op: str = "set",
    text: str = "",
    target: str = "",
    replacement: str = "",
    position: Any = None,
    occurrence: Optional[int] = None,
    replace_all: bool = False,
) -> dict[str, Any]:
    """Targeted subject editing that preserves unaffected words & language."""
    before = (current_subject or "").strip()
    op_n = (op or "set").strip().lower()

    if op_n in ("clear", "clear_all"):
        return {"ok": True, "op": "clear", "before": before, "after": "", "changed": bool(before)}

    if op_n in ("set", "set_subject", "replace_subject", "update_subject", "change_subject", "rewrite_subject", "replace_all") or (op_n == "replace" and not (target or "").strip()):
        after = (text or replacement or "").strip()
        return {"ok": True, "op": op_n, "before": before, "after": after, "changed": after != before}

    if op_n == "append":
        add = (text or replacement or "").strip()
        if not add:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "No text provided to append to subject."}
        after = f"{before} {add}".strip() if before else add
        return {"ok": True, "op": op_n, "before": before, "after": after, "changed": after != before}

    if op_n == "remove_first_word":
        parts = before.split()
        if not parts:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Subject is empty."}
        after = " ".join(parts[1:]).strip()
        return {"ok": True, "op": op_n, "before": before, "after": after, "changed": True}

    if op_n == "remove_last_word":
        parts = before.split()
        if not parts:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Subject is empty."}
        after = " ".join(parts[:-1]).strip()
        return {"ok": True, "op": op_n, "before": before, "after": after, "changed": True}

    if op_n in ("replace_word", "replace_span", "replace_text", "replace_phrase", "replace_substring", "replace", "change", "edit_word", "edit_text", "correct_spelling", "fix_spelling"):
        tgt = (target or "").strip()
        repl = (replacement or text or "").strip()
        if not tgt:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify which word in the subject to replace."}
        pat = re.compile(rf"\b{re.escape(tgt)}\b", re.I) if re.match(r"^\w+$", tgt) else re.compile(re.escape(tgt), re.I)
        matches = list(pat.finditer(before))
        if not matches:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"'{tgt}' not found in subject '{before}'."}
        if len(matches) > 1 and occurrence is None and not replace_all:
            return {
                "ok": False,
                "needs_clarification": True,
                "match_count": len(matches),
                "op": op_n,
                "before": before,
                "after": before,
                "error": f"Found {len(matches)} occurrences of '{tgt}' in subject '{before}'. Which occurrence should I replace (or confirm replacing all)?",
            }
        if replace_all:
            after = pat.sub(lambda mm: (repl[:1].upper() + repl[1:] if (mm.group(0)[:1].isupper() and repl[:1].islower() and mm.group(0)[1:].islower()) else repl), before)
            return {"ok": True, "op": op_n, "before": before, "after": after, "changed": after != before, "count": len(matches)}
        occ_s = parse_ordinal(occurrence) if occurrence is not None and str(occurrence).strip() != "" else None
        idx = (len(matches) - 1) if occ_s == -1 else (max(1, min(len(matches), occ_s or 1)) - 1)
        m = matches[idx]
        matched_orig = before[m.start():m.end()]
        if matched_orig[:1].isupper() and repl[:1].islower() and matched_orig[1:].islower() and not repl.isupper():
            repl = repl[:1].upper() + repl[1:]
        after = before[:m.start()] + repl + before[m.end():]
        return {"ok": True, "op": op_n, "before": before, "after": after, "changed": after != before}

    if op_n in ("delete_word", "delete_span"):
        tgt = (target or text or "").strip()
        if not tgt:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify which word to delete from subject."}
        pat = re.compile(rf"\b{re.escape(tgt)}\b", re.I) if re.match(r"^\w+$", tgt) else re.compile(re.escape(tgt), re.I)
        m = pat.search(before)
        if not m:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"'{tgt}' not found in subject '{before}'."}
        after = re.sub(r"\s{2,}", " ", (before[:m.start()] + before[m.end():]).strip())
        return {"ok": True, "op": op_n, "before": before, "after": after, "changed": after != before}

    if op_n == "make_professional":
        if not before:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Subject is empty."}
        polished = _polish_subject_ai(before)
        return {"ok": True, "op": op_n, "before": before, "after": polished, "changed": polished != before}

    return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"Unsupported subject edit '{op_n}'."}


def _polish_subject_ai(subject: str) -> str:
    try:
        from core import gemini
        out = gemini.text(
            f"Rewrite this email subject to sound polished, natural, and professional while keeping the EXACT same meaning and language. "
            f"Output ONLY the improved subject line (no quotes, no explanation): {subject}",
            gemini.FAST,
            None,
            8000,
        )
        clean = (out or "").strip().strip("\"'")
        if clean and len(clean) <= 160:
            return clean
    except Exception:
        pass
    # Clean deterministic title-case polish fallback
    words = subject.strip().split()
    minor = {"a", "an", "the", "and", "or", "for", "of", "to", "in", "on", "at", "with", "by"}
    out_w = []
    for i, w in enumerate(words):
        if i == 0 or w.lower() not in minor:
            out_w.append(w[:1].upper() + w[1:])
        else:
            out_w.append(w.lower())
    return " ".join(out_w)


# ── HTML / Plain Text Utilities & Windows CF_HTML Clipboard ──────────────────

def plain_text_to_gmail_html(text: str) -> str:
    """Convert clean plain text (with paragraph breaks) into Gmail-native HTML blocks."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    blocks = re.split(r"\n{2,}", raw)
    parts: list[str] = []
    for idx, blk in enumerate(blocks):
        lines = blk.split("\n")
        escaped_lines = [html_lib.escape(ln) if ln else "<br>" for ln in lines]
        inner = "<br>".join(escaped_lines)
        parts.append(f"<div>{inner}</div>")
        if idx < len(blocks) - 1:
            parts.append("<div><br></div>")
    return "".join(parts)


def html_to_plain_text(html_str: str) -> str:
    """Extract clean readable plain text preserving paragraph and line breaks."""
    if not html_str:
        return ""
    s = html_str
    s = re.sub(r"<li\b[^>]*>", "\n• ", s, flags=re.I)
    s = re.sub(r"<div\b[^>]*>\s*<br\s*/?>\s*</div>", "\n\n", s, flags=re.I)
    s = re.sub(r"</(?:div|p|h[1-6]|blockquote|tr)>", "\n", s, flags=re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def build_cf_html(fragment_html: str) -> bytes:
    """Build Windows Clipboard `HTML Format` (CF_HTML v0.9) UTF-8 byte payload."""
    frag = fragment_html or ""
    header_tmpl = (
        "Version:0.9\r\n"
        "StartHTML:{start_html:010d}\r\n"
        "EndHTML:{end_html:010d}\r\n"
        "StartFragment:{start_frag:010d}\r\n"
        "EndFragment:{end_frag:010d}\r\n"
    )
    prefix = "<html><body>\r\n<!--StartFragment-->"
    suffix = "<!--EndFragment-->\r\n</body></html>"
    dummy = header_tmpl.format(start_html=0, end_html=0, start_frag=0, end_frag=0).encode("utf-8")
    prefix_b = prefix.encode("utf-8")
    frag_b = frag.encode("utf-8")
    suffix_b = suffix.encode("utf-8")

    start_html = len(dummy)
    start_frag = start_html + len(prefix_b)
    end_frag = start_frag + len(frag_b)
    end_html = end_frag + len(suffix_b)
    header_b = header_tmpl.format(
        start_html=start_html,
        end_html=end_html,
        start_frag=start_frag,
        end_frag=end_frag,
    ).encode("utf-8")
    return header_b + prefix_b + frag_b + suffix_b + b"\x00"


def set_clipboard_html_and_text(fragment_html: str, plain_text: str) -> bool:
    """Atomically write BOTH `HTML Format` (CF_HTML) and `CF_UNICODETEXT` to Windows Clipboard.

    Pasting (Ctrl+V) into Chrome Gmail's contenteditable compose editor preserves
    Gmail-native bold, italic, underline, colors, highlight, font family, font size,
    alignment, bulleted/numbered lists, indentation, and hyperlinks cleanly!
    """
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
    user32.RegisterClipboardFormatW.restype = ctypes.c_uint

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int

    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13
    cf_html_id = user32.RegisterClipboardFormatW("HTML Format")

    html_bytes = build_cf_html(fragment_html)
    text_bytes = (plain_text or "").encode("utf-16-le") + b"\x00\x00"

    def _put_mem(fmt: int, data: bytes) -> bool:
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(hmem)
        return bool(user32.SetClipboardData(fmt, hmem))

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.025)
    if not opened:
        return False
    try:
        user32.EmptyClipboard()
        ok1 = _put_mem(cf_html_id, html_bytes) if cf_html_id else False
        ok2 = _put_mem(CF_UNICODETEXT, text_bytes)
        return bool(ok1 and ok2)
    finally:
        user32.CloseClipboard()


# ── Phase 6 & 7: Rich HTML Body Editing & Targeted Formatting ────────────────

def _split_html_blocks(body_html: str) -> list[str]:
    """Split a Gmail HTML body into top-level content blocks (ignoring empty spacer divs)."""
    if not body_html or not body_html.strip():
        return []
    raw_blocks = re.findall(
        r"<(?:div|p|ul|ol|blockquote|h[1-6])\b[^>]*>.*?</(?:div|p|ul|ol|blockquote|h[1-6])>",
        body_html,
        flags=re.I | re.S,
    )
    if not raw_blocks:
        return [f"<div>{body_html}</div>"]
    # Filter out pure spacer divs `<div><br></div>`
    content = [b for b in raw_blocks if not re.fullmatch(r"<div\b[^>]*>\s*<br\s*/?>\s*</div>", b.strip(), re.I)]
    return content


def _join_html_blocks(blocks: list[str], *, extra_spacing: bool = False) -> str:
    if not blocks:
        return ""
    spacer = "<div><br></div><div><br></div>" if extra_spacing else "<div><br></div>"
    return spacer.join(blocks)


def _compile_flex_pattern(target: str, *, whole_word: bool = False) -> re.Pattern:
    """Compile case-insensitive regex matching exact single word or whitespace-flexible phrase/multiline."""
    t = (target or "").strip()
    if whole_word and re.match(r"^\w+$", t):
        return re.compile(rf"\b{re.escape(t)}\b", re.I)
    if re.search(r"\s", t):
        parts = [re.escape(p) for p in re.split(r"\s+", t) if p]
        return re.compile(r"\s+".join(parts), re.I)
    return re.compile(re.escape(t), re.I)


def _clean_empty_blocks(html_str: str) -> str:
    """Remove empty inline tags, empty blocks, doubled spacer divs, and leading/trailing <br> inside blocks."""
    s = html_str or ""
    # Strip empty inline wrappers left after cross-tag replacement/deletion (up to 3 nesting passes)
    for _ in range(3):
        ns = re.sub(r"<(b|i|u|s|em|strong|span|font|a)\b[^>]*></\1>", "", s, flags=re.I)
        if ns == s:
            break
        s = ns
    blocks = _split_html_blocks(s)
    kept: list[str] = []
    for b in blocks:
        # Trim leading/trailing <br> inside a block left when deleting its first/last line
        nb = re.sub(r"^(<(?:div|p)\b[^>]*>)(?:\s*<br\s*/?>\s*)+", r"\1", b, flags=re.I)
        nb = re.sub(r"(?:\s*<br\s*/?>\s*)+(</(?:div|p)>)$", r"\1", nb, flags=re.I)
        # Collapse 3+ consecutive <br> inside a block down to 2
        nb = re.sub(r"(?:<br\s*/?>\s*){3,}", "<br><br>", nb, flags=re.I)
        if html_to_plain_text(nb).strip():
            kept.append(nb)
    return _join_html_blocks(kept)


def _find_line_by_token_set(html_str: str, target: str) -> Optional[str]:
    """If `target` has >=2 words and matches the EXACT word set of exactly one line
    (e.g. 'Happy Birthday Subject' -> 'Subject: Happy Birthday'), return that exact line."""
    tgt_toks = set(re.findall(r"[a-z0-9]+", (target or "").lower()))
    if len(tgt_toks) < 2:
        return None
    plain = html_to_plain_text(html_str)
    lines = [ln.strip() for ln in plain.splitlines() if ln.strip()]
    hits = [ln for ln in lines if set(re.findall(r"[a-z0-9]+", ln.lower())) == tgt_toks]
    if len(hits) == 1:
        return hits[0]
    return None


def _replace_across_tags(
    html_str: str,
    target: str,
    repl_html: str,
    *,
    occurrence: int = 1,
    whole_word: bool = False,
) -> tuple[str, bool, str]:
    """Replace/delete a span that crosses inline tags (<b>, <span>), <br>, or block boundaries (</div><div>)."""
    if not html_str or not target:
        return html_str, False, ""
    tokens = re.split(r"(<[^>]+>)", html_str)
    # Build visible-text projection with per-char map -> (tok_idx, unesc_offset) or (tok_idx, -1) for <br>/block break
    proj_chars: list[str] = []
    char_map: list[tuple[int, int]] = []
    tok_unesc: dict[int, str] = {}
    for ti, tok in enumerate(tokens):
        if tok.startswith("<") and tok.endswith(">"):
            if re.fullmatch(r"<br\s*/?>", tok, re.I) or re.fullmatch(r"</(?:div|p|h[1-6]|li|blockquote|tr)>", tok, re.I):
                proj_chars.append("\n")
                char_map.append((ti, -1))
        else:
            u = html_lib.unescape(tok)
            tok_unesc[ti] = u
            for ci, ch in enumerate(u):
                proj_chars.append(ch)
                char_map.append((ti, ci))
    proj = "".join(proj_chars)
    pat = _compile_flex_pattern(target, whole_word=whole_word)
    matches = list(pat.finditer(proj))
    if not matches:
        return html_str, False, ""
    if occurrence == -1:
        m = matches[-1]
    elif occurrence > 0:
        if occurrence > len(matches):
            return html_str, False, ""
        m = matches[occurrence - 1]
    else:
        m = matches[0]
    s_idx, e_idx = m.start(), m.end()
    matched_text = proj[s_idx:e_idx]
    if s_idx >= e_idx:
        return html_str, False, ""

    # Track per-token character deletions (for text tokens) and <br> deletions (only <br>, never <div>/</div>!)
    del_ranges: dict[int, list[tuple[int, int]]] = {}
    drop_br: set[int] = set()
    insert_tok, insert_off = char_map[s_idx]
    for pos in range(s_idx, e_idx):
        ti, ci = char_map[pos]
        if ci == -1:
            if re.fullmatch(r"<br\s*/?>", tokens[ti], re.I):
                drop_br.add(ti)
        else:
            del_ranges.setdefault(ti, []).append((ci, ci + 1))

    out_tokens: list[str] = []
    inserted = False
    for ti, tok in enumerate(tokens):
        if tok.startswith("<") and tok.endswith(">"):
            if ti == insert_tok and insert_off == -1 and not inserted:
                out_tokens.append(repl_html)
                inserted = True
            if ti in drop_br:
                continue
            out_tokens.append(tok)
            continue
        if ti in tok_unesc and (ti in del_ranges or (ti == insert_tok and not inserted)):
            u = tok_unesc[ti]
            rm_set = {a for a, _ in del_ranges.get(ti, [])}
            pieces: list[str] = []
            for ci, ch in enumerate(u):
                if ti == insert_tok and ci == insert_off and not inserted:
                    pieces.append(repl_html)
                    inserted = True
                if ci not in rm_set:
                    pieces.append(html_lib.escape(ch))
            if ti == insert_tok and insert_off == len(u) and not inserted:
                pieces.append(repl_html)
                inserted = True
            out_tokens.append("".join(pieces))
        else:
            out_tokens.append(tok)

    result = _clean_empty_blocks("".join(out_tokens))
    return result, True, matched_text


def _replace_text_node_match(
    html_str: str,
    target: str,
    transform_fn,
    *,
    occurrence: int = 1,
    whole_word: bool = False,
) -> tuple[str, bool, str]:
    """Safely transform ONLY visible text matching `target` inside HTML (NEVER corrupting tags/attributes!)."""
    if not target:
        return html_str, False, "No target text specified."
    tokens = re.split(r"(<[^>]+>)", html_str)
    pat_str = rf"\b{re.escape(target)}\b" if (whole_word and re.match(r"^\w+$", target)) else re.escape(target)
    pat = re.compile(pat_str, re.I)

    seen = 0
    matched_text = ""
    changed = False
    out_tokens: list[str] = []

    for tok in tokens:
        if tok.startswith("<") and tok.endswith(">"):
            out_tokens.append(tok)
            continue
        if changed and occurrence > 0:
            out_tokens.append(tok)
            continue

        def _sub(m: re.Match) -> str:
            nonlocal seen, changed, matched_text
            seen += 1
            if occurrence == 0 or seen == occurrence:
                changed = True
                matched_text = m.group(0)
                return transform_fn(m.group(0))
            return m.group(0)

        unesc = html_lib.unescape(tok)
        new_tok = pat.sub(_sub, unesc)
        if new_tok != unesc:
            out_tokens.append(new_tok)
        else:
            out_tokens.append(tok)

    return "".join(out_tokens), changed, matched_text


def _transform_all_text_nodes(html_str: str, fn) -> str:
    tokens = re.split(r"(<[^>]+>)", html_str)
    out = []
    for tok in tokens:
        if tok.startswith("<") and tok.endswith(">"):
            out.append(tok)
        else:
            out.append(fn(tok))
    return "".join(out)


def _to_sentence_case(text: str) -> str:
    s = text.lower()
    return re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), s)


def apply_body_edit(
    body_html: str,
    *,
    op: str,
    text: str = "",
    target: str = "",
    replacement: str = "",
    paragraph_index: Any = None,
    sentence_index: Any = None,
    char_position: Any = None,
    old_char: str = "",
    new_char: str = "",
    occurrence: Any = None,
    replace_all: bool = False,
    instruction: str = "",
    anchor: str = "",
) -> dict[str, Any]:
    """Apply exact word-level, sentence-level, paragraph-level, or character-level edit to Gmail HTML body."""
    before_html = body_html or ""
    before_plain = html_to_plain_text(before_html)
    op_n = (op or "").strip().lower()

    if op_n in ("clear", "clear_all"):
        return {"ok": True, "op": "clear_all", "html": "", "text": "", "changed": bool(before_plain)}

    if op_n in ("set", "set_body", "rewrite_all", "replace_all", "replace_body", "replace_entire_body", "clear_and_set", "new_body", "overwrite", "overwrite_body") or (
        op_n == "replace" and not (target or "").strip() and (text or replacement or "").strip()
    ):
        new_html = plain_text_to_gmail_html(text or replacement)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": new_html != before_html}

    if op_n == "append":
        add = (text or "").strip()
        if not add:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "No text provided to append."}
        blocks = _split_html_blocks(before_html)
        add_blocks = _split_html_blocks(plain_text_to_gmail_html(add))
        new_html = _join_html_blocks(blocks + add_blocks)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n == "prepend":
        add = (text or "").strip()
        if not add:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "No text provided to prepend."}
        blocks = _split_html_blocks(before_html)
        add_blocks = _split_html_blocks(plain_text_to_gmail_html(add))
        new_html = _join_html_blocks(add_blocks + blocks)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in ("insert_before_paragraph", "insert_after_paragraph"):
        blocks = _split_html_blocks(before_html)
        idx = parse_ordinal(paragraph_index)
        if idx is None:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify paragraph index."}
        real_i = (len(blocks) - 1) if idx == -1 else (idx - 1)
        if real_i < 0 or real_i >= max(1, len(blocks)):
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Paragraph {idx} out of range (total {len(blocks)})."}
        ins_blocks = _split_html_blocks(plain_text_to_gmail_html(text))
        insert_at = real_i if op_n == "insert_before_paragraph" else real_i + 1
        blocks[insert_at:insert_at] = ins_blocks
        new_html = _join_html_blocks(blocks)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in ("insert_before_word", "insert_after_word"):
        anchor = (target or "").strip()
        ins = (text or replacement or "").strip()
        if not anchor or not ins:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify both anchor word and text to insert."}
        def _ins(orig: str) -> str:
            return f"{html_lib.escape(ins)} {orig}" if op_n == "insert_before_word" else f"{orig} {html_lib.escape(ins)}"
        new_html, ok_c, _ = _replace_text_node_match(before_html, anchor, _ins, occurrence=1, whole_word=True)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Anchor '{anchor}' not found in email body."}
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in ("replace_word", "replace_span", "replace_text", "replace_phrase", "replace_substring", "replace", "change", "edit_word", "edit_text", "update_word", "update_text", "edit_phrase", "replace_line", "edit_line", "correct_spelling", "fix_spelling"):
        tgt = (target or "").strip()
        repl = (replacement or text or "").strip()
        # Whole-body spelling/grammar correction when user asks to fix spelling without specifying a single word
        if op_n == "correct_spelling" and not tgt and not repl:
            if not before_plain.strip():
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Email body is empty."}
            polished = _polish_full_body_ai(before_plain, style="proofread")
            new_html = plain_text_to_gmail_html(polished)
            return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": new_html != before_html}
        if not tgt:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify which word or phrase to replace."}
        is_ww = re.match(r"^\w+$", tgt) is not None
        pat_chk = _compile_flex_pattern(tgt, whole_word=is_ww)
        hits_chk = list(pat_chk.finditer(before_plain))
        if not hits_chk:
            alt_line = _find_line_by_token_set(before_html, tgt)
            if alt_line:
                tgt = alt_line
                is_ww = False
                pat_chk = _compile_flex_pattern(tgt, whole_word=False)
                hits_chk = list(pat_chk.finditer(before_plain))
        if not hits_chk:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"'{tgt}' not found in email body."}

        # Resolve natural positional / paragraph / signature hints (e.g. 'under best regards', 'bottom', 'last', '2nd', paragraph_index=-1)
        occ_parsed = parse_ordinal(occurrence) if occurrence is not None and str(occurrence).strip() != "" else None
        p_parsed = parse_ordinal(paragraph_index) if paragraph_index is not None and str(paragraph_index).strip() != "" else None
        hint_low = f"{instruction or ''} {anchor or ''}".lower()
        chosen_occ_1based: Optional[int] = None

        if len(hits_chk) == 1:
            chosen_occ_1based = 1
        elif occ_parsed is not None and not replace_all:
            chosen_occ_1based = len(hits_chk) if occ_parsed == -1 else max(1, min(len(hits_chk), occ_parsed))
        elif not replace_all:
            # 1) Check explicit anchor phrase ('under best regards', 'after regards', 'signature', 'bottom', 'end')
            _anchor_phrases = [a.strip() for a in (anchor or "",) if a.strip()]
            for cue in ("best regards", "warm regards", "kind regards", "sincerely", "warm wishes", "yours truly", "thanks", "regards"):
                if cue in hint_low and cue not in _anchor_phrases:
                    _anchor_phrases.append(cue)
            if _anchor_phrases:
                for ap in _anchor_phrases:
                    m_anc = re.search(re.escape(ap), before_plain, re.I)
                    if m_anc:
                        after_hits = [idx_h for idx_h, mh in enumerate(hits_chk, 1) if mh.start() >= m_anc.start()]
                        if len(after_hits) == 1:
                            chosen_occ_1based = after_hits[0]
                            break
                        if after_hits:
                            chosen_occ_1based = after_hits[-1]
                            break
            # 2) Check 'bottom' / 'last' / 'signature' / 'end' or paragraph_index=-1 / 'last'
            if chosen_occ_1based is None and (
                p_parsed == -1
                or any(k in hint_low for k in ("bottom", "last", "signature", "sign-off", "sign off", "end of", "closing", "below"))
            ):
                chosen_occ_1based = len(hits_chk)
            # 3) Check 'top' / 'first' / 'greeting' / 'beginning' or paragraph_index=1
            elif chosen_occ_1based is None and (
                p_parsed == 1
                or any(k in hint_low for k in ("top", "first", "greeting", "opening", "beginning", "salutation"))
            ):
                chosen_occ_1based = 1
            # 4) Filter by specific paragraph_index if provided
            elif chosen_occ_1based is None and p_parsed is not None and p_parsed > 0:
                blocks_chk = _split_html_blocks(before_html)
                if 1 <= p_parsed <= len(blocks_chk):
                    target_block_txt = html_to_plain_text(blocks_chk[p_parsed - 1])
                    # Count occurrences in preceding blocks to map local match -> global occurrence index
                    prior_hits = sum(len(list(pat_chk.finditer(html_to_plain_text(b)))) for b in blocks_chk[: p_parsed - 1])
                    local_hits = list(pat_chk.finditer(target_block_txt))
                    if len(local_hits) == 1:
                        chosen_occ_1based = prior_hits + 1

        if len(hits_chk) > 1 and chosen_occ_1based is None and not replace_all:
            previews = [
                f"#{i}: …{before_plain[max(0, m.start()-16):min(len(before_plain), m.end()+16)].replace(chr(10), ' ')}…"
                for i, m in enumerate(hits_chk[:5], 1)
            ]
            return {
                "ok": False,
                "needs_clarification": True,
                "match_count": len(hits_chk),
                "op": op_n,
                "html": before_html,
                "text": before_plain,
                "error": f"Found {len(hits_chk)} occurrences of '{tgt}' in email body ({'; '.join(previews)}). Ask which occurrence to change or confirm replacing all.",
            }
        def _rep(orig: str) -> str:
            r_use = repl
            if orig[:1].isupper() and r_use[:1].islower() and orig[1:].islower() and not r_use.isupper():
                r_use = r_use[:1].upper() + r_use[1:]
            return html_lib.escape(r_use).replace("\n", "<br>")
        if replace_all:
            new_html = before_html
            # If replacement contains target (e.g. "Warm regards" -> "Warm regards,\n\nDeepani"),
            # avoid matching the newly inserted copy infinitely on occurrence=1.
            if tgt.lower() in repl.lower():
                new_html, ok_step, _ = _replace_text_node_match(new_html, tgt, _rep, occurrence=1, whole_word=is_ww)
                if not ok_step:
                    new_html, _, _ = _replace_across_tags(new_html, tgt, _rep(tgt), occurrence=1, whole_word=is_ww)
            else:
                for _ in range(len(hits_chk)):
                    new_html, ok_step, _ = _replace_text_node_match(new_html, tgt, _rep, occurrence=1, whole_word=is_ww)
                    if not ok_step:
                        new_html, ok_step, _ = _replace_across_tags(new_html, tgt, _rep(tgt), occurrence=1, whole_word=is_ww)
                    if not ok_step:
                        break
            if not repl:
                new_html = _clean_empty_blocks(new_html)
                new_html = _transform_all_text_nodes(new_html, lambda t: re.sub(r" {2,}", " ", re.sub(r" ([.,!?;:])", r"\1", t)))
            return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": new_html != before_html, "count": len(hits_chk)}
        occ_use = chosen_occ_1based or 1
        new_html, ok_c, _ = _replace_text_node_match(before_html, tgt, _rep, occurrence=occ_use, whole_word=is_ww)
        if not ok_c:
            orig_sample = hits_chk[occ_use - 1].group(0) if 0 <= occ_use - 1 < len(hits_chk) else tgt
            new_html, ok_c, _ = _replace_across_tags(before_html, tgt, _rep(orig_sample), occurrence=occ_use, whole_word=is_ww)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"'{tgt}' not found in email body."}
        if not repl:
            new_html = _clean_empty_blocks(new_html)
            new_html = _transform_all_text_nodes(new_html, lambda t: re.sub(r" {2,}", " ", re.sub(r" ([.,!?;:])", r"\1", t)))
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True, "occurrence_used": occ_use}

    if op_n in (
        "delete_word", "delete_span", "delete_phrase", "delete_text", "delete_line",
        "remove_word", "remove_span", "remove_phrase", "remove_text", "remove_line",
        "erase_word", "erase_text",
    ):
        tgt = (target or text or "").strip()
        if not tgt:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify which word or phrase to delete."}
        is_ww_del = re.match(r"^\w+$", tgt) is not None
        new_html, ok_c, _ = _replace_text_node_match(before_html, tgt, lambda _orig: "", occurrence=1, whole_word=is_ww_del)
        if not ok_c:
            new_html, ok_c, _ = _replace_across_tags(before_html, tgt, "", occurrence=1, whole_word=is_ww_del)
        if not ok_c:
            alt_line = _find_line_by_token_set(before_html, tgt)
            if alt_line:
                new_html, ok_c, _ = _replace_text_node_match(before_html, alt_line, lambda _orig: "", occurrence=1, whole_word=False)
                if not ok_c:
                    new_html, ok_c, _ = _replace_across_tags(before_html, alt_line, "", occurrence=1, whole_word=False)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"'{tgt}' not found in email body."}
        # Clean empty blocks/lines, double spaces, and stray spaces before punctuation
        new_html = _clean_empty_blocks(new_html)
        new_html = _transform_all_text_nodes(new_html, lambda t: re.sub(r" {2,}", " ", re.sub(r" ([.,!?;:])", r"\1", t)))
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in (
        "replace_paragraph", "delete_paragraph", "remove_paragraph",
        "edit_paragraph", "update_paragraph", "change_paragraph",
        "make_paragraph_professional",
    ):
        blocks = _split_html_blocks(before_html)
        if not blocks:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Email body is empty."}
        real_i: Optional[int] = None
        idx: Optional[int] = None
        p_tgt = (target or "").strip()
        if paragraph_index is None and p_tgt:
            # Find the paragraph matching `target` (never blindly delete signature -1!)
            pat_p = _compile_flex_pattern(p_tgt, whole_word=False)
            matching_is = [bi for bi, blk in enumerate(blocks) if pat_p.search(html_to_plain_text(blk))]
            if not matching_is:
                tgt_toks = set(re.findall(r"[a-z0-9]+", p_tgt.lower()))
                if len(tgt_toks) >= 2:
                    matching_is = [
                        bi for bi, blk in enumerate(blocks)
                        if tgt_toks.issubset(set(re.findall(r"[a-z0-9]+", html_to_plain_text(blk).lower())))
                    ]
            if len(matching_is) == 1:
                real_i = matching_is[0]
            elif len(matching_is) > 1:
                previews = [f"#{bi+1}: {html_to_plain_text(blocks[bi])[:50]}…" for bi in matching_is[:4]]
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "match_count": len(matching_is),
                    "op": op_n,
                    "html": before_html,
                    "text": before_plain,
                    "error": f"Multiple paragraphs matched '{p_tgt}' ({'; '.join(previews)}). Specify which paragraph number.",
                }
            else:
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Paragraph matching '{p_tgt}' not found in email body."}
        else:
            idx = parse_ordinal(paragraph_index if paragraph_index is not None else -1)
            if idx is None:
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify which paragraph to edit."}
            real_i = (len(blocks) - 1) if idx == -1 else (idx - 1)
            if real_i < 0 or real_i >= len(blocks):
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Paragraph {idx} out of range (total {len(blocks)})."}
        if op_n in ("delete_paragraph", "remove_paragraph"):
            blocks.pop(real_i)
        elif op_n in ("replace_paragraph", "edit_paragraph", "update_paragraph", "change_paragraph"):
            blocks[real_i] = f"<div>{html_lib.escape((replacement or text).strip()).replace(chr(10), '<br>')}</div>"
        else:
            orig_p = html_to_plain_text(blocks[real_i])
            polished = _polish_paragraph_ai(orig_p)
            blocks[real_i] = f"<div>{html_lib.escape(polished).replace(chr(10), '<br>')}</div>"
        new_html = _join_html_blocks(blocks)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in (
        "replace_sentence", "delete_sentence", "remove_sentence",
        "edit_sentence", "update_sentence", "change_sentence",
    ):
        # Sentence operations preserve other sentences & paragraphs!
        s_tgt = (target or "").strip()
        is_del_s = op_n in ("delete_sentence", "remove_sentence")
        if s_tgt:
            repl_s = "" if is_del_s else html_lib.escape((replacement or text).strip()).replace("\n", "<br>")
            new_html, ok_c, _ = _replace_text_node_match(before_html, s_tgt, lambda _o: repl_s, occurrence=1, whole_word=False)
            if not ok_c:
                new_html, ok_c, _ = _replace_across_tags(before_html, s_tgt, repl_s, occurrence=1, whole_word=False)
            if not ok_c:
                alt_line = _find_line_by_token_set(before_html, s_tgt)
                if alt_line:
                    new_html, ok_c, _ = _replace_text_node_match(before_html, alt_line, lambda _o: repl_s, occurrence=1, whole_word=False)
                    if not ok_c:
                        new_html, ok_c, _ = _replace_across_tags(before_html, alt_line, repl_s, occurrence=1, whole_word=False)
            if not ok_c:
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Sentence '{s_tgt[:60]}' not found."}
            if is_del_s:
                new_html = _clean_empty_blocks(new_html)
            new_html = _transform_all_text_nodes(new_html, lambda t: re.sub(r" {2,}", " ", t))
            return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}
        idx = parse_ordinal(sentence_index if sentence_index is not None else 1)
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", before_plain) if s.strip()]
        if not sents or idx is None:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Could not locate requested sentence."}
        real_i = (len(sents) - 1) if idx == -1 else (idx - 1)
        if real_i < 0 or real_i >= len(sents):
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Sentence {idx} out of range (total {len(sents)})."}
        chosen = sents[real_i]
        repl_s = "" if is_del_s else html_lib.escape((replacement or text).strip()).replace("\n", "<br>")
        new_html, ok_c, _ = _replace_text_node_match(before_html, chosen, lambda _o: repl_s, occurrence=1, whole_word=False)
        if not ok_c:
            new_html, ok_c, _ = _replace_across_tags(before_html, chosen, repl_s, occurrence=1, whole_word=False)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Sentence {idx} could not be replaced cleanly."}
        if is_del_s:
            new_html = _clean_empty_blocks(new_html)
        new_html = _transform_all_text_nodes(new_html, lambda t: re.sub(r" {2,}", " ", t))
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    # Character-level edits on a targeted word (or first matching word / whole body)
    if op_n in ("replace_char", "remove_char", "remove_extra_char", "insert_char_after"):
        scope_word = (target or "").strip()
        idx = parse_ordinal(char_position)
        if scope_word:
            def _char_edit(orig: str) -> str:
                if op_n == "replace_char" and idx is not None:
                    ri = (len(orig) - 1) if idx == -1 else (idx - 1)
                    if 0 <= ri < len(orig):
                        return orig[:ri] + (new_char or replacement) + orig[ri + 1:]
                elif op_n == "remove_char" and idx is not None:
                    ri = (len(orig) - 1) if idx == -1 else (idx - 1)
                    if 0 <= ri < len(orig):
                        return orig[:ri] + orig[ri + 1:]
                elif op_n == "remove_extra_char" and old_char:
                    m_dup = re.search(re.escape(old_char) + re.escape(old_char), orig, re.I)
                    if m_dup:
                        return orig[:m_dup.start() + len(old_char)] + orig[m_dup.end():]
                    m_one = list(re.finditer(re.escape(old_char), orig, re.I))
                    if m_one:
                        mm = m_one[-1]
                        return orig[:mm.start()] + orig[mm.end():]
                elif op_n == "insert_char_after":
                    ins_ch = new_char or text or replacement
                    if idx is None or idx == -1:
                        return orig + ins_ch
                    if 0 <= idx <= len(orig):
                        return orig[:idx] + ins_ch + orig[idx:]
                return orig

            new_html, ok_c, _ = _replace_text_node_match(before_html, scope_word, _char_edit, occurrence=1, whole_word=False)
            if not ok_c or new_html == before_html:
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Character edit failed on '{scope_word}'."}
            return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}
        return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify the target word for character-level body editing."}

    if op_n in (
        "make_professional", "rewrite_professional", "polish", "improve",
        "make_formal", "make_informal", "make_friendly",
        "rewrite", "rewrite_body", "update_body", "modify_body", "edit_content",
        "make_longer", "expand", "elaborate", "make_shorter", "shorten", "condense",
    ):
        if not before_plain.strip():
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Email body is empty; tell me what email to write first."}
        if op_n in ("make_informal", "make_friendly"):
            style_mode = "informal"
        elif op_n == "make_formal":
            style_mode = "formal"
        elif op_n in ("make_longer", "expand", "elaborate"):
            style_mode = "longer"
        elif op_n in ("make_shorter", "shorten", "condense"):
            style_mode = "shorter"
        else:
            style_mode = "professional"
        req_instr = (instruction or text or replacement or "").strip()
        polished = _polish_full_body_ai(before_plain, style=style_mode, instruction=req_instr)
        new_html = plain_text_to_gmail_html(polished)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": new_html != before_html}

    return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Unsupported body edit operation '{op_n}'."}


def _polish_full_body_ai(body_text: str, *, style: str = "professional", instruction: str = "") -> str:
    """Rewrite an existing email body to ChatGPT-grade quality, faithfully applying any explicit edit instruction."""
    mode_desc = {
        "proofread": "fix ONLY spelling, grammar, and punctuation errors while keeping the exact wording, tone, and structure",
        "informal": "rewrite in a warm, natural, friendly, well-structured style suitable for friends/family/close colleagues",
        "formal": "rewrite in a crisp, respectful, executive-grade formal email style with clear greeting, structured paragraphs, and polite closing",
        "longer": "expand and elaborate thoughtfully into a richer, well-developed multi-paragraph email (while keeping the true occasion and tone)",
        "shorter": "tighten into a crisp, concise, clear email while preserving every key fact, name, date, and closing",
        "professional": "rewrite to sound polished, natural, articulate, and ChatGPT-quality while matching the email's true occasion (warm for birthday/festival, formal for job/leave/business)",
    }.get(style, "rewrite to sound polished and natural")
    instr_block = (
        f"\nUSER'S SPECIFIC EDIT INSTRUCTION (MUST BE FOLLOWED ACCURATELY, overriding conflicting older wording such as dates or occasion):\n{instruction.strip()}\n"
        if (instruction or "").strip()
        else ""
    )
    try:
        from core import gemini
        out = gemini.text(
            f"You are an expert email editor. {mode_desc.capitalize()}.\n"
            f"{instr_block}"
            "Preserve ALL existing names, dates, email addresses, numbers, facts, and the exact language/script (English, Tamil, or Tanglish) UNLESS the user's specific edit instruction asks to change them.\n"
            "Do NOT invent personal details, company names, gifts, or commitments. Output ONLY the finished email body (use blank lines between paragraphs):\n\n"
            f"{body_text}",
            gemini.FAST,
            None,
            15000,
        )
        clean = (out or "").strip()
        if clean:
            return clean
    except Exception:
        pass
    return body_text


def _polish_paragraph_ai(paragraph: str) -> str:
    try:
        from core import gemini
        out = gemini.text(
            f"Rewrite ONLY this single email paragraph to sound more polished and professional while keeping the EXACT same meaning, facts, and language. "
            f"Do NOT invent any new facts, dates, or names. Output ONLY the rewritten paragraph:\n\n{paragraph}",
            gemini.FAST,
            None,
            10000,
        )
        clean = (out or "").strip()
        if clean:
            return clean
    except Exception:
        pass
    return paragraph


_FMT_STOPWORDS = {
    "change", "only", "just", "make", "convert", "turn", "set", "apply",
    "format", "style", "word", "words", "phrase", "text", "name", "into",
    "to", "as", "in", "the", "a", "an", "my", "this", "that", "please",
    "email", "gmail", "body", "paragraph", "bold", "italic", "italics",
    "underline", "underlined", "strikethrough", "strike", "highlight",
    "color", "colour", "font", "size", "pannu", "pannunga", "maathu",
    "maatru", "matum", "mattum", "மட்டும்", "போல்ட்", "செய்", "மாற்று",
}


def _extract_format_target_from_instruction(
    instruction: str,
    body_text: str,
    format_type: str = "",
) -> tuple[str, str, Any]:
    """Extract `(target, scope, paragraph_index)` from a natural-language formatting request."""
    raw = (instruction or "").strip()
    if not raw:
        return "", "", None
    low = raw.lower()

    # Explicit whole-body intent
    if re.search(
        r"\b(?:entire|whole|full)\s+(?:email|mail|body|message|letter)\b|\ball\s+text\b|\beverything\b|\bellam\b",
        low,
    ):
        return "", "all", None

    # Explicit paragraph / heading intent
    if re.search(r"\b(?:heading|first\s+line)\b", low):
        return "", "heading", None
    m_para = re.search(r"\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last)\s+paragraph\b", low)
    if m_para:
        p_map = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "last": -1}
        return "", "", p_map.get(m_para.group(1), 1)

    # Explicit quoted target phrase
    m_q = re.search(r"""["']([^"']{1,120})["']""", raw)
    if m_q:
        return m_q.group(1).strip(), "", None

    # Strip command stopwords (English + Tamil/Tanglish)
    raw_tokens = re.findall(r"[A-Za-z0-9&'_]+|[\u0B80-\u0BFF]+", raw)
    fmt_toks = set(re.findall(r"[a-z0-9]+", (format_type or "").lower()))
    cand = [
        t for t in raw_tokens
        if t.lower() not in _FMT_STOPWORDS and t.lower() not in fmt_toks and t != "&"
    ]
    if not cand:
        return "", "", None

    plain = body_text or ""
    # Find longest contiguous span matching body_text (allowing &, comma, -, /, 'and' connectors)
    if plain:
        for span_len in range(len(cand), 0, -1):
            for start in range(0, len(cand) - span_len + 1):
                sub = cand[start : start + span_len]
                pat_str = r"(?:\s*(?:&|,|-|/|\band\b)\s*|\s+)".join(re.escape(w) for w in sub)
                if span_len == 1 and re.match(r"^\w+$", sub[0]):
                    pat_str = rf"\b{pat_str}\b"
                m_hit = re.search(pat_str, plain, re.I)
                if m_hit:
                    # If there are additional distinct tokens matching elsewhere in body,
                    # return all candidate words so multi-word separate formatting works too!
                    if span_len == 1 and len(cand) >= 2:
                        present_all = [
                            w for w in dict.fromkeys(cand)
                            if w.lower() != "and" and re.search(rf"\b{re.escape(w)}\b", plain, re.I)
                        ]
                        if len(present_all) >= 2:
                            return " ".join(present_all), "", None
                    return m_hit.group(0).strip(), "", None

    return " ".join(cand), "", None


def _format_flex_target_in_html(
    before_html: str,
    tgt: str,
    wrap_fn,
) -> tuple[str, bool, str]:
    """Wrap ONLY the matched word/phrase (or separate requested words) in HTML without touching other text."""
    def _wrap_escaped_match(m_str: str) -> str:
        return wrap_fn(html_lib.escape(m_str))

    def _safe_replace_in_nodes(html_s: str, target_s: str, *, whole_word: bool) -> tuple[str, bool, str]:
        if not target_s:
            return html_s, False, ""
        tokens = re.split(r"(<[^>]+>)", html_s)
        pat_str = rf"\b{re.escape(target_s)}\b" if (whole_word and re.match(r"^\w+$", target_s)) else re.escape(target_s)
        pat = re.compile(pat_str, re.I)
        matched_t = ""
        changed = False
        out: list[str] = []
        for tok in tokens:
            if tok.startswith("<") and tok.endswith(">"):
                out.append(tok)
                continue
            if changed:
                out.append(tok)
                continue
            unesc = html_lib.unescape(tok)
            m = pat.search(unesc)
            if not m:
                out.append(tok)
                continue
            changed = True
            matched_t = m.group(0)
            out.append(
                html_lib.escape(unesc[: m.start()])
                + _wrap_escaped_match(m.group(0))
                + html_lib.escape(unesc[m.end() :])
            )
        return "".join(out), changed, matched_t

    is_single_word = re.match(r"^\w+$", tgt) is not None
    # 1. Exact single text-node match
    new_html, ok_c, matched = _safe_replace_in_nodes(before_html, tgt, whole_word=is_single_word)
    if ok_c:
        return new_html, True, matched

    # 2. Exact match crossing inline tags
    plain = html_to_plain_text(before_html)
    pat_exact = _compile_flex_pattern(tgt, whole_word=is_single_word)
    m_ex = pat_exact.search(plain)
    if m_ex:
        orig_span = m_ex.group(0)
        new_html, ok_c, matched = _replace_across_tags(
            before_html, orig_span, _wrap_escaped_match(orig_span), occurrence=1, whole_word=False
        )
        if ok_c:
            return new_html, True, matched

    # 3. Multi-word punctuation-tolerant contiguous match (e.g. "nithish ultron" -> "Nithish & Ultron")
    words = [w for w in re.findall(r"[A-Za-z0-9'_]+|[\u0B80-\u0BFF]+", tgt) if w.lower() not in ("and", "&")]
    if len(words) >= 2:
        flex_pat = r"(?:\s*(?:&|,|-|/|\band\b)\s*|\s+)".join(re.escape(w) for w in words)
        m_flex = re.search(flex_pat, plain, re.I)
        if m_flex:
            orig_span = m_flex.group(0)
            new_html, ok_c, matched = _safe_replace_in_nodes(before_html, orig_span, whole_word=False)
            if ok_c:
                return new_html, True, matched
            new_html, ok_c, matched = _replace_across_tags(
                before_html, orig_span, _wrap_escaped_match(orig_span), occurrence=1, whole_word=False
            )
            if ok_c:
                return new_html, True, matched

        # 4. Separate-word match (e.g. "Nithish" in greeting & "Ultron" in signature)
        distinct_present = [
            w for w in dict.fromkeys(words)
            if re.search(rf"\b{re.escape(w)}\b" if re.match(r"^\w+$", w) else re.escape(w), plain, re.I)
        ]
        if distinct_present:
            cur_html = before_html
            matched_parts: list[str] = []
            for w in distinct_present:
                cur_html, ok_w, mw = _safe_replace_in_nodes(
                    cur_html, w, whole_word=re.match(r"^\w+$", w) is not None
                )
                if ok_w:
                    matched_parts.append(mw)
            if matched_parts:
                return cur_html, True, ", ".join(matched_parts)

    return before_html, False, ""


def apply_body_formatting(
    body_html: str,
    *,
    format_type: str,
    value: str = "",
    target: str = "",
    paragraph_index: Any = None,
    url: str = "",
    scope: str = "",
    instruction: str = "",
) -> dict[str, Any]:
    """Apply Gmail-supported rich formatting to a SPECIFIC word/phrase, paragraph, or entire body (Phase 7).

    Never reformats the whole email when a specific word or paragraph is requested.
    """
    before = body_html or ""
    if not before.strip():
        return {"ok": False, "html": before, "text": "", "error": "Email body is empty; type or generate content before formatting."}

    fmt = (format_type or "").strip().lower().replace(" ", "_").replace("-", "_")
    # Normalize common LLM/voice aliases so font style & color commands always succeed cleanly!
    _fmt_aliases = {
        "b": "bold",
        "i": "italic",
        "italics": "italic",
        "u": "underline",
        "underlined": "underline",
        "strike": "strikethrough",
        "color": "text_color",
        "colour": "text_color",
        "font_color": "text_color",
        "font_colour": "text_color",
        "text_colour": "text_color",
        "fg_color": "text_color",
        "bg": "highlight_color",
        "bg_color": "highlight_color",
        "highlight": "highlight_color",
        "marker": "highlight_color",
        "font": "font_family",
        "font_style": "font_family",
        "font_name": "font_family",
        "typeface": "font_family",
        "size": "font_size",
        "text_size": "font_size",
        "bullets": "bullet_list",
        "bullet": "bullet_list",
        "numbers": "numbered_list",
        "numbered": "numbered_list",
    }
    fmt = _fmt_aliases.get(fmt, fmt)
    val = (value or "").strip()
    tgt = (target or "").strip()

    # Smart rescue when caller passes format_type='font_style'|'font_family'|'style' with value='bold'|'italic'|'underline'...
    _val_style_low = val.lower().replace("-", "_").replace(" ", "_")
    _STYLE_VALUES = {
        "bold": "bold", "b": "bold",
        "italic": "italic", "italics": "italic", "i": "italic",
        "underline": "underline", "underlined": "underline", "u": "underline",
        "strikethrough": "strikethrough", "strike": "strikethrough",
        "uppercase": "uppercase", "lowercase": "lowercase", "sentence_case": "sentence_case",
        "clear_formatting": "clear_formatting", "normal": "clear_formatting",
    }
    if fmt in ("font_family", "style", "text_style", "format_text", "") and _val_style_low in _STYLE_VALUES:
        fmt = _STYLE_VALUES[_val_style_low]
        val = ""

    # Validate Gmail capability honestly BEFORE transforming
    if fmt == "font_family":
        val_norm_font = val.lower().replace("_", " ").strip()
        css_font = GMAIL_SUPPORTED_FONTS.get(val.lower()) or GMAIL_SUPPORTED_FONTS.get(val_norm_font)
        if not css_font:
            supported = ", ".join(sorted({"Sans Serif", "Serif", "Fixed Width", "Wide", "Narrow", "Comic Sans MS", "Garamond", "Georgia", "Tahoma", "Trebuchet MS", "Verdana"}))
            return {
                "ok": False,
                "supported": False,
                "html": before,
                "text": html_to_plain_text(before),
                "error": f"Gmail does not natively support the font '{val}'. Available Gmail fonts: {supported}.",
            }
    if fmt == "text_color":
        c_low = val.lower().replace("_", " ").strip()
        css_color = val if re.fullmatch(r"#[0-9a-fA-F]{3,6}", val) else GMAIL_NAMED_COLORS.get(c_low)
        if not css_color:
            return {
                "ok": False,
                "supported": False,
                "html": before,
                "text": html_to_plain_text(before),
                "error": f"Unsupported color '{val}'. Try standard Gmail colors like blue, dark blue, light blue, red, green, purple, orange, navy, gray, or a #hex code.",
            }
    if fmt in ("highlight", "highlight_color", "background_color"):
        c_low = val.lower().replace("_", " ").strip()
        css_bg = val if re.fullmatch(r"#[0-9a-fA-F]{3,6}", val) else GMAIL_HIGHLIGHT_COLORS.get(c_low, GMAIL_NAMED_COLORS.get(c_low))
        if not css_bg:
            return {"ok": False, "supported": False, "html": before, "text": html_to_plain_text(before), "error": f"Unsupported highlight color '{val}'."}
    if fmt == "font_size":
        sz_low = val.lower()
        if sz_low in ("increase", "bigger", "up", "heading"):
            css_size = "20px"
        elif sz_low in ("decrease", "smaller", "down"):
            css_size = "11px"
        elif re.fullmatch(r"\d+(?:px|pt)", sz_low):
            css_size = sz_low
        else:
            css_size = GMAIL_FONT_SIZES.get(sz_low, "18px")

    # Inline wrapper builder
    def _wrap_inline(inner_html: str) -> str:
        if fmt == "bold":
            return f"<b>{inner_html}</b>"
        if fmt == "italic":
            return f"<i>{inner_html}</i>"
        if fmt == "underline":
            return f"<u>{inner_html}</u>"
        if fmt in ("strikethrough", "strike"):
            return f"<s>{inner_html}</s>"
        if fmt == "font_family":
            return f'<span style="font-family:{css_font};">{inner_html}</span>'
        if fmt == "font_size":
            return f'<span style="font-size:{css_size};">{inner_html}</span>'
        if fmt == "text_color":
            return f'<span style="color:{css_color};">{inner_html}</span>'
        if fmt in ("highlight", "highlight_color", "background_color"):
            return f'<span style="background-color:{css_bg};">{inner_html}</span>'
        if fmt in ("hyperlink", "link"):
            href = (url or val or "").strip()
            if href and not re.match(r"^https?://|^mailto:", href, re.I):
                href = "https://" + href
            return f'<a href="{html_lib.escape(href, quote=True)}">{inner_html}</a>'
        if fmt == "uppercase":
            return _transform_all_text_nodes(inner_html, lambda t: t.upper())
        if fmt == "lowercase":
            return _transform_all_text_nodes(inner_html, lambda t: t.lower())
        if fmt == "sentence_case":
            return _transform_all_text_nodes(inner_html, _to_sentence_case)
        if fmt == "clear_formatting":
            return html_lib.escape(html_to_plain_text(inner_html))
        return inner_html

    # Block-level formatting (alignment, lists, indent, paragraph_spacing)
    if fmt in ("align", "alignment", "align_left", "align_center", "align_right", "bullet_list", "bulleted_list", "numbered_list", "ordered_list", "indent", "outdent", "paragraph_spacing"):
        blocks = _split_html_blocks(before)
        if not blocks:
            return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": "No paragraphs found to format."}

        if fmt == "paragraph_spacing":
            extra = val.lower() not in ("tight", "compact", "normal", "single")
            new_html = _join_html_blocks(blocks, extra_spacing=extra)
            return {"ok": True, "format": fmt, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

        # Select target block indices
        if paragraph_index is not None:
            p_i = parse_ordinal(paragraph_index)
            if p_i is None:
                return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Invalid paragraph index '{paragraph_index}'."}
            ri = (len(blocks) - 1) if p_i == -1 else (p_i - 1)
            if ri < 0 or ri >= len(blocks):
                return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Paragraph {p_i} out of range."}
            indices = [ri]
        elif tgt:
            indices = [i for i, b in enumerate(blocks) if tgt.lower() in html_to_plain_text(b).lower()]
            if not indices:
                return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Could not find paragraph containing '{tgt}'."}
        else:
            indices = list(range(len(blocks)))

        if fmt in ("align", "alignment", "align_left", "align_center", "align_right"):
            direction = fmt.replace("align_", "") if fmt.startswith("align_") else (val.lower() or "left")
            if direction not in ("left", "center", "right", "justify"):
                return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Unsupported alignment '{direction}'."}
            for i in indices:
                inner = re.sub(r"^<div\b[^>]*>|</div>$", "", blocks[i].strip(), flags=re.I)
                blocks[i] = f'<div style="text-align:{direction};">{inner}</div>'
            new_html = _join_html_blocks(blocks)
            return {"ok": True, "format": f"align_{direction}", "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

        if fmt in ("bullet_list", "bulleted_list", "numbered_list", "ordered_list"):
            tag = "ol" if "number" in fmt or "order" in fmt else "ul"
            items = []
            for i in indices:
                lines = [ln.strip() for ln in html_to_plain_text(blocks[i]).splitlines() if ln.strip()]
                for ln in lines:
                    items.append(f"<li>{html_lib.escape(ln)}</li>")
            list_html = f"<{tag}>{''.join(items)}</{tag}>"
            first_i = indices[0]
            new_blocks = [b for idx_b, b in enumerate(blocks) if idx_b not in set(indices)]
            new_blocks.insert(first_i, list_html)
            new_html = _join_html_blocks(new_blocks)
            return {"ok": True, "format": fmt, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

        if fmt == "indent":
            for i in indices:
                blocks[i] = f'<blockquote style="margin:0 0 0 40px;border:none;padding:0;">{blocks[i]}</blockquote>'
            new_html = _join_html_blocks(blocks)
            return {"ok": True, "format": fmt, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

        if fmt == "outdent":
            for i in indices:
                blocks[i] = re.sub(r"^<blockquote\b[^>]*>|</blockquote>$", "", blocks[i].strip(), flags=re.I)
            new_html = _join_html_blocks(blocks)
            return {"ok": True, "format": fmt, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    # Inline / case / clear formatting:
    scope_low = (scope or "").strip().lower()
    _WHOLE_SCOPES = ("all", "entire", "whole", "body", "email")
    _PARA_SCOPES = ("heading", "first_line", "first_paragraph")

    # 0. Rescue target / paragraph / scope from natural-language instruction if caller omitted `target`
    if (not tgt) and (paragraph_index is None) and (scope_low not in (_WHOLE_SCOPES + _PARA_SCOPES)) and instruction:
        inferred_tgt, inferred_scope, inferred_para = _extract_format_target_from_instruction(
            instruction, html_to_plain_text(before), fmt
        )
        if inferred_tgt:
            tgt = inferred_tgt
        elif inferred_scope:
            scope = inferred_scope
            scope_low = inferred_scope.lower()
        elif inferred_para is not None:
            paragraph_index = inferred_para

    # 1. Specific word / phrase target (NEVER affects other words!)
    if tgt:
        new_html, ok_c, matched = _format_flex_target_in_html(before, tgt, _wrap_inline)
        if not ok_c:
            import difflib as _difflib
            plain_words = list(dict.fromkeys(re.findall(r"[A-Za-z0-9_']+", html_to_plain_text(before))))
            low_to_orig: dict[str, str] = {}
            for w in plain_words:
                low_to_orig.setdefault(w.lower(), w)
            close_low = _difflib.get_close_matches(tgt.lower(), list(low_to_orig.keys()), n=3, cutoff=0.50)
            close = [low_to_orig[c] for c in close_low]
            hint = f" Closest words in email body: {', '.join(close)}." if close else ""
            return {
                "ok": False,
                "needs_clarification": bool(close),
                "suggestions": close,
                "html": before,
                "text": html_to_plain_text(before),
                "error": f"Could not find '{tgt}' in email body.{hint}",
            }
        return {
            "ok": True,
            "format": fmt,
            "target": matched,
            "html": new_html,
            "text": html_to_plain_text(new_html),
            "changed": new_html != before,
        }

    # 2. Specific paragraph / heading target
    if paragraph_index is not None or scope_low in _PARA_SCOPES:
        blocks = _split_html_blocks(before)
        p_i = 1 if scope_low in _PARA_SCOPES else parse_ordinal(paragraph_index)
        if not blocks or p_i is None:
            return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": "Could not locate target paragraph."}
        ri = (len(blocks) - 1) if p_i == -1 else (p_i - 1)
        if ri < 0 or ri >= len(blocks):
            return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Paragraph {p_i} out of range."}
        inner = re.sub(r"^<div\b[^>]*>|</div>$", "", blocks[ri].strip(), flags=re.I)
        blocks[ri] = f"<div>{_wrap_inline(inner)}</div>"
        new_html = _join_html_blocks(blocks)
        return {"ok": True, "format": fmt, "paragraph": p_i, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    # 2b. ANTI-WHOLE-BODY GUARD: never silently bold/italicize/underline the entire email!
    if fmt in ("bold", "italic", "underline", "strikethrough", "highlight_color", "hyperlink") and scope_low not in _WHOLE_SCOPES:
        return {
            "ok": False,
            "needs_clarification": True,
            "html": before,
            "text": html_to_plain_text(before),
            "error": (
                f"Specify which exact word or phrase to make '{fmt}' using target='...', "
                "or pass scope='all' / paragraph_index=1 to format the whole email/paragraph."
            ),
        }

    # 3. Entire body (only when no specific word/paragraph was requested)
    if fmt == "clear_formatting":
        plain = html_to_plain_text(before)
        new_html = plain_text_to_gmail_html(plain)
        return {"ok": True, "format": fmt, "html": new_html, "text": plain, "changed": True}

    blocks = _split_html_blocks(before)
    new_blocks = []
    for b in blocks:
        inner = re.sub(r"^<div\b[^>]*>|</div>$", "", b.strip(), flags=re.I)
        new_blocks.append(f"<div>{_wrap_inline(inner)}</div>")
    new_html = _join_html_blocks(new_blocks)
    return {"ok": True, "format": fmt, "scope": "all", "html": new_html, "text": html_to_plain_text(new_html), "changed": True}


# ── Phase 4: Signature Management ────────────────────────────────────────────

_SIGN_OFF_STARTERS = (
    "best regards", "warm regards", "kind regards", "regards", "sincerely",
    "yours sincerely", "yours faithfully", "yours truly", "warm wishes",
    "best wishes", "with love", "cheers", "thanks", "thank you", "many thanks",
    "with gratitude", "respectfully", "அன்புடன்", "நன்றியுடன்", "நன்றி",
)


def update_body_signature(
    body_html: str,
    *,
    sender_name: Optional[str] = None,
    sign_off: Optional[str] = None,
    remove: bool = False,
) -> dict[str, Any]:
    """Add, update, or remove the closing sign-off and sender name cleanly."""
    blocks = _split_html_blocks(body_html)
    # Detect existing signature block at the end
    sig_idx: Optional[int] = None
    if blocks:
        last_plain = html_to_plain_text(blocks[-1]).strip()
        first_ln = last_plain.splitlines()[0].strip().lower().rstrip(",.!") if last_plain else ""
        if any(first_ln == s or first_ln.startswith(s + ",") for s in _SIGN_OFF_STARTERS):
            sig_idx = len(blocks) - 1
        elif len(blocks) >= 2:
            prev_plain = html_to_plain_text(blocks[-2]).strip().lower().rstrip(",.!")
            if any(prev_plain == s for s in _SIGN_OFF_STARTERS) and len(last_plain.split()) <= 4:
                sig_idx = len(blocks) - 2

    if remove:
        if sig_idx is not None:
            blocks = blocks[:sig_idx]
        new_html = _join_html_blocks(blocks)
        return {"ok": True, "removed": sig_idx is not None, "html": new_html, "text": html_to_plain_text(new_html)}

    existing_sign_off = "Best regards,"
    existing_name = ""
    if sig_idx is not None:
        sig_lines = [ln.strip() for ln in html_to_plain_text(_join_html_blocks(blocks[sig_idx:])).splitlines() if ln.strip()]
        if sig_lines:
            existing_sign_off = sig_lines[0]
        if len(sig_lines) >= 2:
            existing_name = sig_lines[1]
        blocks = blocks[:sig_idx]

    final_sign_off = (sign_off or existing_sign_off).strip()
    if final_sign_off and not final_sign_off.endswith((",", ".", "!")):
        final_sign_off += ","
    final_name = (sender_name if sender_name is not None else existing_name).strip()

    sig_html = f"<div>{html_lib.escape(final_sign_off)}"
    if final_name:
        sig_html += f"<br>{html_lib.escape(final_name)}"
    sig_html += "</div>"
    blocks.append(sig_html)
    new_html = _join_html_blocks(blocks)
    return {
        "ok": True,
        "sign_off": final_sign_off,
        "sender_name": final_name,
        "html": new_html,
        "text": html_to_plain_text(new_html),
    }


# ── Phase 4 & 5: AI Professional Email Generator ─────────────────────────────

def _get_verified_profile_sender_name() -> str:
    """Return verified saved profile user_name if configured (NEVER invents an unverified name)."""
    try:
        from memory.config_manager import get_user_name
        raw = (get_user_name() or "").strip()
        if raw and raw.lower() not in ("boss", "user", "unknown"):
            return raw
    except Exception:
        pass
    return ""


def generate_professional_email(
    purpose: str,
    *,
    recipient_name: str = "",
    tone: str = "auto",
    language: str = "English",
    signature_name: str = "",
    sign_off: str = "",
    include_subject: bool = True,
    extra_details: str = "",
    research: bool = False,
) -> dict[str, Any]:
    """Generate a complete, well-structured, context-appropriate email (subject + multi-paragraph body).

    Strictly obeys Phase 4, 5 & 9 rules:
      - Matches tone & length to purpose (warm/natural for birthday wishes, formal/structured for job/business/academic).
      - Runs current web research via `core.seo_research_agent` ONLY when `research=True` (never on ordinary emails!).
      - Never invents personal facts, dates, promises, statistics, or relationships.
      - Uses exact requested signature, or verified saved profile name if unspecified (empty if none configured).
    """
    purp = (purpose or "").strip()
    if not purp:
        return {"ok": False, "error": "Please describe the purpose of the email you want generated."}

    final_sig_name = (signature_name or "").strip() or _get_verified_profile_sender_name()
    rec_display = (recipient_name or "").strip()
    lang_use = (language or "English").strip()
    tone_use = (tone or "auto").strip()
    research_notes = ""
    if research:
        try:
            from core.seo_research_agent import research_topic_dated
            r_out = research_topic_dated(purp)
            if isinstance(r_out, dict) and r_out.get("summary"):
                research_notes = str(r_out["summary"])[:900]
        except Exception:
            try:
                from actions.web_search import web_search
                s_out = str(web_search({"mode": "search", "query": purp}) or "")
                if s_out:
                    research_notes = s_out[:900]
            except Exception:
                pass

    prompt = (
        "You are an expert writer crafting a polished, ChatGPT-quality email ready to send in Gmail.\n"
        f"Purpose / Topic: {purp}\n"
        f"Recipient Name: {rec_display or '(not specified — use a natural greeting without inventing a name)'}\n"
        f"Requested Tone: {tone_use} (if 'auto': warm, genuine & personal for birthday/festival/function/personal wishes; respectful, crisp & structured for leave letter/job application/internship/official/college/business/complaint/follow-up)\n"
        f"Language & Script: {lang_use} (preserve exact requested language — English, Tamil Unicode, or Tanglish)\n"
        f"Requested Sign-off: {sign_off or '(match tone naturally: Warm wishes, / With love, / Best regards, / Sincerely,)'}\n"
        f"Sender Signature Name: {final_sig_name or '(omit sender name — end with sign-off only)'}\n"
        + (f"Extra Details: {extra_details}\n" if extra_details else "")
        + (f"Verified Current Research Notes (use only if directly relevant; NEVER fabricate statistics):\n{research_notes}\n" if research_notes else "")
        + "\nTOPIC-SPECIFIC EXCELLENCE GUIDE:\n"
        "- Birthday wishes (personal/friend): heartfelt, cheerful, specific to friendship/joy — NEVER write 'on behalf of the entire team', 'workplace', or 'continued prosperity' unless the user explicitly asked for a corporate/team/boss email!\n"
        "- Leave letter: crisp formal subject ('Leave Application – [Date/Reason]'), clear request, bracketed placeholders like [Start Date] if omitted, coverage/handover note, respectful closing.\n"
        "- Job / internship application: sharp subject ('Application for <Role> – <Name>'), strong concise opening, 2 focused paragraphs highlighting fit/enthusiasm (no fabricated degrees/metrics), polite call to action & closing.\n"
        "- Festival / wedding / function invitation: warm, celebratory subject & inviting body with bracketed [Date] / [Time] / [Venue] placeholders only when not provided.\n"
        "- Thank you / follow-up / apology / meeting / business / complaint: natural opening, clear main point, actionable next step, polite closing.\n"
        "\nSTRICT RULES:\n"
        "1. Structure: clear Greeting -> engaging Opening -> 2 to 3 well-written paragraphs -> natural Closing -> Sign-off (+ Sender Name ONLY if provided).\n"
        "2. Sound genuinely human, articulate, and tailored — zero robotic fluff, zero clichés, zero typos.\n"
        "3. NEVER invent personal facts, ages, dates, gift promises, company names, attachments, or credentials not given above.\n"
        "4. Return STRICT JSON ONLY: {\"subject\": \"...\", \"body\": \"...\", \"tone\": \"...\"}. Use \\n\\n between paragraphs in body.\n"
    )

    try:
        from core import gemini
        raw = gemini.text(prompt, gemini.FAST, None, 15000)
        if raw:
            m = re.search(r"\{[\s\S]*\}", raw)
            if m:
                data = json.loads(m.group(0))
                subj = str(data.get("subject") or "").strip()
                body = str(data.get("body") or "").strip()
                used_tone = str(data.get("tone") or tone_use).strip()
                if body and len(body) >= 60:
                    return {
                        "ok": True,
                        "source": "gemini",
                        "subject": subj if include_subject else "",
                        "body": body,
                        "body_html": plain_text_to_gmail_html(body),
                        "tone": used_tone,
                        "language": lang_use,
                        "signature_name": final_sig_name,
                    }
    except Exception:
        pass

    # High-quality deterministic fallback (if offline / API momentarily unavailable)
    return _fallback_structured_email(
        purp,
        recipient_name=rec_display,
        tone=tone_use,
        language=lang_use,
        signature_name=final_sig_name,
        sign_off=sign_off,
        include_subject=include_subject,
    )


def _fallback_structured_email(
    purpose: str,
    *,
    recipient_name: str = "",
    tone: str = "auto",
    language: str = "English",
    signature_name: str = "",
    sign_off: str = "",
    include_subject: bool = True,
) -> dict[str, Any]:
    low = purpose.lower()
    greeting_name = recipient_name or ("Friend" if "friend" in low or "birthday" in low else "")
    sig_block_tail = f"\n{signature_name}" if signature_name else ""

    if "birthday" in low:
        subj = f"Warmest Birthday Wishes{', ' + recipient_name if recipient_name else ''}!"
        greet = f"Dear {greeting_name}," if greeting_name else "Dear Friend,"
        so = (sign_off or "Warm wishes,").rstrip(",") + ","
        body = (
            f"{greet}\n\n"
            "Wishing you a very happy birthday! I hope your special day brings you plenty of joy, laughter, and memorable moments with the people who mean the most to you.\n\n"
            "May the year ahead bring you good health, continued success in everything you work toward, and new opportunities that make every day rewarding. You truly deserve all the happiness and positivity that comes your way.\n\n"
            "Take some time to relax, celebrate, and enjoy every bit of your day to the fullest. Wishing you once again a wonderful birthday and a fantastic year ahead!\n\n"
            f"{so}{sig_block_tail}"
        )
        t_out = "warm-professional"
    elif "congrat" in low:
        subj = "Heartfelt Congratulations on Your Achievement!"
        greet = f"Dear {recipient_name}," if recipient_name else "Hello,"
        so = (sign_off or "Warm regards,").rstrip(",") + ","
        body = (
            f"{greet}\n\n"
            "Heartfelt congratulations on your wonderful achievement! It is truly inspiring to see your dedication and hard work pay off so well.\n\n"
            "Reaching this milestone reflects the consistent effort, focus, and perseverance you have put in. I have no doubt that this success is only the beginning of many more accomplishments ahead.\n\n"
            "Wishing you continued growth, fulfillment, and success in all your future endeavors.\n\n"
            f"{so}{sig_block_tail}"
        )
        t_out = "professional"
    elif "thank" in low or "appreciat" in low:
        subj = "Thank You for Your Support and Assistance"
        greet = f"Dear {recipient_name}," if recipient_name else "Dear Sir/Madam,"
        so = (sign_off or "Best regards,").rstrip(",") + ","
        body = (
            f"{greet}\n\n"
            "I am writing to express my sincere gratitude for your generous time, guidance, and support. Your assistance made a meaningful difference and is deeply appreciated.\n\n"
            "Thank you once again for your thoughtfulness and willingness to help. I look forward to staying in touch and working together again in the future.\n\n"
            f"{so}{sig_block_tail}"
        )
        t_out = "professional"
    elif "apolog" in low or "sorry" in low:
        subj = "Sincere Apologies"
        greet = f"Dear {recipient_name}," if recipient_name else "Hello,"
        so = (sign_off or "Sincerely,").rstrip(",") + ","
        body = (
            f"{greet}\n\n"
            "I am writing to offer my sincere apologies for any inconvenience caused. I take full responsibility and truly regret how this situation unfolded.\n\n"
            "Please know that I value our relationship and am committed to making sure this does not happen again. Thank you for your patience and understanding.\n\n"
            f"{so}{sig_block_tail}"
        )
        t_out = "formal"
    else:
        subj = _polish_subject_ai(purpose[:90])
        greet = f"Dear {recipient_name}," if recipient_name else "Hello,"
        so = (sign_off or "Best regards,").rstrip(",") + ","
        body = (
            f"{greet}\n\n"
            f"I hope this email finds you well. I am writing to you regarding {purpose.rstrip('.')}.\n\n"
            "Please let me know a convenient time to discuss this further or if you need any additional details from my side. I would be glad to provide any information that would be helpful.\n\n"
            "Thank you for your time and consideration. I look forward to hearing from you soon.\n\n"
            f"{so}{sig_block_tail}"
        )
        t_out = tone if tone != "auto" else "professional"

    return {
        "ok": True,
        "source": "structured_fallback",
        "subject": subj if include_subject else "",
        "body": body,
        "body_html": plain_text_to_gmail_html(body),
        "tone": t_out,
        "language": language,
        "signature_name": signature_name,
    }


# ── Session Container with Undo/Redo & Stage Telemetry ───────────────────────

@dataclass
class GmailComposeSession:
    session_id: str = field(default_factory=lambda: f"gmc_{uuid.uuid4().hex[:8]}")
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:8]}")
    state: GmailComposeState = GmailComposeState.IDLE
    hwnd: Optional[int] = None
    recipients: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    subject: str = ""
    body_html: str = ""
    signature_name: str = ""
    sign_off: str = ""
    pending_send_action_id: str = ""
    sent_action_ids: set[str] = field(default_factory=set)
    stage_timings_ms: dict[str, float] = field(default_factory=dict)
    _undo_stack: list[tuple[list[str], str, str]] = field(default_factory=list)
    _redo_stack: list[tuple[list[str], str, str]] = field(default_factory=list)
    updated_at: float = field(default_factory=time.monotonic)

    def push_undo(self) -> None:
        self._undo_stack.append((list(self.recipients), self.subject, self.body_html))
        if len(self._undo_stack) > 40:
            del self._undo_stack[:-40]
        self._redo_stack.clear()
        self.updated_at = time.monotonic()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append((list(self.recipients), self.subject, self.body_html))
        self.recipients, self.subject, self.body_html = self._undo_stack.pop()
        self.updated_at = time.monotonic()
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append((list(self.recipients), self.subject, self.body_html))
        self.recipients, self.subject, self.body_html = self._redo_stack.pop()
        self.updated_at = time.monotonic()
        return True

    @property
    def body_text(self) -> str:
        return html_to_plain_text(self.body_html)

    def primary_recipient(self) -> str:
        return self.recipients[0] if self.recipients else ""

    def reset(self) -> None:
        self.session_id = f"gmc_{uuid.uuid4().hex[:8]}"
        self.task_id = f"task_{uuid.uuid4().hex[:8]}"
        self.state = GmailComposeState.IDLE
        self.recipients.clear()
        self.cc.clear()
        self.bcc.clear()
        self.subject = ""
        self.body_html = ""
        self.signature_name = ""
        self.sign_off = ""
        self.pending_send_action_id = ""
        self._undo_stack.clear()
        self._redo_stack.clear()
        self.updated_at = time.monotonic()

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "task_id": self.task_id,
            "state": self.state.value,
            "recipients": list(self.recipients),
            "cc": list(self.cc),
            "bcc": list(self.bcc),
            "subject": self.subject,
            "body_preview": self.body_text[:280],
            "body_length": len(self.body_text),
            "has_formatting": bool(re.search(r"<(?:b|i|u|s|span|ul|ol|blockquote|a)\b", self.body_html or "", re.I)),
            "stage_timings_ms": dict(self.stage_timings_ms),
        }
