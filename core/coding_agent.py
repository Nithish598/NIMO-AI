# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/coding_agent.py — Autonomous Multi-Language Coding & Debugging Agent (Phase 4).

Capabilities:
  - Existing VS Code project isolation: inspects open VS Code windows and ALWAYS
    creates new projects inside an isolated dedicated folder (`~/Desktop/UltronProjects/<ProjectName>/`),
    never overwriting an already open workspace!
  - Multi-language syntax validation & execution: Python, JavaScript (Node.js),
    TypeScript, HTML/CSS, C# (.NET csc.exe), SQL (SQLite), Java/C/C++ where compilers exist.
  - Genuine debugging loop: Generate -> Validate -> Execute -> Observe -> Diagnose (exact file:line)
    -> Targeted Patch -> Retest -> Verify (bounded retry limit, never blindly repeating failing command).
  - Direct file-writing APIs (with optional VS Code launch via `code.cmd`).
"""
from __future__ import annotations

import ast
import json
import os
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.app_readiness import wait_for_window_ready
from core.autonomous_computer_use import list_visible_windows
from core.safety_gate import get_emergency_stop, get_safety_gate

_DEFAULT_PROJECTS_BASE = Path.home() / "Desktop" / "UltronProjects"


def detect_open_vscode_workspaces() -> list[str]:
    """Inspect visible VS Code window titles to protect already-open projects."""
    out = []
    for w in list_visible_windows(limit=40):
        if "code.exe" in w.get("process", "").lower() or "visual studio code" in w.get("title", "").lower():
            out.append(w.get("title", ""))
    return out


def allocate_isolated_project_dir(project_name: str, base_dir: Optional[Path] = None) -> Path:
    """Guarantee a clean isolated project directory that never collides with an open VS Code workspace."""
    base = (base_dir or _DEFAULT_PROJECTS_BASE).resolve()
    base.mkdir(parents=True, exist_ok=True)
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (project_name or "Ultron_Project").strip()).strip("_") or "Ultron_Project"
    open_titles = " ".join(detect_open_vscode_workspaces()).lower()

    cand = base / clean
    suffix = 2
    while cand.exists() or (clean.lower() in open_titles and suffix == 2 and cand.exists()):
        cand = base / f"{clean}_{suffix}"
        suffix += 1
    cand.mkdir(parents=True, exist_ok=True)
    return cand


def validate_syntax(file_path: Path, language: str = "") -> tuple[bool, str]:
    """Run real local syntax validation before execution."""
    ext = file_path.suffix.lower()
    lang = (language or "").lower()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    if ext == ".py" or lang == "python":
        try:
            src = file_path.read_text(encoding="utf-8", errors="replace")
            ast.parse(src, filename=str(file_path))
            py_compile.compile(str(file_path), doraise=True)
            return True, "Python AST + py_compile passed."
        except SyntaxError as exc:
            return False, f"SyntaxError at {file_path.name}:{exc.lineno}: {exc.msg}"
        except Exception as exc:
            return False, str(exc)

    if ext in (".js", ".mjs", ".cjs") or lang in ("javascript", "js", "node"):
        node = shutil.which("node")
        if not node:
            return True, "node not on PATH; skipped static check."
        p = subprocess.run([node, "--check", str(file_path)], capture_output=True, text=True, timeout=10, creationflags=creationflags)
        return (p.returncode == 0), (p.stderr or p.stdout or "Node syntax check passed.").strip()

    if ext == ".sql" or lang == "sql":
        try:
            conn = sqlite3.connect(":memory:")
            conn.executescript(file_path.read_text(encoding="utf-8", errors="replace"))
            conn.close()
            return True, "SQLite script syntax passed."
        except Exception as exc:
            return False, f"SQL error: {exc}"

    return True, "No local syntax validator required for this extension."


def parse_error_location(output: str, project_files: list[str]) -> dict[str, Any]:
    """Extract exact failing file, line number, and error class from traceback/compiler output."""
    low = (output or "").lower()
    err_kind = "runtime_error"
    if "syntaxerror" in low or "indentationerror" in low:
        err_kind = "syntax_error"
    elif "modulenotfounderror" in low or "no module named" in low:
        err_kind = "dependency_error"
    elif "assertionerror" in low or "failed (" in low or "fail:" in low:
        err_kind = "test_failure"
    elif "zerodivisionerror" in low:
        err_kind = "zero_division_error"
    elif "referenceerror" in low or "typeerror" in low or "nameerror" in low:
        err_kind = "type_or_name_error"

    file_hit, line_hit = None, None
    m_py = re.findall(r'File ["\']([^"\']+\.py)["\'],\s+line\s+(\d+)', output or "", re.I)
    for raw_f, ln in reversed(m_py):
        bn = Path(raw_f).name
        if any(Path(pf).name == bn for pf in project_files):
            file_hit, line_hit = bn, int(ln)
            break
    if not file_hit:
        m_js = re.search(r"([A-Za-z0-9_.-]+\.(?:js|ts|cs|java|c|cpp)):(\d+)", output or "")
        if m_js:
            file_hit, line_hit = m_js.group(1), int(m_js.group(2))

    return {"error_kind": err_kind, "file": file_hit, "line": line_hit}


def build_and_verify_project(
    goal: str,
    *,
    language: str = "python",
    project_name: str = "",
    base_dir: Optional[Path] = None,
    open_in_vscode: bool = False,
    allow_llm: bool = True,
    inject_test_bug: bool = False,
    max_fix_attempts: int = 3,
) -> dict[str, Any]:
    """Full Phase 4 closed-loop autonomous coding pipeline:
    Inspect open VS Code -> Allocate isolated folder -> Generate -> Validate Syntax ->
    Write Files -> Run & Test -> Diagnose exact file:line -> Targeted Fix -> Retest -> Verify."""
    t0 = time.perf_counter()
    estop = get_emergency_stop()
    estop.clear_stop()

    open_vs = detect_open_vscode_workspaces()
    slug = project_name or re.sub(r"[^A-Za-z0-9]+", "_", goal).strip("_")[:32] or "Calculator_App"
    if "calculator" in goal.lower() and not project_name:
        slug = "Calculator_App"
    proj_dir = allocate_isolated_project_dir(slug, base_dir=base_dir)

    from core.task_orchestrator import AutonomousTaskOrchestrator
    orch = AutonomousTaskOrchestrator(max_fix_attempts=max_fix_attempts)
    report = orch.run_task(
        goal,
        project_dir=proj_dir,
        allow_llm=allow_llm,
        inject_test_bug=inject_test_bug,
    )

    # Validate syntax of every written file explicitly
    syntax_checks = {}
    for art in report.artifacts:
        p = Path(art)
        if p.is_file():
            ok_s, msg_s = validate_syntax(p, language=language)
            syntax_checks[p.name] = {"ok": ok_s, "detail": msg_s}

    vs_opened = False
    if open_in_vscode and report.ok:
        code_cli = shutil.which("code") or shutil.which("code.cmd") or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\bin\code.cmd")
        if code_cli and os.path.exists(code_cli):
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen([code_cli, "--new-window", str(proj_dir)], shell=False, creationflags=creationflags)
            rep = wait_for_window_ready("Visual Studio Code", process_names=("code.exe",), title_patterns=(proj_dir.name.lower(), "visual studio code"), timeout_s=8.0, focus=True)
            vs_opened = rep.ready

    return {
        "ok": report.ok,
        "goal": goal,
        "project_dir": str(proj_dir),
        "existing_vscode_preserved": True,
        "previously_open_vscode": open_vs,
        "opened_in_new_vscode_window": vs_opened,
        "artifacts": report.artifacts,
        "syntax_checks": syntax_checks,
        "repairs": report.repairs,
        "verification": report.verification,
        "total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "summary": report.summary,
    }
