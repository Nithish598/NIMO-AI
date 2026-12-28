"""
core/mcp_client.py — Protocol-Compliant MCP JSON-RPC 2.0 Client (Stdio & Localhost HTTP).

Implements the Model Context Protocol (MCP 2024-11-05 / 2025-03-26) directly over:
  1. Stdio transport (newline-delimited UTF-8 JSON-RPC 2.0 over subprocess pipes)
  2. Streamable HTTP transport (127.0.0.1 loopback with Bearer token authentication)

Completely independent of Gemini Live so MCP tools work identically in voice mode,
text mode, autonomous orchestration, and automated tests on Python 3.14+.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

MCP_PROTOCOL_VERSION = "2024-11-05"


class MCPError(RuntimeError):
    """Raised when an MCP transport or JSON-RPC call fails."""


@dataclass
class MCPToolSpec:
    server_id: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})
    permission: str = "read_only"

    @property
    def qualified_name(self) -> str:
        return f"{self.server_id}.{self.name}"


class StdioMCPClient:
    """Persistent JSON-RPC 2.0 MCP client over local subprocess stdin/stdout."""

    def __init__(
        self,
        server_id: str,
        command: list[str],
        *,
        cwd: Optional[str] = None,
        env: Optional[dict[str, str]] = None,
        timeout_s: float = 20.0,
    ) -> None:
        self.server_id = server_id
        self.command = list(command)
        self.cwd = cwd
        self.env = env
        self.timeout_s = timeout_s

        self._proc: Optional[subprocess.Popen] = None
        self._req_id = 0
        self._lock = threading.RLock()
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._stderr_thread: Optional[threading.Thread] = None
        self.server_info: dict[str, Any] = {}
        self.capabilities: dict[str, Any] = {}
        self.connected = False

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self.connected

    def stderr_summary(self) -> str:
        return "\n".join(self._stderr_tail).strip()

    def _drain_stderr(self, pipe) -> None:
        try:
            for line in pipe:
                s = line.rstrip()
                if s:
                    self._stderr_tail.append(s)
        except Exception:
            pass

    def connect(self) -> dict[str, Any]:
        with self._lock:
            self.close()
            proc_env = os.environ.copy()
            if self.env:
                proc_env.update(self.env)
            proc_env.setdefault("PYTHONUNBUFFERED", "1")
            proc_env.setdefault("PYTHONIOENCODING", "utf-8")

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            try:
                self._proc = subprocess.Popen(
                    self.command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=self.cwd,
                    env=proc_env,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=creationflags,
                )
            except Exception as exc:
                raise MCPError(f"Failed to launch MCP server '{self.server_id}': {exc}") from exc

            self._stderr_thread = threading.Thread(
                target=self._drain_stderr,
                args=(self._proc.stderr,),
                daemon=True,
                name=f"mcp-stderr-{self.server_id}",
            )
            self._stderr_thread.start()

            init_res = self._request(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "clientInfo": {"name": "ultron-mcp-client", "version": "1.0.0"},
                },
                timeout_s=min(self.timeout_s, 15.0),
            )
            self.server_info = dict(init_res.get("serverInfo") or {})
            self.capabilities = dict(init_res.get("capabilities") or {})
            self._notify("notifications/initialized", {})
            self.connected = True
            return init_res

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _send_line(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.poll() is not None:
            raise MCPError(f"MCP server '{self.server_id}' process is not running.")
        raw = json.dumps(payload, ensure_ascii=False)
        self._proc.stdin.write(raw + "\n")
        self._proc.stdin.flush()

    def _notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send_line(msg)

    def _readline_with_timeout(self, timeout_s: float) -> str:
        """Read one stdout line without hanging forever if the child server stalls."""
        assert self._proc is not None and self._proc.stdout is not None
        result: list[Optional[str]] = [None]
        err: list[Optional[Exception]] = [None]

        def _reader():
            try:
                result[0] = self._proc.stdout.readline()
            except Exception as exc:
                err[0] = exc

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout_s)
        if t.is_alive():
            raise TimeoutError(f"MCP server '{self.server_id}' timed out after {timeout_s}s")
        if err[0] is not None:
            raise err[0]
        return result[0] or ""

    def _request(self, method: str, params: Optional[dict[str, Any]] = None, timeout_s: Optional[float] = None) -> Any:
        with self._lock:
            req_id = self._next_id()
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            self._send_line(msg)

            deadline = time.monotonic() + (timeout_s if timeout_s is not None else self.timeout_s)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MCPError(f"MCP '{self.server_id}' timeout waiting for response to {method}")
                line = self._readline_with_timeout(remaining)
                if not line:
                    err_tail = self.stderr_summary()
                    raise MCPError(
                        f"MCP server '{self.server_id}' closed stdout during '{method}'"
                        + (f": {err_tail}" if err_tail else "")
                    )
                line = line.strip()
                if not line:
                    continue
                try:
                    resp = json.loads(line)
                except json.JSONDecodeError:
                    continue  # Ignore stray non-JSON stdout banner if any
                if not isinstance(resp, dict):
                    continue
                if "id" not in resp:
                    continue  # Server notification
                if resp.get("id") != req_id:
                    continue
                if "error" in resp and resp["error"] is not None:
                    e = resp["error"]
                    raise MCPError(f"MCP '{self.server_id}' error in {method}: {e.get('message', e)}")
                return resp.get("result")

    def ping(self) -> bool:
        try:
            self._request("ping", {}, timeout_s=5.0)
            return True
        except Exception:
            return False

    def list_tools(self) -> list[dict[str, Any]]:
        res = self._request("tools/list", {})
        return list((res or {}).get("tools") or [])

    def call_tool(self, tool_name: str, arguments: Optional[dict[str, Any]] = None, timeout_s: Optional[float] = None) -> dict[str, Any]:
        res = self._request(
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
            timeout_s=timeout_s or self.timeout_s,
        )
        return dict(res or {})

    def close(self) -> None:
        with self._lock:
            self.connected = False
            if self._proc is not None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.close()
                except Exception:
                    pass
                try:
                    if self._proc.poll() is None:
                        self._proc.terminate()
                        self._proc.wait(timeout=2.0)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None


class HttpMCPClient:
    """MCP JSON-RPC 2.0 client over authenticated Streamable HTTP (localhost-first)."""

    def __init__(
        self,
        server_id: str,
        url: str,
        *,
        bearer_token_env: str = "",
        timeout_s: float = 20.0,
        allow_remote: bool = False,
    ) -> None:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if not allow_remote and host not in ("127.0.0.1", "localhost", "::1"):
            raise MCPError(f"Refusing remote MCP HTTP URL '{url}' without allow_remote=True.")
        self.server_id = server_id
        self.url = url
        self.bearer_token_env = bearer_token_env
        self.timeout_s = timeout_s
        self._req_id = 0
        self._lock = threading.RLock()
        self.server_info: dict[str, Any] = {}
        self.capabilities: dict[str, Any] = {}
        self.connected = False

    def is_alive(self) -> bool:
        return self.connected

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.bearer_token_env:
            token = os.environ.get(self.bearer_token_env, "").strip()
            if not token:
                raise MCPError(f"Environment variable '{self.bearer_token_env}' is not set for MCP server '{self.server_id}'.")
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(self, method: str, params: Optional[dict[str, Any]] = None, timeout_s: Optional[float] = None) -> Any:
        with self._lock:
            self._req_id += 1
            payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._req_id, "method": method}
            if params is not None:
                payload["params"] = params
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(self.url, data=body, headers=self._headers(), method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout_s or self.timeout_s) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                raise MCPError(f"MCP HTTP '{self.server_id}' HTTP {exc.code}: {exc.reason}") from exc
            except Exception as exc:
                raise MCPError(f"MCP HTTP '{self.server_id}' connection failed: {exc}") from exc

            # Handle JSON or SSE response body
            data = None
            if raw.lstrip().startswith("data:"):
                for line in raw.splitlines():
                    if line.startswith("data:"):
                        chunk = line[5:].strip()
                        if chunk:
                            try:
                                data = json.loads(chunk)
                            except json.JSONDecodeError:
                                continue
            else:
                data = json.loads(raw)

            if not isinstance(data, dict):
                raise MCPError(f"Invalid MCP HTTP response from '{self.server_id}'")
            if "error" in data and data["error"] is not None:
                raise MCPError(f"MCP HTTP '{self.server_id}' error: {data['error']}")
            return data.get("result")

    def connect(self) -> dict[str, Any]:
        res = self._request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "clientInfo": {"name": "ultron-mcp-client", "version": "1.0.0"},
            },
        )
        self.server_info = dict((res or {}).get("serverInfo") or {})
        self.capabilities = dict((res or {}).get("capabilities") or {})
        self.connected = True
        return res or {}

    def ping(self) -> bool:
        try:
            self._request("ping", {}, timeout_s=5.0)
            return True
        except Exception:
            return False

    def list_tools(self) -> list[dict[str, Any]]:
        res = self._request("tools/list", {})
        return list((res or {}).get("tools") or [])

    def call_tool(self, tool_name: str, arguments: Optional[dict[str, Any]] = None, timeout_s: Optional[float] = None) -> dict[str, Any]:
        res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout_s=timeout_s)
        return dict(res or {})

    def close(self) -> None:
        self.connected = False
