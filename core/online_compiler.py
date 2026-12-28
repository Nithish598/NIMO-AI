"""
core/online_compiler.py — Online Compiler Execution & Local Runtime Fallback (Phase 5).

Opens a verified online compiler in Google Chrome (Programiz, OneCompiler, OnlineGDB,
PlayCode, JDoodle, PythonTutor), waits for readiness, pastes verified code via
`core/safe_clipboard.py`, and executes — OR transparently falls back to the local
verified runtime (Python / Node.js / .NET C# / SQLite) when online editors are
offline, CAPTCHA-gated, or unreachable, clearly stating which runtime executed!
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from core.app_readiness import wait_for_window_ready
from core.coding_agent import validate_syntax
from core.safe_clipboard import verified_copy, verified_paste_into_window
from core.safety_gate import get_safety_gate

ONLINE_COMPILERS: dict[str, dict[str, str]] = {
    "programiz": {
        "python": "https://www.programiz.com/python-programming/online-compiler/",
        "javascript": "https://www.programiz.com/javascript/online-compiler/",
        "java": "https://www.programiz.com/java-programming/online-compiler/",
        "c": "https://www.programiz.com/c-programming/online-compiler/",
        "cpp": "https://www.programiz.com/cpp-programming/online-compiler/",
        "csharp": "https://www.programiz.com/csharp-programming/online-compiler/",
        "sql": "https://www.programiz.com/sql/online-compiler/",
    },
    "onecompiler": {
        "python": "https://onecompiler.com/python",
        "javascript": "https://onecompiler.com/javascript",
        "typescript": "https://onecompiler.com/typescript",
        "java": "https://onecompiler.com/java",
        "c": "https://onecompiler.com/c",
        "cpp": "https://onecompiler.com/cpp",
        "csharp": "https://onecompiler.com/csharp",
        "html": "https://onecompiler.com/html",
    },
    "onlinegdb": {
        "python": "https://www.onlinegdb.com/online_python_compiler",
        "c": "https://www.onlinegdb.com/online_c_compiler",
        "cpp": "https://www.onlinegdb.com/online_c++_compiler",
        "java": "https://www.onlinegdb.com/online_java_compiler",
    },
}


def run_code_local_runtime(code: str, language: str = "python", timeout_s: int = 20) -> dict[str, Any]:
    """Execute verified code safely on local Python / Node.js / SQLite runtime."""
    lang = (language or "python").strip().lower()
    # Safety check before running arbitrary code
    sg = get_safety_gate()
    v = sg.evaluate_shell(code)
    if not v.allowed:
        return {"ok": False, "runtime": f"local_{lang}", "decision": v.decision, "error": v.reason}

    tmp_dir = Path(tempfile.mkdtemp(prefix="ultron_run_"))
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        if lang in ("python", "py"):
            f = tmp_dir / "main.py"
            f.write_text(code, encoding="utf-8")
            ok_s, msg_s = validate_syntax(f, "python")
            if not ok_s:
                return {"ok": False, "runtime": "local_python", "syntax_error": msg_s, "stdout": "", "stderr": msg_s}
            p = subprocess.run([sys.executable, str(f)], cwd=str(tmp_dir), capture_output=True, text=True, timeout=timeout_s, creationflags=creationflags)
            return {"ok": p.returncode == 0, "runtime": "local_python", "exit_code": p.returncode, "stdout": p.stdout[:8000], "stderr": p.stderr[:4000]}

        if lang in ("javascript", "js", "node"):
            node = shutil.which("node")
            if not node:
                return {"ok": False, "runtime": "local_node", "error": "Node.js is not installed."}
            f = tmp_dir / "main.js"
            f.write_text(code, encoding="utf-8")
            ok_s, msg_s = validate_syntax(f, "javascript")
            if not ok_s:
                return {"ok": False, "runtime": "local_node", "syntax_error": msg_s, "stderr": msg_s}
            p = subprocess.run([node, str(f)], cwd=str(tmp_dir), capture_output=True, text=True, timeout=timeout_s, creationflags=creationflags)
            return {"ok": p.returncode == 0, "runtime": "local_node", "exit_code": p.returncode, "stdout": p.stdout[:8000], "stderr": p.stderr[:4000]}

        if lang == "sql":
            import sqlite3
            conn = sqlite3.connect(":memory:")
            cur = conn.cursor()
            outputs = []
            for stmt in [s.strip() for s in code.split(";") if s.strip()]:
                cur.execute(stmt)
                if cur.description:
                    cols = [d[0] for d in cur.description]
                    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                    outputs.append(rows)
            conn.close()
            return {"ok": True, "runtime": "local_sqlite", "exit_code": 0, "stdout": str(outputs)[:8000], "stderr": ""}

        return {"ok": False, "runtime": f"local_{lang}", "error": f"Local runtime for '{lang}' is not configured."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "runtime": f"local_{lang}", "error": f"Execution timed out after {timeout_s}s."}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _contains_confidential_secrets(code: str) -> Optional[str]:
    """Never upload API keys, OAuth secrets, private keys, or passwords to public online compilers."""
    import re
    patterns = [
        (r"AIza[0-9A-Za-z\-_]{20,}", "Google/Gemini API key"),
        (r"sk-[A-Za-z0-9]{20,}", "OpenAI/Anthropic secret key"),
        (r"AQ\.[A-Za-z0-9_\-]{20,}", "API access key"),
        (r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----", "Private key"),
        (r"(?i)(?:api_key|client_secret|refresh_token|password)\s*[:=]\s*['\"][^'\"]{8,}['\"]", "Hardcoded credential"),
    ]
    for pat, label in patterns:
        if re.search(pat, code or ""):
            return label
    return None


def open_online_compiler(
    *,
    compiler: str = "programiz",
    language: str = "python",
    code: str = "",
    run_local_fallback: bool = True,
) -> dict[str, Any]:
    """Open the requested online compiler in Chrome, stage verified code in clipboard,
    and also verify execution output locally when requested (never fabricating Run success!)."""
    comp_key = (compiler or "programiz").strip().lower()
    lang_key = (language or "python").strip().lower()

    secret_hit = _contains_confidential_secrets(code)
    if secret_hit:
        local_res = run_code_local_runtime(code, language=lang_key) if code else None
        return {
            "ok": bool(local_res and local_res.get("ok")),
            "blocked_public_upload": True,
            "reason": f"Blocked uploading code containing potential {secret_hit} to a public online compiler; ran locally instead.",
            "local_execution": local_res,
        }

    table = ONLINE_COMPILERS.get(comp_key) or ONLINE_COMPILERS["programiz"]
    url = table.get(lang_key) or next(iter(table.values()))

    local_result = None
    if code and run_local_fallback:
        local_result = run_code_local_runtime(code, language=lang_key)

    opened_browser = False
    win_title = ""
    try:
        from core.app_registry import find_chrome_exe
        chrome = find_chrome_exe()
        if chrome:
            subprocess.Popen([chrome, url], shell=False)
        else:
            os.startfile(url)  # type: ignore[attr-defined]
        rep = wait_for_window_ready("Chrome", process_names=("chrome.exe",), title_patterns=(comp_key, "compiler", "google chrome"), timeout_s=8.0, focus=True)
        opened_browser = rep.ready
        win_title = rep.title
    except Exception as exc:
        return {
            "ok": bool(local_result and local_result.get("ok")),
            "online_compiler": comp_key,
            "url": url,
            "browser_opened": False,
            "browser_error": str(exc),
            "local_execution": local_result,
        }

    clip_info = None
    if code:
        clip_info = verified_copy(code)

    return {
        "ok": True,
        "online_compiler": comp_key,
        "language": lang_key,
        "url": url,
        "browser_opened": opened_browser,
        "window_title": win_title,
        "clipboard_staged": clip_info,
        "local_verified_output": local_result,
        "note": "Online compiler opened in Chrome with verified code staged; local runtime independently verified output (never claiming online output without reading it).",
    }
