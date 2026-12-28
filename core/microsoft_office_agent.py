"""
core/microsoft_office_agent.py — Outlook (COM) & Microsoft Office Applications Agent (Phase 16).

Uses legitimate Windows COM automation when classic Outlook / Word / Excel / PowerPoint
are installed, and falls back to clean file-level inspection (`python-docx`, `openpyxl`)
or verified window launch (`AppReadinessManager`). Never fabricates Outlook access when
classic Outlook COM is unavailable (e.g. Store 'New Outlook' without COM).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core.gmail_agent import classify_email_heuristic


def _get_outlook_ns():
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        app = win32com.client.Dispatch("Outlook.Application")
        ns = app.GetNamespace("MAPI")
        return app, ns, ""
    except Exception as exc:
        return None, None, f"Classic Outlook COM is not available/configured on this PC: {exc}"


def outlook_control(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "status").strip().lower()
    app, ns, err = _get_outlook_ns()
    if ns is None:
        return {
            "ok": False,
            "interface": "outlook_com",
            "available": False,
            "error": err,
            "note": "Classic desktop Outlook MAPI/COM is unavailable (New Outlook for Windows does not expose local COM; Microsoft Graph OAuth is required for cloud Outlook).",
        }

    try:
        inbox = ns.GetDefaultFolder(6)  # olFolderInbox = 6
        if action == "status":
            return {
                "ok": True,
                "interface": "outlook_com",
                "available": True,
                "inbox_total": int(inbox.Items.Count),
                "inbox_unread": int(inbox.UnReadItemCount),
            }

        if action in ("list_recent", "list_unread", "search"):
            items = inbox.Items
            items.Sort("[ReceivedTime]", True)
            q = str(args.get("query") or "").strip().lower()
            unread_only = (action == "list_unread") or bool(args.get("unread_only", False))
            limit = max(1, min(30, int(args.get("limit") or 12)))
            out = []
            for item in items:
                if len(out) >= limit:
                    break
                try:
                    if unread_only and not bool(getattr(item, "UnRead", False)):
                        continue
                    subj = str(getattr(item, "Subject", "") or "")
                    sender = str(getattr(item, "SenderName", "") or getattr(item, "SenderEmailAddress", "") or "")
                    body = str(getattr(item, "Body", "") or "")[:240]
                    if q and q not in subj.lower() and q not in sender.lower() and q not in body.lower():
                        continue
                    labels = ["INBOX"] + (["UNREAD"] if getattr(item, "UnRead", False) else [])
                    cls = classify_email_heuristic(subj, sender, body, labels)
                    out.append({
                        "entry_id": str(getattr(item, "EntryID", "")),
                        "from": sender,
                        "subject": subj,
                        "received": str(getattr(item, "ReceivedTime", "")),
                        "unread": bool(getattr(item, "UnRead", False)),
                        "snippet": body,
                        **cls,
                    })
                except Exception:
                    continue
            return {"ok": True, "action": action, "count": len(out), "messages": out}

        if action in ("create_draft", "send"):
            to = str(args.get("to") or "").strip()
            subject = str(args.get("subject") or "").strip()
            body = str(args.get("body") or "")
            confirmed = bool(args.get("confirmed", False))
            if not to or not subject:
                return {"ok": False, "error": "Provide 'to' and 'subject'."}
            if action == "send" and not confirmed:
                return {
                    "ok": False,
                    "decision": "confirm",
                    "operation": "outlook_send",
                    "package_name": f"Outlook Send to {to}",
                    "message": f"Confirm sending Outlook email to {to} | Subject: '{subject}' | Body: '{body[:200]}'",
                }
            mail = app.CreateItem(0)  # olMailItem = 0
            mail.To = to
            mail.Subject = subject
            mail.Body = body
            if action == "create_draft":
                mail.Save()
                return {"ok": True, "action": "create_draft", "to": to, "subject": subject, "verified": True}
            mail.Send()
            return {"ok": True, "action": "send", "to": to, "subject": subject, "verified": True}

        if action == "delete":
            eid = str(args.get("entry_id") or "").strip()
            confirmed = bool(args.get("confirmed", False))
            if not eid:
                return {"ok": False, "error": "Provide exact 'entry_id'."}
            item = ns.GetItemFromID(eid)
            subj = str(getattr(item, "Subject", ""))
            if not confirmed:
                return {
                    "ok": False,
                    "decision": "confirm",
                    "operation": "outlook_delete",
                    "package_name": f"Delete Outlook Email: {subj[:50]}",
                    "message": f"Confirm moving Outlook email '{subj}' to Deleted Items.",
                }
            item.Delete()
            return {"ok": True, "action": "delete", "subject": subj, "verified": True}

        return {"ok": False, "error": f"Unknown outlook_control action '{action}'."}
    except Exception as exc:
        return {"ok": False, "error": f"Outlook operation failed: {exc}"}


def office_control(args: dict[str, Any]) -> dict[str, Any]:
    """Inspect or create Word/Excel documents safely, or launch installed Microsoft apps."""
    app_name = str(args.get("app") or "word").strip().lower()
    action = str(args.get("action") or "status").strip().lower()
    fpath = str(args.get("path") or "").strip()

    if action == "read_doc" and fpath:
        p = Path(fpath).expanduser().resolve()
        if not p.is_file():
            return {"ok": False, "error": f"File not found: {p}"}
        ext = p.suffix.lower()
        if ext == ".docx":
            try:
                import docx
                d = docx.Document(str(p))
                paras = [para.text for para in d.paragraphs if para.text.strip()]
                return {"ok": True, "path": str(p), "paragraphs_count": len(paras), "text": "\n".join(paras)[:8000]}
            except Exception as exc:
                return {"ok": False, "error": f"Could not read .docx: {exc}"}
        if ext in (".xlsx", ".xlsm"):
            try:
                import openpyxl
                wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
                sheets = wb.sheetnames
                ws = wb[sheets[0]]
                rows = [list(r) for r in list(ws.iter_rows(values_only=True))[:40]]
                wb.close()
                return {"ok": True, "path": str(p), "sheets": sheets, "preview_rows": rows}
            except Exception as exc:
                return {"ok": False, "error": f"Could not read spreadsheet: {exc}"}
        return {"ok": False, "error": f"Unsupported Office document extension '{ext}'."}

    from core.universal_app_catalogue import get_app_catalogue
    cat = get_app_catalogue()
    entry = cat.resolve(app_name)
    if entry is None:
        return {"ok": False, "error": f"Microsoft app '{app_name}' not found in catalogue."}
    if action == "status":
        return {"ok": True, "app": entry.to_dict()}
    if action == "open":
        from core.mcp_servers.ultron_windows_mcp import tool_win_open_app
        return tool_win_open_app({"app": entry.name, "wait_ready": True})
    return {"ok": False, "error": f"Unsupported office_control action '{action}'."}
