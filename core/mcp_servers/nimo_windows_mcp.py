# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/mcp_servers/nimo_windows_mcp.py — Windows 11 System, Settings, Store (winget),
Universal App Launcher (with Readiness), File Explorer & Local Media MCP Server.

Genuine standalone MCP JSON-RPC 2.0 stdio server (protocol 2024-11-05).
Covers Phases 2, 4, 5, 6, and 10 with real Windows 11 OS APIs, SHGetKnownFolderPath,
winget CLI, ms-settings URIs, and event-driven AppReadinessManager.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import stat
import string
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

_NIMO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_NIMO_ROOT) not in sys.path:
    sys.path.insert(0, str(_NIMO_ROOT))

# Ensure Per-Monitor V2 DPI awareness so Win32 window rects, UIA bounds, and cursor coordinates align 1:1 on 150% displays!
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

from core.app_readiness import wait_for_window_ready
try:
    from core.subprocess_utils import patch_windows_subprocesses
    patch_windows_subprocesses()
except Exception:
    pass
from core.safety_gate import get_safety_gate
from core.universal_app_catalogue import get_app_catalogue

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "nimo-windows-system-mcp", "version": "1.0.0"}

_MEDIA_EXTS = frozenset({".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".mp3", ".wav", ".flac", ".m4a"})

_SETTINGS_URIS: dict[str, tuple[str, str]] = {
    "home": ("ms-settings:", "Settings"),
    "display": ("ms-settings:display", "Display"),
    "resolution": ("ms-settings:display", "Display Resolution"),
    "scaling": ("ms-settings:display", "Display Scaling"),
    "multiple_displays": ("ms-settings:display", "Multiple Displays"),
    "graphics": ("ms-settings:display-advancedgraphics", "Graphics Settings"),
    "sound": ("ms-settings:sound", "Sound"),
    "audio": ("ms-settings:sound", "Sound"),
    "microphone": ("ms-settings:privacy-microphone", "Microphone Settings"),
    "bluetooth": ("ms-settings:bluetooth", "Bluetooth & Devices"),
    "wifi": ("ms-settings:network-wifi", "Wi-Fi"),
    "network": ("ms-settings:network", "Network & Internet"),
    "personalization": ("ms-settings:personalization", "Personalization"),
    "colors": ("ms-settings:colors", "Personalization Colors (Dark/Light Mode)"),
    "dark_mode": ("ms-settings:colors", "Personalization Colors (Dark/Light Mode)"),
    "light_mode": ("ms-settings:colors", "Personalization Colors (Dark/Light Mode)"),
    "apps": ("ms-settings:appsfeatures", "Installed Apps"),
    "default_apps": ("ms-settings:defaultapps", "Default Apps"),
    "storage": ("ms-settings:storagesense", "Storage"),
    "windows_update": ("ms-settings:windowsupdate", "Windows Update"),
    "update": ("ms-settings:windowsupdate", "Windows Update"),
    "security": ("ms-settings:windowsdefender", "Windows Security"),
    "windows_security": ("ms-settings:windowsdefender", "Windows Security"),
    "accessibility": ("ms-settings:easeofaccess", "Accessibility"),
    "keyboard": ("ms-settings:easeofaccess-keyboard", "Keyboard Settings"),
    "mouse": ("ms-settings:mousetouchpad", "Mouse Settings"),
    "power": ("ms-settings:powersleep", "Power & Battery"),
    "battery": ("ms-settings:powersleep", "Power & Battery"),
    "notifications": ("ms-settings:notifications", "Notifications"),
    "focus": ("ms-settings:quiethours", "Focus & Do Not Disturb"),
    "privacy": ("ms-settings:privacy", "Privacy & Security"),
    "accounts": ("ms-settings:yourinfo", "Accounts"),
    "date_time": ("ms-settings:dateandtime", "Date & Time"),
    "language": ("ms-settings:regionlanguage", "Language & Region"),
    "taskbar": ("ms-settings:taskbar", "Taskbar Settings"),
    "about": ("ms-settings:about", "About Your PC"),
    "system_info": ("ms-settings:about", "About Your PC"),
}

_ADMIN_TOOLS: dict[str, tuple[list[str], str]] = {
    "task_manager": (["taskmgr.exe"], "Task Manager"),
    "device_manager": (["cmd.exe", "/c", "start", "", "devmgmt.msc"], "Device Manager"),
    "disk_management": (["cmd.exe", "/c", "start", "", "diskmgmt.msc"], "Disk Management"),
    "computer_management": (["cmd.exe", "/c", "start", "", "compmgmt.msc"], "Computer Management"),
    "services": (["cmd.exe", "/c", "start", "", "services.msc"], "Windows Services"),
    "event_viewer": (["cmd.exe", "/c", "start", "", "eventvwr.msc"], "Event Viewer"),
    "control_panel": (["control.exe"], "Control Panel"),
}


def _known_folder(name: str) -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder(name)
    except Exception:
        return Path.home() / name.capitalize()


def tool_win_list_installed_apps(args: dict[str, Any]) -> dict[str, Any]:
    cat = get_app_catalogue()
    if args.get("refresh"):
        cat.discover_installed(force=True)
    summary = cat.discover_installed(force=False)
    category = str(args.get("category") or "").strip().lower()
    installed_only = bool(args.get("installed_only", False))
    query = str(args.get("query") or "").strip().lower()
    items = cat.list_by_category(category=category, installed_only=installed_only)
    if query:
        items = [i for i in items if query in i["name"].lower() or query in i["key"].lower()]
    limit = max(1, min(120, int(args.get("limit") or 50)))
    return {
        "ok": True,
        "summary": summary,
        "returned": min(len(items), limit),
        "total_matched": len(items),
        "apps": items[:limit],
    }


def tool_win_open_app(args: dict[str, Any]) -> dict[str, Any]:
    app_query = str(args.get("app") or args.get("name") or "").strip()
    if not app_query:
        return {"ok": False, "error": "Provide 'app' name."}
    wait_ready = bool(args.get("wait_ready", True))
    timeout_s = max(2.0, min(25.0, float(args.get("timeout_s") or 12.0)))

    cat = get_app_catalogue()
    entry = cat.resolve(app_query)
    if entry is None:
        # Delegate to existing app_registry open_application as dynamic fallback
        try:
            from core.app_registry import open_application
            res = open_application(app_query)
            return {"ok": bool(res.get("ok")), "app": app_query, "source": "app_registry", "details": res}
        except Exception as exc:
            return {"ok": False, "error": f"Application '{app_query}' not found: {exc}"}

    # 1. If already running & responsive -> focus immediately with ZERO delay!
    if entry.installed and (entry.process_names or entry.window_patterns):
        quick = wait_for_window_ready(
            entry.name,
            process_names=entry.process_names,
            title_patterns=entry.window_patterns or (entry.name.lower(),),
            timeout_s=0.5,
            focus=True,
        )
        if quick.ready:
            return {
                "ok": True,
                "app": entry.name,
                "category": entry.category,
                "effective_mode": entry.effective_mode,
                "already_running": True,
                "readiness": quick.to_dict(),
            }

    # 2. Launch locally if installed, otherwise verified official web fallback
    launched_how = ""
    if entry.installed:
        tgt = entry.resolved_target
        try:
            if entry.install_source == "start_app" and tgt:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{tgt}"], shell=False)
                launched_how = f"AppsFolder:{tgt}"
            elif entry.uri and (entry.install_source == "builtin" or not tgt):
                if entry.uri == "explorer.exe":
                    subprocess.Popen(["explorer.exe"], shell=False)
                elif entry.uri.startswith("shell:") or entry.uri.endswith(":\\"):
                    subprocess.Popen(["explorer.exe", entry.uri], shell=False)
                else:
                    os.startfile(entry.uri)  # type: ignore[attr-defined]
                launched_how = f"uri:{entry.uri}"
            elif tgt and tgt.lower().endswith(".lnk"):
                os.startfile(tgt)  # type: ignore[attr-defined]
                launched_how = f"shortcut:{tgt}"
            elif tgt:
                if tgt.lower().endswith((".cmd", ".bat", ".msc")):
                    os.startfile(tgt)  # type: ignore[attr-defined]
                else:
                    subprocess.Popen([tgt], shell=False)
                launched_how = f"exe:{tgt}"
            else:
                return {"ok": False, "error": f"No launchable target for installed app '{entry.name}'."}
        except Exception as exc:
            return {"ok": False, "error": f"Failed launching '{entry.name}': {exc}"}

        readiness = None
        if wait_ready:
            readiness = wait_for_window_ready(
                entry.name,
                process_names=entry.process_names,
                title_patterns=entry.window_patterns or (entry.name.lower(),),
                timeout_s=timeout_s,
                focus=True,
                verify_uia=False,
            ).to_dict()
        return {
            "ok": True,
            "app": entry.name,
            "category": entry.category,
            "installed": True,
            "effective_mode": entry.effective_mode,
            "launched_via": launched_how,
            "readiness": readiness,
        }

    if entry.official_url:
        try:
            from core.app_registry import open_website_in_chrome
            ok, msg = open_website_in_chrome(
                entry.official_url,
                entry.window_patterns or (entry.name.lower(),),
                entry.name,
            )
            return {
                "ok": ok,
                "app": entry.name,
                "installed": False,
                "effective_mode": "web_fallback",
                "url": entry.official_url,
                "message": msg,
            }
        except Exception as exc:
            return {"ok": False, "error": f"Web fallback failed for '{entry.name}': {exc}"}

    return {"ok": False, "app": entry.name, "installed": False, "error": f"'{entry.name}' is not installed and has no web fallback."}


def tool_win_settings_open(args: dict[str, Any]) -> dict[str, Any]:
    page = str(args.get("page") or "home").strip().lower().replace(" ", "_").replace("-", "_")
    if page in _ADMIN_TOOLS:
        cmd, label = _ADMIN_TOOLS[page]
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(cmd, shell=False, creationflags=creationflags)
            return {"ok": True, "opened": label, "page": page, "interface": "windows_mmc_or_exe"}
        except Exception as exc:
            return {"ok": False, "error": f"Could not open {label}: {exc}"}

    from core.windows_settings_navigator import navigate_settings_page
    return navigate_settings_page(page, verify_content=bool(args.get("verify", True)))


def tool_win_quick_system_control(args: dict[str, Any]) -> dict[str, Any]:
    """Phases 26-29: Verified Wi-Fi, Bluetooth, Airplane Mode, Volume/Mute/Audio Devices,
    Brightness, Dark/Light Mode, Night Light, Battery Saver, and Windows 11 Quick Settings control."""
    op = str(args.get("operation") or args.get("action") or args.get("setting") or "").strip().lower().replace(" ", "_").replace("-", "_")
    val = args.get("value")
    flow = str(args.get("flow") or "output").strip().lower()
    desired_on = args.get("desired_on")
    if op in ("night_light", "nightlight") and desired_on is not None:
        op = "night_light_on" if bool(desired_on) else "night_light_off"
    elif op in ("battery_saver", "energy_saver") and desired_on is not None:
        op = "battery_saver_on" if bool(desired_on) else "battery_saver_off"
    elif not op and args.get("tile"):
        op = "quick_settings_toggle"

    from core.windows_audio_control import (
        change_volume_relative,
        get_audio_state,
        list_audio_devices,
        open_sound_settings,
        parse_volume_value,
        set_mute_state,
        set_volume_percent,
    )
    from core.windows_system_control import (
        change_brightness_relative,
        discover_quick_settings,
        get_airplane_mode_status,
        get_battery_saver_status,
        get_bluetooth_status,
        get_brightness_status,
        get_mobile_hotspot_status,
        get_night_light_status,
        get_theme_mode,
        get_wifi_status,
        open_mobile_hotspot_settings,
        set_airplane_mode,
        set_battery_saver_state,
        set_bluetooth_state,
        set_brightness_exact,
        set_mobile_hotspot_state,
        set_night_light_state,
        set_theme_mode,
        set_wifi_state,
        toggle_quick_setting,
    )

    if op == "wifi_status": return get_wifi_status()
    if op == "wifi_on": return set_wifi_state(True)
    if op == "wifi_off": return set_wifi_state(False)
    if op == "bluetooth_status": return get_bluetooth_status(include_devices=True)
    if op == "bluetooth_on": return set_bluetooth_state(True)
    if op == "bluetooth_off": return set_bluetooth_state(False)
    if op == "airplane_status": return get_airplane_mode_status()
    if op == "airplane_on": return set_airplane_mode(True)
    if op == "airplane_off": return set_airplane_mode(False)
    if op in ("hotspot_status", "mobile_hotspot_status"): return get_mobile_hotspot_status()
    if op in ("hotspot_on", "mobile_hotspot_on"): return set_mobile_hotspot_state(True)
    if op in ("hotspot_off", "mobile_hotspot_off"): return set_mobile_hotspot_state(False)
    if op in ("hotspot_settings", "mobile_hotspot_settings"): return open_mobile_hotspot_settings()
    if op == "quick_settings_list": return discover_quick_settings()
    if op == "quick_settings_toggle": return toggle_quick_setting(str(args.get("tile") or val or ""), desired_on=args.get("desired_on"))
    if op == "volume_get": return get_audio_state(flow=flow)
    if op == "volume_set": return set_volume_percent(parse_volume_value(val, default=50), flow=flow)
    if op == "volume_change": return change_volume_relative(val if val is not None else 10, flow=flow)
    if op == "mute": return set_mute_state(True, flow=flow)
    if op == "unmute": return set_mute_state(False, flow=flow)
    if op == "audio_devices": return list_audio_devices()
    if op == "sound_settings": return open_sound_settings(str(val or "sound"))
    if op == "brightness_get": return get_brightness_status()
    if op == "brightness_set": return set_brightness_exact(int(val if val is not None else 75))
    if op == "brightness_change": return change_brightness_relative(int(val if val is not None else 10))
    if op == "theme_get": return get_theme_mode()
    if op == "dark_mode": return set_theme_mode("dark")
    if op == "light_mode": return set_theme_mode("light")
    if op == "night_light_get": return get_night_light_status()
    if op == "night_light_on": return set_night_light_state(True)
    if op == "night_light_off": return set_night_light_state(False)
    if op in ("battery_saver_get", "battery_saver_status", "energy_saver_status"): return get_battery_saver_status()
    if op in ("battery_saver_on", "energy_saver_on"): return set_battery_saver_state(True)
    if op in ("battery_saver_off", "energy_saver_off"): return set_battery_saver_state(False)
    if op in ("shutdown", "shut_down", "power_off", "power_shutdown"):
        return {
            "ok": False,
            "decision": "confirm",
            "operation": "power_shutdown",
            "package_name": "Shut Down Windows",
            "message": "Are you sure you want to shut down this computer? Unsaved work will be lost.",
        }
    if op in ("restart", "reboot", "power_restart"):
        return {
            "ok": False,
            "decision": "confirm",
            "operation": "power_restart",
            "package_name": "Restart Windows",
            "message": "Are you sure you want to restart this computer? Unsaved work will be lost.",
        }
    if op in ("sleep", "suspend", "put_to_sleep", "power_sleep"):
        return {
            "ok": False,
            "decision": "confirm",
            "operation": "power_sleep",
            "package_name": "Put System to Sleep",
            "message": "Are you sure you want to put this computer into Sleep mode?",
        }
    return {"ok": False, "error": f"Unsupported system control operation '{op}'."}


def tool_win_window_control(args: dict[str, Any]) -> dict[str, Any]:
    """Phase 36: Verified window & running Python application multitasking management."""
    from core.window_manager_agent import get_window_manager_agent
    wm = get_window_manager_agent()
    op = str(args.get("operation") or "list").strip().lower()
    target = args.get("target") or ""
    if op == "list": return {"ok": True, "windows": wm.list_windows()}
    if op == "list_python": return {"ok": True, "python_apps": wm.list_python_apps()}
    if op == "minimize": return wm.minimize(target)
    if op == "maximize": return wm.maximize(target)
    if op == "restore": return wm.restore(target)
    if op == "switch": return wm.switch_to(target)
    if op == "close": return wm.close_window(target)
    if op == "minimize_all": return wm.minimize_all()
    if op == "restore_all": return wm.restore_all()
    if op == "show_desktop": return wm.show_desktop()
    return {"ok": False, "error": f"Unsupported window operation '{op}'."}


def tool_win_file_explorer_control(args: dict[str, Any]) -> dict[str, Any]:
    """Phase 32: Verified File Explorer & exact file/folder operations."""
    from core.file_explorer_agent import get_file_explorer_agent
    fe = get_file_explorer_agent()
    op = str(args.get("operation") or "open").strip().lower()
    if op == "open": return fe.open_folder(str(args.get("path") or args.get("folder") or ""))
    if op == "refresh": return fe.refresh(args.get("hwnd"))
    if op == "new_folder": return fe.create_folder(str(args.get("parent") or ""), str(args.get("name") or ""))
    if op == "new_file": return fe.create_file(str(args.get("parent") or ""), str(args.get("name") or ""), str(args.get("content") or ""))
    if op == "rename": return fe.rename_item(str(args.get("src") or ""), str(args.get("new_name") or ""))
    if op == "copy": return fe.copy_item(str(args.get("src") or ""), str(args.get("dst") or ""))
    if op == "move": return fe.move_item(str(args.get("src") or ""), str(args.get("dst") or ""))
    if op == "search": return fe.search_files(str(args.get("root") or ""), str(args.get("query") or ""))
    if op in ("open_file", "open_image", "play_video"): return fe.open_media_or_file(str(args.get("path") or ""), kind=op.replace("open_", "").replace("play_", ""))
    return fe.explorer_action(op, hwnd=args.get("hwnd"))


def tool_win_system_info(args: dict[str, Any]) -> dict[str, Any]:
    info: dict[str, Any] = {"ok": True, "platform": sys.platform}
    try:
        import platform, psutil
        vm = psutil.virtual_memory()
        info["os"] = f"{platform.system()} {platform.release()} (Build {platform.version()})"
        info["cpu_count"] = os.cpu_count()
        info["cpu_percent"] = psutil.cpu_percent(interval=0.1)
        info["ram_total_gb"] = round(vm.total / (1024 ** 3), 2)
        info["ram_available_gb"] = round(vm.available / (1024 ** 3), 2)
        info["ram_percent"] = vm.percent
    except Exception:
        pass

    # Detect Dark/Light mode from Windows Personalize registry
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            apps_light, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            sys_light, _ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
            winreg.CloseKey(k)
            info["theme"] = {
                "apps": "light" if apps_light else "dark",
                "system": "light" if sys_light else "dark",
            }
        except Exception:
            pass
        # Mounted drives & drive types (fixed vs removable external storage)
        drives = []
        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        type_names = {2: "removable", 3: "fixed", 4: "network", 5: "cdrom", 6: "ramdisk"}
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                dt = type_names.get(int(get_drive_type(root)), "unknown")
                try:
                    u = shutil.disk_usage(root)
                    drives.append({
                        "drive": f"{letter}:",
                        "type": dt,
                        "total_gb": round(u.total / (1024 ** 3), 2),
                        "free_gb": round(u.free / (1024 ** 3), 2),
                    })
                except Exception:
                    drives.append({"drive": f"{letter}:", "type": dt})
        info["drives"] = drives
    return info


def _run_winget(wargs: list[str], timeout_s: int = 25) -> tuple[int, str, str]:
    winget = shutil.which("winget")
    if not winget:
        return -1, "", "winget.exe is not available on this Windows installation."
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(
            [winget, *wargs],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_s, creationflags=creationflags,
        )
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:
        return -1, "", str(exc)


def tool_win_store_search(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "Provide 'query' to search Microsoft Store / winget."}
    source = str(args.get("source") or "").strip().lower()
    wargs = ["search", query, "--accept-source-agreements"]
    if source in ("msstore", "winget"):
        wargs.extend(["--source", source])
    code, out, err = _run_winget(wargs, timeout_s=25)
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.strip().startswith(("-", "\\", "|", "/"))]
    # Parse table rows cleanly
    packages = []
    header_seen = False
    for ln in out.splitlines():
        if re.match(r"^\s*-{5,}", ln):
            header_seen = True
            continue
        if not header_seen or not ln.strip():
            continue
        parts = re.split(r"\s{2,}", ln.strip())
        if len(parts) >= 2:
            packages.append({
                "name": parts[0],
                "id": parts[1],
                "version": parts[2] if len(parts) >= 3 else "",
                "source": parts[-1] if len(parts) >= 4 else (source or "winget/msstore"),
            })
        if len(packages) >= 15:
            break
    return {
        "ok": code == 0 and len(packages) > 0,
        "query": query,
        "count": len(packages),
        "packages": packages,
        "error": "" if code == 0 else (err or out[-300:]),
    }


def tool_win_store_open_listing(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    product_id = str(args.get("product_id") or "").strip()
    try:
        if product_id:
            uri = f"ms-windows-store://pdp/?ProductId={product_id}"
        elif query:
            import urllib.parse
            uri = f"ms-windows-store://search/?query={urllib.parse.quote(query)}"
        else:
            uri = "ms-windows-store://home"
        os.startfile(uri)  # type: ignore[attr-defined]
        rep = wait_for_window_ready("Microsoft Store", process_names=("winstore.app.exe",), title_patterns=("microsoft store",), timeout_s=8.0, focus=True)
        return {"ok": True, "uri": uri, "verified_window": rep.ready, "wait_ms": round(rep.wait_ms, 2)}
    except Exception as exc:
        return {"ok": False, "error": f"Could not open Microsoft Store: {exc}"}


def tool_win_store_check_updates(args: dict[str, Any]) -> dict[str, Any]:
    code, out, err = _run_winget(["upgrade", "--accept-source-agreements"], timeout_s=30)
    updates = []
    header_seen = False
    for ln in out.splitlines():
        if re.match(r"^\s*-{5,}", ln):
            header_seen = True
            continue
        if not header_seen or not ln.strip() or "upgrades available" in ln.lower():
            continue
        parts = re.split(r"\s{2,}", ln.strip())
        if len(parts) >= 4:
            updates.append({
                "name": parts[0],
                "id": parts[1],
                "installed_version": parts[2],
                "available_version": parts[3],
                "source": parts[4] if len(parts) >= 5 else "",
            })
        if len(updates) >= 25:
            break
    return {"ok": code == 0, "updates_count": len(updates), "updates": updates, "error": "" if code == 0 else err[:300]}


def tool_win_store_app_info(args: dict[str, Any]) -> dict[str, Any]:
    """Fetch full verified Microsoft Store / winget package metadata (name, publisher, version, homepage)."""
    pkg_id = str(args.get("package_id") or "").strip()
    if not pkg_id:
        return {"ok": False, "error": "Provide exact 'package_id' from win_store_search."}
    code, out, err = _run_winget(["show", "--id", pkg_id, "--exact", "--accept-source-agreements"], timeout_s=20)
    meta: dict[str, str] = {}
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("Found "):
            meta["found"] = s[6:]
        elif ":" in s and not s.startswith(("http://", "https://")):
            k, _, v = s.partition(":")
            kl = k.strip().lower().replace(" ", "_")
            if kl in ("version", "publisher", "publisher_url", "homepage", "license", "description", "moniker", "installer_type"):
                meta[kl] = v.strip()
    return {"ok": code == 0 and bool(meta), "package_id": pkg_id, "metadata": meta, "error": "" if code == 0 else err[:300]}


def tool_win_store_manage_package(args: dict[str, Any]) -> dict[str, Any]:
    """Install or uninstall a verified Microsoft Store / winget package ONLY with explicit confirmation."""
    op = str(args.get("operation") or "").strip().lower()
    pkg_id = str(args.get("package_id") or "").strip()
    confirmed = bool(args.get("confirmed", False))
    if op not in ("install", "uninstall"):
        return {"ok": False, "error": "operation must be 'install' or 'uninstall'."}
    if not pkg_id or not re.match(r"^[A-Za-z0-9._-]+$", pkg_id):
        return {"ok": False, "error": "Provide an exact verified package_id from win_store_search."}

    # Always inspect package metadata (including Publisher) before allowing install/uninstall!
    code_s, out_s, _ = _run_winget(["show", "--id", pkg_id, "--exact", "--accept-source-agreements"], timeout_s=20)
    publisher = ""
    pkg_name = pkg_id
    for ln in out_s.splitlines():
        if ln.strip().startswith("Found "):
            pkg_name = ln.strip()[6:]
        elif ln.strip().lower().startswith("publisher:"):
            publisher = ln.split(":", 1)[1].strip()

    if not confirmed:
        return {
            "ok": False,
            "decision": "confirm",
            "operation": op,
            "package_id": pkg_id,
            "package_name": pkg_name,
            "publisher": publisher or "Unverified — inspect carefully before confirming",
            "message": f"Confirmation required before {op}ing '{pkg_name}' (ID: {pkg_id}, Publisher: {publisher or 'unknown'}).",
        }

    if op == "install":
        code, out, err = _run_winget(
            ["install", "--id", pkg_id, "--exact", "--accept-package-agreements", "--accept-source-agreements"],
            timeout_s=180,
        )
    else:
        code, out, err = _run_winget(["uninstall", "--id", pkg_id, "--exact"], timeout_s=120)

    # Verify final installed state via winget list
    vcode, vout, _ = _run_winget(["list", "--id", pkg_id, "--exact"], timeout_s=20)
    now_installed = (vcode == 0 and pkg_id.lower() in vout.lower())
    verified = now_installed if op == "install" else (not now_installed)
    return {
        "ok": code == 0 and verified,
        "operation": op,
        "package_id": pkg_id,
        "publisher": publisher,
        "verified_state": "installed" if now_installed else "not_installed",
        "output_tail": (out or err)[-500:],
    }


def _summarize_dir_entries(path: Path, limit: int) -> dict[str, Any]:
    """Count all top-level visible/hidden items accurately and return top `limit` entries."""
    hidden_mask = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2) | getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 0x4)
    total_files = 0
    total_folders = 0
    hidden_count = 0
    candidates: list[tuple[bool, float, str, int]] = []
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                    attrs = getattr(st, "st_file_attributes", 0)
                    is_hidden = bool(attrs & hidden_mask) if sys.platform == "win32" else entry.name.startswith(".")
                    if is_hidden:
                        hidden_count += 1
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                    if is_dir:
                        total_folders += 1
                    else:
                        total_files += 1
                    candidates.append((not is_dir, -st.st_mtime, entry.name, 0 if is_dir else st.st_size))
                except OSError:
                    continue
    except OSError:
        return {
            "count": 0,
            "total_count": 0,
            "total_files": 0,
            "total_folders": 0,
            "hidden_count": 0,
            "total_including_hidden": 0,
            "returned_count": 0,
            "truncated": False,
            "entries": [],
            "summary": "Unable to read directory entries.",
        }

    candidates.sort(key=lambda row: (row[0], row[1], row[2].lower()))
    entries = [
        {"name": name, "type": "dir" if not not_dir else "file", "size_bytes": size_bytes}
        for not_dir, _, name, size_bytes in candidates[:limit]
    ]
    total_visible = total_files + total_folders
    truncated = len(entries) < total_visible
    summary = f"{total_visible} items ({total_files} files, {total_folders} folders)"
    if hidden_count:
        summary += f"; {hidden_count} hidden/system excluded"
    if truncated:
        summary += f"; showing first {len(entries)} entries"
    return {
        "count": total_visible,
        "total_count": total_visible,
        "total_files": total_files,
        "total_folders": total_folders,
        "hidden_count": hidden_count,
        "total_including_hidden": total_visible + hidden_count,
        "returned_count": len(entries),
        "truncated": truncated,
        "entries": entries,
        "summary": summary,
    }


