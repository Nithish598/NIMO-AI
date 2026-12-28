"""
actions/mcp_bridge.py — ULTRON Centralized MCP Control & Diagnostics Bridge Tool.

Exposes ULTRON's centralized MCP Manager (`core/mcp_manager.py`) for live server
diagnostics, dynamic server addition/removal, health checks, intent tool selection,
and invoking any discovered MCP tool.
"""
from __future__ import annotations

import json

from core.mcp_manager import MCPServerConfig, get_mcp_manager


def mcp_control(parameters: dict, player=None, speak=None, response=None, session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action") or "diagnostics").strip().lower()
    mgr = get_mcp_manager()

    if action == "diagnostics":
        mgr.ensure_connected()
        return json.dumps(mgr.diagnostics(), ensure_ascii=False)

    if action == "list_servers":
        return json.dumps({"servers": mgr.list_servers()}, ensure_ascii=False)

    if action == "connect_all":
        return json.dumps({"results": mgr.connect_all_enabled(parallel=True)}, ensure_ascii=False)

    if action == "health_check":
        return json.dumps({"health": mgr.health_check()}, ensure_ascii=False)

    if action == "list_tools":
        server_id = str(params.get("server_id") or "").strip() or None
        specs = mgr.list_tools(server_id=server_id, auto_connect=True)
        return json.dumps({
            "count": len(specs),
            "tools": [
                {
                    "qualified_name": s.qualified_name,
                    "direct_tool_name": f"mcp_{s.name}",
                    "server_id": s.server_id,
                    "name": s.name,
                    "permission": s.permission,
                    "description": s.description,
                }
                for s in specs
            ],
        }, ensure_ascii=False)

    if action == "select_tools":
        intent = str(params.get("intent") or "").strip()
        specs = mgr.select_tools(intent, top_k=int(params.get("top_k") or 8))
        return json.dumps({
            "intent": intent,
            "selected": [
                {"qualified_name": s.qualified_name, "description": s.description, "input_schema": s.input_schema}
                for s in specs
            ],
        }, ensure_ascii=False)

    if action == "call_tool":
        tool_name = str(params.get("tool_name") or "").strip()
        if not tool_name:
            return "Provide 'tool_name' to invoke via MCP."
        raw_args = params.get("arguments")
        if isinstance(raw_args, str):
            try:
                arguments = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError as exc:
                return f"Invalid JSON in 'arguments': {exc}"
        elif isinstance(raw_args, dict):
            arguments = raw_args
        else:
            arguments = {}
        server_id = str(params.get("server_id") or "").strip() or None
        res = mgr.call_tool(tool_name, arguments, server_id=server_id)
        return json.dumps(res, ensure_ascii=False)[:16000]

    if action == "add_server":
        sid = str(params.get("server_id") or "").strip()
        name = str(params.get("name") or sid).strip()
        transport = str(params.get("transport") or "stdio").strip().lower()
        if not sid:
            return "Provide 'server_id' to register."
        raw_cmd = params.get("command") or ""
        cmd = json.loads(raw_cmd) if isinstance(raw_cmd, str) and raw_cmd.strip().startswith("[") else ([x for x in str(raw_cmd).split() if x] if isinstance(raw_cmd, str) else list(raw_cmd))
        cfg = MCPServerConfig(
            id=sid,
            name=name,
            transport=transport,
            command=cmd,
            url=str(params.get("url") or "").strip(),
            bearer_token_env=str(params.get("bearer_token_env") or "").strip(),
            enabled=True,
            permission=str(params.get("permission") or "read_only"),
        )
        mgr.register_server(cfg, persist=True)
        conn = mgr.connect(sid)
        return json.dumps({"registered": sid, "connection": conn}, ensure_ascii=False)

    if action == "remove_server":
        sid = str(params.get("server_id") or "").strip()
        if not sid:
            return "Provide 'server_id' to remove."
        return json.dumps(mgr.remove_server(sid, persist=True), ensure_ascii=False)

    if action in ("enable_server", "disable_server"):
        sid = str(params.get("server_id") or "").strip()
        if not sid:
            return "Provide 'server_id'."
        res = mgr.set_enabled(sid, enabled=(action == "enable_server"))
        if action == "enable_server":
            res["connection"] = mgr.connect(sid)
        return json.dumps(res, ensure_ascii=False)

    return f"Unknown mcp_control action '{action}'. Use diagnostics, list_servers, list_tools, select_tools, call_tool, health_check, connect_all, add_server, remove_server."


TOOL = {
    "name": "mcp_control",
    "description": (
        "Centralized Model Context Protocol (MCP) Manager & Diagnostics. Inspect live verified status of all "
        "connected MCP servers (ultron_workspace, ultron_desktop, ultron_windows_system, ultron_dev_apps), "
        "view real discovered tools, run health checks, add/remove MCP servers dynamically, or invoke any MCP tool."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "One of: diagnostics, list_servers, list_tools, select_tools, call_tool, health_check, connect_all, add_server, remove_server, enable_server, disable_server",
            },
            "server_id": {"type": "STRING", "description": "MCP server ID (e.g. 'ultron_workspace', 'ultron_desktop', 'ultron_windows_system', 'ultron_dev_apps')."},
            "tool_name": {"type": "STRING", "description": "MCP tool name or qualified 'server.tool' name for call_tool."},
            "arguments": {"type": "STRING", "description": "JSON object string of arguments for call_tool."},
            "intent": {"type": "STRING", "description": "Task description for select_tools."},
            "name": {"type": "STRING", "description": "Display name for add_server."},
            "transport": {"type": "STRING", "description": "Transport for add_server: stdio | http."},
            "command": {"type": "STRING", "description": "JSON list or command string for stdio add_server."},
            "url": {"type": "STRING", "description": "Localhost HTTP URL for http add_server."},
            "bearer_token_env": {"type": "STRING", "description": "Env var holding Bearer token for http add_server."},
        },
        "required": ["action"],
    },
    "handler": mcp_control,
}
