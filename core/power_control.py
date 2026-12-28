"""
core/power_control.py — Verified Windows System Power Operations (Shutdown, Restart, Sleep)
strictly gated behind ULTRON's Unified Voice + Manual Confirmation Manager (`core/confirm.py`).

CRITICAL SAFETY RULES:
  - NO automatic shutdown, restart, or sleep without explicit human confirmation.
  - Supports BOTH clicking Confirm on the HUD popup AND voice confirmation.
  - Uses full System32 paths (`shutdown.exe`) and checks real process return codes,
    fixing the previous bug where clicking Confirm could silently fail.
  - Clearly distinguishes Windows OS power operations from closing ULTRON ("Goodbye ULTRON").
"""
from __future__ import annotations

import ctypes
import os
import platform
import subprocess
import time
from typing import Any

from core import confirm

_OS = platform.system()
_WIN_HIDE: dict[str, Any] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if _OS == "Windows" else {}

# Optional test hook: when True, simulates OS power commands without shutting down the test host.
DRY_RUN_MODE: bool = False


def _shutdown_exe() -> str:
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    cand = os.path.join(sys_root, "System32", "shutdown.exe")
    return cand if os.path.isfile(cand) else "shutdown"


def execute_windows_shutdown(*, delay_s: int = 3, dry_run: bool = False) -> dict[str, Any]:
    """Execute actual Windows Shutdown AFTER explicit human confirmation."""
    delay = max(0, min(30, int(delay_s)))
    if dry_run or DRY_RUN_MODE:
        return {
            "ok": True,
            "verified": True,
            "dry_run": True,
            "operation": "power_shutdown",
            "command": f"shutdown.exe /s /t {delay}",
            "message": f"[DRY_RUN] Windows shutdown initiated (delay={delay}s).",
        }

    if _OS == "Windows":
        exe = _shutdown_exe()
        try:
            p = subprocess.run(
                [exe, "/s", "/t", str(delay), "/c", "ULTRON confirmed system shutdown"],
                capture_output=True, text=True, timeout=8, **_WIN_HIDE,
            )
            if p.returncode == 1190:
                # Another shutdown was already pending -> abort old timer and apply fresh one
                subprocess.run([exe, "/a"], capture_output=True, timeout=5, **_WIN_HIDE)
                time.sleep(0.15)
                p = subprocess.run(
                    [exe, "/s", "/t", str(delay), "/c", "ULTRON confirmed system shutdown"],
                    capture_output=True, text=True, timeout=8, **_WIN_HIDE,
                )
            if p.returncode == 0:
                return {
                    "ok": True,
                    "verified": True,
                    "operation": "power_shutdown",
                    "returncode": 0,
                    "message": f"Windows shutdown confirmed and initiated ({delay}s).",
                }
            # Retry once with /f if an open app blocked standard /s
            p2 = subprocess.run(
                [exe, "/s", "/f", "/t", str(delay)],
                capture_output=True, text=True, timeout=8, **_WIN_HIDE,
            )
            if p2.returncode == 0:
                return {
                    "ok": True,
                    "verified": True,
                    "operation": "power_shutdown",
                    "returncode": 0,
                    "message": f"Windows shutdown confirmed and initiated ({delay}s).",
                }
            err = (p2.stderr or p2.stdout or p.stderr or p.stdout or f"exit code {p2.returncode}").strip()
            return {"ok": False, "verified": False, "operation": "power_shutdown", "error": f"Windows shutdown failed: {err}"}
        except Exception as exc:
            return {"ok": False, "verified": False, "operation": "power_shutdown", "error": f"Windows shutdown failed: {exc}"}
    elif _OS == "Darwin":
        p = subprocess.run(["osascript", "-e", 'tell application "System Events" to shut down'], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "verified": p.returncode == 0, "operation": "power_shutdown", "message": "Shutdown initiated." if p.returncode == 0 else p.stderr}
    else:
        p = subprocess.run(["systemctl", "poweroff"], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "verified": p.returncode == 0, "operation": "power_shutdown", "message": "Shutdown initiated." if p.returncode == 0 else p.stderr}


def execute_windows_restart(*, delay_s: int = 3, dry_run: bool = False) -> dict[str, Any]:
    """Execute actual Windows Restart AFTER explicit human confirmation."""
    delay = max(0, min(30, int(delay_s)))
    if dry_run or DRY_RUN_MODE:
        return {
            "ok": True,
            "verified": True,
            "dry_run": True,
            "operation": "power_restart",
            "command": f"shutdown.exe /r /t {delay}",
            "message": f"[DRY_RUN] Windows restart initiated (delay={delay}s).",
        }

    if _OS == "Windows":
        exe = _shutdown_exe()
        try:
            p = subprocess.run(
                [exe, "/r", "/t", str(delay), "/c", "ULTRON confirmed system restart"],
                capture_output=True, text=True, timeout=8, **_WIN_HIDE,
            )
            if p.returncode == 1190:
                subprocess.run([exe, "/a"], capture_output=True, timeout=5, **_WIN_HIDE)
                time.sleep(0.15)
                p = subprocess.run(
                    [exe, "/r", "/t", str(delay), "/c", "ULTRON confirmed system restart"],
                    capture_output=True, text=True, timeout=8, **_WIN_HIDE,
                )
            if p.returncode == 0:
                return {
                    "ok": True,
                    "verified": True,
                    "operation": "power_restart",
                    "returncode": 0,
                    "message": f"Windows restart confirmed and initiated ({delay}s).",
                }
            p2 = subprocess.run(
                [exe, "/r", "/f", "/t", str(delay)],
                capture_output=True, text=True, timeout=8, **_WIN_HIDE,
            )
            if p2.returncode == 0:
                return {
                    "ok": True,
                    "verified": True,
                    "operation": "power_restart",
                    "returncode": 0,
                    "message": f"Windows restart confirmed and initiated ({delay}s).",
                }
            err = (p2.stderr or p2.stdout or p.stderr or p.stdout or f"exit code {p2.returncode}").strip()
            return {"ok": False, "verified": False, "operation": "power_restart", "error": f"Windows restart failed: {err}"}
        except Exception as exc:
            return {"ok": False, "verified": False, "operation": "power_restart", "error": f"Windows restart failed: {exc}"}
    elif _OS == "Darwin":
        p = subprocess.run(["osascript", "-e", 'tell application "System Events" to restart'], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "verified": p.returncode == 0, "operation": "power_restart", "message": "Restart initiated." if p.returncode == 0 else p.stderr}
    else:
        p = subprocess.run(["systemctl", "reboot"], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "verified": p.returncode == 0, "operation": "power_restart", "message": "Restart initiated." if p.returncode == 0 else p.stderr}