def tool_win_open_folder_and_list(args: dict[str, Any]) -> dict[str, Any]:
    target = str(args.get("folder") or "downloads").strip()
    open_ui = bool(args.get("open_explorer", True))
    low = target.lower()
    if low in ("recycle bin", "trash"):
        if open_ui:
            subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"], shell=False)
        return {"ok": True, "folder": "Recycle Bin", "opened": open_ui}

    if low in ("downloads", "documents", "desktop", "pictures", "videos", "music", "home"):
        path = _known_folder(low)
    else:
        from core.file_explorer_agent import get_file_explorer_agent, resolve_folder_target
        # If File Explorer is already open & visibly shows this folder (e.g. Bandicam / NIMO), click it in ms!
        if open_ui and not re.match(r"^[a-zA-Z]:\\", target):
            try:
                fe = get_file_explorer_agent()
                clicked = fe.open_folder(target)
                if clicked.get("ok") and clicked.get("method", "").startswith("explorer_"):
                    res_p = Path(resolve_folder_target(target))
                    limit = max(1, min(100, int(args.get("limit") or 40)))
                    listing = (
                        _summarize_dir_entries(res_p, limit)
                        if res_p.is_dir()
                        else {
                            "count": 0,
                            "total_count": 0,
                            "total_files": 0,
                            "total_folders": 0,
                            "hidden_count": 0,
                            "total_including_hidden": 0,
                            "returned_count": 0,
                            "truncated": False,
                            "entries": [],
                            "summary": f"Folder not found: {res_p}",
                        }
                    )
                    clicked["path"] = str(res_p) if res_p.is_dir() else target
                    clicked["explorer_opened"] = True
                    clicked["explorer_verified"] = True
                    clicked.update(listing)
                    return clicked
            except Exception:
                pass
        resolved_str = resolve_folder_target(target)
        path = Path(resolved_str).expanduser()
        if len(target) == 2 and target[1] == ":" and target[0].isalpha():
            path = Path(target + "\\")

    if not path.exists() or not path.is_dir():
        return {"ok": False, "error": f"Folder not found: {path}"}

    verified_win = False
    if open_ui:
        subprocess.Popen(["explorer.exe", str(path)], shell=False)
        rep = wait_for_window_ready(
            path.name or str(path),
            process_names=("explorer.exe",),
            title_patterns=(path.name.lower(), "file explorer"),
            timeout_s=5.0,
            focus=True,
        )
        verified_win = rep.ready

    limit = max(1, min(100, int(args.get("limit") or 40)))
    listing = _summarize_dir_entries(path, limit)
    return {
        "ok": True,
        "path": str(path),
        "explorer_opened": open_ui,
        "explorer_verified": verified_win,
        **listing,
    }


