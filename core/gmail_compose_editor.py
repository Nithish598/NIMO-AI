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
    "crimson": "#b71c1c",
    "blue": "#1155cc",
    "navy": "#0b3d91",
    "sky blue": "#2196f3",
    "green": "#1e7e34",
    "dark green": "#145a32",
    "orange": "#e65100",
    "yellow": "#f9ab00",
    "gold": "#d4a017",
    "purple": "#6a1b9a",
    "violet": "#7b1fa2",
    "pink": "#c2185b",
    "magenta": "#ad1457",
    "gray": "#5f6368",
    "grey": "#5f6368",
    "brown": "#5d4037",
    "teal": "#00695c",
    "cyan": "#00838f",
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
) -> dict[str, Any]:
    """Targeted subject editing that preserves unaffected words & language."""
    before = (current_subject or "").strip()
    op_n = (op or "set").strip().lower()

    if op_n in ("clear", "clear_all"):
        return {"ok": True, "op": "clear", "before": before, "after": "", "changed": bool(before)}

    if op_n in ("set", "replace_all", "replace"):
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

    if op_n in ("replace_word", "replace_span", "correct_spelling"):
        tgt = (target or "").strip()
        repl = (replacement or text or "").strip()
        if not tgt:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": "Specify which word in the subject to replace."}
        pat = re.compile(rf"\b{re.escape(tgt)}\b", re.I) if re.match(r"^\w+$", tgt) else re.compile(re.escape(tgt), re.I)
        m = pat.search(before)
        if not m:
            return {"ok": False, "op": op_n, "before": before, "after": before, "error": f"'{tgt}' not found in subject '{before}'."}
        # Preserve leading capitalization if user replaced a capitalized word with lowercase
        matched_orig = before[m.start():m.end()]
        if matched_orig[:1].isupper() and repl[:1].islower() and matched_orig[1:].islower():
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
) -> dict[str, Any]:
    """Apply exact word-level, sentence-level, paragraph-level, or character-level edit to Gmail HTML body."""
    before_html = body_html or ""
    before_plain = html_to_plain_text(before_html)
    op_n = (op or "").strip().lower()

    if op_n in ("clear", "clear_all"):
        return {"ok": True, "op": "clear_all", "html": "", "text": "", "changed": bool(before_plain)}

    if op_n in ("set", "set_body", "rewrite_all", "replace_all"):
        new_html = plain_text_to_gmail_html(text)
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

    if op_n in ("replace_word", "replace_span", "correct_spelling"):
        tgt = (target or "").strip()
        repl = (replacement or text or "").strip()
        if not tgt:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify which word or phrase to replace."}
        def _rep(orig: str) -> str:
            r_use = repl
            if orig[:1].isupper() and r_use[:1].islower() and orig[1:].islower():
                r_use = r_use[:1].upper() + r_use[1:]
            return html_lib.escape(r_use)
        new_html, ok_c, _ = _replace_text_node_match(before_html, tgt, _rep, occurrence=1, whole_word=re.match(r"^\w+$", tgt) is not None)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"'{tgt}' not found in email body."}
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in ("delete_word", "delete_span"):
        tgt = (target or text or "").strip()
        if not tgt:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify which word or phrase to delete."}
        new_html, ok_c, _ = _replace_text_node_match(before_html, tgt, lambda _orig: "", occurrence=1, whole_word=re.match(r"^\w+$", tgt) is not None)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"'{tgt}' not found in email body."}
        # Clean double spaces created by deleting a single word
        new_html = _transform_all_text_nodes(new_html, lambda t: re.sub(r" {2,}", " ", re.sub(r" ([.,!?;:])", r"\1", t)))
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in ("replace_paragraph", "delete_paragraph", "make_paragraph_professional"):
        blocks = _split_html_blocks(before_html)
        if not blocks:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Email body is empty."}
        idx = parse_ordinal(paragraph_index if paragraph_index is not None else -1)
        if idx is None:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": "Specify which paragraph to edit."}
        real_i = (len(blocks) - 1) if idx == -1 else (idx - 1)
        if real_i < 0 or real_i >= len(blocks):
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Paragraph {idx} out of range (total {len(blocks)})."}
        if op_n == "delete_paragraph":
            blocks.pop(real_i)
        elif op_n == "replace_paragraph":
            blocks[real_i] = f"<div>{html_lib.escape((replacement or text).strip())}</div>"
        else:
            orig_p = html_to_plain_text(blocks[real_i])
            polished = _polish_paragraph_ai(orig_p)
            blocks[real_i] = f"<div>{html_lib.escape(polished)}</div>"
        new_html = _join_html_blocks(blocks)
        return {"ok": True, "op": op_n, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

    if op_n in ("replace_sentence", "delete_sentence"):
        # Sentence operations preserve other sentences & paragraphs!
        s_tgt = (target or "").strip()
        if s_tgt:
            repl_s = "" if op_n == "delete_sentence" else html_lib.escape((replacement or text).strip())
            new_html, ok_c, _ = _replace_text_node_match(before_html, s_tgt, lambda _o: repl_s, occurrence=1, whole_word=False)
            if not ok_c:
                return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Sentence '{s_tgt[:60]}' not found."}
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
        repl_s = "" if op_n == "delete_sentence" else html_lib.escape((replacement or text).strip())
        new_html, ok_c, _ = _replace_text_node_match(before_html, chosen, lambda _o: repl_s, occurrence=1, whole_word=False)
        if not ok_c:
            return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Sentence {idx} could not be replaced cleanly."}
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

    return {"ok": False, "op": op_n, "html": before_html, "text": before_plain, "error": f"Unsupported body edit operation '{op_n}'."}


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


def apply_body_formatting(
    body_html: str,
    *,
    format_type: str,
    value: str = "",
    target: str = "",
    paragraph_index: Any = None,
    url: str = "",
    scope: str = "",
) -> dict[str, Any]:
    """Apply Gmail-supported rich formatting to a SPECIFIC word/phrase, paragraph, or entire body (Phase 7).

    Never reformats the whole email when a specific word or paragraph is requested.
    """
    before = body_html or ""
    if not before.strip():
        return {"ok": False, "html": before, "text": "", "error": "Email body is empty; type or generate content before formatting."}

    fmt = (format_type or "").strip().lower().replace(" ", "_").replace("-", "_")
    val = (value or "").strip()
    tgt = (target or "").strip()

    # Validate Gmail capability honestly BEFORE transforming
    if fmt == "font_family":
        css_font = GMAIL_SUPPORTED_FONTS.get(val.lower())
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
        c_low = val.lower()
        css_color = val if re.fullmatch(r"#[0-9a-fA-F]{3,6}", val) else GMAIL_NAMED_COLORS.get(c_low)
        if not css_color:
            return {
                "ok": False,
                "supported": False,
                "html": before,
                "text": html_to_plain_text(before),
                "error": f"Unsupported color '{val}'. Try standard Gmail colors like blue, red, green, purple, orange, navy, gray, or a #hex code.",
            }
    if fmt in ("highlight", "highlight_color", "background_color"):
        c_low = val.lower()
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
            return f'<span style="font-family:{GMAIL_SUPPORTED_FONTS[val.lower()]};">{inner_html}</span>'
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
    # 1. Specific word / phrase target (NEVER affects other words!)
    if tgt:
        new_html, ok_c, matched = _replace_text_node_match(
            before, tgt, _wrap_inline, occurrence=1, whole_word=re.match(r"^\w+$", tgt) is not None
        )
        if not ok_c:
            return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Could not find '{tgt}' in email body."}
        return {
            "ok": True,
            "format": fmt,
            "target": matched,
            "html": new_html,
            "text": html_to_plain_text(new_html),
            "changed": new_html != before,
        }

    # 2. Specific paragraph / heading target
    if paragraph_index is not None or (scope or "").lower() in ("heading", "first_line", "first_paragraph"):
        blocks = _split_html_blocks(before)
        p_i = 1 if (scope or "").lower() in ("heading", "first_line", "first_paragraph") else parse_ordinal(paragraph_index)
        if not blocks or p_i is None:
            return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": "Could not locate target paragraph."}
        ri = (len(blocks) - 1) if p_i == -1 else (p_i - 1)
        if ri < 0 or ri >= len(blocks):
            return {"ok": False, "html": before, "text": html_to_plain_text(before), "error": f"Paragraph {p_i} out of range."}
        inner = re.sub(r"^<div\b[^>]*>|</div>$", "", blocks[ri].strip(), flags=re.I)
        blocks[ri] = f"<div>{_wrap_inline(inner)}</div>"
        new_html = _join_html_blocks(blocks)
        return {"ok": True, "format": fmt, "paragraph": p_i, "html": new_html, "text": html_to_plain_text(new_html), "changed": True}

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
) -> dict[str, Any]:
    """Generate a complete, well-structured, context-appropriate email (subject + multi-paragraph body).

    Strictly obeys Phase 4 & 5 rules:
      - Matches tone & length to purpose (warm/natural for birthday wishes, formal/structured for job/business/academic).
      - Never invents personal facts, dates, promises, or relationships.
      - Uses exact requested signature, or verified saved profile name if unspecified (empty if none configured).
    """
    purp = (purpose or "").strip()
    if not purp:
        return {"ok": False, "error": "Please describe the purpose of the email you want generated."}

    final_sig_name = (signature_name or "").strip() or _get_verified_profile_sender_name()
    rec_display = (recipient_name or "").strip()
    lang_use = (language or "English").strip()
    tone_use = (tone or "auto").strip()

    prompt = (
        "You are writing a real, polished email to be typed directly into Gmail.\n"
        f"Purpose: {purp}\n"
        f"Recipient Name: {rec_display or '(not specified — use a natural greeting without inventing a name)'}\n"
        f"Requested Tone: {tone_use} (choose the best natural tone if 'auto': warm & heartfelt for birthday/personal, polished & formal for job/college/business/official)\n"
        f"Language: {lang_use}\n"
        f"Requested Sign-off: {sign_off or '(choose natural context-matched sign-off such as Warm wishes, or Best regards,)'}\n"
        f"Sender Signature Name: {final_sig_name or '(omit sender name — end with sign-off only)'}\n"
        + (f"Extra Details: {extra_details}\n" if extra_details else "")
        + "\nSTRICT RULES:\n"
        "1. Write a COMPLETE, natural, well-structured email with:\n"
        "   - Clear Greeting\n"
        "   - Thoughtful Opening sentence\n"
        "   - 2 to 3 well-developed paragraphs for the main message and supporting thoughts (NOT just 3 short generic lines)\n"
        "   - Warm/appropriate closing sentence\n"
        "   - Sign-off + Sender Signature Name (ONLY if Sender Signature Name is provided above)\n"
        "2. Match length naturally to the occasion — detailed and polished, never robotic or bloated.\n"
        "3. Do NOT force corporate jargon into a friendly birthday message.\n"
        "4. NEVER invent personal details, specific dates, ages, gift promises, phone numbers, company names, or facts not provided.\n"
        "5. Return STRICT JSON ONLY with keys {\"subject\": \"...\", \"body\": \"...\", \"tone\": \"...\"}. Use \\n\\n between paragraphs in body.\n"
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
