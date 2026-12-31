# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/mcp_manager.py — Centralized MCP Server Registry, Verified Connection Pool,
Dynamic Tool Discovery & First-Class ULTRON Tool Exporter (Phases 1 & 15).

Completely independent of Gemini Live so MCP tools work identically across voice
conversation, typed chat, autonomous task orchestration, and automated tests.

Key guarantees:
  - Duplicate connection prevention via per-server connection locks.
  - Strict verification: a server is ONLY marked `connected=True` after
    `initialize` + `tools/list` AND a real `ping` / smoke verification succeed.
  - Dynamic first-class registration: `export_action_records()` exports every
    discovered MCP tool as a typed ULTRON `ActionRecord` so Gemini Live invokes
    MCP tools directly instead of falling back to blind mouse clicks.
  - Live add/remove/enable/disable servers without rewriting ULTRON.
  - Rich connection diagnostics (`diagnostics()`) without ever logging secrets.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Union

from core.mcp_client import HttpMCPClient, MCPError, MCPToolSpec, StdioMCPClient

_ULTRON_ROOT = Path(__file__).resolve().parent.parent
_WORKSPACE_ROOT = _ULTRON_ROOT.parent
_DEFAULT_CONFIG = _ULTRON_ROOT / "config" / "mcp_servers.json"
_AUDIT_LOG = _ULTRON_ROOT / "memory" / "mcp_audit.jsonl"

_PERMISSION_RANK = {
    "read_only": 1,
    "workspace_write": 2,
    "desktop_control": 3,
}


@dataclass
class MCPServerConfig:
    id: str
    name: str
    transport: str = "stdio"  # "stdio" | "http"
    command: list[str] = field(default_factory=list)
    cwd: str = ""
    url: str = ""
    bearer_token_env: str = ""
    env: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    permission: str = "read_only"
    tags: list[str] = field(default_factory=list)
    verify_tool: str = ""
    verify_args: dict[str, Any] = field(default_factory=dict)
    notes: str = ""


@dataclass
class MCPServerDiagnostics:
    server_id: str
    status: str = "disconnected"  # disconnected | initializing | connected_verified | error
    initialized: bool = False
    verified: bool = False
    tools_count: int = 0
    connect_ms: float = 0.0
    ping_ms: float = 0.0
    last_successful_op: str = ""
    last_successful_ts: str = ""
    last_error: str = ""
    pid: int = 0


def _expand_vars(value: str) -> str:
    return (
        (value or "")
        .replace("${PYTHON}", sys.executable)
        .replace("${ULTRON_ROOT}", str(_ULTRON_ROOT))
        .replace("${WORKSPACE_ROOT}", str(_WORKSPACE_ROOT))
    )


