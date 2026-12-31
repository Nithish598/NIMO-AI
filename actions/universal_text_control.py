"""
actions/universal_text_control.py — Auto-discovered ULTRON Action Tool for the Shared Universal Text Engine.

Handles:
  - Active app/tab/website/input-field inspection (`inspect`)
  - Context-aware typing into the currently active field (`type`) — ChatGPT, Claude, YouTube, Instagram,
    WhatsApp draft, Gmail, Notepad, or any active website (NEVER Chrome's address bar unless requested!)
  - Context-aware searching (`search`) — YouTube search box, in-page website search, ChatGPT/Claude prompt,
    etc.; uses Chrome address bar / Google ONLY when `explicit_browser_search=true`
  - Strict targeted single-word/phrase edits (`replace_word`, `delete_word`, `insert_before`, `insert_after`)
    with ZERO Ctrl+A and multiple-occurrence ambiguity clarification
  - Context-aware formatting (`format`) with honest capability checks on plain-text editors
  - WhatsApp unsent draft entry & single-word draft edits (`draft_whatsapp`, `edit_whatsapp_draft`) — NEVER sends
  - Professional Gmail drafting/editing with separate To/Subject/Body & optional research (`compose_gmail`, `edit_gmail`)
  - Undo / redo (`undo`, `redo`)
"""
from __future__ import annotations

from typing import Any


def _fmt_result(res: dict[str, Any]) -> str:
    if res.get("ok"):
        return str(res.get("message") or res.get("after") or "Done.")
    if res.get("needs_clarification"):
        return f"[NEEDS_CLARIFICATION] {res.get('error') or 'Please clarify which occurrence or field to edit.'}"
    return f"ERROR: {res.get('error') or 'Operation failed.'}"


