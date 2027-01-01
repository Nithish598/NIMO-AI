# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/mcp_servers/nimo_comms_mcp.py — Gmail OAuth2, Outlook/Office, SEO & Google Services MCP Server.

Genuine standalone MCP JSON-RPC 2.0 stdio server (protocol 2024-11-05).
Covers Phases 9, 12, 16, and 17 cleanly behind ONE additional Live gateway
(`mcp_srv_nimo_comms_research`) so Gemini Live remains at ~54 tool declarations.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

_NIMO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_NIMO_ROOT) not in sys.path:
    sys.path.insert(0, str(_NIMO_ROOT))

try:
    from core.subprocess_utils import patch_windows_subprocesses
    patch_windows_subprocesses()
except Exception:
    pass

# Ensure Per-Monitor V2 DPI awareness so Chrome Gmail UIA rects and cursor clicks align 1:1 on 150% displays!
try:
    import ctypes as _ctypes
    _ctypes.windll.user32.SetProcessDpiAwarenessContext(_ctypes.c_void_p(-4))
except Exception:
    try:
        import ctypes as _ctypes
        _ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "nimo-comms-research-mcp", "version": "1.0.0"}


def tool_gmail_status(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import (
        gmail_connect,
        gmail_disconnect,
        gmail_list_accounts,
        gmail_list_labels,
        gmail_reconnect,
        gmail_refresh_token,
        gmail_set_active_account,
        gmail_status,
        gmail_test_connection,
    )
    action = str(args.get("action") or "").strip().lower()
    scope_tier = str(args.get("scope_tier") or "readonly").strip().lower()
    account = str(args.get("account") or args.get("email") or "").strip()
    if action in ("connect", "add_account") or bool(args.get("authorize", False)):
        return gmail_connect(scope_tier=scope_tier, add_account=(action == "add_account"), account_hint=account)
    if action == "reconnect":
        return gmail_reconnect(email=account, scope_tier=scope_tier)
    if action == "switch_account" or action == "set_active_account":
        return gmail_set_active_account(account)
    if action == "list_accounts":
        return {"ok": True, "accounts": gmail_list_accounts()}
    if action == "test":
        return gmail_test_connection(account)
    if action == "disconnect":
        return gmail_disconnect(email=account, revoke=bool(args.get("revoke", True)))
    if action == "refresh":
        return gmail_refresh_token(email=account)
    if action == "labels":
        return gmail_list_labels()
    return gmail_status(authorize=False, scope_tier=scope_tier, account=account)


def tool_gmail_dashboard(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_dashboard
    return gmail_dashboard()


def tool_gmail_search_and_read(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_get_attachment, gmail_read, gmail_search, gmail_summarize
    action = str(args.get("action") or "").strip().lower()
    if action == "summarize" or bool(args.get("summarize", False)):
        return gmail_summarize(str(args.get("message_id") or "this"))
    if action == "attachment":
        return gmail_get_attachment(
            message_id=str(args.get("message_id") or ""),
            attachment_id=str(args.get("attachment_id") or ""),
            filename=str(args.get("filename") or ""),
        )
    if action == "read" or args.get("message_id"):
        return gmail_read(str(args.get("message_id") or "latest"))
    return gmail_search(
        query=str(args.get("query") or ""),
        max_results=int(args.get("max_results") or 15),
        include_spam_trash=bool(args.get("include_spam_trash", False)),
        sender=str(args.get("sender") or ""),
        subject=str(args.get("subject") or ""),
        after_date=str(args.get("after_date") or ""),
        before_date=str(args.get("before_date") or ""),
        keywords=str(args.get("keywords") or ""),
        unread_only=bool(args.get("unread_only", False)),
    )


def tool_gmail_categorize_and_subscriptions(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_search, gmail_subscriptions
    mode = str(args.get("mode") or "categorize").strip().lower()
    if mode == "subscriptions":
        return gmail_subscriptions(max_results=int(args.get("max_results") or 25))
    return gmail_search(
        query=str(args.get("query") or "in:inbox"),
        max_results=int(args.get("max_results") or 20),
        include_spam_trash=bool(args.get("include_spam_trash", False)),
    )


def tool_gmail_compose_and_send(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_create_draft, gmail_send
    raw_action = str(args.get("action") or "").strip().lower()
    # NEVER silently downgrade a send request (or confirmed=True call) into a draft!
    # Default to "send" unless "draft" is explicitly requested (safe: confirmed=False triggers confirmation preview).
    if raw_action in ("draft", "save_draft", "create_draft") and "confirmed" not in args:
        action = "draft"
    else:
        action = "send"
    to = str(args.get("to") or "").strip()
    purpose = str(args.get("purpose") or "").strip()
    subject = str(args.get("subject") or ("" if purpose else "Message from NIMO")).strip()
    body = str(args.get("body") or "")
    cc = str(args.get("cc") or "")
    bcc = str(args.get("bcc") or "")
    gen_kw = dict(
        purpose=purpose,
        recipient_name=str(args.get("recipient_name") or ""),
        tone=str(args.get("tone") or "auto"),
        language=str(args.get("language") or "English"),
        signature_name=str(args.get("signature_name") or ""),
        professional=bool(args.get("professional", False)),
        research=bool(args.get("research", False)),
    )
    if action == "send":
        return gmail_send(to, subject, body, cc=cc, bcc=bcc, confirmed=bool(args.get("confirmed", False)), **gen_kw)
    return gmail_create_draft(to, subject, body, cc=cc, bcc=bcc, **gen_kw)


def tool_gmail_send_email(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_send
    purpose = str(args.get("purpose") or "").strip()
    return gmail_send(
        to=str(args.get("to") or "").strip(),
        subject=str(args.get("subject") or ("" if purpose else "Message from NIMO")).strip(),
        body=str(args.get("body") or ""),
        cc=str(args.get("cc") or ""),
        bcc=str(args.get("bcc") or ""),
        confirmed=bool(args.get("confirmed", False)),
        purpose=purpose,
        recipient_name=str(args.get("recipient_name") or ""),
        tone=str(args.get("tone") or "auto"),
        language=str(args.get("language") or "English"),
        signature_name=str(args.get("signature_name") or ""),
        professional=bool(args.get("professional", False)),
        research=bool(args.get("research", False)),
    )


def tool_gmail_create_draft(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_create_draft
    purpose = str(args.get("purpose") or "").strip()
    return gmail_create_draft(
        to=str(args.get("to") or "").strip(),
        subject=str(args.get("subject") or ("" if purpose else "Draft from NIMO")).strip(),
        body=str(args.get("body") or ""),
        cc=str(args.get("cc") or ""),
        bcc=str(args.get("bcc") or ""),
        purpose=purpose,
        recipient_name=str(args.get("recipient_name") or ""),
        tone=str(args.get("tone") or "auto"),
        language=str(args.get("language") or "English"),
        signature_name=str(args.get("signature_name") or ""),
        professional=bool(args.get("professional", False)),
        research=bool(args.get("research", False)),
    )


def tool_gmail_browser_control(args: dict[str, Any]) -> dict[str, Any]:
    """Mode B (ADD-ONLY): Direct Chrome Gmail Browser Compose, Exact Editing, Rich Formatting, Draft & Send."""
    from core.gmail_browser_agent import get_gmail_browser_agent
    return get_gmail_browser_agent().dispatch(args)


def tool_gmail_manage_messages(args: dict[str, Any]) -> dict[str, Any]:
    from core.gmail_agent import gmail_manage_messages
    raw_ids = args.get("message_ids") or []
    if isinstance(raw_ids, str):
        ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
    else:
        ids = [str(x).strip() for x in raw_ids if str(x).strip()]
    return gmail_manage_messages(
        operation=str(args.get("operation") or ""),
        message_ids=ids,
        label_name=str(args.get("label_name") or ""),
        confirmed=bool(args.get("confirmed", False)),
    )


def tool_outlook_control(args: dict[str, Any]) -> dict[str, Any]:
    from core.microsoft_office_agent import outlook_control
    return outlook_control(args)


def tool_office_control(args: dict[str, Any]) -> dict[str, Any]:
    from core.microsoft_office_agent import office_control
    return office_control(args)


def tool_seo_analyze(args: dict[str, Any]) -> dict[str, Any]:
    from core.seo_research_agent import seo_audit_url, seo_keyword_research
    action = str(args.get("action") or "audit_url").strip().lower()
    if action == "keyword_research":
        return seo_keyword_research(str(args.get("topic") or args.get("query") or ""))
    return seo_audit_url(str(args.get("url") or ""))


def tool_google_services_control(args: dict[str, Any]) -> dict[str, Any]:
    from core.seo_research_agent import google_services_control
    return google_services_control(
        service=str(args.get("service") or "search"),
        action=str(args.get("action") or "open"),
        query=str(args.get("query") or ""),
    )


TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "gmail_status": (
        "Check Gmail OAuth2 status/account/scopes, list or switch connected accounts, add another Google account, reconnect, test connection, disconnect/revoke, refresh token, or list inbox labels.",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "connect", "add_account", "reconnect", "switch_account", "list_accounts", "test", "disconnect", "refresh", "labels"]},
                "account": {"type": "string"},
                "authorize": {"type": "boolean"},
                "scope_tier": {"type": "string", "enum": ["readonly", "compose", "modify"]},
                "revoke": {"type": "boolean"},
            },
        },
        tool_gmail_status,
    ),
    "gmail_dashboard": (
        "Retrieve verified Gmail Inbox, Unread, Important, Starred, Spam, Trash, Promotions, and Social counts plus recent inbox sample.",
        {"type": "object", "properties": {}},
        tool_gmail_dashboard,
    ),
    "gmail_search_and_read": (
        "Search Gmail messages (by query, sender, subject, date, keywords, or unread_only), read a selected/latest email with attachment metadata, summarize an email, or safely download an attachment.",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "read", "summarize", "attachment"]},
                "query": {"type": "string"},
                "sender": {"type": "string"},
                "subject": {"type": "string"},
                "after_date": {"type": "string"},
                "before_date": {"type": "string"},
                "keywords": {"type": "string"},
                "unread_only": {"type": "boolean"},
                "message_id": {"type": "string"},
                "attachment_id": {"type": "string"},
                "filename": {"type": "string"},
                "summarize": {"type": "boolean"},
                "max_results": {"type": "integer"},
                "include_spam_trash": {"type": "boolean"},
            },
        },
        tool_gmail_search_and_read,
    ),
    "gmail_categorize_and_subscriptions": (
        "Categorize Gmail messages (separating verified Gmail labels from AI predictions; preserving OTPs/receipts) or detect verified vs promotional subscriptions.",
        {"type": "object", "properties": {"mode": {"type": "string", "enum": ["categorize", "subscriptions"]}, "query": {"type": "string"}, "max_results": {"type": "integer"}}},
        tool_gmail_categorize_and_subscriptions,
    ),
    "gmail_send_email": (
        "Send an email via Gmail API (always shows To/Subject/Body for explicit confirmation when confirmed=false; actually sends and verifies SENT label when confirmed=true). Supports ChatGPT-grade generation via optional `purpose`, `recipient_name`, `tone` ('auto'|'formal'|'professional'|'informal'|'warm'), `professional=true`, and `research=true` (shares Mode B's generator + sends rich HTML + plain text!).",
        {"type": "object", "properties": {"to": {"type": "string"}, "cc": {"type": "string"}, "bcc": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "purpose": {"type": "string"}, "recipient_name": {"type": "string"}, "tone": {"type": "string"}, "language": {"type": "string"}, "signature_name": {"type": "string"}, "professional": {"type": "boolean"}, "research": {"type": "boolean"}, "confirmed": {"type": "boolean"}}, "required": ["to"]},
        tool_gmail_send_email,
    ),
    "gmail_create_draft": (
        "Save an email as a Gmail DRAFT ONLY (does NOT send). Supports ChatGPT-grade generation via optional `purpose`, `recipient_name`, `tone`, `professional=true`.",
        {"type": "object", "properties": {"to": {"type": "string"}, "cc": {"type": "string"}, "bcc": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "purpose": {"type": "string"}, "recipient_name": {"type": "string"}, "tone": {"type": "string"}, "language": {"type": "string"}, "signature_name": {"type": "string"}, "professional": {"type": "boolean"}, "research": {"type": "boolean"}}, "required": ["to"]},
        tool_gmail_create_draft,
    ),
    "gmail_browser_control": (
        "Mode B Pure Chrome Gmail UI Control (separate from Mode A Gmail API; clicks directly inside Chrome Gmail with NO confirmation popup and NO Gmail API calls): open Gmail in Chrome, click Compose, enter/edit recipient email in To field ONLY when asked, enter/edit subject, dictate or AI-generate professional emails, edit body words/sentences/paragraphs/chars, apply rich Gmail formatting, manage signature, undo/redo, click Save & close for draft, or click Gmail's blue Send button directly. For format_body (bold/italic/underline/color), ALWAYS pass target='<exact word or phrase>' when formatting specific words (and scope='all' ONLY when the user explicitly asks to format the entire email). CRITICAL: If the user says they will type or already manually typed/edited the recipient (To), subject, or body, DO NOT pass `to` in generate_email/open_and_compose and NEVER overwrite any manually typed field — call action='send' directly to send the live composed email AS-IS without modifying anything.",
        {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "open_and_compose", "set_recipient", "add_recipient", "edit_recipient", "clear_recipient",
                        "set_subject", "edit_subject", "clear_subject",
                        "focus_body", "set_body", "append_body", "edit_body", "clear_body",
                        "set_signature", "remove_signature",
                        "generate_email", "format_body",
                        "undo", "redo", "review", "status", "wait",
                        "save_draft", "send", "cancel",
                    ],
                },
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "text": {"type": "string"},
                "edit_op": {"type": "string"},
                "instruction": {"type": "string"},
                "target": {"type": "string", "description": "Exact word or phrase to edit or format (REQUIRED for partial bold/italic/underline/color)."},
                "replacement": {"type": "string"},
                "value": {"type": "string"},
                "position": {"type": "string"},
                "old_char": {"type": "string"},
                "new_char": {"type": "string"},
                "paragraph_index": {"type": "string"},
                "sentence_index": {"type": "string"},
                "occurrence": {"type": "string", "description": "Match index when multiple occurrences exist: '1', '2', 'last', 'first', or '-1'"},
                "anchor": {"type": "string", "description": "Context anchor phrase near the match, e.g. 'best regards' or 'signature' or 'bottom'"},
                "replace_all": {"type": "boolean"},
                "research": {"type": "boolean"},
                "recipient_index": {"type": "integer"},
                "purpose": {"type": "string"},
                "recipient_name": {"type": "string"},
                "tone": {"type": "string"},
                "language": {"type": "string"},
                "signature_name": {"type": "string"},
                "sign_off": {"type": "string"},
                "include_subject": {"type": "boolean"},
                "extra_details": {"type": "string"},
                "format_type": {"type": "string", "description": "Formatting style: bold, italic, underline, strikethrough, text_color, highlight_color, font_family, font_size, etc."},
                "url": {"type": "string"},
                "scope": {"type": "string", "description": "Pass 'all' ONLY when the user explicitly wants to format the entire email body; otherwise pass target."},
                "keep_as_draft": {"type": "boolean"},
                "send_action_id": {"type": "string"},
                "confirmed": {"type": "boolean"},
            },
            "required": ["action"],
        },
        tool_gmail_browser_control,
    ),
    "gmail_compose_and_send": (
        "Send an email (default, confirm-gated) or create a Gmail draft (set action='draft'). Prefer gmail_send_email to send and gmail_create_draft to save a draft.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["send", "draft"]}, "to": {"type": "string"}, "cc": {"type": "string"}, "bcc": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "confirmed": {"type": "boolean"}}, "required": ["to", "subject"]},
        tool_gmail_compose_and_send,
    ),
    "gmail_manage_messages": (
        "Manage Gmail messages: archive, mark_read, mark_unread, star, unstar, add_label, mark_spam (confirm), move_to_trash (confirm with sample preview).",
        {"type": "object", "properties": {"operation": {"type": "string", "enum": ["archive", "mark_read", "mark_unread", "star", "unstar", "add_label", "mark_spam", "move_to_trash"]}, "message_ids": {"type": "string"}, "label_name": {"type": "string"}, "confirmed": {"type": "boolean"}}, "required": ["operation", "message_ids"]},
        tool_gmail_manage_messages,
    ),
    "outlook_control": (
        "Operate local desktop Outlook (MAPI/COM): status, list_recent, list_unread, search, create_draft, send (confirmed), delete (confirmed).",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["status", "list_recent", "list_unread", "search", "create_draft", "send", "delete"]}, "query": {"type": "string"}, "to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "entry_id": {"type": "string"}, "confirmed": {"type": "boolean"}}, "required": ["action"]},
        tool_outlook_control,
    ),
    "office_control": (
        "Inspect Word/Excel files (.docx/.xlsx) or check/open Microsoft Office apps (Word, Excel, PowerPoint, OneNote, Teams, OneDrive, Edge).",
        {"type": "object", "properties": {"app": {"type": "string"}, "action": {"type": "string", "enum": ["status", "open", "read_doc"]}, "path": {"type": "string"}}, "required": ["action"]},
        tool_office_control,
    ),
    "seo_analyze": (
        "Run real public technical SEO audits (title, meta, headings, links, images, robots.txt, sitemap.xml, TTFB) or search-intent keyword research.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["audit_url", "keyword_research"]}, "url": {"type": "string"}, "topic": {"type": "string"}}, "required": ["action"]},
        tool_seo_analyze,
    ),
    "google_services_control": (
        "Open/search Google services (Search, Drive, Docs, Sheets, Slides, Calendar, Forms, Keep, Photos, Maps, Meet, Contacts, Translate, Gemini) or run timestamped fresh web search.",
        {"type": "object", "properties": {"service": {"type": "string"}, "action": {"type": "string", "enum": ["open", "url", "fresh_search"]}, "query": {"type": "string"}}, "required": ["service"]},
        tool_google_services_control,
    ),
}


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_message(msg: dict[str, Any]) -> None:
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if method == "notifications/initialized":
        return
    if method == "initialize":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}})
        return
    if method == "ping":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return
    if method == "tools/list":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": [{"name": n, "description": d, "inputSchema": s} for n, (d, s, _) in TOOLS.items()]}})
        return
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name not in TOOLS:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}})
            return
        try:
            res = TOOLS[name][2](arguments)
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": not bool(res.get("ok", True))}})
        except Exception as exc:
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}], "isError": True}})
        return
    if req_id is not None:
        _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


def main() -> int:
    for line in sys.stdin:
        s = line.strip()
        if not s:
            continue
        try:
            msg = json.loads(s)
            if isinstance(msg, dict):
                handle_message(msg)
        except json.JSONDecodeError as exc:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