def tool_win_find_local_media(args: dict[str, Any]) -> dict[str, Any]:
    """Search actual local folders (Downloads, Videos, Desktop, Music) for media files.
    NEVER substitutes YouTube or invents files."""
    query = str(args.get("query") or "").strip().lower()
    folder_hint = str(args.get("folder") or "").strip().lower()
    if folder_hint:
        roots = [_known_folder(folder_hint)] if folder_hint in ("downloads", "videos", "desktop", "music", "documents") else [Path(folder_hint).expanduser()]
    else:
        roots = [_known_folder("downloads"), _known_folder("videos"), _known_folder("desktop"), _known_folder("music")]

    # Tokenize query & normalize "season 1 episode 1" -> s01e01 / epi 1 / ep 1
    q_tokens = [t for t in re.findall(r"[a-z0-9]+", query) if t not in ("play", "pannu", "folder", "la", "the", "video", "song", "movie", "in", "from")]
    matches: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()

    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        try:
            for item in root.rglob("*"):
                if not item.is_file() or item.suffix.lower() not in _MEDIA_EXTS:
                    continue
                key = str(item.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                name_l = item.name.lower()
                if not q_tokens:
                    score = 1
                else:
                    hits = sum(1 for tok in q_tokens if tok in name_l or (tok == "episode" and ("epi" in name_l or "ep" in name_l or re.search(r"s\d+e\d+", name_l))) or (tok == "season" and re.search(r"s\d+", name_l)))
                    if hits == 0:
                        continue
                    score = hits * 10 + (5 if query in name_l else 0)
                matches.append((score, {
                    "name": item.name,
                    "path": str(item.resolve()),
                    "folder": root.name,
                    "ext": item.suffix.lower(),
                    "size_mb": round(item.stat().st_size / (1024 * 1024), 2),
                }))
        except OSError:
            continue

    matches.sort(key=lambda pair: pair[0], reverse=True)
    top = [m for _s, m in matches[:15]]
    return {
        "ok": True,
        "query": query,
        "found_count": len(top),
        "ambiguous": len(top) > 1 and len(q_tokens) > 0 and matches[0][0] == matches[1][0],
        "files": top,
        "note": "" if top else f"No matching local media file found for '{query}' in {[str(r) for r in roots]}.",
    }


def tool_win_play_local_media(args: dict[str, Any]) -> dict[str, Any]:
    """Open a verified local media file in VLC, Windows Media Player, Media Player, or OS default."""
    raw_path = str(args.get("path") or "").strip()
    query = str(args.get("query") or "").strip()
    folder = str(args.get("folder") or "").strip()
    player_pref = str(args.get("player") or "").strip().lower()

    target_file: Path | None = None
    if raw_path:
        p = Path(raw_path).expanduser()
        if not p.is_file():
            p2 = Path.home() / raw_path
            if p2.is_file():
                p = p2
        if p.is_file():
            target_file = p.resolve()

    if target_file is None and query:
        search = tool_win_find_local_media({"query": query, "folder": folder})
        files = search.get("files") or []
        if not files:
            return {"ok": False, "error": search.get("note") or f"No local media file matching '{query}'."}
        if search.get("ambiguous"):
            return {
                "ok": False,
                "ambiguous": True,
                "candidates": files[:5],
                "message": "Multiple matching local media files found; please specify which one to play.",
            }
        target_file = Path(files[0]["path"])

    if target_file is None or not target_file.is_file():
        return {"ok": False, "error": "Provide a valid local media 'path' or 'query'."}

    if target_file.suffix.lower() not in _MEDIA_EXTS:
        return {"ok": False, "error": f"Unsupported media format: {target_file.suffix}"}

    # Prefer requested player or installed VLC -> Media Player / WMP -> OS default handler
    launched = ""
    vlc_paths = [
        shutil.which("vlc"),
        r"C:\Program Files\VideoLAN\VLC\vlc.exe",
        r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
    ]
    vlc_exe = next((p for p in vlc_paths if p and os.path.exists(p)), None)
    wmp_exe = next((p for p in (r"C:\Program Files\Windows Media Player\wmplayer.exe", r"C:\Program Files (x86)\Windows Media Player\wmplayer.exe") if os.path.exists(p)), None)

    try:
        if (player_pref == "vlc" or not player_pref) and vlc_exe:
            subprocess.Popen([vlc_exe, str(target_file)], shell=False)
            launched = "VLC Media Player"
            rep = wait_for_window_ready("VLC", process_names=("vlc.exe",), title_patterns=("vlc", target_file.stem.lower()), timeout_s=6.0)
        elif player_pref in ("wmp", "windows media player") and wmp_exe:
            subprocess.Popen([wmp_exe, str(target_file)], shell=False)
            launched = "Windows Media Player"
            rep = wait_for_window_ready("Windows Media Player", process_names=("wmplayer.exe",), title_patterns=("windows media player",), timeout_s=6.0)
        else:
            os.startfile(str(target_file))  # type: ignore[attr-defined]
            launched = "Windows Default Media Player"
            rep = wait_for_window_ready(
                "Media Player",
                process_names=("microsoft.media.player.exe", "wmplayer.exe", "vlc.exe", "video.ui.exe"),
                title_patterns=("media player", "vlc", "movies", target_file.stem.lower()),
                timeout_s=6.0,
            )
        return {
            "ok": True,
            "file": target_file.name,
            "path": str(target_file),
            "player": launched,
            "verified_playing_window": rep.ready,
            "window_title": rep.title,
        }
    except Exception as exc:
        return {"ok": False, "error": f"Failed to play '{target_file.name}': {exc}"}


def tool_win_display_control(args: dict[str, Any]) -> dict[str, Any]:
    """Read or set Windows 11 Display Scale (%) and Brightness (%) with verified readback."""
    from core.windows_display_registry import get_display_state, set_display_brightness, set_display_scale
    action = str(args.get("action") or "get").strip().lower()
    if action in ("get", "status", "info", "list_scales"):
        return get_display_state()
    if action == "set_brightness":
        if args.get("value") is None:
            return {"ok": False, "error": "Provide 'value' (0..100) for brightness."}
        return set_display_brightness(int(args["value"]))
    if action == "set_scale":
        if args.get("value") is None:
            return {"ok": False, "error": "Provide 'value' (e.g. 100, 125, 150, 175) for display scale."}
        return set_display_scale(int(re.sub(r"[^0-9]", "", str(args["value"])) or "100"))
    return {"ok": False, "error": f"Unknown win_display_control action '{action}'. Use get, set_brightness, or set_scale."}


def tool_win_registry_control(args: dict[str, Any]) -> dict[str, Any]:
    """Backup-first, confirmation-gated Windows Registry inspection and authorized modification (Phase 6)."""
    from core.windows_display_registry import (
        backup_registry_key,
        delete_registry_value,
        inspect_registry_key,
        restore_registry_backup,
        set_registry_value,
    )
    action = str(args.get("action") or "read").strip().lower()
    hive = str(args.get("hive") or "HKCU").strip()
    subkey = str(args.get("subkey") or "").strip()
    value_name = str(args.get("value_name") or "").strip()
    confirmed = bool(args.get("confirmed", False))

    if action == "read":
        return inspect_registry_key(hive, subkey, value_name=value_name)
    if action == "backup":
        return backup_registry_key(hive, subkey)
    if action == "write":
        return set_registry_value(
            hive, subkey, value_name,
            args.get("value"),
            value_type=str(args.get("value_type") or "REG_SZ"),
            confirmed=confirmed,
        )
    if action == "delete":
        return delete_registry_value(hive, subkey, value_name, confirmed=confirmed)
    if action == "restore":
        return restore_registry_backup(str(args.get("backup_file") or ""), confirmed=confirmed)
    return {"ok": False, "error": f"Unknown win_registry_control action '{action}'. Use read, backup, write, delete, restore."}


TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "win_list_installed_apps": (
        "Discover and list apps across all 12 categories (Messaging, Social, Browsers, Google, Microsoft, Adobe, Video Editing, Dev, AI, Storage, Store, plus dynamically discovered Windows 11 apps).",
        {"type": "object", "properties": {"category": {"type": "string"}, "query": {"type": "string"}, "installed_only": {"type": "boolean"}, "refresh": {"type": "boolean"}, "limit": {"type": "integer"}}},
        tool_win_list_installed_apps,
    ),
    "win_open_app": (
        "Launch any catalogued or installed Windows 11 app and wait dynamically until its real window is responsive and ready (or open its official website fallback if not installed).",
        {"type": "object", "properties": {"app": {"type": "string"}, "wait_ready": {"type": "boolean"}, "timeout_s": {"type": "number"}}, "required": ["app"]},
        tool_win_open_app,
    ),
    "win_settings_open": (
        "Open any Windows 11 Settings page (display, resolution, scaling, sound, microphone, bluetooth, wifi, network, personalization, dark_mode, apps, default_apps, storage, windows_update, security, accessibility, keyboard, mouse, power, about, graphics) or admin tool (task_manager, device_manager, disk_management, computer_management, control_panel).",
        {"type": "object", "properties": {"page": {"type": "string"}}, "required": ["page"]},
        tool_win_settings_open,
    ),
    "win_system_info": (
        "Inspect live Windows 11 OS build, CPU/RAM usage, dark/light theme state, and mounted fixed/removable drives.",
        {"type": "object", "properties": {}},
        tool_win_system_info,
    ),
    "win_store_search": (
        "Search Microsoft Store and Windows Package Manager (winget) returning verified package names, exact IDs, versions, and sources.",
        {"type": "object", "properties": {"query": {"type": "string"}, "source": {"type": "string"}}, "required": ["query"]},
        tool_win_store_search,
    ),
    "win_store_open_listing": (
        "Open Microsoft Store to a specific ProductId listing or search query and verify Store window readiness.",
        {"type": "object", "properties": {"query": {"type": "string"}, "product_id": {"type": "string"}}},
        tool_win_store_open_listing,
    ),
    "win_store_check_updates": (
        "Check for available application updates across installed Windows apps via winget upgrade.",
        {"type": "object", "properties": {}},
        tool_win_store_check_updates,
    ),
    "win_store_app_info": (
        "Inspect detailed Microsoft Store / winget application info (publisher, version, license, description) for a package_id.",
        {"type": "object", "properties": {"package_id": {"type": "string"}}, "required": ["package_id"]},
        tool_win_store_app_info,
    ),
    "win_store_manage_package": (
        "Install or uninstall a verified Microsoft Store/winget package by exact package_id (requires confirmed=true after verifying publisher).",
        {"type": "object", "properties": {"operation": {"type": "string", "enum": ["install", "uninstall"]}, "package_id": {"type": "string"}, "confirmed": {"type": "boolean"}}, "required": ["operation", "package_id"]},
        tool_win_store_manage_package,
    ),
    "win_open_folder_and_list": (
        "Open Windows File Explorer to Downloads, Documents, Desktop, Pictures, Videos, Music, Recycle Bin, or a drive/path, verify it opened, and return accurate total item/file/folder counts (top-level visible, plus hidden_count) along with up to limit sample entries.",
        {"type": "object", "properties": {"folder": {"type": "string"}, "open_explorer": {"type": "boolean"}, "limit": {"type": "integer"}}, "required": ["folder"]},
        tool_win_open_folder_and_list,
    ),
    "win_find_local_media": (
        "Search real local Windows folders (Downloads, Videos, Desktop, Music) for matching local video/audio files without substituting YouTube.",
        {"type": "object", "properties": {"query": {"type": "string"}, "folder": {"type": "string"}}, "required": ["query"]},
        tool_win_find_local_media,
    ),
    "win_play_local_media": (
        "Play a verified local media file from Downloads/Videos/Desktop in VLC, Windows Media Player, or Media Player and verify playback window readiness.",
        {"type": "object", "properties": {"path": {"type": "string"}, "query": {"type": "string"}, "folder": {"type": "string"}, "player": {"type": "string"}}},
        tool_win_play_local_media,
    ),
    "win_display_control": (
        "Read or change Windows 11 Display Scale (%) and Brightness (%) using official Windows DisplayConfig/WMI APIs with mandatory before/after readback verification.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["get", "set_brightness", "set_scale"]}, "value": {"type": "integer"}}, "required": ["action"]},
        tool_win_display_control,
    ),
    "win_registry_control": (
        "Inspect, backup (.reg), restore, or safely modify Windows Registry keys/values with strict type validation and mandatory confirmation for writes/deletes.",
        {"type": "object", "properties": {"action": {"type": "string", "enum": ["read", "backup", "write", "delete", "restore"]}, "hive": {"type": "string"}, "subkey": {"type": "string"}, "value_name": {"type": "string"}, "value": {"type": "string"}, "value_type": {"type": "string"}, "backup_file": {"type": "string"}, "confirmed": {"type": "boolean"}}, "required": ["action"]},
        tool_win_registry_control,
    ),
    "win_quick_system_control": (
        "Verified Windows 11 system controls: Wi-Fi ON/OFF/status, Bluetooth ON/OFF/status/devices, Airplane Mode ON/OFF/status, exact Volume 0-100/mute/unmute/devices, Brightness 0-100, Dark/Light Mode, Night Light (night_light_on/night_light_off/night_light_get), Battery Saver (battery_saver_on/battery_saver_off/battery_saver_status), and Quick Settings.",
        {"type": "object", "properties": {"operation": {"type": "string"}, "value": {}, "flow": {"type": "string"}, "tile": {"type": "string"}, "desired_on": {"type": "boolean"}}, "required": ["operation"]},
        tool_win_quick_system_control,
    ),
    "win_window_control": (
        "Verified Windows 11 window & Python app management: list, list_python, minimize, maximize, restore, switch, close, minimize_all, restore_all, show_desktop.",
        {"type": "object", "properties": {"operation": {"type": "string"}, "target": {"type": "string"}}, "required": ["operation"]},
        tool_win_window_control,
    ),
    "win_file_explorer_control": (
        "Verified Windows 11 File Explorer & file operations: open, refresh, new_folder, new_file, rename, copy, move, search, open_image, play_video, new_tab, new_window, back, forward, up.",
        {"type": "object", "properties": {"operation": {"type": "string"}, "path": {"type": "string"}, "parent": {"type": "string"}, "name": {"type": "string"}, "src": {"type": "string"}, "dst": {"type": "string"}, "new_name": {"type": "string"}, "root": {"type": "string"}, "query": {"type": "string"}, "content": {"type": "string"}}, "required": ["operation"]},
        tool_win_file_explorer_control,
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
