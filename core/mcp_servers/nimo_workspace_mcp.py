# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/mcp_servers/nimo_workspace_mcp.py — Genuine Standalone MCP Stdio Server.

Implements MCP JSON-RPC 2.0 (protocol 2024-11-05) over stdin/stdout providing
safety-gated, real tools for:
  - Filesystem inspection, reading, writing, searching, and directory creation
  - Git repository inspection (status, log, diff)
  - SQLite database querying and execution
  - Safety-gated Terminal / PowerShell execution for building, running & testing code
  - Web research / documentation summaries (DuckDuckGo / Wikipedia when online)

Launch directly as an MCP server:
    python core/mcp_servers/nimo_workspace_mcp.py
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

# Ensure NIMO root is importable
_NIMO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_NIMO_ROOT) not in sys.path:
    sys.path.insert(0, str(_NIMO_ROOT))

from core.safety_gate import get_safety_gate
try:
    from core.subprocess_utils import patch_windows_subprocesses
    patch_windows_subprocesses()
except Exception:
    pass

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "nimo-workspace-mcp", "version": "1.0.0"}

_DEFAULT_WORKSPACE = _NIMO_ROOT.parent


def _resolve_path(path_str: str) -> Path:
    p = Path(path_str).expanduser()
    if not p.is_absolute():
        p = (_DEFAULT_WORKSPACE / p).resolve()
    else:
        p = p.resolve()
    return p


# ─────────────────────────────────────────────────────────────────────────────
# Tool Implementations
# ─────────────────────────────────────────────────────────────────────────────

def tool_fs_list_dir(args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve_path(str(args.get("path") or _DEFAULT_WORKSPACE))
    if not target.exists():
        return {"ok": False, "error": f"Path does not exist: {target}"}
    if not target.is_dir():
        return {"ok": False, "error": f"Not a directory: {target}"}
    limit = max(1, min(200, int(args.get("limit") or 100)))
    entries = []
    for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:limit]:
        try:
            st = item.stat()
            entries.append({
                "name": item.name,
                "type": "dir" if item.is_dir() else "file",
                "size": st.st_size if item.is_file() else 0,
            })
        except OSError:
            entries.append({"name": item.name, "type": "unknown", "size": 0})
    return {"ok": True, "path": str(target), "count": len(entries), "entries": entries}


