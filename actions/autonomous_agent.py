"""
actions/autonomous_agent.py — ULTRON Auto-Discovered Autonomous Task Orchestrator Tool.

Allows Gemini Live or text chat to delegate complex multi-step engineering,
research, and Windows desktop workflows to `core/task_orchestrator.py` with
closed-loop verification, MCP tool discovery, self-healing bug repair, and
SafetyGate + EmergencyStop enforcement.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.task_orchestrator import get_task_orchestrator


def autonomous_task(parameters: dict, player=None, speak=None, response=None, session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action") or "run").strip().lower()
    from core.multi_agent_orchestrator import get_multi_agent_orchestrator
    mao = get_multi_agent_orchestrator()

    if action == "list_agents":
        return json.dumps({"ok": True, "agents": mao.list_agents()}, ensure_ascii=False)

    goal = str(params.get("goal") or params.get("task") or "").strip()
    if not goal:
        return json.dumps({"ok": False, "verification_status": "FAILED", "error": "Provide a clear multi-step 'goal' for ULTRON's autonomous orchestrator."})

    proj_dir_raw = str(params.get("project_dir") or "").strip()
    if proj_dir_raw:
        orch = get_task_orchestrator()
        report = orch.run_task(goal, project_dir=Path(proj_dir_raw))
        return json.dumps(report.to_dict(), ensure_ascii=False)[:16000]

    report = mao.execute_goal(goal)
    return json.dumps(report, ensure_ascii=False)[:16000]


TOOL = {
    "name": "autonomous_task",
    "description": (
        "Central 15-specialist Multi-Agent Orchestrator & closed-loop autonomous execution engine: "
        "understands complex multi-step requests, selects the right specialist agent (Windows, Mouse/Keyboard, "
        "Screen Intelligence, Apps, Coding, Paint, WhatsApp, Gmail/Outlook, YouTube, Browser/Google/SEO, VS Code, "
        "Creative/Blender, MCP), runs with 13-state tracking, verifies real outcomes, and reports honest status."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "Optional: 'run' (default) or 'list_agents'.",
            },
            "goal": {
                "type": "STRING",
                "description": (
                    "Full multi-step task description, e.g. 'Create a Python calculator application, run it, "
                    "test it and fix the bugs' or 'Draw a green crocodile in Paint and save as crocodile.png'."
                ),
            },
            "project_dir": {
                "type": "STRING",
                "description": "Optional target directory path for created project or plan files.",
            },
        },
        "required": ["goal"],
    },
    "handler": autonomous_task,
}
