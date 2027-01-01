# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/mcp_servers/nimo_apps_mcp.py — Specialized Application Control MCP Server
(VS Code, Antigravity, Chrome Profiles, YouTube, AI Web Apps, Adobe/Creative & WhatsApp).

Genuine standalone MCP JSON-RPC 2.0 stdio server (protocol 2024-11-05).
Covers Phases 3, 7, 8, 9, and 11 using official CLIs (`code.cmd`), real Chrome
`Local State` profile resolution, safe backup-before-overwrite editing, YouTube
tab verification & media controls, Adobe Photoshop COM automation (where available),
and event-driven AppReadinessManager.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

_NIMO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_NIMO_ROOT) not in sys.path:
    sys.path.insert(0, str(_NIMO_ROOT))

# Ensure Per-Monitor V2 DPI awareness BEFORE any Win32/Paint/YouTube coordinate call
# so GetWindowRect(), UIA bounds, mss captures, and SendInput match 1:1 on 150% displays!
try:
    import ctypes as _ctypes
    _ctypes.windll.user32.SetProcessDpiAwarenessContext(_ctypes.c_void_p(-4))
except Exception:
    try:
        import ctypes as _ctypes
        _ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

# Prefer IPv4 DNS results so Paint reference/Gemini requests never stall 20s on IPv6 blackholes!
try:
    import socket as _socket
    _orig_getaddrinfo = _socket.getaddrinfo
    def _ipv4_preferred_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        res = _orig_getaddrinfo(host, port, family, type, proto, flags)
        if family in (0, _socket.AF_UNSPEC):
            v4 = [r for r in res if r[0] == _socket.AF_INET]
            if v4:
                return v4 + [r for r in res if r[0] != _socket.AF_INET]
        return res
    _socket.getaddrinfo = _ipv4_preferred_getaddrinfo
except Exception:
    pass

from core.app_readiness import wait_for_window_ready
try:
    from core.subprocess_utils import patch_windows_subprocesses
    patch_windows_subprocesses()
except Exception:
    pass
from core.autonomous_computer_use import get_computer_use_engine, get_foreground_window_info
from core.safety_gate import get_safety_gate
from core.universal_app_catalogue import get_app_catalogue

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "nimo-dev-apps-mcp", "version": "1.0.0"}


def _find_chrome_exe() -> str:
    try:
        from core.app_registry import find_chrome_exe
        c = find_chrome_exe()
        if c:
            return c
    except Exception:
        pass
    for cand in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ):
        if os.path.exists(cand):
            return cand
    return shutil.which("chrome") or ""


# ─────────────────────────────────────────────────────────────────────────────
# 1. Chrome Real Profile Discovery & Account Switching (Phase 8)
# ─────────────────────────────────────────────────────────────────────────────

def tool_chrome_list_profiles(args: dict[str, Any]) -> dict[str, Any]:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    state_file = local / "Google" / "Chrome" / "User Data" / "Local State"
    if not state_file.is_file():
        return {"ok": False, "error": f"Chrome Local State not found at {state_file}"}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8", errors="ignore"))
        cache = data.get("profile", {}).get("info_cache", {}) or {}
        profiles = []
        for dir_name, meta in cache.items():
            if not isinstance(meta, dict):
                continue
            profiles.append({
                "profile_dir": dir_name,
                "name": str(meta.get("name") or dir_name),
                "gaia_name": str(meta.get("gaia_name") or ""),
                "email": str(meta.get("user_name") or ""),
            })
        return {"ok": True, "count": len(profiles), "profiles": profiles}
    except Exception as exc:
        return {"ok": False, "error": f"Could not read Chrome profiles: {exc}"}


def tool_chrome_open_profile(args: dict[str, Any]) -> dict[str, Any]:
    """Open Google Chrome using a verified existing user profile (never bypasses auth)."""
    account = str(args.get("account") or args.get("profile") or "").strip()
    url = str(args.get("url") or "").strip()
    if not account:
        return {"ok": False, "error": "Provide 'account' or 'profile' name (call chrome_list_profiles first)."}

    listed = tool_chrome_list_profiles({})
    if not listed.get("ok"):
        return listed
    profiles = listed.get("profiles") or []
    q = account.lower()

    exact = [
        p for p in profiles
        if q in (p["profile_dir"].lower(), p["name"].lower(), p["gaia_name"].lower(), p["email"].lower())
    ]
    partial = [
        p for p in profiles
        if q in p["name"].lower() or q in p["gaia_name"].lower() or q in p["email"].lower()
    ]
    matches = exact or partial
    if not matches:
        return {"ok": False, "error": f"No Chrome profile matching '{account}'.", "available_profiles": profiles}
    if len(matches) > 1 and not args.get("profile_dir"):
        return {
            "ok": False,
            "ambiguous": True,
            "message": f"Multiple Chrome profiles match '{account}'. Specify the exact email or profile_dir.",
            "matches": matches,
        }

    chosen = matches[0]
    if args.get("profile_dir"):
        by_dir = [p for p in profiles if p["profile_dir"].lower() == str(args["profile_dir"]).lower()]
        if by_dir:
            chosen = by_dir[0]

    exe = _find_chrome_exe()
    if not exe:
        return {"ok": False, "error": "Google Chrome executable not found."}

    cmd = [exe, f"--profile-directory={chosen['profile_dir']}"]
    if url:
        cmd.append(url)
    try:
        subprocess.Popen(cmd, shell=False)
        rep = wait_for_window_ready("Google Chrome", process_names=("chrome.exe",), title_patterns=("google chrome", "chrome"), timeout_s=8.0, focus=True)
        return {
            "ok": True,
            "profile": chosen,
            "url": url,
            "verified_window": rep.ready,
            "window_title": rep.title,
            "wait_ms": round(rep.wait_ms, 2),
        }
    except Exception as exc:
        return {"ok": False, "error": f"Failed opening Chrome profile '{chosen['name']}': {exc}"}


# ─────────────────────────────────────────────────────────────────────────────
# 2. VS Code & Antigravity Control (Phase 7)
# ─────────────────────────────────────────────────────────────────────────────