def universal_text_control(parameters: dict[str, Any] | None = None, player: Any = None, **kwargs: Any) -> str:
    params = parameters or {}
    action = str(params.get("action") or "inspect").strip().lower().replace("-", "_").replace(" ", "_")
    if player:
        try:
            player.write_log(f"[universal_text] {action}")
        except Exception:
            pass

    from core.universal_text_engine import get_universal_text_engine
    eng = get_universal_text_engine()

    if action in ("inspect", "context", "status", "detect"):
        ctx = eng.detect_context()
        d = ctx.to_dict()
        foc = d.get("focused_field")
        foc_desc = f"{foc['role']} ('{foc['name']}', editable={foc['editable']})" if foc else "none"
        return (
            f"Active app: {d['app_key']} | window='{d['window_title']}' | site='{d['site_key']}' "
            f"| url='{d['url']}' | method={d['detection_method']} | focused={foc_desc} "
            f"| visible_fields={len(d['visible_fields'])} | plain_text={d['capabilities']['plain_text']} "
            f"| text_len={d['current_text_len']}"
        )

    if action in ("type", "enter", "enter_text", "type_here", "dictate"):
        txt_in = str(params.get("text") or "")
        if not txt_in.strip():
            from core.universal_text_engine import get_adapter
            ctx = eng.detect_context()
            f_role = str(params.get("field_role") or "auto")
            fld, ambig = get_adapter(ctx.app_key).match_field(ctx.visible_fields, f_role)
            if fld is None:
                if ambig:
                    names = ", ".join(f"'{f.name}' ({f.role})" for f in ambig[:5])
                    return f"[NEEDS_CLARIFICATION] Multiple input fields found in {ctx.app_key}: {names}. Which field should I focus?"
                return f"ERROR: Could not find an editable input field in active {ctx.app_key} ('{ctx.window_title}')."
            ok_f, f_info = eng._focus_field(ctx, fld)
            if ok_f:
                return f"{ctx.app_key.title()} input box ('{fld.name}') is focused and ready. Tell me what to type."
            return f"ERROR: Could not focus '{fld.name}' ({f_info})."
        res = eng.enter_text(
            txt_in,
            field_role=str(params.get("field_role") or "auto"),
            submit=bool(params.get("submit", False)),
            clear_first=bool(params.get("clear_first", False)),
        )
        return _fmt_result(res)

    if action in ("search", "search_here", "search_in_this"):
        res = eng.search_here(
            str(params.get("query") or params.get("text") or ""),
            explicit_browser_search=bool(params.get("explicit_browser_search", False)),
        )
        return _fmt_result(res)

    if action in ("replace", "replace_word", "replace_phrase", "change_word", "correct_spelling",
                  "delete_word", "delete_phrase", "insert_before", "insert_after"):
        op_map = {
            "replace": "replace",
            "replace_word": "replace",
            "replace_phrase": "replace",
            "change_word": "replace",
            "correct_spelling": "replace",
            "delete_word": "delete",
            "delete_phrase": "delete",
            "insert_before": "insert_before",
            "insert_after": "insert_after",
        }
        occ_raw = params.get("occurrence")
        occ = int(occ_raw) if occ_raw is not None and str(occ_raw).strip() != "" else None
        res = eng.edit_text(
            op_map[action],
            target=str(params.get("target") or params.get("old_text") or ""),
            replacement=str(params.get("replacement") or params.get("text") or params.get("new_text") or ""),
            occurrence=occ,
            replace_all=bool(params.get("replace_all", False)),
            case_sensitive=bool(params.get("case_sensitive", False)),
            field_role=str(params.get("field_role") or "auto"),
        )
        return _fmt_result(res)

    if action in ("format", "format_text", "style"):
        res = eng.format_text(
            str(params.get("style") or params.get("format") or ""),
            target=str(params.get("target") or ""),
            value=str(params.get("value") or params.get("color") or params.get("size") or ""),
            field_role=str(params.get("field_role") or "auto"),
        )
        return _fmt_result(res)

    if action in ("draft_whatsapp", "whatsapp_draft"):
        res = eng._whatsapp_draft_enter(
            str(params.get("text") or ""),
            clear_first=bool(params.get("clear_first", False)),
        )
        return _fmt_result(res)

    if action in ("edit_whatsapp_draft", "whatsapp_edit_draft"):
        occ_raw = params.get("occurrence")
        occ = int(occ_raw) if occ_raw is not None and str(occ_raw).strip() != "" else None
        res = eng.edit_whatsapp_draft(
            op=str(params.get("op") or "replace"),
            target=str(params.get("target") or params.get("old_text") or ""),
            replacement=str(params.get("replacement") or params.get("text") or ""),
            occurrence=occ,
            replace_all=bool(params.get("replace_all", False)),
            message_already_sent=bool(params.get("message_already_sent", False)),
        )
        return _fmt_result(res)

    if action in ("compose_gmail", "gmail_compose"):
        from core.gmail_browser_agent import get_gmail_browser_agent
        gba = get_gmail_browser_agent()
        purpose = str(params.get("purpose") or params.get("text") or "").strip()
        if purpose:
            res = gba.generate_and_compose(
                purpose=purpose,
                to=str(params.get("to") or ""),
                recipient_name=str(params.get("recipient_name") or ""),
                tone=str(params.get("tone") or "auto"),
                language=str(params.get("language") or "English"),
                signature_name=str(params.get("signature_name") or ""),
                extra_details=str(params.get("extra_details") or ""),
                research=bool(params.get("research", False)),
            )
        else:
            res = gba.open_and_compose(
                to=str(params.get("to") or ""),
                subject=str(params.get("subject") or ""),
                body=str(params.get("body") or params.get("text") or ""),
            )
        return _fmt_result(res)

    if action in ("edit_gmail", "gmail_edit"):
        from core.gmail_browser_agent import get_gmail_browser_agent
        gba = get_gmail_browser_agent()
        fld = str(params.get("field_role") or "body").strip().lower()
        occ_raw = params.get("occurrence")
        occ = int(occ_raw) if occ_raw is not None and str(occ_raw).strip() != "" else None
        if fld == "subject":
            res = gba.edit_subject_field(
                op=str(params.get("op") or "replace_word"),
                target=str(params.get("target") or ""),
                replacement=str(params.get("replacement") or params.get("text") or ""),
                text=str(params.get("text") or ""),
                occurrence=occ,
                replace_all=bool(params.get("replace_all", False)),
            )
        elif fld in ("recipient", "to"):
            res = gba.edit_recipient_field(
                op=str(params.get("op") or "auto"),
                old_text=str(params.get("target") or ""),
                new_text=str(params.get("replacement") or params.get("text") or ""),
                new_value=str(params.get("to") or params.get("text") or ""),
            )
        else:
            res = gba.edit_body_field(
                op=str(params.get("op") or "replace_word"),
                target=str(params.get("target") or ""),
                replacement=str(params.get("replacement") or params.get("text") or ""),
                text=str(params.get("text") or ""),
                occurrence=occ,
                replace_all=bool(params.get("replace_all", False)),
            )
        return _fmt_result(res)

    if action in ("send_gmail", "gmail_send"):
        from core.gmail_browser_agent import get_gmail_browser_agent
        if not bool(params.get("confirmed", False)):
            return "[NEEDS_CLARIFICATION] Confirm before clicking Send inside Chrome Gmail."
        return _fmt_result(get_gmail_browser_agent().send_email(confirmed=True))

    if action == "undo":
        return _fmt_result(eng.undo_or_redo(redo=False))
    if action == "redo":
        return _fmt_result(eng.undo_or_redo(redo=True))

    return f"Unknown universal_text_control action: '{action}'."


