"""
core/multi_agent_orchestrator.py — ULTRON 15-Specialist Multi-Agent Central Orchestrator,
13-State Execution Machine & Strict Zero-False-Success Verification Engine (Phases 2, 18, 21, 22).

Unifies ALL 15 specialist agents behind ONE central orchestrator and ONE shared ExecutionState
protected by `acting_lock` and `EmergencyStopController` (no isolated agents competing for
mouse, keyboard, or screen).
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

from core.action_verification_engine import (
    ActionRecord,
    ActionVerificationEngine,
    VerificationStatus,
    get_action_verification_engine,
)
from core.input_control_agent import MouseKeyboardControlAgent, get_input_control_agent
from core.safety_gate import get_emergency_stop
from core.screen_intelligence_agent import ScreenIntelligenceAgent, get_screen_intelligence_agent


class TaskState(str, Enum):
    RECEIVED = "RECEIVED"
    UNDERSTANDING = "UNDERSTANDING"
    PLANNING = "PLANNING"
    WAITING_FOR_APPLICATION = "WAITING_FOR_APPLICATION"
    READY = "READY"
    EXECUTING = "EXECUTING"
    OBSERVING = "OBSERVING"
    VERIFYING = "VERIFYING"
    RECOVERING = "RECOVERING"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


def verify_tool_outcome(tool_name: str, raw_result: Any) -> tuple[bool, VerificationStatus, str]:
    """Strict Zero-False-Success tool outcome verifier delegated to ActionVerificationEngine."""
    rec = get_action_verification_engine().verify_tool_result(tool_name, raw_result)
    return rec.ok, rec.final_status, rec.reason


@dataclass
class AgentDescriptor:
    id: str
    title: str
    domain: str
    primary_mcp_server: str
    capabilities: list[str]


SPECIALIST_AGENTS: dict[str, AgentDescriptor] = {
    "central_orchestrator": AgentDescriptor("central_orchestrator", "Central Orchestrator Agent", "orchestration", "", ["plan", "route", "monitor", "recover", "verify"]),
    "task_understanding": AgentDescriptor("task_understanding", "Task Understanding & Reasoning Agent", "reasoning", "", ["intent", "context", "disambiguate", "decompose"]),
    "windows_control": AgentDescriptor("windows_control", "Windows Computer Control Agent", "windows_os", "ultron_windows_system", ["display_scale", "brightness", "settings", "registry", "file_manager", "store", "system_info"]),
    "mouse_keyboard": AgentDescriptor("mouse_keyboard", "Mouse & Keyboard Agent", "input", "ultron_desktop", ["click", "drag", "hover", "scroll", "type", "hotkey", "combobox", "slider"]),
    "screen_intelligence": AgentDescriptor("screen_intelligence", "Screen Intelligence Agent", "vision", "ultron_desktop", ["observe", "uia_tree", "winrt_ocr", "change_gate", "readiness"]),
    "application_control": AgentDescriptor("application_control", "Application Control Agent", "apps", "ultron_windows_system", ["discover_apps", "launch", "window_manage", "web_fallback"]),
    "coding_development": AgentDescriptor("coding_development", "Coding & Development Agent", "coding", "ultron_dev_apps", ["isolated_project", "write_code", "test", "debug", "online_compiler"]),
    "paint_drawing": AgentDescriptor("paint_drawing", "Paint & Drawing Agent", "drawing", "ultron_dev_apps", ["plan_art", "draw", "set_color", "fill_color", "select_tool", "erase", "save_as"]),
    "whatsapp_intelligence": AgentDescriptor("whatsapp_intelligence", "WhatsApp Agent", "messaging", "ultron_dev_apps", ["unread", "recent", "reader", "status", "calls", "send_confirmed"]),
    "gmail_email": AgentDescriptor("gmail_email", "Gmail & Email Intelligence Agent", "email", "ultron_comms_research", ["dashboard", "search", "read", "categorize", "subscriptions", "draft", "send_confirmed", "spam_trash_confirmed", "outlook"]),
    "youtube_control": AgentDescriptor("youtube_control", "YouTube Agent", "media", "ultron_dev_apps", ["search", "play_first", "playback", "speed", "seek", "captions", "comments"]),
    "browser_google": AgentDescriptor("browser_google", "Browser & Google Intelligence Agent", "browser", "ultron_comms_research", ["chrome_profiles", "tabs", "google_services", "seo_audit", "fresh_research"]),
    "vscode_devtools": AgentDescriptor("vscode_devtools", "VS Code & Developer Tools Agent", "devtools", "ultron_dev_apps", ["vscode_open", "extensions", "git", "shell", "search_code"]),
    "creative_video": AgentDescriptor("creative_video", "Video Editing & Creative Software Agent", "creative", "ultron_dev_apps", ["photoshop_com", "blender_3d", "premiere", "resolve", "capcut", "timeline"]),
    "mcp_management": AgentDescriptor("mcp_management", "MCP Management Agent", "mcp", "", ["discover_servers", "health", "schemas", "call_tool"]),
}


@dataclass
class ExecutionState:
    goal: str
    state: TaskState = TaskState.RECEIVED
    selected_agent: str = "central_orchestrator"
    intent_kind: str = "command"  # question | command | multi_step | dictation
    state_history: list[str] = field(default_factory=lambda: [TaskState.RECEIVED.value])
    steps_executed: list[dict[str, Any]] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    final_summary: str = ""
    error: str = ""

    def transition(self, new_state: TaskState) -> None:
        self.state = new_state
        self.state_history.append(new_state.value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.verification_status == VerificationStatus.COMPLETED_AND_VERIFIED,
            "verification_status": self.verification_status.value,
            "state": self.state.value,
            "state_history": self.state_history,
            "selected_agent": self.selected_agent,
            "selected_agent_title": SPECIALIST_AGENTS.get(self.selected_agent, SPECIALIST_AGENTS["central_orchestrator"]).title,
            "intent_kind": self.intent_kind,
            "goal": self.goal,
            "steps_executed": self.steps_executed,
            "timings_ms": self.timings_ms,
            "summary": self.final_summary,
            "error": self.error,
        }


class MultiAgentOrchestrator:
    """Central coordinator selecting the optimal specialist agent and executing verified steps."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_context: dict[str, Any] = {}
        self.screen: ScreenIntelligenceAgent = get_screen_intelligence_agent()
        self.input_agent: MouseKeyboardControlAgent = get_input_control_agent()
        self.verifier: ActionVerificationEngine = get_action_verification_engine()
        from core.chrome_browser_agent import get_chrome_browser_agent
        from core.file_explorer_agent import get_file_explorer_agent
        from core.window_manager_agent import get_window_manager_agent
        self.chrome_agent = get_chrome_browser_agent()
        self.explorer_agent = get_file_explorer_agent()
        self.window_mgr = get_window_manager_agent()

    def execute_verified_desktop_action(
        self,
        operation: str,
        *,
        target: str = "",
        control_type: str = "",
        text: str = "",
        app_or_window: str = "",
        expected_text_after: str = "",
        allow_self_uia: bool = False,
        parent_task_id: str = "",
    ) -> dict[str, Any]:
        """Priority 4 end-to-end foundational pipeline:
        SCREEN INTELLIGENCE -> MOUSE/KEYBOARD CONTROL -> SCREEN INTELLIGENCE -> ACTION VERIFICATION -> HONEST RESPONSE."""
        t0 = time.perf_counter()
        op = (operation or "").strip().lower()
        pre_snap = self.screen.capture(
            mode="app_window" if app_or_window else "active_window",
            app_or_title=app_or_window,
            include_uia=True,
            include_ocr=True,
            allow_self_uia=allow_self_uia,
        )

        rec: ActionRecord
        if op == "read_screen":
            read_res = self.screen.read_screen()
            rec = self.verifier.verify_tool_result("read_screen", read_res, parent_task_id=parent_task_id)
        elif op in ("click", "double_click", "right_click"):
            clicks = 2 if op == "double_click" else 1
            button = "right" if op == "right_click" else "left"
            if app_or_window and pre_snap.target_window:
                from core.app_readiness import focus_hwnd
                focus_hwnd(pre_snap.target_window.hwnd)
                time.sleep(0.15)
                pre_snap = self.screen.capture(
                    mode="app_window",
                    hwnd=pre_snap.target_window.hwnd,
                    include_uia=True,
                    include_ocr=True,
                    allow_self_uia=allow_self_uia,
                )
            match = self.screen.find_target(
                target,
                control_type=control_type,
                snapshot=pre_snap,
                allow_self_uia=allow_self_uia,
            )
            if not match.found or match.target is None:
                inp_res = {"ok": False, "error": match.reason}
            elif match.ambiguous:
                inp_res = {"ok": False, "error": match.clarification_prompt, "ambiguous": True}
            else:
                inp_res = self.input_agent.click_target(
                    match.target,
                    control_type=control_type,
                    button=button,
                    clicks=clicks,
                    verify_change=True,
                    allow_self_uia=allow_self_uia,
                )
            rec = self.verifier.verify_click(
                intended_target=target,
                intended_app=app_or_window or (pre_snap.target_window.process_name if pre_snap.target_window else ""),
                input_result=inp_res,
                before_snapshot=(inp_res.before_snapshot if hasattr(inp_res, "before_snapshot") else None) or pre_snap,
                after_snapshot=(inp_res.after_snapshot if hasattr(inp_res, "after_snapshot") else None),
                expected_text_after=expected_text_after,
                parent_task_id=parent_task_id,
            )
        elif op == "focus_and_type":
            inp_res = self.input_agent.focus_and_type(
                text,
                expected_app=app_or_window,
                field_query=target,
                verify_readback=True,
                allow_self_uia=allow_self_uia,
            )
            rec = self.verifier.verify_text_entry(
                text,
                observed_text=inp_res.observed_text or None,
                intended_app=app_or_window,
                input_result=inp_res,
                allow_self_uia=allow_self_uia,
                parent_task_id=parent_task_id,
            )
        else:
            rec = self.verifier.verify_tool_result(op, {"ok": False, "error": f"Unsupported desktop action '{op}'."}, parent_task_id=parent_task_id)

        out = rec.to_dict()
        out["voice_response"] = ActionVerificationEngine.format_honest_voice_report(rec)
        out["pipeline"] = [
            "central_orchestrator",
            "screen_intelligence",
            "mouse_keyboard" if op != "read_screen" else "read_only_capture",
            "screen_intelligence_post",
            "action_verification",
            "verified_user_response",
        ]
        out["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return out

    def list_agents(self) -> list[dict[str, Any]]:
        return [
            {
                "id": a.id,
                "title": a.title,
                "domain": a.domain,
                "primary_mcp_server": a.primary_mcp_server,
                "capabilities": a.capabilities,
            }
            for a in SPECIALIST_AGENTS.values()
        ]

    def understand_and_select_agent(self, goal: str) -> tuple[str, str, dict[str, Any]]:
        """Task Understanding & Reasoning Agent: classify intent kind & select specialist agent."""
        low = (goal or "").strip().lower()
        is_question = low.endswith("?") or low.startswith(("what ", "how ", "who ", "why ", "when ", "which ", "tell me", "list ", "show ", "check "))
        intent_kind = "question" if (is_question and not any(v in low for v in ("create", "draw", "set ", "change ", "move ", "delete ", "send ", "open ", "play ", "run "))) else "command"

        if any(k in low for k in ("mcp status", "mcp server", "mcp tool", "mcp health", "connected mcp")):
            return "mcp_management", intent_kind, {"tool": "mcp_control", "args": {"action": "diagnostics"}}

        if any(k in low for k in ("gmail", "spam email", "unread email", "subscription email", "trash email", "outlook", "inbox")):
            return "gmail_email", intent_kind, {}

        if "whatsapp" in low or any(k in low for k in ("unread message", "recent message", "missed call", "whatsapp status")):
            return "whatsapp_intelligence", intent_kind, {}

        if "paint" in low or any(k in low for k in ("draw ", "crocodile", "elephant", "fill color", "change color", "ரெட் கலர்", "வரைஞ்சு")):
            return "paint_drawing", intent_kind, {}

        if any(k in low for k in ("display scale", "brightness", "பிரைட்னஸ்", "registry", "hkcu", "hklm", "windows settings", "display settings", "microsoft store", "winget", "downloads", "file explorer")):
            return "windows_control", intent_kind, {}

        if "youtube" in low:
            return "youtube_control", intent_kind, {}

        if any(k in low for k in ("seo", "robots.txt", "sitemap", "keyword research", "google drive", "google docs", "google sheets", "google calendar", "chrome profile")):
            return "browser_google", intent_kind, {}

        if any(k in low for k in ("blender", "photoshop", "premiere", "after effects", "davinci", "capcut", "audacity", "3d model")):
            return "creative_video", intent_kind, {}

        if any(k in low for k in ("vs code", "vscode", "extension", "git status", "git diff", "git log")):
            return "vscode_devtools", intent_kind, {}

        if any(k in low for k in ("online compiler", "calculator app", "build a ", "create a python", "write code", "run code", "fix bugs", "html coding")):
            return "coding_development", intent_kind, {}

        if any(k in low for k in ("read screen", "what is on my screen", "ocr", "list controls", "observe screen")):
            return "screen_intelligence", intent_kind, {}

        if any(k in low for k in ("click ", "scroll ", "press ", "hotkey", "combobox", "dropdown", "slider")):
            return "mouse_keyboard", intent_kind, {}

        if any(k in low for k in ("open ", "launch ", "close ", "minimize ", "maximize ", "installed apps")):
            return "application_control", intent_kind, {}

        return "central_orchestrator", "multi_step", {}

    def execute_goal(self, goal: str, *, context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Run a goal through the 13-state machine with MCP priority, verification, and honest status."""
        t0 = time.perf_counter()
        st = ExecutionState(goal=(goal or "").strip())
        estop = get_emergency_stop()
        if estop.is_stopped():
            st.transition(TaskState.CANCELLED)
            st.verification_status = VerificationStatus.FAILED
            st.error = f"Halted by Emergency Stop: {estop.stop_reason}"
            return st.to_dict()

        # 1. UNDERSTANDING & AGENT SELECTION
        st.transition(TaskState.UNDERSTANDING)
        t_u = time.perf_counter()
        agent_id, intent_kind, hint = self.understand_and_select_agent(st.goal)
        st.selected_agent = agent_id
        st.intent_kind = intent_kind
        st.timings_ms["understanding_and_select_ms"] = round((time.perf_counter() - t_u) * 1000.0, 2)

        # 2. PLANNING (check deterministic router first -> then specialist MCP dispatch -> then TaskOrchestrator)
        st.transition(TaskState.PLANNING)
        from core.intelligent_router import route_intelligent_command
        from core.mcp_manager import get_mcp_manager

        routed = route_intelligent_command(st.goal)
        mgr = get_mcp_manager()

        st.transition(TaskState.READY)
        st.transition(TaskState.EXECUTING)
        t_exec = time.perf_counter()

        raw_res: Any = None
        executed_tool = ""
        executed_args: dict[str, Any] = {}

        try:
            if routed is not None and routed.tool == "mcp_control":
                from actions.mcp_bridge import mcp_control
                executed_tool = "mcp_control"
                executed_args = dict(routed.params)
                raw_res = mcp_control(executed_args)
            elif routed is not None and routed.tool.startswith("mcp_"):
                executed_tool = routed.tool[4:]
                executed_args = dict(routed.params)
                raw_res = mgr.call_tool(executed_tool, executed_args)
            elif agent_id == "coding_development":
                executed_tool = "coding_project_build"
                executed_args = {"goal": st.goal, "open_in_vscode": "vs code" in st.goal.lower() or "vscode" in st.goal.lower()}
                raw_res = mgr.call_tool(executed_tool, executed_args)
            elif agent_id == "screen_intelligence":
                executed_tool = "desktop_observe"
                executed_args = {"include_controls": True, "named_walk": True}
                raw_res = mgr.call_tool(executed_tool, executed_args)
            elif agent_id == "mcp_management":
                from actions.mcp_bridge import mcp_control
                executed_tool = "mcp_control"
                executed_args = {"action": "diagnostics"}
                raw_res = mcp_control(executed_args)
            else:
                # Delegate complex multi-step plans to closed-loop AutonomousTaskOrchestrator
                from core.task_orchestrator import get_task_orchestrator
                executed_tool = "task_orchestrator"
                executed_args = {"goal": st.goal}
                raw_res = get_task_orchestrator().run_task(st.goal)
        except Exception as exc:
            raw_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        st.timings_ms["execution_ms"] = round((time.perf_counter() - t_exec) * 1000.0, 2)

        # 3. OBSERVING & VERIFYING (Priority 3 & 4 Independent Verification Engine)
        st.transition(TaskState.OBSERVING)
        st.transition(TaskState.VERIFYING)
        t_v = time.perf_counter()
        action_rec = self.verifier.verify_tool_result(
            executed_tool or agent_id,
            raw_res,
            parent_task_id=f"goal_{int(t0 * 1000)}",
        )
        ok_v = action_rec.ok
        v_status = action_rec.final_status
        reason = action_rec.reason
        voice_summary = ActionVerificationEngine.format_honest_voice_report(action_rec)
        st.timings_ms["verification_ms"] = round((time.perf_counter() - t_v) * 1000.0, 2)
        st.timings_ms["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        st.steps_executed.append({
            "action_id": action_rec.action_id,
            "agent": agent_id,
            "tool": executed_tool,
            "args": executed_args,
            "ok": ok_v,
            "verification_status": v_status.value,
            "voice_response": voice_summary,
            "result": raw_res if isinstance(raw_res, (dict, str)) else str(raw_res)[:1200],
        })
        st.verification_status = v_status

        if v_status == VerificationStatus.WAITING_FOR_CONFIRMATION:
            st.transition(TaskState.WAITING_FOR_CONFIRMATION)
            st.final_summary = voice_summary
        elif v_status == VerificationStatus.CANCELLED:
            st.transition(TaskState.CANCELLED)
            st.error = reason
            st.final_summary = voice_summary
        elif ok_v:
            st.transition(TaskState.COMPLETED)
            st.final_summary = voice_summary
        else:
            st.transition(TaskState.FAILED)
            st.error = reason
            st.final_summary = voice_summary

        with self._lock:
            self._last_context = {"goal": st.goal, "agent": agent_id, "status": v_status.value}
        return st.to_dict()


_orchestrator: Optional[MultiAgentOrchestrator] = None


def get_multi_agent_orchestrator() -> MultiAgentOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = MultiAgentOrchestrator()
    return _orchestrator