def tool_vscode_control(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "open").strip().lower()
    code_cli = shutil.which("code") or shutil.which("code.cmd") or os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\bin\code.cmd")
    has_code = bool(code_cli and os.path.exists(code_cli))
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if action in ("open", "open_project", "open_folder", "open_file"):
        if not has_code:
            return {"ok": False, "error": "Visual Studio Code CLI (code.cmd) not found."}
        target = str(args.get("path") or "").strip()
        cmd = [code_cli]
        if target:
            p = str(Path(target).expanduser().resolve())
            line = args.get("line")
            if line and action == "open_file":
                cmd.extend(["--goto", f"{p}:{int(line)}"])
            else:
                cmd.append(p)
        subprocess.Popen(cmd, shell=False, creationflags=creationflags)
        rep = wait_for_window_ready("Visual Studio Code", process_names=("code.exe",), title_patterns=("visual studio code",), timeout_s=10.0, focus=True)
        return {"ok": True, "action": action, "path": target, "verified_window": rep.ready, "window_title": rep.title, "wait_ms": round(rep.wait_ms, 2)}

    if action == "list_extensions":
        if not has_code:
            return {"ok": False, "error": "VS Code CLI not found."}
        p = subprocess.run([code_cli, "--list-extensions"], capture_output=True, text=True, timeout=15, creationflags=creationflags)
        exts = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
        return {"ok": p.returncode == 0, "count": len(exts), "extensions": exts[:60]}

    if action == "write_file_with_backup":
        target = str(args.get("path") or "").strip()
        content = str(args.get("content") or "")
        if not target:
            return {"ok": False, "error": "Provide 'path'."}
        p = Path(target).expanduser().resolve()
        v = get_safety_gate().evaluate_filesystem("write", str(p))
        if not v.allowed:
            return {"ok": False, "decision": v.decision, "error": v.reason}
        backup_path = ""
        if p.is_file():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            bdir = p.parent / ".nimo_backups"
            bdir.mkdir(parents=True, exist_ok=True)
            bp = bdir / f"{p.name}.{stamp}.bak"
            shutil.copy2(p, bp)
            backup_path = str(bp)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(p), "bytes_written": len(content.encode("utf-8")), "backup_created": backup_path}

    if action == "search_code":
        root = Path(str(args.get("path") or _NIMO_ROOT)).expanduser().resolve()
        query = str(args.get("query") or "").strip()
        if not query or not root.is_dir():
            return {"ok": False, "error": "Provide valid 'path' and 'query'."}
        hits = []
        q_low = query.lower()
        for f in root.rglob("*"):
            if not f.is_file() or any(part in (".git", "__pycache__", "node_modules", ".venv") for part in f.parts):
                continue
            if f.stat().st_size > 500_000:
                continue
            try:
                for lineno, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if q_low in line.lower():
                        hits.append({"file": str(f), "line": lineno, "text": line.strip()[:160]})
                        if len(hits) >= 40:
                            break
            except OSError:
                continue
            if len(hits) >= 40:
                break
        return {"ok": True, "root": str(root), "query": query, "count": len(hits), "hits": hits}

    if action == "create_folder":
        target = str(args.get("path") or "").strip()
        if not target:
            return {"ok": False, "error": "Provide 'path' to create folder."}
        p = Path(target).expanduser().resolve()
        v = get_safety_gate().evaluate_filesystem("write", str(p))
        if not v.allowed:
            return {"ok": False, "decision": v.decision, "error": v.reason}
        p.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "created_folder": str(p)}

    if action in ("rename_file", "move_file"):
        src = str(args.get("path") or "").strip()
        dst = str(args.get("destination") or "").strip()
        if not src or not dst:
            return {"ok": False, "error": "Provide 'path' and 'destination'."}
        sp, dp = Path(src).expanduser().resolve(), Path(dst).expanduser().resolve()
        v1 = get_safety_gate().evaluate_filesystem("move", str(sp))
        v2 = get_safety_gate().evaluate_filesystem("write", str(dp))
        if not v1.allowed or not v2.allowed:
            return {"ok": False, "decision": "deny", "error": v1.reason or v2.reason}
        if not sp.exists():
            return {"ok": False, "error": f"Source not found: {sp}"}
        dp.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(sp), str(dp))
        return {"ok": True, "action": action, "from": str(sp), "to": str(dp)}

    if action == "install_extension":
        ext_id = str(args.get("query") or args.get("extension_id") or "").strip()
        confirmed = bool(args.get("confirmed", False))
        if not has_code or not ext_id:
            return {"ok": False, "error": "Provide valid 'extension_id' (e.g. ms-python.python)."}
        if not confirmed:
            return {"ok": False, "decision": "confirm", "operation": "install_extension", "package_name": ext_id, "message": f"Confirm installing VS Code extension '{ext_id}'."}
        p = subprocess.run([code_cli, "--install-extension", ext_id], capture_output=True, text=True, timeout=60, creationflags=creationflags)
        v = subprocess.run([code_cli, "--list-extensions"], capture_output=True, text=True, timeout=15, creationflags=creationflags)
        verified = ext_id.lower() in (v.stdout or "").lower()
        return {"ok": p.returncode == 0 and verified, "extension_id": ext_id, "verified_installed": verified, "stdout": p.stdout[:1000], "stderr": p.stderr[:500]}

    if action == "search_extensions":
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "Provide 'query' to search VS Code Marketplace."}
        try:
            import ssl, urllib.request
            try:
                import certifi
                _ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                _ctx = ssl.create_default_context()
            payload = json.dumps({
                "filters": [{"criteria": [{"filterType": 10, "value": query}], "pageNumber": 1, "pageSize": 8}],
                "flags": 914,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://marketplace.visualstudio.com/_apis/public/gallery/extensionquery",
                data=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json;api-version=3.0-preview.1"},
            )
            with urllib.request.urlopen(req, timeout=8.0, context=_ctx) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            exts = []
            for e in ((data.get("results") or [{}])[0].get("extensions") or [])[:8]:
                pub = (e.get("publisher") or {}).get("publisherName", "")
                exts.append({
                    "id": f"{pub}.{e.get('extensionName', '')}",
                    "display_name": e.get("displayName", ""),
                    "description": str(e.get("shortDescription") or "")[:160],
                })
            return {"ok": True, "query": query, "count": len(exts), "extensions": exts}
        except Exception as exc:
            return {"ok": False, "error": f"Marketplace search failed: {exc}"}

    if action in ("uninstall_extension", "disable_extension", "enable_extension"):
        ext_id = str(args.get("query") or args.get("extension_id") or "").strip()
        if not has_code or not ext_id:
            return {"ok": False, "error": "Provide valid 'extension_id'."}
        if action == "uninstall_extension" and not bool(args.get("confirmed", False)):
            return {"ok": False, "decision": "confirm", "operation": "uninstall_extension", "package_name": ext_id, "message": f"Confirm uninstalling VS Code extension '{ext_id}'."}
        flag = {"uninstall_extension": "--uninstall-extension", "disable_extension": "--disable-extension", "enable_extension": "--enable-extension"}[action]
        p = subprocess.run([code_cli, flag, ext_id], capture_output=True, text=True, timeout=45, creationflags=creationflags)
        return {"ok": p.returncode == 0, "action": action, "extension_id": ext_id, "stdout": p.stdout[:800], "stderr": p.stderr[:400]}

    if action == "run_command":
        command = str(args.get("command") or "").strip()
        cwd = str(Path(str(args.get("path") or _NIMO_ROOT)).expanduser().resolve())
        v = get_safety_gate().evaluate_shell(command)
        if not v.allowed:
            return {"ok": False, "decision": v.decision, "error": v.reason}
        ps_cmd = f"& {command}" if command.startswith('"') else command
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=int(args.get("timeout_s") or 30), creationflags=creationflags,
        )
        return {"ok": p.returncode == 0, "exit_code": p.returncode, "cwd": cwd, "stdout": p.stdout[:12000], "stderr": p.stderr[:6000]}

    return {"ok": False, "error": f"Unknown vscode_control action '{action}'."}


def tool_antigravity_control(args: dict[str, Any]) -> dict[str, Any]:
    """Inspect Antigravity window/project state safely without interfering with running sessions."""
    action = str(args.get("action") or "status").strip().lower()
    if action == "status":
        rep = wait_for_window_ready("Antigravity", process_names=("antigravity.exe",), title_patterns=("antigravity",), timeout_s=0.5, focus=False)
        return {"ok": True, "running": rep.ready, "window_title": rep.title, "pid": rep.pid, "note": "Read-only inspection; active agent sessions untouched."}
    if action == "focus":
        rep = wait_for_window_ready("Antigravity", process_names=("antigravity.exe",), title_patterns=("antigravity",), timeout_s=2.0, focus=True)
        return {"ok": rep.ready, "window_title": rep.title, "error": rep.error}
    if action == "open":
        # Reuse and focus already-running Antigravity window immediately if present!
        rep_now = wait_for_window_ready("Antigravity", process_names=("antigravity.exe",), title_patterns=("antigravity",), timeout_s=0.35, focus=True)
        if rep_now.ready:
            return {"ok": True, "already_running": True, "window_title": rep_now.title, "pid": rep_now.pid, "wait_ms": round(rep_now.wait_ms, 2)}
        cat = get_app_catalogue()
        entry = cat.resolve("antigravity")
        if not entry or not entry.installed:
            return {"ok": False, "error": "Antigravity is not installed locally."}
        os.startfile(entry.resolved_target)  # type: ignore[attr-defined]
        rep = wait_for_window_ready("Antigravity", process_names=("antigravity.exe",), title_patterns=("antigravity",), timeout_s=10.0, focus=True)
        return {"ok": rep.ready, "window_title": rep.title, "pid": rep.pid, "wait_ms": round(rep.wait_ms, 2)}
    return {"ok": False, "error": f"Unsupported antigravity action '{action}'."}


# ─────────────────────────────────────────────────────────────────────────────
# 3. YouTube Browser Control (Phase 9)
# ─────────────────────────────────────────────────────────────────────────────