TOOL = {
    "name": "universal_text_control",
    "description": (
        "Shared active-window & active-website text intelligence engine. "
        "Detects the CURRENTLY OPEN app, browser tab, URL, and real input field (ChatGPT, Claude, YouTube, "
        "Instagram, WhatsApp Desktop, Gmail, Notepad, or any active website). "
        "Use for: 'type what I say here' (NEVER uses Chrome address bar unless explicit_browser_search=true!), "
        "'search in this' (reuses active YouTube/website search field), "
        "'change only this word' (strict targeted selection, NEVER Ctrl+A, asks on multiple matches!), "
        "'make this word bold/italic/red' (honest capability check — refuses on plain-text editors like Notepad), "
        "WhatsApp draft-only typing/word editing (NEVER sends!), and Gmail separate To/Subject/Body composing/editing "
        "(prefer mcp_srv_ultron_comms_research tool='gmail_browser_control' for Chrome Gmail UI compose/send)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "inspect | type | search | replace_word | delete_word | insert_before | insert_after | format | draft_whatsapp | edit_whatsapp_draft | compose_gmail | edit_gmail | undo | redo"
            },
            "text": {
                "type": "STRING",
                "description": "Exact text to type/enter (preserve English, Tamil Unicode, or Tanglish verbatim; omit command wrapper words)"
            },
            "query": {
                "type": "STRING",
                "description": "Search query for action='search'"
            },
            "field_role": {
                "type": "STRING",
                "description": "auto | composer | search | subject | body | recipient | document"
            },
            "explicit_browser_search": {
                "type": "BOOLEAN",
                "description": "Set true ONLY if the user explicitly says 'Search in Chrome' or 'Search in Google'"
            },
            "submit": {
                "type": "BOOLEAN",
                "description": "Set true only when user explicitly asks to submit/press Enter"
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Set true ONLY when user explicitly asks to clear/erase the whole field first"
            },
            "target": {
                "type": "STRING",
                "description": "Exact existing word/phrase to replace, delete, insert around, or format"
            },
            "replacement": {
                "type": "STRING",
                "description": "Replacement word/phrase for targeted edit"
            },
            "occurrence": {
                "type": "INTEGER",
                "description": "1-based match index when multiple occurrences exist (after clarification)"
            },
            "replace_all": {
                "type": "BOOLEAN",
                "description": "Set true ONLY when user explicitly asks to replace all occurrences"
            },
            "style": {
                "type": "STRING",
                "description": "For format: bold | italic | underline | strikethrough | color | highlight | font_family | font_size | align_left | align_center | align_right | bullet_list | numbered_list"
            },
            "value": {
                "type": "STRING",
                "description": "Style value (e.g. 'red', 'large', 'Arial')"
            },
            "message_already_sent": {
                "type": "BOOLEAN",
                "description": "Set true if the user asks to edit a WhatsApp message that has already been sent"
            },
            "to": {
                "type": "STRING",
                "description": "Gmail recipient email (strictly separate from subject/body)"
            },
            "subject": {
                "type": "STRING",
                "description": "Gmail subject line (for direct compose_gmail)"
            },
            "body": {
                "type": "STRING",
                "description": "Gmail body text (for direct compose_gmail)"
            },
            "purpose": {
                "type": "STRING",
                "description": "Email purpose for AI-generated compose_gmail"
            },
            "recipient_name": {
                "type": "STRING",
                "description": "Recipient name for greeting in compose_gmail"
            },
            "tone": {
                "type": "STRING",
                "description": "auto | formal | professional | warm | personal | follow_up | academic | complaint"
            },
            "research": {
                "type": "BOOLEAN",
                "description": "Set true ONLY when user explicitly asks for current web research / SEO facts in the email"
            }
        },
        "required": ["action"]
    },
    "handler": universal_text_control,
}