def tool_fs_read_file(args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve_path(str(args.get("path") or ""))
    if not target.is_file():
        return {"ok": False, "error": f"File not found: {target}"}
    max_chars = max(100, min(60000, int(args.get("max_chars") or 20000)))
    content = target.read_text(encoding="utf-8", errors="replace")
    truncated = len(content) > max_chars
    return {
        "ok": True,
        "path": str(target),
        "size": target.stat().st_size,
        "truncated": truncated,
        "content": content[:max_chars],
    }


def tool_fs_write_file(args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve_path(str(args.get("path") or ""))
    sg = get_safety_gate()
    verdict = sg.evaluate_filesystem("write", str(target))
    if not verdict.allowed:
        return {"ok": False, "decision": verdict.decision, "error": verdict.reason}
    content = str(args.get("content") or "")
    append = bool(args.get("append", False))
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with target.open(mode, encoding="utf-8") as fh:
        fh.write(content)
    return {"ok": True, "path": str(target), "bytes_written": len(content.encode("utf-8")), "append": append}


def tool_fs_mkdir(args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve_path(str(args.get("path") or ""))
    sg = get_safety_gate()
    verdict = sg.evaluate_filesystem("write", str(target))
    if not verdict.allowed:
        return {"ok": False, "decision": verdict.decision, "error": verdict.reason}
    target.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": str(target)}


def tool_fs_search_files(args: dict[str, Any]) -> dict[str, Any]:
    root = _resolve_path(str(args.get("path") or _DEFAULT_WORKSPACE))
    pattern = str(args.get("pattern") or "*").strip()
    contains = str(args.get("contains") or "").strip().lower()
    limit = max(1, min(100, int(args.get("limit") or 30)))
    if not root.is_dir():
        return {"ok": False, "error": f"Not a directory: {root}"}
    matches = []
    for p in root.rglob(pattern):
        if any(part in (".git", "__pycache__", "node_modules", ".venv", "venv") for part in p.parts):
            continue
        if contains and p.is_file():
            try:
                if p.stat().st_size > 1_000_000:
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore").lower()
                if contains not in txt:
                    continue
            except OSError:
                continue
        matches.append(str(p))
        if len(matches) >= limit:
            break
    return {"ok": True, "root": str(root), "count": len(matches), "matches": matches}


def _run_git(cwd: Path, git_args: list[str]) -> dict[str, Any]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            ["git", *git_args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=creationflags,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": proc.stdout[:16000],
            "stderr": proc.stderr[:4000],
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def tool_git_status(args: dict[str, Any]) -> dict[str, Any]:
    cwd = _resolve_path(str(args.get("path") or _NIMO_ROOT))
    return _run_git(cwd, ["status", "--short", "--branch"])


def tool_git_log(args: dict[str, Any]) -> dict[str, Any]:
    cwd = _resolve_path(str(args.get("path") or _NIMO_ROOT))
    n = max(1, min(30, int(args.get("limit") or 10)))
    return _run_git(cwd, ["log", f"-n{n}", "--oneline"])


def tool_git_diff(args: dict[str, Any]) -> dict[str, Any]:
    cwd = _resolve_path(str(args.get("path") or _NIMO_ROOT))
    extra = ["--stat"] if args.get("stat_only", True) else []
    return _run_git(cwd, ["diff", *extra])


def tool_sqlite_query(args: dict[str, Any]) -> dict[str, Any]:
    db_path = _resolve_path(str(args.get("db_path") or ""))
    sql = str(args.get("sql") or "").strip()
    if not sql.lower().startswith(("select", "pragma", "with", "explain")):
        return {"ok": False, "error": "sqlite_query only permits read-only SELECT/PRAGMA/WITH/EXPLAIN statements."}
    if not db_path.exists():
        return {"ok": False, "error": f"Database not found: {db_path}"}
    params = args.get("params") or []
    limit = max(1, min(500, int(args.get("limit") or 100)))
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(sql, params)
        rows = [dict(r) for r in cur.fetchmany(limit)]
        return {"ok": True, "db_path": str(db_path), "row_count": len(rows), "rows": rows}
    finally:
        conn.close()


def tool_sqlite_execute(args: dict[str, Any]) -> dict[str, Any]:
    db_path = _resolve_path(str(args.get("db_path") or ""))
    sg = get_safety_gate()
    verdict = sg.evaluate_filesystem("write", str(db_path))
    if not verdict.allowed:
        return {"ok": False, "decision": verdict.decision, "error": verdict.reason}
    sql = str(args.get("sql") or "").strip()
    if re.search(r"\bdrop\s+(?:table|database)\b", sql, re.I):
        return {"ok": False, "decision": "confirm", "error": "DROP TABLE/DATABASE blocked without explicit confirmation."}
    params = args.get("params") or []
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        cur = conn.execute(sql, params)
        conn.commit()
        return {"ok": True, "db_path": str(db_path), "rowcount": cur.rowcount, "lastrowid": cur.lastrowid}
    finally:
        conn.close()


def tool_run_shell(args: dict[str, Any]) -> dict[str, Any]:
    command = str(args.get("command") or "").strip()
    if not command:
        return {"ok": False, "error": "Command is required."}
    sg = get_safety_gate()
    verdict = sg.evaluate_shell(command)
    if not verdict.allowed:
        return {"ok": False, "decision": verdict.decision, "error": verdict.reason}

    cwd = _resolve_path(str(args.get("cwd") or _DEFAULT_WORKSPACE))
    timeout = max(1, min(120, int(args.get("timeout_s") or 30)))
    shell_kind = str(args.get("shell") or "powershell").strip().lower()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    if shell_kind == "cmd":
        argv = ["cmd.exe", "/c", command]
    else:
        ps_cmd = f"& {command}" if command.startswith('"') else command
        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd]

    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "cwd": str(cwd),
            "stdout": proc.stdout[:16000],
            "stderr": proc.stderr[:8000],
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": -1, "error": f"Command timed out after {timeout}s."}
    except Exception as exc:
        return {"ok": False, "exit_code": -1, "error": str(exc)}


def tool_web_research(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "Query is required."}
    max_results = max(1, min(10, int(args.get("max_results") or 5)))
    results: list[dict[str, str]] = []

    # Try DuckDuckGo Instant Answer JSON API first (no API key needed)
    try:
        url = "https://api.duckduckgo.com/?" + urllib.parse.urlencode({
            "q": query, "format": "json", "no_html": "1", "skip_disambig": "1"
        })
        req = urllib.request.Request(url, headers={"User-Agent": "NIMO-MCP-Research/1.0"})
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if data.get("AbstractText"):
            results.append({
                "title": data.get("Heading") or query,
                "snippet": data["AbstractText"],
                "url": data.get("AbstractURL") or "",
                "source": "duckduckgo",
            })
        for topic in data.get("RelatedTopics") or []:
            if isinstance(topic, dict) and topic.get("Text"):
                results.append({
                    "title": topic["Text"].split(" - ")[0][:100],
                    "snippet": topic["Text"][:300],
                    "url": topic.get("FirstURL") or "",
                    "source": "duckduckgo",
                })
            if len(results) >= max_results:
                break
    except Exception as exc:
        ddg_err = str(exc)
    else:
        ddg_err = ""

    # Supplement with Wikipedia OpenSearch if fewer than max_results
    if len(results) < max_results:
        try:
            wiki_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "opensearch", "search": query, "limit": str(max_results), "format": "json"
            })
            req = urllib.request.Request(wiki_url, headers={"User-Agent": "NIMO-MCP-Research/1.0"})
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                wdata = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(wdata, list) and len(wdata) >= 4:
                for title, desc, link in zip(wdata[1], wdata[2], wdata[3]):
                    results.append({"title": title, "snippet": desc, "url": link, "source": "wikipedia"})
                    if len(results) >= max_results:
                        break
        except Exception as exc:
            if not results:
                return {"ok": False, "error": f"Web research unavailable (network blocked/offline): {ddg_err or exc}"}

    return {"ok": True, "query": query, "count": len(results), "results": results[:max_results]}


# ─────────────────────────────────────────────────────────────────────────────
# MCP Tool Registry & JSON-RPC 2.0 Loop
# ─────────────────────────────────────────────────────────────────────────────

TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "fs_list_dir": (
        "List files and subdirectories in a local folder.",
        {"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}},
        tool_fs_list_dir,
    ),
    "fs_read_file": (
        "Read UTF-8 text content of a local file.",
        {"type": "object", "properties": {"path": {"type": "string"}, "max_chars": {"type": "integer"}}, "required": ["path"]},
        tool_fs_read_file,
    ),
    "fs_write_file": (
        "Create or write a local file (protected Windows system directories are blocked).",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}},
            "required": ["path", "content"],
        },
        tool_fs_write_file,
    ),
    "fs_mkdir": (
        "Create a directory (and missing parent directories).",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        tool_fs_mkdir,
    ),
    "fs_search_files": (
        "Search files by glob pattern and optional text content inside a directory.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "pattern": {"type": "string"},
                "contains": {"type": "string"},
                "limit": {"type": "integer"},
            },
        },
        tool_fs_search_files,
    ),
    "git_status": (
        "Inspect git status and current branch in a repository directory.",
        {"type": "object", "properties": {"path": {"type": "string"}}},
        tool_git_status,
    ),
    "git_log": (
        "Show recent git commits in a repository directory.",
        {"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}},
        tool_git_log,
    ),
    "git_diff": (
        "Show git diff summary in a repository directory.",
        {"type": "object", "properties": {"path": {"type": "string"}, "stat_only": {"type": "boolean"}}},
        tool_git_diff,
    ),
    "sqlite_query": (
        "Run a read-only SQLite SELECT/PRAGMA query against a local .db/.sqlite file.",
        {
            "type": "object",
            "properties": {"db_path": {"type": "string"}, "sql": {"type": "string"}, "params": {"type": "array"}, "limit": {"type": "integer"}},
            "required": ["db_path", "sql"],
        },
        tool_sqlite_query,
    ),
    "sqlite_execute": (
        "Execute a SQLite CREATE/INSERT/UPDATE statement (DROP blocked without confirmation).",
        {
            "type": "object",
            "properties": {"db_path": {"type": "string"}, "sql": {"type": "string"}, "params": {"type": "array"}},
            "required": ["db_path", "sql"],
        },
        tool_sqlite_execute,
    ),
    "run_shell": (
        "Run a PowerShell or CMD command safely (checked by NIMO SafetyGate before execution) to build, run, or test projects.",
        {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "cwd": {"type": "string"},
                "shell": {"type": "string", "enum": ["powershell", "cmd"]},
                "timeout_s": {"type": "integer"},
            },
            "required": ["command"],
        },
        tool_run_shell,
    ),
    "web_research": (
        "Search DuckDuckGo Instant Answers and Wikipedia for up-to-date facts and documentation summaries.",
        {"type": "object", "properties": {"query": {"type": "string"}, "max_results": {"type": "integer"}}, "required": ["query"]},
        tool_web_research,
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
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        })
        return

    if method == "ping":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "tools/list":
        tool_list = [
            {"name": name, "description": desc, "inputSchema": schema}
            for name, (desc, schema, _fn) in TOOLS.items()
        ]
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": tool_list}})
        return

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name not in TOOLS:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            })
            return
        try:
            res = TOOLS[name][2](arguments)
            is_err = not bool(res.get("ok", True))
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "isError": is_err,
                },
            })
        except Exception as exc:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                    "isError": True,
                },
            })
        return

    if req_id is not None:
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        })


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