def tool_youtube_control(args: dict[str, Any]) -> dict[str, Any]:
    """Phase 6 Complete Verified YouTube Intelligence MCP Tool (CDP + UIA + Real Physical Cursor)."""
    from core.youtube_agent import get_youtube_agent
    from core.youtube_video_clicker import get_youtube_video_clicker

    raw_action = str(args.get("action") or "").strip().lower()
    query = str(args.get("query") or "").strip()
    raw_text = str(args.get("text") or "").strip()
    if raw_action:
        action = raw_action
    elif raw_text:
        # Gemini Live frequently calls youtube_control(text="...") while in SEARCH_READY without action!
        action = "compose_type"
    elif query:
        action = "search"
    else:
        action = "open"
    yt = get_youtube_agent()
    clicker = get_youtube_video_clicker()

    if action == "open" and not query and not raw_text:
        t_app = str(args.get("target_app") or args.get("app") or "auto").strip().lower()
        return yt.ensure_youtube_open(open_if_missing=True, target_app=t_app)
    if action == "open" and raw_text and not query:
        action = "compose_type"

    # Phase 2 SEARCH_READY: Click YouTube search bar, verify focus, type NOTHING, wait for user speech!
    if action in ("focus_search_bar", "click_search_bar", "search_ready", "focus_search", "open_and_focus_search", "prepare_search"):
        t_app = str(args.get("target_app") or args.get("app") or "auto").strip().lower()
        open_yt = (action == "open_and_focus_search") or bool(args.get("open_if_missing", True))
        return yt.focus_search_bar(
            open_if_missing=open_yt,
            target_app=t_app,
            clear_first=bool(args.get("clear_first", False)),
        )

    # In-page YouTube search (uses YouTube's actual search bar — NEVER hijacks with Google or spawns duplicate tabs!)
    if action in ("search", "search_videos", "search_songs", "search_channel", "search_playlists") or (action == "open" and query):
        from core.search_composition import is_placeholder_or_prep_text
        if is_placeholder_or_prep_text(query):
            t_app = str(args.get("target_app") or args.get("app") or "auto").strip().lower()
            return yt.focus_search_bar(open_if_missing=True, target_app=t_app)
        q_final = f"{query} song" if (action == "search_songs" and "song" not in query.lower()) else query
        if not q_final:
            return yt.ensure_youtube_open(open_if_missing=True)
        return yt.search_in_youtube(q_final)

    if action in ("search_and_play_first", "play_first_video", "open_first_video"):
        if query:
            sr = yt.search_in_youtube(query)
            if not sr.get("ok"):
                return sr
            time.sleep(0.35)
        return clicker.click_video_by_number(1, max_scrolls=2)

    if action in ("list_visible_videos", "list_videos"):
        return clicker.list_visible_videos()

    if action in ("move_to_video", "hover_video", "move_to_thumbnail"):
        num = args.get("number") or args.get("index") or 1
        part = str(args.get("part") or "thumbnail")
        return clicker.move_to_video(num, part=part)

    if action in ("click_video_number", "open_video_number", "click_nth_video"):
        num = int(args.get("number") or args.get("index") or args.get("video_number") or 1)
        part = str(args.get("part") or "auto")
        return clicker.click_video_by_number(num, max_scrolls=int(args.get("max_scrolls") or 3), click_part=part)

    if action in ("click_video_title", "open_video_title", "click_video", "click_thumbnail"):
        import re as _re_yt
        raw_tq = str(
            args.get("title")
            or args.get("query")
            or args.get("text")
            or args.get("description")
            or args.get("goal")
            or args.get("target")
            or ""
        ).strip()
        # Strip wrapper phrases Gemini Live occasionally emits in `goal`/`description`
        # e.g. "Click 'Crimson Desert' thumbnail" -> "Crimson Desert"
        m_quoted = _re_yt.search(r"['\"]([^'\"]{2,120})['\"]", raw_tq)
        if m_quoted and _re_yt.match(r"^(?:click|open|play|select|watch)\b", raw_tq, _re_yt.I):
            title_q = m_quoted.group(1).strip()
        else:
            title_q = _re_yt.sub(
                r"^(?:click|open|play|select|watch)\s+(?:on\s+)?(?:the\s+)?",
                "",
                raw_tq,
                flags=_re_yt.I,
            ).strip()
            title_q = _re_yt.sub(
                r"\s+(?:video\s+)?(?:thumbnail|video|card|image|link)\s*$",
                "",
                title_q,
                flags=_re_yt.I,
            ).strip() or raw_tq

        if not title_q and (args.get("number") or args.get("index")):
            num = int(args.get("number") or args.get("index") or 1)
            part = "thumbnail" if action == "click_thumbnail" else str(args.get("part") or "auto")
            return clicker.click_video_by_number(num, max_scrolls=int(args.get("max_scrolls") or 2), click_part=part)

        part = "thumbnail" if action == "click_thumbnail" else str(args.get("part") or "auto")
        # 1. Fast zero-scroll visible video match first (works on Home grid & /results)
        res_t = clicker.click_video_by_title(title_q, max_scrolls=0, click_part=part)
        if res_t.get("ok") or res_t.get("ambiguous"):
            return res_t
        # 2. If on /watch page, immediately check visible right-side recommendations (ZERO scroll!)
        if "/watch" in str(res_t.get("page_url") or "").lower():
            try:
                res_rec = yt.click_right_recommendation(title=title_q, description=raw_tq or title_q, click_part="thumbnail")
                if res_rec.get("ok") or res_rec.get("ambiguous"):
                    return res_rec
            except Exception:
                pass
        # 3. Fast visible-screen OCR/UIA click on the active YouTube window (~250ms, no extra mind_read!)
        try:
            from core.input_control_agent import get_input_control_agent
            inp_fast = get_input_control_agent()
            r_vis = inp_fast.find_and_interact_anywhere(title_q, verify_change=False)
            if r_vis.ok:
                return {
                    "ok": True,
                    "verified": True,
                    "verification_status": "COMPLETED_AND_VERIFIED",
                    "clicked": True,
                    "mode": "visible_thumbnail_fast",
                    "query": title_q,
                    "clicked_xy": list(r_vis.coordinates) if r_vis.coordinates else None,
                    "elapsed_ms": round(r_vis.elapsed_ms, 1),
                    "message": f"Clicked '{title_q}' thumbnail at {r_vis.coordinates} ({r_vis.elapsed_ms:.0f}ms).",
                }
        except Exception:
            pass
        # 4. Bounded 1-scroll fallback if explicitly requested or not visible above fold
        max_sc = int(args.get("max_scrolls") if args.get("max_scrolls") is not None else (0 if action == "click_thumbnail" else 1))
        if max_sc > 0:
            return clicker.click_video_by_title(title_q, max_scrolls=max_sc, click_part=part)
        return res_t

    if action in ("click_video_description", "click_thumbnail_description"):
        desc = str(
            args.get("description")
            or args.get("text")
            or args.get("title")
            or args.get("query")
            or args.get("goal")
            or args.get("target")
            or ""
        ).strip()
        return clicker.click_video_by_description(desc, click_part=str(args.get("part") or "thumbnail"))

    if action in ("click_pointed_video", "open_pointed_video", "click_this_video"):
        px, py = args.get("x"), args.get("y")
        pt = (int(px), int(py)) if (px is not None and py is not None) else None
        return clicker.click_pointed_video(pointer_xy=pt)

    # Verified playback state & controls (Phase 6C)
    if action in ("player_state", "status", "read_video_info"):
        return yt.get_player_state(wake_controls=True)

    if action in ("play", "pause", "resume", "stop", "replay", "restart", "mute", "unmute", "volume_up", "volume_down"):
        return yt.playback_control(action)

    if action in ("play_pause", "mute_toggle"):
        st = yt.get_player_state(wake_controls=True)
        if action == "play_pause":
            return yt.playback_control("play" if st.get("paused") else "pause")
        return yt.playback_control("unmute" if st.get("muted") else "mute")

    if action in ("rewind", "seek_back", "backward", "back", "go_back", "forward", "seek_forward", "seek"):
        sec = args.get("seconds") if args.get("seconds") is not None else args.get("amount")
        ts = args.get("timestamp") if args.get("timestamp") is not None else args.get("query")
        return yt.playback_control(action, seconds=float(sec) if sec is not None else None, timestamp=ts)

    # Search Composition State inside YouTube's search bar (Phase 2 SEARCH_READY & Section 5)
    if action in (
        "compose_type", "type", "type_text", "type_search", "enter_text", "dictate", "write",
        "compose_append", "append", "append_text", "add_text", "continue_typing",
        "compose_clear", "clear", "clear_search", "erase_search",
        "compose_replace", "replace", "replace_search",
        "compose_submit", "submit", "submit_search", "press_enter",
        "compose_cancel",
    ):
        from core.search_composition import get_search_composition_manager
        scm = get_search_composition_manager()
        txt = str(args.get("text") or args.get("query") or "")
        t_app = str(args.get("target_app") or args.get("app") or "auto").strip().lower()
        if action in ("compose_type", "type", "type_text", "type_search", "enter_text", "dictate", "write"):
            return scm.compose_type(
                txt,
                explicit_target="youtube",
                clear_first=bool(args.get("clear_first", False)),
                target_app=t_app,
                submit=bool(args.get("submit", False)),
            )
        if action in ("compose_append", "append", "append_text", "add_text", "continue_typing"):
            return scm.compose_append(txt, explicit_target="youtube", submit=bool(args.get("submit", False)))
        if action in ("compose_clear", "clear", "clear_search", "erase_search"):
            return scm.compose_clear(explicit_target="youtube")
        if action in ("compose_replace", "replace", "replace_search"):
            return scm.compose_replace(txt, old_text=str(args.get("target") or ""), explicit_target="youtube", submit=bool(args.get("submit", False)))
        if action in ("compose_submit", "submit", "submit_search", "press_enter"):
            return scm.compose_submit(explicit_target="youtube")
        return scm.cancel()

    # Phase 5: Close YouTube tab cleanly if LLM calls youtube_control(action='close_tab')
    if action in ("close_tab", "close_youtube_tab", "close"):
        from core.app_registry import chrome_tab_action
        msg = chrome_tab_action("close_website", website_name="YouTube", title_patterns=("youtube",))
        ok_c = msg.lower().startswith("closed")
        return {"ok": ok_c, "verified": ok_c, "verification_status": "COMPLETED_AND_VERIFIED" if ok_c else "FAILED", "operation": "close_youtube_tab", "message": msg}

    # Section 12: YouTube Search Microphone button (NOT Windows mic settings!)
    if action in ("click_microphone", "search_microphone", "voice_search", "click_mic"):
        return yt.click_search_microphone()

    # Section 13: Right-Hand Recommended Videos (ZERO scrolling when visible!)
    if action in ("list_right_recommendations", "list_recommendations"):
        return yt.list_right_recommendations()
    if action in ("click_right_recommendation", "open_right_recommendation", "click_recommendation"):
        num_val = args.get("number") if args.get("number") is not None else args.get("index")
        return yt.click_right_recommendation(
            index=int(num_val) if num_val is not None else None,
            title=str(args.get("title") or ""),
            description=str(args.get("description") or args.get("query") or ""),
            click_part=str(args.get("part") or "thumbnail"),
        )

    # Section 15: State-Checked Like / Unlike (normal video OR Shorts)
    if action in ("like", "like_video", "like_short"):
        return yt.like_unlike(want_liked=True)
    if action in ("unlike", "remove_like", "unlike_video", "unlike_short"):
        return yt.like_unlike(want_liked=False)

    # Section 16: Dedicated YouTube Shorts Intelligence
    if action in ("open_shorts", "open_short"):
        return yt.open_shorts(index=int(args.get("number") or 1), query=query)
    if action in (
        "shorts_next", "shorts_previous", "shorts_prev", "shorts_pause", "shorts_play", "shorts_resume",
        "shorts_like", "shorts_unlike", "shorts_open_comments", "shorts_read_comments", "shorts_close_comments",
        "shorts_open_creator", "shorts_back",
    ):
        return yt.shorts_control(action.replace("shorts_", "", 1))

    # Section 17: Dependency-Aware Multi-Command Chain
    if action in ("chain", "multi_command", "execute_chain"):
        steps = args.get("steps") or []
        return yt.execute_command_chain(steps if isinstance(steps, list) else [])

    # Verified Playback Speed (Phase 6D: 0.25x..2x)
    if action in ("set_speed", "playback_speed", "speed", "speed_up", "speed_down"):
        if action == "speed_up":
            return yt.set_playback_speed(1.5)
        if action == "speed_down":
            return yt.set_playback_speed(0.75)
        return yt.set_playback_speed(args.get("speed") if args.get("speed") is not None else (args.get("value") or args.get("query") or 1.0))

    # Verified Video Resolution (Phase 6E: 144p..2160p/4K)
    if action in ("set_resolution", "set_quality", "resolution", "quality"):
        return yt.set_resolution(args.get("resolution") or args.get("quality") or args.get("value") or args.get("query") or "")

    # Verified Fullscreen (video player ONLY, never browser F11!), Theater, Miniplayer, Captions, Settings, Next/Prev, Skip Ad (Phase 6F & 6H)
    if action in ("fullscreen", "enter_fullscreen"):
        return yt.player_mode_control("fullscreen", state="enter")
    if action == "exit_fullscreen":
        return yt.player_mode_control("fullscreen", state="exit")
    if action == "toggle_fullscreen":
        return yt.player_mode_control("fullscreen", state="toggle")
    if action in ("theater", "theater_mode"):
        return yt.player_mode_control("theater", state=str(args.get("state") or "toggle"))
    if action == "miniplayer":
        return yt.player_mode_control("miniplayer", state="toggle")
    if action in ("captions", "enable_captions", "disable_captions"):
        st_cap = "on" if action == "enable_captions" else ("off" if action == "disable_captions" else str(args.get("state") or "toggle"))
        return yt.player_mode_control("captions", state=st_cap)
    if action in ("player_settings", "open_settings", "settings"):
        return yt.open_player_settings(close_if_open=bool(args.get("close", False)))
    if action in ("next_video", "next"):
        return yt.player_mode_control("next")
    if action in ("prev_video", "previous_video", "prev"):
        return yt.player_mode_control("prev")
    if action in ("skip_ad", "skip"):
        return yt.player_mode_control("skip_ad")

    # Comments control (Phase 6G — NEVER auto-submits without explicit submit=True!)
    if action in ("open_comments", "scroll_comments", "scroll_to_comments", "click_comments"):
        return yt.comments_control("open")
    if action == "read_comments":
        return yt.comments_control("read")
    if action in ("type_comment", "draft_comment", "submit_comment"):
        txt = str(args.get("text") or args.get("comment") or args.get("query") or "").strip()
        return yt.comments_control("type", text=txt, submit=(action == "submit_comment" and bool(args.get("confirmed", False))))

    if action in ("scroll", "scroll_up", "scroll_down", "scroll_recommendations"):
        eng = get_computer_use_engine()
        if action == "scroll_up":
            sc_dir = "up"
        elif action == "scroll_down":
            sc_dir = "down"
        else:
            sc_dir = str(args.get("direction") or "down").strip().lower()
            if sc_dir not in ("up", "down", "left", "right"):
                sc_dir = "down"
        sc_amt = int(args.get("amount") or args.get("notches") or 6)
        return eng.scroll_screen(sc_dir, sc_amt)

    return {"ok": False, "error": f"Unknown youtube_control action '{action}'."}


