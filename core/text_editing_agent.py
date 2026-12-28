"""
core/text_editing_agent.py — Shared Intelligent Text-Editing Layer for Chrome & Notepad (Phase 3).

Provides a single deterministic, unit-testable editing model distinguishing:
  - APPEND (default when adding text — never erases existing text; duplicate-guarded!)
  - REPLACE_SPAN (replaces ONLY the requested word/phrase; preserves surrounding text!)
  - REPLACE_ALL (only when explicitly requested)
  - INSERT_AT (start / end / before:<anchor> / after:<anchor>)
  - DELETE_SPAN (confirms target exists first; removes ONLY that target!)
  - CLEAR_ALL (only when explicitly requested)
  - SUBMIT (only when explicitly requested)

Also detects unsupported rich-text formatting requests for plain-text Notepad
(per-word font color, bold, italic, underline, font family/size) so ULTRON reports
the limitation honestly instead of pretending formatting was applied.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional


class TextEditOp(str, Enum):
    APPEND = "append"
    REPLACE_SPAN = "replace_span"
    REPLACE_ALL = "replace_all"
    INSERT_AT = "insert_at"
    DELETE_SPAN = "delete_span"
    DELETE_SELECTED = "delete_selected"
    SELECT_ALL = "select_all"
    CLEAR_ALL = "clear_all"
    SUBMIT = "submit"


@dataclass
class TextEditResult:
    ok: bool
    op: TextEditOp
    before: str
    after: str
    changed: bool
    duplicate_prevented: bool = False
    error: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "op": self.op.value,
            "changed": self.changed,
            "duplicate_prevented": self.duplicate_prevented,
            "before": self.before,
            "after": self.after,
            "error": self.error,
            "note": self.note,
        }


_UNSUPPORTED_NOTEPAD_FORMAT_RE = re.compile(
    r"\b(?:change\s+(?:the\s+)?(?:font\s+)?colou?r|make\s+(?:.+?\s+)?(?:bold|italic|underlined?|red|blue|green|yellow|purple|pink|orange)|"
    r"highlight\s+(?:the\s+)?(?:word|text|sentence)|font\s+colou?r|text\s+colou?r|per[- ]word\s+colou?r)\b",
    re.IGNORECASE,
)


def detect_unsupported_notepad_formatting(command_text: str) -> Optional[str]:
    """Detect rich-text / per-word color formatting requests that standard Windows Notepad cannot do."""
    if _UNSUPPORTED_NOTEPAD_FORMAT_RE.search(command_text or ""):
        return (
            "Standard Windows Notepad is a plain-text editor and does not support "
            "per-word font colors, highlighting, bold, italic, or underline formatting. "
            "If you'd like rich formatting, let me know and I can use WordPad/Word/HTML instead."
        )
    return None


def _smart_join(existing: str, addition: str, *, newline: bool = False) -> str:
    add = addition or ""
    if not existing:
        return add
    if newline:
        sep = "" if existing.endswith(("\n", "\r")) else "\n"
        return existing + sep + add
    if existing[-1].isspace() or (add and add[0].isspace()):
        return existing + add
    if add and add[0] in ".,!?;:)":
        return existing + add
    return existing + " " + add


def apply_text_edit(
    existing: str,
    op: TextEditOp,
    *,
    text: str = "",
    target: str = "",
    position: str = "end",
    newline: bool = False,
    prevent_duplicate: bool = True,
    case_sensitive: bool = False,
) -> TextEditResult:
    """Apply a deterministic, verified text-editing operation to `existing` content."""
    before = existing if existing is not None else ""

    if op == TextEditOp.APPEND:
        add = (text or "").strip() if not (text or "").startswith("\n") else text
        if not add:
            return TextEditResult(False, op, before, before, False, error="No text provided to append.")
        # Duplicate prevention: if the document/bar ALREADY ends with the exact requested phrase, don't double-insert!
        if prevent_duplicate and before.strip():
            norm_b = re.sub(r"\s+", " ", before.strip()).lower()
            norm_a = re.sub(r"\s+", " ", add.strip()).lower()
            if norm_b.endswith(norm_a):
                return TextEditResult(
                    True, op, before, before, False,
                    duplicate_prevented=True,
                    note=f"'{add.strip()}' is already at the end of the text; skipped duplicate append.",
                )
        after = _smart_join(before, add, newline=newline)
        return TextEditResult(
            True, op, before, after, after != before,
            note=f"Appended '{add.strip()}' while preserving existing text.",
        )

    if op == TextEditOp.REPLACE_ALL:
        after = text if text is not None else ""
        return TextEditResult(
            True, op, before, after, after != before,
            note="Replaced entire content as explicitly requested.",
        )

    if op == TextEditOp.CLEAR_ALL:
        return TextEditResult(True, op, before, "", before != "", note="Cleared all text.")

    if op == TextEditOp.REPLACE_SPAN:
        tgt = (target or "")
        if not tgt:
            return TextEditResult(False, op, before, before, False, error="No target word/phrase specified to replace.")
        flags = 0 if case_sensitive else re.IGNORECASE
        pat = re.compile(re.escape(tgt), flags)
        if not pat.search(before):
            return TextEditResult(
                False, op, before, before, False,
                error=f"Target text '{tgt}' was not found in the current content; nothing was modified.",
            )
        after, count = pat.subn(lambda _m: text, before, count=1)
        return TextEditResult(
            count > 0, op, before, after, after != before,
            note=f"Replaced only '{tgt}' with '{text}', preserving the rest of the text.",
        )

    if op == TextEditOp.DELETE_SPAN:
        tgt = (target or "")
        if not tgt:
            return TextEditResult(False, op, before, before, False, error="No target word/phrase specified to delete.")
        flags = 0 if case_sensitive else re.IGNORECASE
        pat = re.compile(re.escape(tgt), flags)
        if not pat.search(before):
            return TextEditResult(
                False, op, before, before, False,
                error=f"Target text '{tgt}' was not found in the current content; nothing was deleted.",
            )
        # Remove only the matched span and collapse any accidental double space left between adjacent words
        m = pat.search(before)
        assert m is not None
        left = before[: m.start()]
        right = before[m.end() :]
        if left.endswith(" ") and right.startswith(" "):
            after = left + right[1:]
        elif left.endswith(" ") and (not right or right[0] in ".,!?;:"):
            after = left.rstrip(" ") + right
        elif not left and right.startswith(" "):
            after = right.lstrip(" ")
        else:
            after = left + right
        return TextEditResult(
            True, op, before, after, after != before,
            note=f"Deleted only '{tgt}', preserving all unrelated text.",
        )

    if op == TextEditOp.INSERT_AT:
        ins = text or ""
        if not ins:
            return TextEditResult(False, op, before, before, False, error="No text provided to insert.")
        pos = (position or "end").strip()
        pos_l = pos.lower()
        if pos_l in ("start", "beginning", "top"):
            after = _smart_join(ins, before) if before else ins
            return TextEditResult(True, op, before, after, True, note=f"Inserted '{ins}' at the start.")
        if pos_l in ("end", "bottom"):
            return apply_text_edit(before, TextEditOp.APPEND, text=ins, newline=newline, prevent_duplicate=prevent_duplicate)
        if pos_l.startswith("before:"):
            anchor = pos[7:].strip()
            m = re.search(re.escape(anchor), before, re.IGNORECASE)
            if not m:
                return TextEditResult(False, op, before, before, False, error=f"Anchor '{anchor}' not found in content.")
            after = before[: m.start()] + ins + ("" if ins.endswith(" ") else " ") + before[m.start() :]
            return TextEditResult(True, op, before, after, True, note=f"Inserted '{ins}' before '{anchor}'.")
        if pos_l.startswith("after:"):
            anchor = pos[6:].strip()
            m = re.search(re.escape(anchor), before, re.IGNORECASE)
            if not m:
                return TextEditResult(False, op, before, before, False, error=f"Anchor '{anchor}' not found in content.")
            after = before[: m.end()] + ("" if ins.startswith((" ", ".", ",", "!", "?")) else " ") + ins + before[m.end() :]
            return TextEditResult(True, op, before, after, True, note=f"Inserted '{ins}' after '{anchor}'.")
        return apply_text_edit(before, TextEditOp.APPEND, text=ins, newline=newline, prevent_duplicate=prevent_duplicate)

    return TextEditResult(False, op, before, before, False, error=f"Unsupported text edit operation: {op.value}")
