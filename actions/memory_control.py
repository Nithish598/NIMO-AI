# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
actions/memory_control.py — Auto-Discovered Dedicated Local SQLite+FTS5 Memory & Storage Tool.
"""
from __future__ import annotations

import json
from typing import Any

from memory.nimo_memory_db import get_nimo_memory_db
from memory.storage_manager import get_storage_manager


def nimo_memory_control(parameters: dict[str, Any], player=None, **kwargs) -> str:
    params = dict(parameters or {})
    action = str(params.get("action") or "search").strip().lower()
    category = str(params.get("category") or "").strip().lower() or None
    key = str(params.get("key") or "").strip()
    value = str(params.get("value") or "").strip()
    query = str(params.get("query") or "").strip()
    confirmed = bool(params.get("confirmed", False))

    db = get_nimo_memory_db()
    sm = get_storage_manager()

    if action == "save":
        res = db.save_entry(category or "personal", key or "note", value)
        return json.dumps(res, ensure_ascii=False)
    if action == "search":
        hits = db.search(query, category=category, limit=int(params.get("limit") or 10))
        return json.dumps({"ok": True, "count": len(hits), "matches": hits}, ensure_ascii=False)
    if action == "list":
        rows = db.list_entries(category=category, limit=int(params.get("limit") or 50))
        return json.dumps({"ok": True, "count": len(rows), "entries": rows}, ensure_ascii=False)
    if action == "storage_status":
        return json.dumps(sm.get_usage_report(), ensure_ascii=False)
    if action == "backup":
        return json.dumps(db.backup_memory(), ensure_ascii=False)
    if action == "restore":
        return json.dumps(db.restore_memory(str(params.get("backup_path") or "")), ensure_ascii=False)
    if action == "delete_entry":
        return json.dumps(db.delete_entry(int(params.get("entry_id") or 0)), ensure_ascii=False)
    if action == "reset_category":
        return json.dumps(db.reset_category(category or "", confirmed=confirmed), ensure_ascii=False)
    return json.dumps({"ok": False, "error": f"Unknown memory action '{action}'."}, ensure_ascii=False)


TOOL = {
    "name": "nimo_memory_control",
    "description": (
        "Manage NIMO's dedicated local SQLite+FTS5 persistent memory and 20 GB storage budget. "
        "Actions: save, search, list, storage_status, backup, restore, delete_entry, reset_category. "
        "Never invent memories — report honestly when nothing matches."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["save", "search", "list", "storage_status", "backup", "restore", "delete_entry", "reset_category"],
            },
            "category": {
                "type": "STRING",
                "enum": ["personal", "conversation", "preferences", "research", "search_history", "knowledge"],
            },
            "key": {"type": "string"},
            "value": {"type": "string"},
            "query": {"type": "string"},
            "entry_id": {"type": "integer"},
            "backup_path": {"type": "string"},
            "confirmed": {"type": "boolean"},
            "limit": {"type": "integer"},
        },
        "required": ["action"],
    },
    "handler": nimo_memory_control,
}