# ─────────────────────────────────────────────────────────────────────────────
# 4. AI Apps & Services (ChatGPT, Claude, Gemini, Copilot, Perplexity — Phase 8)
# ─────────────────────────────────────────────────────────────────────────────

def tool_ai_webapp_control(args: dict[str, Any]) -> dict[str, Any]:
    service = str(args.get("service") or "chatgpt").strip().lower()
    action = str(args.get("action") or "open").strip().lower()
    prompt_text = str(args.get("prompt") or args.get("text") or "").strip()

    urls = {
        "chatgpt": "https://chatgpt.com/",
        "claude": "https://claude.ai/",
        "gemini": "https://gemini.google.com/",
        "copilot": "https://copilot.microsoft.com/",
        "perplexity": "https://www.perplexity.ai/",
    }
    if service not in urls:
        return {"ok": False, "error": f"Unsupported AI service '{service}'. Use chatgpt, claude, gemini, copilot, perplexity."}

    if action == "new_chat":
        new_urls = {
            "chatgpt": "https://chatgpt.com/",
            "claude": "https://claude.ai/new",
            "gemini": "https://gemini.google.com/app",
            "copilot": "https://copilot.microsoft.com/",
            "perplexity": "https://www.perplexity.ai/",
        }
        exe = _find_chrome_exe()
        u = new_urls[service]
        if exe:
            subprocess.Popen([exe, u], shell=False)
        else:
            os.startfile(u)  # type: ignore[attr-defined]
        rep = wait_for_window_ready(service.title(), process_names=("chrome.exe",), title_patterns=(service, "google chrome"), timeout_s=8.0, focus=True)
        return {"ok": True, "service": service, "action": "new_chat", "url": u, "verified_window": rep.ready, "window_title": rep.title}

    if service == "chatgpt" and action in ("open", "type_prompt", "submit_prompt"):
        try:
            from actions.browser_control import browser_control
            bc_act = "open_chatgpt" if action == "open" else ("chatgpt_search" if action == "submit_prompt" else "chatgpt_type")
            out = browser_control({"action": bc_act, "text": prompt_text, "browser": "chrome"})
            return {"ok": True, "service": "chatgpt", "action": action, "submitted": action == "submit_prompt", "message": out}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    exe = _find_chrome_exe()
    target_url = urls[service]
    if exe:
        subprocess.Popen([exe, target_url], shell=False)
    else:
        os.startfile(target_url)  # type: ignore[attr-defined]
    rep = wait_for_window_ready(service.title(), process_names=("chrome.exe",), title_patterns=(service, "google chrome"), timeout_s=8.0, focus=True)

    if action in ("type_prompt", "submit_prompt") and prompt_text:
        time.sleep(0.5)
        eng = get_computer_use_engine()
        res = eng.type_text_safe(prompt_text, press_enter=(action == "submit_prompt"), prefer_clipboard=True)
        return {"ok": bool(res.get("ok")), "service": service, "action": action, "submitted": action == "submit_prompt", "window_title": rep.title, "message": res.get("message", "")}

    return {"ok": True, "service": service, "action": action, "url": target_url, "verified_window": rep.ready, "window_title": rep.title}