def execute_windows_sleep(*, dry_run: bool = False) -> dict[str, Any]:
    """Execute actual Windows Sleep (Suspend, NOT Hibernate) AFTER explicit human confirmation."""
    if dry_run or DRY_RUN_MODE:
        return {
            "ok": True,
            "verified": True,
            "dry_run": True,
            "operation": "power_sleep",
            "command": "SetSuspendState(0, 0, 0)",
            "message": "[DRY_RUN] Windows sleep mode initiated.",
        }

    if _OS == "Windows":
        try:
            # Official Win32 PowrProf SetSuspendState(bHibernate=False, bForce=False, bWakeupEventsDisabled=False)
            res = int(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))
            if res != 0:
                return {
                    "ok": True,
                    "verified": True,
                    "operation": "power_sleep",
                    "message": "Windows sleep mode executed.",
                }
            # Fallback via rundll32 if direct call returned 0
            p = subprocess.run(
                ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                capture_output=True, text=True, timeout=10, **_WIN_HIDE,
            )
            ok = (p.returncode == 0)
            return {
                "ok": ok,
                "verified": ok,
                "operation": "power_sleep",
                "message": "Windows sleep mode executed." if ok else f"Windows sleep failed: {(p.stderr or p.stdout or p.returncode)}",
            }
        except Exception as exc:
            return {"ok": False, "verified": False, "operation": "power_sleep", "error": f"Windows sleep failed: {exc}"}
    elif _OS == "Darwin":
        p = subprocess.run(["osascript", "-e", 'tell application "System Events" to sleep'], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "verified": p.returncode == 0, "operation": "power_sleep", "message": "Sleep initiated." if p.returncode == 0 else p.stderr}
    else:
        p = subprocess.run(["systemctl", "suspend"], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "verified": p.returncode == 0, "operation": "power_sleep", "message": "Sleep initiated." if p.returncode == 0 else p.stderr}


def _power_announce_before(action: str) -> str:
    try:
        from memory.config_manager import get_response_language
        lang = get_response_language() or "ta"
    except Exception:
        lang = "ta"
    if lang == "ta":
        return {
            "shutdown": "சரி நிதீஷ், கணினியை ஷட்டவுன் செய்கிறேன்.",
            "restart": "சரி நிதீஷ், கணினியை ரீஸ்டார்ட் செய்கிறேன்.",
            "sleep": "சரி நிதீஷ், கணினியை ஸ்லீப் மோடில் வைக்கிறேன்.",
        }.get(action, "")
    return {
        "shutdown": "Okay Nithish, shutting down the system now.",
        "restart": "Okay Nithish, restarting the system now.",
        "sleep": "Okay Nithish, putting the system to sleep now.",
    }.get(action, "")


def request_power_action(action: str, *, dry_run: bool = False) -> str:
    """Open the unified Voice + Manual confirmation popup for Shutdown, Restart, or Sleep.
    NEVER executes any power action before explicit human confirmation."""
    act = (action or "").strip().lower()
    if act in ("power_off", "poweroff", "shut_down"):
        act = "shutdown"
    elif act in ("reboot",):
        act = "restart"
    elif act in ("suspend", "sleep_computer", "put_to_sleep"):
        act = "sleep"

    specs = {
        "shutdown": (
            "power_shutdown",
            "Shut Down Windows",
            "Are you sure you want to shut down this computer? Unsaved work will be lost.",
            "▸  CONFIRM SHUTDOWN",
            lambda: execute_windows_shutdown(delay_s=3, dry_run=dry_run),
        ),
        "restart": (
            "power_restart",
            "Restart Windows",
            "Are you sure you want to restart this computer? Unsaved work will be lost.",
            "▸  CONFIRM RESTART",
            lambda: execute_windows_restart(delay_s=3, dry_run=dry_run),
        ),
        "sleep": (
            "power_sleep",
            "Put System to Sleep",
            "Are you sure you want to put this computer into Sleep mode?",
            "▸  CONFIRM SLEEP",
            lambda: execute_windows_sleep(dry_run=dry_run),
        ),
    }
    if act not in specs:
        return f"Unsupported power action: '{action}'. Use shutdown, restart, or sleep."

    cat, title, detail, btn_lbl, runner = specs[act]
    return confirm.request(
        key=act,
        category=cat,
        title=title,
        detail=detail,
        confirm_label=btn_lbl,
        cancel_label="CANCEL",
        announce_before_run=_power_announce_before(act),
        run=runner,
    )