def _json_schema_to_gemini_params(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert standard MCP JSON Schema (`type: 'object'`) to Gemini FunctionDeclaration schema (`type: 'OBJECT'`)."""
    type_map = {
        "object": "OBJECT",
        "string": "STRING",
        "integer": "INTEGER",
        "number": "NUMBER",
        "boolean": "BOOLEAN",
        "array": "ARRAY",
    }

    def _conv(node: Any, is_root: bool = False) -> dict[str, Any]:
        if not isinstance(node, dict):
            return {"type": "STRING"}
        raw_t = str(node.get("type") or "string").lower()
        out: dict[str, Any] = {"type": type_map.get(raw_t, "STRING")}
        if node.get("description"):
            out["description"] = str(node["description"])[:240]
        if raw_t == "object":
            props = {}
            for k, v in (node.get("properties") or {}).items():
                props[str(k)] = _conv(v, is_root=False)
            if not props and not is_root:
                # Gemini Live rejects nested OBJECT schemas with empty properties (1007)
                return {"type": "STRING", "description": str(node.get("description") or "JSON value")[:240]}
            out["properties"] = props
            if node.get("required"):
                out["required"] = [str(r) for r in node["required"] if str(r) in props]
        elif raw_t == "array":
            out["items"] = _conv(node.get("items") or {"type": "string"}, is_root=False)
        elif node.get("enum"):
            out["enum"] = [str(e) for e in node["enum"]]
        return out

    converted = _conv(schema or {"type": "object", "properties": {}}, is_root=True)
    if converted.get("type") != "OBJECT":
        converted = {"type": "OBJECT", "properties": {}}
    converted.setdefault("properties", {})
    return converted


class MCPManager:
    """Central manager for all registered MCP servers, verified connections, and discovered tools."""

    def __init__(self, config_path: Path | None = None, audit_log: Path | None = None) -> None:
        self.config_path = config_path or _DEFAULT_CONFIG
        self.audit_log = audit_log or _AUDIT_LOG
        self._lock = threading.RLock()
        self._server_locks: dict[str, threading.Lock] = {}
        self._configs: dict[str, MCPServerConfig] = {}
        self._clients: dict[str, Union[StdioMCPClient, HttpMCPClient]] = {}
        self._tools: dict[str, MCPToolSpec] = {}  # qualified_name -> MCPToolSpec
        self._diag: dict[str, MCPServerDiagnostics] = {}
        self.load_config()

    def _get_server_lock(self, server_id: str) -> threading.Lock:
        with self._lock:
            lk = self._server_locks.get(server_id)
            if lk is None:
                lk = threading.Lock()
                self._server_locks[server_id] = lk
            return lk

    def load_config(self) -> None:
        with self._lock:
            self._configs.clear()
            if not self.config_path.exists():
                return
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            for item in data.get("servers") or []:
                cfg = MCPServerConfig(
                    id=str(item["id"]),
                    name=str(item.get("name") or item["id"]),
                    transport=str(item.get("transport") or "stdio").lower(),
                    command=[str(x) for x in (item.get("command") or [])],
                    cwd=str(item.get("cwd") or ""),
                    url=str(item.get("url") or ""),
                    bearer_token_env=str(item.get("bearer_token_env") or ""),
                    env=dict(item.get("env") or {}),
                    enabled=bool(item.get("enabled", True)),
                    permission=str(item.get("permission") or "read_only"),
                    tags=[str(t).lower() for t in (item.get("tags") or [])],
                    verify_tool=str(item.get("verify_tool") or ""),
                    verify_args=dict(item.get("verify_args") or {}),
                    notes=str(item.get("notes") or ""),
                )
                self._configs[cfg.id] = cfg
                self._diag.setdefault(cfg.id, MCPServerDiagnostics(server_id=cfg.id))

    def save_config(self) -> None:
        with self._lock:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 2,
                "servers": [
                    {
                        "id": c.id,
                        "name": c.name,
                        "transport": c.transport,
                        **({"command": c.command, "cwd": c.cwd} if c.transport == "stdio" else {"url": c.url, "bearer_token_env": c.bearer_token_env}),
                        **({"env": c.env} if c.env else {}),
                        "enabled": c.enabled,
                        "permission": c.permission,
                        "tags": c.tags,
                        **({"verify_tool": c.verify_tool, "verify_args": c.verify_args} if c.verify_tool else {}),
                        "notes": c.notes,
                    }
                    for c in self._configs.values()
                ],
            }
            self.config_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def register_server(self, cfg: MCPServerConfig, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            self._configs[cfg.id] = cfg
            self._diag.setdefault(cfg.id, MCPServerDiagnostics(server_id=cfg.id))
            if persist:
                self.save_config()
            return {"ok": True, "server_id": cfg.id, "enabled": cfg.enabled}

    def remove_server(self, server_id: str, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            if server_id not in self._configs:
                return {"ok": False, "error": f"Unknown MCP server '{server_id}'."}
            self.disconnect(server_id)
            self._configs.pop(server_id, None)
            self._diag.pop(server_id, None)
            if persist:
                self.save_config()
            return {"ok": True, "removed": server_id}

    def set_enabled(self, server_id: str, enabled: bool, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            cfg = self._configs.get(server_id)
            if cfg is None:
                return {"ok": False, "error": f"Unknown MCP server '{server_id}'."}
            cfg.enabled = bool(enabled)
            if not enabled:
                self.disconnect(server_id)
            if persist:
                self.save_config()
            return {"ok": True, "server_id": server_id, "enabled": cfg.enabled}

    def _build_client(self, cfg: MCPServerConfig) -> Union[StdioMCPClient, HttpMCPClient]:
        if cfg.transport == "stdio":
            cmd = [_expand_vars(part) for part in cfg.command]
            cwd = _expand_vars(cfg.cwd) if cfg.cwd else str(_ULTRON_ROOT)
            return StdioMCPClient(cfg.id, cmd, cwd=cwd, env=cfg.env or None)
        if cfg.transport == "http":
            return HttpMCPClient(cfg.id, cfg.url, bearer_token_env=cfg.bearer_token_env)
        raise MCPError(f"Unsupported MCP transport: {cfg.transport}")

    def connect(self, server_id: str, *, force_reconnect: bool = False) -> dict[str, Any]:
        """Initialize, discover tools, AND verify via ping + optional smoke tool call.
        Prevents duplicate connections with a per-server lock."""
        slock = self._get_server_lock(server_id)
        with slock:
            with self._lock:
                cfg = self._configs.get(server_id)
                if cfg is None:
                    return {"ok": False, "server_id": server_id, "error": f"Server '{server_id}' is not registered."}
                if not cfg.enabled:
                    return {"ok": False, "server_id": server_id, "error": f"Server '{server_id}' is disabled in config."}

                existing = self._clients.get(server_id)
                diag = self._diag.setdefault(server_id, MCPServerDiagnostics(server_id=server_id))
                if not force_reconnect and existing is not None and existing.is_alive() and diag.verified:
                    return {
                        "ok": True,
                        "server_id": server_id,
                        "reused": True,
                        "tools_count": diag.tools_count,
                        "tools": [s.name for s in self._tools.values() if s.server_id == server_id],
                        "connect_ms": 0.0,
                    }
                diag.status = "initializing"
                diag.initialized = False
                diag.verified = False

            t0 = time.perf_counter()
            self.disconnect(server_id)
            try:
                client = self._build_client(cfg)
                init_res = client.connect()
                raw_tools = client.list_tools()

                # Real verification step: ping + optional non-mutating smoke tool call
                t_ping = time.perf_counter()
                ping_ok = client.ping()
                ping_ms = round((time.perf_counter() - t_ping) * 1000.0, 2)
                if not ping_ok:
                    client.close()
                    raise MCPError(f"Server '{server_id}' initialized but failed ping verification.")

                last_op = "ping"
                if cfg.verify_tool:
                    v_args = {
                        k: (_expand_vars(v) if isinstance(v, str) else v)
                        for k, v in (cfg.verify_args or {}).items()
                    }
                    vres = client.call_tool(cfg.verify_tool, v_args, timeout_s=10.0)
                    if bool(vres.get("isError", False)):
                        client.close()
                        raise MCPError(f"Server '{server_id}' failed verification tool '{cfg.verify_tool}': {vres}")
                    last_op = f"verify:{cfg.verify_tool}"

                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                now_iso = datetime.now(timezone.utc).isoformat()
                pid = int(getattr(getattr(client, "_proc", None), "pid", 0) or 0)

                with self._lock:
                    self._clients[server_id] = client
                    for t in raw_tools:
                        name = str(t.get("name") or "").strip()
                        if not name:
                            continue
                        spec = MCPToolSpec(
                            server_id=server_id,
                            name=name,
                            description=str(t.get("description") or ""),
                            input_schema=dict(t.get("inputSchema") or {"type": "object", "properties": {}}),
                            permission=cfg.permission,
                        )
                        self._tools[spec.qualified_name] = spec

                    self._diag[server_id] = MCPServerDiagnostics(
                        server_id=server_id,
                        status="connected_verified",
                        initialized=True,
                        verified=True,
                        tools_count=len(raw_tools),
                        connect_ms=elapsed_ms,
                        ping_ms=ping_ms,
                        last_successful_op=last_op,
                        last_successful_ts=now_iso,
                        last_error="",
                        pid=pid,
                    )

                return {
                    "ok": True,
                    "server_id": server_id,
                    "server_info": init_res.get("serverInfo") or {},
                    "verified": True,
                    "tools_count": len(raw_tools),
                    "tools": [t.get("name") for t in raw_tools],
                    "connect_ms": elapsed_ms,
                    "ping_ms": ping_ms,
                }
            except Exception as exc:
                err_txt = re.sub(r"(?i)(token|api[_-]?key|secret|password)\s*[:=]\s*\S+", r"\1=[REDACTED]", str(exc))
                with self._lock:
                    self._diag[server_id] = MCPServerDiagnostics(
                        server_id=server_id,
                        status="error",
                        initialized=False,
                        verified=False,
                        tools_count=0,
                        last_error=err_txt,
                    )
                return {"ok": False, "server_id": server_id, "verified": False, "error": err_txt}

    def connect_all_enabled(self, *, parallel: bool = True) -> dict[str, dict[str, Any]]:
        with self._lock:
            ids = [sid for sid, cfg in self._configs.items() if cfg.enabled]
        if not parallel or len(ids) <= 1:
            return {sid: self.connect(sid) for sid in ids}

        results: dict[str, dict[str, Any]] = {}
        threads = []

        def _worker(sid: str):
            results[sid] = self.connect(sid)

        for sid in ids:
            t = threading.Thread(target=_worker, args=(sid,), daemon=True, name=f"mcp-conn-{sid}")
            threads.append(t)
            t.start()
        for t in threads:
            t.join(timeout=20.0)
        return results

    def ensure_connected(self, server_id: Optional[str] = None) -> None:
        with self._lock:
            targets = [server_id] if server_id else [sid for sid, c in self._configs.items() if c.enabled]
        for sid in targets:
            if not sid:
                continue
            client = self._clients.get(sid)
            diag = self._diag.get(sid)
            if client is None or not client.is_alive() or not (diag and diag.verified):
                self.connect(sid)

    def disconnect(self, server_id: str) -> None:
        with self._lock:
            client = self._clients.pop(server_id, None)
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            stale = [k for k, spec in self._tools.items() if spec.server_id == server_id]
            for k in stale:
                self._tools.pop(k, None)
            if server_id in self._diag:
                self._diag[server_id].status = "disconnected"
                self._diag[server_id].verified = False
                self._diag[server_id].initialized = False
                self._diag[server_id].tools_count = 0
                self._diag[server_id].pid = 0

    def close_all(self) -> None:
        with self._lock:
            for sid in list(self._clients.keys()):
                self.disconnect(sid)

    def list_servers(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for sid, cfg in self._configs.items():
                client = self._clients.get(sid)
                diag = self._diag.get(sid) or MCPServerDiagnostics(server_id=sid)
                alive = bool(client and client.is_alive() and diag.verified)
                tool_names = [s.name for s in self._tools.values() if s.server_id == sid]
                out.append({
                    "id": sid,
                    "name": cfg.name,
                    "transport": cfg.transport,
                    "enabled": cfg.enabled,
                    "connected": alive,
                    "status": diag.status if alive else ("disabled" if not cfg.enabled else diag.status),
                    "initialized": diag.initialized and alive,
                    "verified": diag.verified and alive,
                    "permission": cfg.permission,
                    "tags": cfg.tags,
                    "tools_count": len(tool_names),
                    "tools": tool_names,
                    "connect_ms": diag.connect_ms,
                    "ping_ms": diag.ping_ms,
                    "last_successful_op": diag.last_successful_op,
                    "last_successful_ts": diag.last_successful_ts,
                    "last_error": diag.last_error,
                    "pid": diag.pid if alive else 0,
                    "notes": cfg.notes,
                })
            return out

    def diagnostics(self) -> dict[str, Any]:
        """Full Phase 15 MCP diagnostics snapshot (zero secrets)."""
        servers = self.list_servers()
        connected = [s for s in servers if s["connected"] and s["verified"]]
        return {
            "config_path": str(self.config_path),
            "total_configured": len(servers),
            "connected_verified": len(connected),
            "total_discovered_tools": sum(s["tools_count"] for s in connected),
            "servers": servers,
        }

    def list_tools(self, server_id: Optional[str] = None, auto_connect: bool = True) -> list[MCPToolSpec]:
        if auto_connect:
            self.ensure_connected(server_id)
        with self._lock:
            specs = list(self._tools.values())
            if server_id:
                specs = [s for s in specs if s.server_id == server_id]
            return specs

    def export_action_records(self, *, prefix: str = "mcp_", expose_individual_to_live: bool = False) -> list[Any]:
        """Dynamically export discovered MCP tools as ULTRON ActionRecords:
        1. Every individual tool (`mcp_<tool>`) is registered for direct zero-overhead
           execution by intelligent_router, autonomous_task, and ActionRegistry.run().
        2. One compact dynamic gateway per connected MCP server (`mcp_srv_<server>`)
           is exposed to Gemini Live (`expose_to_live=True`) with the live discovered
           tool enum + flat parameters — avoiding Gemini Live's ~100-tool stall!
        """
        from core.action_loader import ActionRecord

        specs = self.list_tools(auto_connect=False)
        records: list[ActionRecord] = []
        used_names: set[str] = set()
        by_server: dict[str, list[MCPToolSpec]] = {}

        def _invoke_with_hud_confirm(qname: str, raw_tool_name: str, args_copy: dict[str, Any]) -> str:
            # Phase 5 security: NEVER allow the model to bypass the human Voice + Manual
            # Gmail send confirmation popup by passing confirmed=True directly!
            _is_gmail_send = (
                raw_tool_name == "gmail_send_email"
                or (
                    raw_tool_name == "gmail_compose_and_send"
                    and str(args_copy.get("action") or "draft").strip().lower() == "send"
                )
            )
            call_args = dict(args_copy)
            if _is_gmail_send:
                # If a gmail_send confirmation popup is ALREADY open for this exact recipient
                # (>= 1.2s old, proving a real follow-up turn after the popup appeared) and
                # Gemini Live re-called with confirmed=True in response to user's voice approval,
                # atomically resolve the active popup (closing the UI banner + sending the exact
                # frozen email once!). First-turn model confirmed=True attempts are ALWAYS blocked!
                try:
                    from core import confirm as hud_confirm
                    _pend = hud_confirm.get_pending()
                    _req_to = str(call_args.get("to") or "").strip().lower()
                    _pend_to = str((_pend.metadata or {}).get("to") or "").strip().lower() if _pend else ""
                    if (
                        bool(call_args.get("confirmed"))
                        and _pend is not None
                        and _pend.category == "gmail_send"
                        and _pend_to
                        and (_req_to == _pend_to or not _req_to)
                        and (time.monotonic() - _pend.at) >= 1.2
                    ):
                        _r_cfm = hud_confirm.resolve(
                            True,
                            source="voice",
                            confirmation_id=_pend.confirmation_id,
                            sync=True,
                            silent_speak=True,
                        )
                        if _r_cfm.get("ok"):
                            _raw_inner = _r_cfm.get("result") if isinstance(_r_cfm.get("result"), dict) else {}
                            return json.dumps({
                                "ok": True,
                                "verified": True,
                                "verified_sent": True,
                                "id": _raw_inner.get("id", ""),
                                "to": _raw_inner.get("to") or _pend_to,
                                "message": _r_cfm.get("message") or "Email sent and verified.",
                            }, ensure_ascii=False)
                        return json.dumps({
                            "ok": False,
                            "verified": False,
                            "error": str(_r_cfm.get("error") or _r_cfm.get("message") or "Email send failed."),
                        }, ensure_ascii=False)

                    # Idempotent duplicate-confirm guard: if the email was ALREADY confirmed & sent
                    # (or is actively sending on the confirm worker thread) within the last 25s,
                    # NEVER fall through with empty `to` -> false FAILED voice & Activity Log error!
                    if bool(call_args.get("confirmed")) and _pend is None:
                        _recent = hud_confirm.get_recent_resolved(
                            "gmail_send",
                            within_s=25.0,
                            states=(
                                hud_confirm.ConfirmationState.CONFIRMED,
                                hud_confirm.ConfirmationState.EXECUTING,
                                hud_confirm.ConfirmationState.COMPLETED_AND_VERIFIED,
                                hud_confirm.ConfirmationState.FAILED,
                                hud_confirm.ConfirmationState.CANCELLED,
                            ),
                        )
                        if _recent is not None:
                            _rec_to = str((_recent.metadata or {}).get("to") or "").strip().lower()
                            if (not _req_to) or (_req_to == _rec_to):
                                hud_confirm.wait_for_completion(_recent, timeout_s=12.0)
                                if _recent.state == hud_confirm.ConfirmationState.COMPLETED_AND_VERIFIED:
                                    return json.dumps({
                                        "ok": True,
                                        "verified": True,
                                        "verified_sent": True,
                                        "already_sent": True,
                                        "to": _rec_to,
                                        "message": _recent.result_text or f"Email to {_rec_to} was sent and verified.",
                                    }, ensure_ascii=False)
                                if _recent.state == hud_confirm.ConfirmationState.CANCELLED and not _req_to:
                                    return json.dumps({
                                        "ok": False,
                                        "cancelled": True,
                                        "message": "Email sending was cancelled as requested.",
                                    }, ensure_ascii=False)
                                if _recent.state == hud_confirm.ConfirmationState.FAILED:
                                    return json.dumps({
                                        "ok": False,
                                        "verified": False,
                                        "error": _recent.result_text or "Email send failed.",
                                    }, ensure_ascii=False)
                except Exception:
                    pass
                call_args["confirmed"] = False

            res = self.call_tool(qname, call_args)
            data = res.get("data")
            if isinstance(data, dict) and data.get("decision") == "confirm":
                try:
                    op_name = str(data.get("operation") or "").strip().lower()
                    if op_name in ("power_shutdown", "power_restart", "power_sleep"):
                        from core.power_control import request_power_action
                        return request_power_action(op_name.replace("power_", ""))

                    from core import confirm as hud_confirm

                    if _is_gmail_send:
                        import hashlib
                        prev = data.get("preview") if isinstance(data.get("preview"), dict) else {}
                        to_v = str(prev.get("to") or call_args.get("to") or "").strip()
                        cc_v = str(prev.get("cc") or call_args.get("cc") or "").strip()
                        bcc_v = str(prev.get("bcc") or call_args.get("bcc") or "").strip()
                        subj_v = str(prev.get("subject") or call_args.get("subject") or "Message from ULTRON").strip()
                        body_v = str(prev.get("body") if prev.get("body") is not None else (call_args.get("body") or ""))

                        # Freeze exact immutable payload so nothing changes while waiting for confirmation
                        frozen_args = {
                            "to": to_v,
                            "subject": subj_v,
                            "body": body_v,
                            "cc": cc_v,
                            "bcc": bcc_v,
                            "confirmed": True,
                        }
                        if raw_tool_name == "gmail_compose_and_send":
                            frozen_args["action"] = "send"

                        fp = hashlib.sha256(
                            f"{to_v.lower()}|{cc_v.lower()}|{bcc_v.lower()}|{subj_v}|{body_v}".encode("utf-8", errors="ignore")
                        ).hexdigest()[:20]

                        detail_lines = [f"To: {to_v}"]
                        if cc_v:
                            detail_lines.append(f"Cc: {cc_v}")
                        detail_lines.append(f"Subject: {subj_v}")
                        detail_lines.append(f"Message: {body_v[:220]}")
                        detail_str = "\n".join(detail_lines)

                        def _run_gmail_confirmed(_fargs=dict(frozen_args), _to=to_v, _subj=subj_v) -> dict[str, Any]:
                            c_res = self.call_tool(qname, dict(_fargs))
                            c_data = c_res.get("data") if isinstance(c_res, dict) else {}
                            if isinstance(c_data, dict) and c_data.get("ok") and c_data.get("verified_sent"):
                                try:
                                    from memory.config_manager import get_response_language
                                    lang = get_response_language() or "ta"
                                except Exception:
                                    lang = "ta"
                                msg = (
                                    f"சரி நிதீஷ், {_to} க்கு மின்னஞ்சல் வெற்றிகரமாக அனுப்பிவிட்டேன்."
                                    if lang == "ta"
                                    else f"Done Nithish, the email to {_to} has been sent and verified."
                                )
                                return {
                                    "ok": True,
                                    "verified": True,
                                    "verified_sent": True,
                                    "id": c_data.get("id", ""),
                                    "to": _to,
                                    "subject": _subj,
                                    "message": msg,
                                }
                            err_txt = (
                                (c_data.get("error") or c_data.get("message"))
                                if isinstance(c_data, dict)
                                else str(c_res)
                            ) or "Gmail send could not be verified."
                            return {"ok": False, "verified": False, "error": str(err_txt), "message": str(err_txt)}

                        return hud_confirm.request(
                            key=f"gmail_send_{fp}",
                            category="gmail_send",
                            title=f"Send Email to {to_v}",
                            detail=detail_str,
                            run=_run_gmail_confirmed,
                            confirm_label="▸  CONFIRM SEND",
                            cancel_label="CANCEL",
                            payload_fingerprint=fp,
                            metadata={"to": to_v, "subject": subj_v},
                        )

                    title = str(data.get("package_name") or data.get("operation") or raw_tool_name)
                    detail = str(data.get("message") or json.dumps(data, ensure_ascii=False)[:300])

                    def _run_confirmed() -> str:
                        c_args = dict(call_args)
                        c_args["confirmed"] = True
                        c_res = self.call_tool(qname, c_args)
                        return json.dumps(c_res, ensure_ascii=False)[:2000]

                    return hud_confirm.request(
                        key=f"mcp_{raw_tool_name}_{abs(hash(detail)) % 10000}",
                        title=f"Confirm: {title}",
                        detail=detail,
                        run=_run_confirmed,
                    )
                except Exception:
                    pass
            return json.dumps(res, ensure_ascii=False)[:14000]

        for spec in specs:
            by_server.setdefault(spec.server_id, []).append(spec)
            raw_id = f"{prefix}{spec.name}"
            clean_id = re.sub(r"[^a-zA-Z0-9_]", "_", raw_id)[:63]
            if clean_id in used_names:
                clean_id = re.sub(r"[^a-zA-Z0-9_]", "_", f"{prefix}{spec.server_id}_{spec.name}")[:63]
            used_names.add(clean_id)

            g_params = _json_schema_to_gemini_params(spec.input_schema)
            desc = f"[MCP:{spec.server_id}] {spec.description}".strip()

            def _make_handler(qname: str, raw_tool_name: str) -> Callable:
                def _handler(parameters: dict = None, player=None, speak=None, response=None, session_memory=None) -> str:
                    return _invoke_with_hud_confirm(qname, raw_tool_name, dict(parameters or {}))
                return _handler

            records.append(ActionRecord(
                name=clean_id,
                description=desc,
                parameters=g_params,
                handler=_make_handler(spec.qualified_name, spec.name),
                file=f"mcp://{spec.server_id}/{spec.name}",
                valid=True,
                expose_to_live=expose_individual_to_live,
            ))

        # Dynamic per-server Live gateway tools (keeps Gemini Live ~71 tools = fast 600ms replies!)
        for sid, server_specs in by_server.items():
            gw_name = re.sub(r"[^a-zA-Z0-9_]", "_", f"mcp_srv_{sid}")[:63]
            tool_names = [s.name for s in server_specs]
            # Collect union of top-level scalar argument names dynamically from live schemas
            flat_props: dict[str, dict[str, Any]] = {
                "tool": {
                    "type": "STRING",
                    "description": f"Exact tool on {sid}: " + ", ".join(tool_names),
                    "enum": tool_names,
                },
                "args_json": {
                    "type": "STRING",
                    "description": "Optional JSON object string of arguments (or pass common fields directly).",
                },
            }
            for s in server_specs:
                for pname, pdef in (s.input_schema.get("properties") or {}).items():
                    if pname in flat_props or len(flat_props) >= 64:
                        continue
                    ptype = str((pdef or {}).get("type") or "string").lower()
                    gtype = {"integer": "INTEGER", "number": "NUMBER", "boolean": "BOOLEAN"}.get(ptype, "STRING")
                    flat_props[pname] = {"type": gtype}

            cfg = self._configs.get(sid)
            gw_desc = f"[MCP Server: {sid}] {(cfg.name if cfg else sid)}. Tools: {', '.join(tool_names)}."

            def _make_gw(server_id_val: str) -> Callable:
                def _gw_handler(parameters: dict = None, player=None, speak=None, response=None, session_memory=None) -> str:
                    p = dict(parameters or {})
                    tname = str(p.pop("tool", "") or "").strip()
                    if not tname:
                        return f"Specify 'tool' for MCP server '{server_id_val}'."
                    args_dict: dict[str, Any] = {}
                    raw_j = p.pop("args_json", None)
                    if isinstance(raw_j, str) and raw_j.strip():
                        try:
                            parsed = json.loads(raw_j)
                            if isinstance(parsed, dict):
                                args_dict.update(parsed)
                        except json.JSONDecodeError:
                            pass
                    # Direct flat parameters override/populate cleanly
                    for k, v in p.items():
                        if v is not None and v != "":
                            args_dict[k] = v
                    # Auto-alias Paint sub-actions if Gemini Live passes action as tool name (e.g. tool='fill_color')
                    _PAINT_SUBACTIONS = {
                        "fill_color", "set_color", "change_color", "invert_colors",
                        "brush_size", "select_tool", "erase", "erase_object", "erase_and_draw",
                        "remove_object", "delete_object", "undo", "redo",
                        "clear", "new_canvas", "save", "save_as", "save_and_close", "close_without_saving",
                    }
                    if server_id_val == "ultron_dev_apps" and tname in _PAINT_SUBACTIONS:
                        args_dict.setdefault("action", tname)
                        tname = "paint_draw"
                    return _invoke_with_hud_confirm(f"{server_id_val}.{tname}", tname, args_dict)
                return _gw_handler

            records.append(ActionRecord(
                name=gw_name,
                description=gw_desc[:400],
                parameters={"type": "OBJECT", "properties": flat_props, "required": ["tool"]},
                handler=_make_gw(sid),
                file=f"mcp://{sid}/*",
                valid=True,
                expose_to_live=True,
            ))

        return records

    def select_tools(self, intent: str, top_k: int = 8) -> list[MCPToolSpec]:
        """Dynamically rank discovered MCP tools by intent relevance."""
        specs = self.list_tools(auto_connect=True)
        tokens = set(re.findall(r"[a-z0-9_]+", (intent or "").lower()))
        if not tokens:
            return specs[:top_k]

        scored: list[tuple[float, MCPToolSpec]] = []
        for spec in specs:
            cfg = self._configs.get(spec.server_id)
            haystack = " ".join([
                spec.server_id,
                spec.name.replace("_", " "),
                spec.description,
                " ".join(cfg.tags) if cfg else "",
            ]).lower()
            hay_tokens = set(re.findall(r"[a-z0-9_]+", haystack))
            overlap = len(tokens & hay_tokens)
            name_bonus = 2.0 if any(t in spec.name.lower() for t in tokens if len(t) >= 3) else 0.0
            score = overlap + name_bonus
            if score > 0:
                scored.append((score, spec))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [s for _sc, s in scored[:top_k]]

    def resolve_tool(self, tool_name: str) -> Optional[MCPToolSpec]:
        self.ensure_connected()
        with self._lock:
            if tool_name in self._tools:
                return self._tools[tool_name]
            low = tool_name.strip().lower()
            for spec in self._tools.values():
                if spec.name.lower() == low or spec.qualified_name.lower() == low:
                    return spec
            return None

    def _audit(self, server_id: str, tool_name: str, ok: bool, elapsed_ms: float, error: str = "") -> None:
        try:
            self.audit_log.parent.mkdir(parents=True, exist_ok=True)
            clean_err = re.sub(r"(?i)(token|api[_-]?key|secret|password)\s*[:=]\s*\S+", r"\1=[REDACTED]", error or "")
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "server": server_id,
                "tool": tool_name,
                "ok": ok,
                "elapsed_ms": round(elapsed_ms, 2),
                "error": clean_err[:200],
            }
            with self.audit_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def call_tool(
        self,
        tool_name: str,
        arguments: Optional[dict[str, Any]] = None,
        *,
        server_id: Optional[str] = None,
        max_permission: str = "desktop_control",
        timeout_s: Optional[float] = None,
    ) -> dict[str, Any]:
        """Call a verified MCP tool with per-tool timeout and ZERO auto-retry for drawing / GUI tools."""
        t0 = time.perf_counter()
        if server_id:
            self.ensure_connected(server_id)
            spec = self._tools.get(f"{server_id}.{tool_name}") or self.resolve_tool(tool_name)
        else:
            spec = self.resolve_tool(tool_name)

        if spec is None:
            return {"ok": False, "error": f"MCP tool '{tool_name}' not found among connected verified servers."}

        _TOOL_TIMEOUTS = {
            "paint_draw": 95.0,
            "coding_project_build": 90.0,
            "online_compiler_run": 60.0,
            "adobe_creative_control": 60.0,
        }
        eff_timeout = float(timeout_s if timeout_s is not None else _TOOL_TIMEOUTS.get(spec.name, 40.0))
        _NO_AUTO_RETRY_TOOLS = {
            "paint_draw", "desktop_act", "desktop_invoke_control", "desktop_set_control",
            "whatsapp_control", "gmail_compose_and_send", "gmail_send_email",
            "gmail_create_draft", "gmail_manage_messages",
            "coding_project_build", "win_registry_control", "win_store_manage_package",
        }
        max_attempts = 1 if spec.name in _NO_AUTO_RETRY_TOOLS else 2

        req_rank = _PERMISSION_RANK.get(spec.permission, 3)
        max_rank = _PERMISSION_RANK.get(max_permission, 3)
        if req_rank > max_rank:
            err = f"Permission denied: tool '{spec.qualified_name}' requires '{spec.permission}', ceiling is '{max_permission}'."
            self._audit(spec.server_id, spec.name, False, (time.perf_counter() - t0) * 1000.0, err)
            return {"ok": False, "error": err}

        last_err = ""
        for attempt in range(max_attempts):
            client = self._clients.get(spec.server_id)
            if client is None or not client.is_alive():
                conn_res = self.connect(spec.server_id, force_reconnect=True)
                if not conn_res.get("ok"):
                    last_err = conn_res.get("error", "reconnect failed")
                    break
                client = self._clients.get(spec.server_id)
            assert client is not None
            try:
                raw = client.call_tool(spec.name, arguments or {}, timeout_s=eff_timeout)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                texts = [c.get("text", "") for c in (raw.get("content") or []) if isinstance(c, dict) and c.get("type") == "text"]
                joined = "\n".join(texts).strip()
                parsed_data: Any = joined
                if joined:
                    try:
                        parsed_data = json.loads(joined)
                    except json.JSONDecodeError:
                        parsed_data = joined
                is_err = bool(raw.get("isError", False))
                with self._lock:
                    diag = self._diag.get(spec.server_id)
                    if diag and not is_err:
                        diag.last_successful_op = spec.name
                        diag.last_successful_ts = datetime.now(timezone.utc).isoformat()
                        diag.last_error = ""
                self._audit(spec.server_id, spec.name, not is_err, elapsed_ms, "" if not is_err else str(parsed_data)[:180])
                return {
                    "ok": not is_err,
                    "server_id": spec.server_id,
                    "tool": spec.name,
                    "qualified_name": spec.qualified_name,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "data": parsed_data,
                }
            except Exception as exc:
                last_err = str(exc)
                self.disconnect(spec.server_id)
                is_timeout = ("timed out" in last_err.lower()) or isinstance(exc, TimeoutError)
                if attempt == 0 and (max_attempts > 1) and not is_timeout:
                    continue
                break

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with self._lock:
            diag = self._diag.get(spec.server_id)
            if diag:
                diag.last_error = last_err[:240]
        self._audit(spec.server_id, spec.name, False, elapsed_ms, last_err)
        return {"ok": False, "server_id": spec.server_id, "tool": spec.name, "error": last_err, "elapsed_ms": round(elapsed_ms, 2)}

    def health_check(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            enabled_ids = [sid for sid, cfg in self._configs.items() if cfg.enabled]
        for sid in enabled_ids:
            client = self._clients.get(sid)
            if client is None or not client.is_alive():
                res = self.connect(sid, force_reconnect=True)
                out[sid] = {"healthy": bool(res.get("ok")), "reconnected": True, **res}
            else:
                t0 = time.perf_counter()
                ok = client.ping()
                ping_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                if not ok:
                    res = self.connect(sid, force_reconnect=True)
                    out[sid] = {"healthy": bool(res.get("ok")), "reconnected": True, **res}
                else:
                    with self._lock:
                        if sid in self._diag:
                            self._diag[sid].ping_ms = ping_ms
                    out[sid] = {
                        "healthy": True,
                        "reconnected": False,
                        "ping_ms": ping_ms,
                        "tools_count": sum(1 for s in self._tools.values() if s.server_id == sid),
                    }
        return out


_manager: Optional[MCPManager] = None


def get_mcp_manager() -> MCPManager:
    global _manager
    if _manager is None:
        _manager = MCPManager()
    return _manager