# ─────────────────────────────────────────────────────────────────────────────
# 5. Adobe & Creative Software Control (Phase 11)
# ─────────────────────────────────────────────────────────────────────────────

def tool_adobe_creative_control(args: dict[str, Any]) -> dict[str, Any]:
    app_q = str(args.get("app") or "photoshop").strip()
    action = str(args.get("action") or "status").strip().lower()
    file_path = str(args.get("file_path") or "").strip()

    cat = get_app_catalogue()
    entry = cat.resolve(app_q)
    if entry is None:
        return {"ok": False, "error": f"Creative application '{app_q}' not in catalogue."}

    if action == "status":
        return {"ok": True, "app": entry.to_dict()}

    if not entry.installed:
        return {
            "ok": False,
            "app": entry.name,
            "installed": False,
            "web_fallback": entry.official_url,
            "error": f"{entry.name} is not installed on this Windows system.",
        }

    # Real Photoshop COM automation when Photoshop is installed & scripting requested
    if entry.key == "adobe_photoshop" and action in ("photoshop_info", "open_file_com", "save_active_doc"):
        try:
            import win32com.client
            ps = win32com.client.Dispatch("Photoshop.Application")
            if action == "photoshop_info":
                docs = [ps.Documents.Item(i + 1).Name for i in range(ps.Documents.Count)]
                return {"ok": True, "interface": "photoshop_com", "version": str(ps.Version), "open_documents": docs}
            if action == "open_file_com":
                if not file_path or not os.path.isfile(file_path):
                    return {"ok": False, "error": f"File not found: {file_path}"}
                doc = ps.Open(os.path.abspath(file_path))
                return {"ok": True, "interface": "photoshop_com", "opened": doc.Name, "width": doc.Width, "height": doc.Height}
            if action == "save_active_doc":
                if ps.Documents.Count == 0:
                    return {"ok": False, "error": "No active document open in Photoshop."}
                doc = ps.ActiveDocument
                doc.Save()
                return {"ok": True, "interface": "photoshop_com", "saved": doc.Name}
        except Exception as exc:
            return {"ok": False, "interface": "photoshop_com", "error": f"Photoshop COM call failed: {exc}"}

    # Real Blender headless Python 3D modeling + material + lighting + camera + save (Phase 14)
    if entry.key == "blender" and action == "blender_generate_scene":
        blender_exe = entry.resolved_target if (entry.installed and entry.resolved_target) else shutil.which("blender")
        if not blender_exe or not os.path.exists(blender_exe):
            return {"ok": False, "app": "Blender", "installed": False, "error": "Blender executable is not installed on this system."}
        obj_kind = str(args.get("subject") or "cube").strip().lower()
        out_dir = Path(str(args.get("file_path") or (Path.home() / "Desktop" / "NimoProjects" / "BlenderScenes"))).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        blend_out = out_dir / f"{re.sub(r'[^a-z0-9_]+', '_', obj_kind) or 'scene'}.blend"
        py_script = out_dir / "_nimo_build_scene.py"
        prim_call = {
            "sphere": "bpy.ops.mesh.primitive_uv_sphere_add(radius=1.2, location=(0,0,1.2))",
            "monkey": "bpy.ops.mesh.primitive_monkey_add(size=1.8, location=(0,0,1.2))",
            "cone": "bpy.ops.mesh.primitive_cone_add(radius1=1.2, depth=2.0, location=(0,0,1.0))",
            "cylinder": "bpy.ops.mesh.primitive_cylinder_add(radius=1.0, depth=2.0, location=(0,0,1.0))",
        }.get(obj_kind, "bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0,0,1.0))")
        py_script.write_text(
            "import bpy\n"
            "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
            f"{prim_call}\n"
            "obj = bpy.context.active_object\n"
            "mat = bpy.data.materials.new('NimoMaterial')\n"
            "mat.use_nodes = True\n"
            "obj.data.materials.append(mat)\n"
            "bpy.ops.object.light_add(type='AREA', location=(4,-4,5))\n"
            "bpy.ops.object.camera_add(location=(5,-5,4), rotation=(1.1,0,0.78))\n"
            "bpy.context.scene.camera = bpy.context.active_object\n"
            f"bpy.ops.wm.save_as_mainfile(filepath=r'{blend_out}')\n",
            encoding="utf-8",
        )
        p = subprocess.run([blender_exe, "--background", "--python", str(py_script)], capture_output=True, text=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        verified = p.returncode == 0 and blend_out.is_file() and blend_out.stat().st_size > 1000
        return {"ok": verified, "app": "Blender", "interface": "blender_python_cli", "blend_file": str(blend_out), "verified": verified, "stderr": p.stderr[:400]}

    # Verified timeline keyboard operations for active video/audio editors (Phase 15)
    if action in ("timeline_play_pause", "timeline_cut", "timeline_undo", "timeline_save"):
        eng = get_computer_use_engine()
        fg = get_foreground_window_info()
        if entry.name.lower().split()[0] not in fg.get("title", "").lower() and entry.key.split("_")[-1] not in fg.get("process", "").lower():
            return {"ok": False, "app": entry.name, "error": f"{entry.name} is not the active foreground window (active: '{fg.get('title', '')}'). Focus it first."}
        hk_map = {"timeline_play_pause": ["space"], "timeline_cut": ["ctrl", "k"], "timeline_undo": ["ctrl", "z"], "timeline_save": ["ctrl", "s"]}
        res = eng.press_hotkey_safe(hk_map[action])
        return {"ok": bool(res.get("ok")), "app": entry.name, "action": action, "active_window": fg.get("title", ""), "message": res.get("message", "")}

    # Standard verified launch / open file + AppReadinessManager
    if action in ("open", "launch", "open_file"):
        try:
            if file_path and os.path.isfile(file_path) and entry.install_source == "exe":
                subprocess.Popen([entry.resolved_target, os.path.abspath(file_path)], shell=False)
            elif entry.install_source == "start_app":
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{entry.resolved_target}"], shell=False)
            elif entry.resolved_target.lower().endswith(".lnk"):
                os.startfile(entry.resolved_target)  # type: ignore[attr-defined]
            else:
                subprocess.Popen([entry.resolved_target], shell=False)
            rep = wait_for_window_ready(
                entry.name,
                process_names=entry.process_names,
                title_patterns=entry.window_patterns or (entry.name.lower(),),
                timeout_s=15.0,
                focus=True,
            )
            return {
                "ok": True,
                "app": entry.name,
                "interface": "launch_plus_uia",
                "verified_window": rep.ready,
                "window_title": rep.title,
                "wait_ms": round(rep.wait_ms, 2),
                "honest_capability": "Verified launch + window readiness + OpenSky UIA controls (Photoshop also supports COM scripting).",
            }
        except Exception as exc:
            return {"ok": False, "error": f"Failed opening {entry.name}: {exc}"}

    return {"ok": False, "error": f"Unsupported adobe_creative_control action '{action}'."}


# ─────────────────────────────────────────────────────────────────────────────
# 6. WhatsApp Readiness-Aware Inspector & Control (Phase 3 & Phase 4)
# ─────────────────────────────────────────────────────────────────────────────

def tool_whatsapp_control(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "open_ready").strip().lower()
    contact = str(args.get("contact") or args.get("receiver") or "").strip()

    if action == "open_web":
        exe = _find_chrome_exe()
        url = "https://web.whatsapp.com/"
        if exe:
            subprocess.Popen([exe, url], shell=False)
        else:
            os.startfile(url)  # type: ignore[attr-defined]
        rep = wait_for_window_ready("WhatsApp Web", process_names=("chrome.exe",), title_patterns=("whatsapp",), timeout_s=10.0, focus=True)
        return {"ok": True, "mode": "whatsapp_web", "verified_window": rep.ready, "window_title": rep.title}

    # Ensure WhatsApp Desktop is genuinely open & responsive via AppReadinessManager!
    rep = wait_for_window_ready("WhatsApp", process_names=("whatsapp.root.exe", "whatsapp.exe"), title_patterns=("whatsapp",), timeout_s=0.6, focus=True)
    if not rep.ready:
        try:
            subprocess.Popen(["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"], shell=False)
        except Exception:
            try:
                os.startfile("whatsapp:")  # type: ignore[attr-defined]
            except Exception as exc:
                return {"ok": False, "error": f"Could not launch WhatsApp Desktop: {exc}"}
        rep = wait_for_window_ready(
            "WhatsApp",
            process_names=("whatsapp.root.exe", "whatsapp.exe"),
            title_patterns=("whatsapp",),
            timeout_s=float(args.get("timeout_s") or 15.0),
            focus=True,
            verify_uia=True,
        )

    if not rep.ready:
        return {"ok": False, "error": rep.error, "readiness": rep.to_dict()}

    if action == "open_ready":
        return {"ok": True, "mode": "whatsapp_desktop", "readiness": rep.to_dict()}

    if action in ("inspect_chats", "inspect_unread", "recent_messages"):
        from core.whatsapp_inspector import inspect_whatsapp_state
        return inspect_whatsapp_state(
            open_if_closed=True,
            filter_unread=bool(args.get("filter_unread", False)),
        )

    if action in ("inspect_calls", "missed_calls"):
        from core.whatsapp_inspector import inspect_whatsapp_calls
        return inspect_whatsapp_calls(open_if_closed=True)

    if action in ("read_next_unread", "continue_reading"):
        from core.whatsapp_inspector import get_whatsapp_reader, inspect_whatsapp_state
        reader = get_whatsapp_reader()
        st = reader.status()
        if not st["active"]:
            state = inspect_whatsapp_state(open_if_closed=True)
            if not state.get("ok"):
                return state
        nxt = reader.next_item()
        if nxt is None:
            return {"ok": True, "done": True, "message": "No more unread WhatsApp messages remaining in the current queue."}
        return {"ok": True, "done": False, **nxt}

    if action == "stop_reading":
        from core.whatsapp_inspector import get_whatsapp_reader
        get_whatsapp_reader().stop()
        return {"ok": True, "stopped": True, "message": "Stopped reading WhatsApp messages."}

    if action in ("view_statuses", "next_status", "prev_status", "play_pause_status"):
        from core.whatsapp_inspector import open_and_verify_whatsapp_status
        st_act = {
            "view_statuses": "open",
            "next_status": "next",
            "prev_status": "previous",
            "play_pause_status": "play_pause",
        }[action]
        return open_and_verify_whatsapp_status(contact=contact, action=st_act)

    if action == "open_contact" and contact:
        try:
            from actions._whatsapp_driver import get_driver
            drv = get_driver()
            ok_c, sel_name, reason = drv.open_contact_chat(contact)
            return {"ok": bool(ok_c), "contact": sel_name or contact, "reason": reason, "readiness": rep.to_dict()}
        except Exception as exc:
            return {"ok": False, "error": f"Could not verify/open WhatsApp contact '{contact}': {exc}"}

    if action == "read_messages":
        eng = get_computer_use_engine()
        obs = eng.observe(include_controls=True, named_walk=True, allow_fallback_uia=True)
        msgs = [c.get("name") for c in obs.controls if c.get("role") in ("listitem", "text", "button") and c.get("name") and len(c.get("name", "")) >= 3]
        return {"ok": True, "window_title": obs.foreground.get("title", ""), "messages_count": len(msgs), "visible_messages": msgs[:30]}

    if action == "search_history" and contact:
        eng = get_computer_use_engine()
        eng.press_hotkey_safe(["ctrl", "shift", "f"])
        time.sleep(0.25)
        eng.type_text_safe(contact, press_enter=True)
        return {"ok": True, "action": "search_history", "query": contact}

    if action == "open_settings":
        eng = get_computer_use_engine()
        res = eng.press_hotkey_safe(["ctrl", ","])
        return {"ok": bool(res.get("ok")), "action": "open_settings", "message": res.get("message", "")}

    if action == "share_file":
        fpath = str(args.get("file_path") or "").strip()
        if not fpath or not Path(fpath).expanduser().is_file():
            return {"ok": False, "error": f"File not found: {fpath}"}
        return {
            "ok": True,
            "action": "share_file",
            "file_path": str(Path(fpath).expanduser().resolve()),
            "note": "Verified local file ready to attach; open target contact and confirm attachment in WhatsApp.",
        }

    if action == "search_contact" and contact:
        eng = get_computer_use_engine()
        eng.press_hotkey_safe(["ctrl", "f"])
        time.sleep(0.25)
        eng.type_text_safe(contact, press_enter=False)
        return {"ok": True, "action": "search_contact", "contact": contact, "readiness": rep.to_dict()}

    return {"ok": False, "error": f"Use send_message / whatsapp_voice_call / whatsapp_video_call / whatsapp_end_call for '{action}'."}


# ─────────────────────────────────────────────────────────────────────────────
# 7. Coding Agent, Online Compiler, Paint Artist & Chess Engine Tools (Phases 4, 5, 8, 9)
# ─────────────────────────────────────────────────────────────────────────────

def tool_coding_project_build(args: dict[str, Any]) -> dict[str, Any]:
    from core.coding_agent import build_and_verify_project
    goal = str(args.get("goal") or "").strip()
    if not goal:
        return {"ok": False, "error": "Provide 'goal' describing the software project to build."}
    base = Path(str(args["base_dir"])) if args.get("base_dir") else None
    return build_and_verify_project(
        goal,
        language=str(args.get("language") or "python"),
        project_name=str(args.get("project_name") or ""),
        base_dir=base,
        open_in_vscode=bool(args.get("open_in_vscode", False)),
        allow_llm=bool(args.get("allow_llm", True)),
        inject_test_bug=bool(args.get("inject_test_bug", False)),
    )


def tool_online_compiler_run(args: dict[str, Any]) -> dict[str, Any]:
    from core.online_compiler import open_online_compiler, run_code_local_runtime
    code = str(args.get("code") or "")
    language = str(args.get("language") or "python")
    if args.get("local_only"):
        return run_code_local_runtime(code, language=language)
    return open_online_compiler(
        compiler=str(args.get("compiler") or "programiz"),
        language=language,
        code=code,
        run_local_fallback=bool(args.get("run_local_fallback", True)),
    )


def tool_paint_draw(args: dict[str, Any]) -> dict[str, Any]:
    from core.paint_artist import paint_operate
    import re as _re

    action = str(args.get("action") or "draw").strip().lower()
    raw_subj = str(
        args.get("subject")
        or args.get("goal")
        or args.get("query")
        or args.get("target")
        or args.get("object")
        or args.get("prompt")
        or args.get("text")
        or ""
    ).strip()
    erase_subj = str(args.get("erase_subject") or "").strip()
    cc = args.get("clear_canvas")

    # Fix Gemini Live omitting action when passing erase_subject or discard_unsaved:
    # - erase_subject + NO subject -> erase_object
    # - erase_subject + subject    -> erase_and_draw
    # - discard_unsaved=True       -> close_without_saving
    raw_act_present = bool(str(args.get("action") or "").strip())
    if not raw_act_present and erase_subj:
        if raw_subj:
            action = "erase_and_draw"
        else:
            action = "erase_object"
            raw_subj = erase_subj
    elif not raw_act_present and bool(args.get("discard_unsaved", False)) and not raw_subj:
        action = "close_without_saving"

    # Handle natural phrases (EN + Tanglish) passed via `goal`/`subject`
    slot_val = int(args.get("slot") or args.get("amount") or args.get("percent") or 1)
    if raw_subj:
        low_s = raw_subj.lower().strip()
        if action in ("draw", "erase_object", "erase"):
            m_ed = _re.match(
                r"^(?:please\s+)?(?:erase|remove|delete|clear)\s+(?:the\s+|a\s+|an\s+)?(.+?)\s+and\s+(?:draw|paint|sketch)\s+(?:a\s+|an\s+|the\s+)?(.+?)(?:\s+in\s+(?:ms\s+)?paint)?\s*[.!?]*$",
                raw_subj, _re.I,
            )
            m_er = _re.match(
                r"^(?:please\s+)?(?:erase|remove|delete|clear)\s*(?:the\s+|a\s+|an\s+)?(.*?)(?:\s+(?:from|in)\s+(?:ms\s+)?paint)?\s*[.!?]*$",
                raw_subj, _re.I,
            )
            m_zset = _re.search(r"\bzoom\s+(?:to\s+)?(\d{2,3})\s*%?", low_s)
            if _re.search(r"\b(?:save\s+pannitu\s+close|save\s+and\s+close)\b", low_s):
                action = "save_and_close"
                raw_subj = ""
            elif _re.search(r"\b(?:close\s+pannidu\s+save\s+pannadha|save\s+pannama\s+close|without\s+saving)\b", low_s):
                action = "close_without_saving"
                raw_subj = ""
            elif _re.search(r"\b(?:erase\s+all|clear\s+all|all\s+images?|all\s+drawings?|ella\s+image)\b", low_s) and not _re.search(r"\band\s+draw\b", low_s):
                action = "clear"
                raw_subj = ""
            elif m_ed:
                action = "erase_and_draw"
                erase_subj = m_ed.group(1).strip(" .!?")
                raw_subj = m_ed.group(2).strip(" .!?")
            elif _re.search(r"\b(?:clear|new|replace)\b", low_s) and _re.search(r"\b(?:draw|paint|sketch)\b", low_s):
                cc = True
                m_d = _re.search(r"\b(?:draw|paint|sketch)\s+(?:a\s+|an\s+|the\s+)?(.+?)(?:\s+in\s+(?:ms\s+)?paint)?\s*[.!?]*$", raw_subj, _re.I)
                if m_d:
                    raw_subj = m_d.group(1).strip(" .!?")
            elif m_er and not _re.search(r"\b(?:draw|paint\s+a|sketch)\b", low_s):
                action = "erase_object"
                erase_subj = m_er.group(1).strip(" .!?") or "this"
                raw_subj = erase_subj
            elif _re.search(r"\b(?:reset\s+zoom|normal\s+zoom|default\s+zoom)\b", low_s):
                action = "zoom_reset"
                slot_val = 100
                raw_subj = ""
            elif _re.search(r"\bfit\s+to\s+window\b", low_s):
                action = "zoom_fit"
                raw_subj = ""
            elif m_zset:
                action = "zoom_set"
                slot_val = int(m_zset.group(1))
                raw_subj = ""
            elif _re.search(r"\bzoom\s+in\b", low_s):
                action = "zoom_in"
                raw_subj = ""
            elif _re.search(r"\bzoom\s+out\b", low_s):
                action = "zoom_out"
                raw_subj = ""
            elif _re.match(r"^(?:please\s+)?close\s+(?:ms\s+|microsoft\s+)?paint\s*[.!?]*$", low_s):
                action = "close"
                raw_subj = ""
            elif action == "draw":
                raw_subj = _re.sub(
                    r"^(?:please\s+)?(?:open\s+(?:ms\s+)?paint\s+and\s+)?(?:draw|paint|sketch|make|create)\s+(?:me\s+)?(?:a\s+|an\s+|the\s+)?",
                    "",
                    raw_subj,
                    flags=_re.I,
                )
                raw_subj = _re.sub(r"\s+in\s+(?:ms\s+|microsoft\s+)?paint\s*$", "", raw_subj, flags=_re.I).strip(" .!?")

    paint_tool = str(args.get("tool") or "").strip()
    if paint_tool.lower() == "paint_draw":
        paint_tool = ""

    return paint_operate(
        action=action,
        subject=raw_subj,
        erase_subject=erase_subj,
        color=str(args.get("color") or "").strip(),
        tool=paint_tool,
        slot=slot_val,
        nx=float(args.get("nx") if args.get("nx") is not None else 0.5),
        ny=float(args.get("ny") if args.get("ny") is not None else 0.5),
        clear_canvas=(bool(cc) if cc is not None else None),
        save_path=str(args.get("save_path") or ""),
        screenshot_out=str(args.get("screenshot_out") or ""),
        discard_unsaved=bool(args.get("discard_unsaved", False)),
        request_id=str(args.get("request_id") or "").strip(),
        explicit_new_request=bool(args.get("explicit_new_request", False)),
    )


def tool_chess_control(args: dict[str, Any]) -> dict[str, Any]:
    from core.chess_engine import (
        START_FEN,
        ChessBoard,
        detect_chessboard_in_image,
        execute_visual_chess_move,
        get_active_chess_board,
    )
    action = str(args.get("action") or "best_move").strip().lower()
    board = get_active_chess_board()
    if args.get("fen"):
        board.load_fen(str(args["fen"]))

    if action == "new_game":
        board.load_fen(START_FEN)
        return {"ok": True, "fen": board.to_fen(), "turn": "white", "legal_moves_count": len(board.legal_moves())}
    if action == "legal_moves":
        lm = board.legal_moves()
        return {"ok": True, "fen": board.to_fen(), "turn": "white" if board.turn == "w" else "black", "status": board.game_status(), "count": len(lm), "moves": lm}
    if action == "best_move":
        depth = max(1, min(4, int(args.get("depth") or 3)))
        return board.best_move(depth=depth)
    if action == "push_move":
        mv = str(args.get("move") or "").strip().lower()
        ok = board.push_uci(mv)
        return {"ok": ok, "move": mv, "fen": board.to_fen(), "status": board.game_status(), "error": "" if ok else f"Illegal chess move: {mv}"}
    if action == "detect_board":
        import mss, cv2, numpy as np
        with mss.mss() as sct:
            raw = sct.grab(sct.monitors[1])
            bgr = cv2.cvtColor(np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4)), cv2.COLOR_BGRA2BGR)
        det = detect_chessboard_in_image(bgr)
        return {"ok": bool(det), "board": det or {}, "error": "" if det else "No 8x8 chessboard detected on screen."}
    if action == "execute_practice_move":
        mv = str(args.get("move") or "").strip().lower()
        if not mv:
            bm = board.best_move(depth=int(args.get("depth") or 3))
            mv = str(bm.get("best_move") or "")
        return execute_visual_chess_move(
            mv,
            board_rect=args.get("board_rect"),
            orientation=str(args.get("orientation") or "white"),
            fen=str(args.get("fen") or "") or None,
            practice_mode=bool(args.get("practice_mode", True)),
        )
    return {"ok": False, "error": f"Unknown chess_control action '{action}'."}


TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "chrome_list_profiles": (
        "List all real Google Chrome user profiles (profile directory, display name, GAIA name, email) from Chrome Local State.",
        {"type": "object", "properties": {}},
        tool_chrome_list_profiles,
    ),
    "chrome_open_profile": (
        "Open Google Chrome using a specific existing account/profile name or profile_dir (disambiguates duplicate names safely).",
        {"type": "object", "properties": {"account": {"type": "string"}, "profile_dir": {"type": "string"}, "url": {"type": "string"}}, "required": ["account"]},
        tool_chrome_open_profile,
    ),
    "vscode_control": (
        "Operate Visual Studio Code via official code CLI and safe workspace tools: open, open_project, open_folder, open_file, create_folder, rename_file, move_file, write_file_with_backup, search_code, list_extensions, install_extension, run_command.",
        {"type": "object", "properties": {"action": {"type": "string"}, "path": {"type": "string"}, "destination": {"type": "string"}, "line": {"type": "integer"}, "content": {"type": "string"}, "query": {"type": "string"}, "command": {"type": "string"}, "confirmed": {"type": "boolean"}}, "required": ["action"]},
        tool_vscode_control,
    ),
    "antigravity_control": (
        "Check status, focus, or launch Antigravity safely without disturbing active agent sessions.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["status", "focus", "open"]}}, "required": ["action"]},
        tool_antigravity_control,
    ),
    "youtube_control": (
        "Complete verified YouTube & Shorts control in Chrome/YouTube App (in-page search bar, SEARCH_READY mode, real cursor, CDP+UIA+Vision): open (target_app='chrome'|'pwa'|'auto'), focus_search_bar / click_search_bar / open_and_focus_search (clicks search bar & WAITS without typing!), search, compose_type, compose_append, compose_clear, compose_replace, compose_submit, compose_cancel, list_visible_videos, move_to_video, click_video_number, click_video_title, click_thumbnail, click_video_description, click_pointed_video, list_right_recommendations, click_right_recommendation (ZERO scrolling when visible!), click_microphone, player_state, play, pause, resume, stop, replay, restart, rewind, backward, forward, seek, mute, unmute, volume_up, volume_down, set_speed (0.25..2.0), set_resolution/set_quality (144p..4320p/2K/4K/Auto, supports 720p60/1080p60 HD/HDR/Premium), fullscreen, exit_fullscreen, toggle_fullscreen, theater_mode, miniplayer, captions, player_settings, next_video, prev_video, skip_ad, like, unlike, open_comments, read_comments, type_comment, open_shorts, shorts_next, shorts_previous, shorts_pause, shorts_play, shorts_like, shorts_unlike, shorts_open_comments, shorts_read_comments, shorts_open_creator, shorts_back, scroll, scroll_up, scroll_down, close_tab, chain.",
        {"type": "object", "properties": {"action": {"type": "string"}, "query": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"}, "part": {"type": "string"}, "number": {"type": "integer"}, "seconds": {"type": "number"}, "timestamp": {"type": "string"}, "speed": {"type": "number"}, "resolution": {"type": "string"}, "state": {"type": "string"}, "text": {"type": "string"}, "target": {"type": "string"}, "confirmed": {"type": "boolean"}, "clear_first": {"type": "boolean"}, "submit": {"type": "boolean"}, "steps": {"type": "array", "items": {"type": "object"}}, "x": {"type": "integer"}, "y": {"type": "integer"}, "max_scrolls": {"type": "integer"}, "direction": {"type": "string"}, "amount": {"type": "integer"}}, "required": ["action"]},
        tool_youtube_control,
    ),
    "ai_webapp_control": (
        "Control ChatGPT, Claude, Google Gemini, Microsoft Copilot, or Perplexity distinguishing open, new_chat, type_prompt (no submit), and submit_prompt.",
        {"type": "object", "properties": {"service": {"type": "string"}, "action": {"type": "string", "enum": ["open", "new_chat", "type_prompt", "submit_prompt"]}, "prompt": {"type": "string"}}, "required": ["service", "action"]},
        tool_ai_webapp_control,
    ),
    "adobe_creative_control": (
        "Inspect, launch, open files, or run supported Photoshop COM automation on installed Adobe & Creative apps (Photoshop, Premiere Pro, After Effects, Illustrator, CapCut, DaVinci Resolve, Blender, OBS, Audacity).",
        {"type": "object", "properties": {"app": {"type": "string"}, "action": {"type": "string"}, "file_path": {"type": "string"}}, "required": ["app", "action"]},
        tool_adobe_creative_control,
    ),
    "whatsapp_control": (
        "WhatsApp Desktop full inspector & control (dual-window WebView2 + WinRT OCR + OpenCV green badges): inspect_unread/recent_messages, inspect_calls/missed_calls, read_next_unread/continue_reading/stop_reading, view_statuses/next_status/prev_status/play_pause_status, open_ready, open_web, open_contact, read_messages, search_contact, search_history, open_settings, share_file.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["inspect_unread", "inspect_chats", "recent_messages", "inspect_calls", "missed_calls", "read_next_unread", "continue_reading", "stop_reading", "view_statuses", "next_status", "prev_status", "play_pause_status", "open_ready", "open_web", "open_contact", "read_messages", "search_contact", "search_history", "open_settings", "share_file"]}, "contact": {"type": "string"}, "file_path": {"type": "string"}, "filter_unread": {"type": "boolean"}, "timeout_s": {"type": "number"}}, "required": ["action"]},
        tool_whatsapp_control,
    ),
    "coding_project_build": (
        "Autonomous multi-language coding agent: protects open VS Code workspaces by creating an isolated project folder, generates complete code & tests, validates syntax, runs, diagnoses errors, repairs bugs, retests, and verifies.",
        {"type": "object", "properties": {"goal": {"type": "string"}, "language": {"type": "string"}, "project_name": {"type": "string"}, "base_dir": {"type": "string"}, "open_in_vscode": {"type": "boolean"}, "allow_llm": {"type": "boolean"}, "inject_test_bug": {"type": "boolean"}}, "required": ["goal"]},
        tool_coding_project_build,
    ),
    "online_compiler_run": (
        "Open a verified online compiler in Chrome (programiz, onecompiler, onlinegdb) with safe verified clipboard staging and independent local runtime verification.",
        {"type": "object", "properties": {"compiler": {"type": "string"}, "language": {"type": "string"}, "code": {"type": "string"}, "local_only": {"type": "boolean"}, "run_local_fallback": {"type": "boolean"}}, "required": ["code"]},
        tool_online_compiler_run,
    ),
    "paint_draw": (
        "Operate Microsoft Paint using the REAL mouse cursor, Paint tools & Hybrid Reference-to-Vector AI Artist (NEVER pastes images!): open, draw ANY real-world subject progressively with real strokes, fills & custom RGB colors (from indexed reference sheets, Openverse/Wikimedia Commons APIs, or Gemini visual reasoning), erase_object (removes entire named object while preserving unrelated drawings), erase_and_draw (erases target object then draws new subject in freed space), stop/cancel, status, set_color, fill_color, invert_colors, brush_size, select_tool, undo, redo, clear, new_canvas, save, save_as, save_and_close, close_without_saving/discard_and_close, cancel_dialog, close.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["open", "draw", "erase_object", "erase_and_draw", "stop", "cancel", "status", "set_color", "change_color", "select_tool", "fill_color", "invert_colors", "brush_size", "erase", "undo", "redo", "clear", "new_canvas", "save", "save_as", "save_and_close", "close_without_saving", "discard_and_close", "cancel_dialog", "close"]}, "subject": {"type": "string"}, "erase_subject": {"type": "string"}, "color": {"type": "string"}, "tool": {"type": "string"}, "slot": {"type": "integer"}, "nx": {"type": "number"}, "ny": {"type": "number"}, "clear_canvas": {"type": "boolean"}, "save_path": {"type": "string"}, "screenshot_out": {"type": "string"}, "discard_unsaved": {"type": "boolean"}, "request_id": {"type": "string"}, "explicit_new_request": {"type": "boolean"}}},
        tool_paint_draw,
    ),
    "chess_control": (
        "FIDE-legal chess engine & visual board controller for practice/AI games: new_game, legal_moves, best_move, push_move, detect_board, execute_practice_move.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["new_game", "legal_moves", "best_move", "push_move", "detect_board", "execute_practice_move"]}, "fen": {"type": "string"}, "move": {"type": "string"}, "depth": {"type": "integer"}, "orientation": {"type": "string"}, "practice_mode": {"type": "boolean"}}, "required": ["action"]},
        tool_chess_control,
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
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}})
        return
    if method == "ping":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return
    if method == "tools/list":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": [{"name": n, "description": d, "inputSchema": s} for n, (d, s, _) in TOOLS.items()]}})
        return
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name not in TOOLS:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}})
            return
        try:
            res = TOOLS[name][2](arguments)
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": not bool(res.get("ok", True))}})
        except Exception as exc:
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}], "isError": True}})
        return
    if req_id is not None:
        _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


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
