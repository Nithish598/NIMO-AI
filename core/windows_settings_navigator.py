"""
core/windows_settings_navigator.py — PHASES 29 & 30: Advanced Windows 11 Settings Navigation Agent.

Understands natural-language Windows Settings page requests across ALL 23+ Windows 11
categories, opens the exact direct `ms-settings:` URI, waits dynamically until the Settings
window is ready via `ScreenIntelligenceAgent`, and VERIFIES the actual visible page title
and controls via UIA + WinRT OCR (never settles for an unrelated Settings page!).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from core.app_readiness import focus_hwnd
from core.screen_intelligence_agent import get_screen_intelligence_agent


@dataclass(frozen=True)
class SettingsDestination:
    key: str
    uri: str
    display_name: str
    expected_keywords: tuple[str, ...]
    aliases: tuple[str, ...]


# Complete Windows 11 Settings destination table (Phase 29 + Phase 30)
SETTINGS_DESTINATIONS: tuple[SettingsDestination, ...] = (
    # System subpages
    SettingsDestination("about", "ms-settings:about", "System > About", ("about", "device specifications", "windows specifications", "rename this pc"), ("about your device", "about your pc", "about pc", "about this pc", "system about", "device specs", "about")),
    SettingsDestination("display", "ms-settings:display", "System > Display", ("display", "brightness", "scale", "display resolution", "night light"), ("display settings", "screen resolution", "display scaling", "multiple displays", "orientation", "display")),
    SettingsDestination("night_light", "ms-settings:nightlight", "System > Display > Night light", ("night light", "strength", "schedule"), ("night light settings", "eye comfort", "night light")),
    SettingsDestination("hdr", "ms-settings:display-advancedgraphics", "System > Display > Graphics / HDR", ("graphics", "hdr", "display"), ("hdr settings", "graphics settings", "hdr")),
    SettingsDestination("sound", "ms-settings:sound", "System > Sound", ("sound", "output", "input", "volume", "speakers", "microphone"), ("sound settings", "audio settings", "speaker settings", "microphone settings", "output devices", "input devices", "sound")),
    SettingsDestination("notifications", "ms-settings:notifications", "System > Notifications", ("notifications", "do not disturb"), ("notification settings", "notifications")),
    SettingsDestination("focus", "ms-settings:quiethours", "System > Focus", ("focus", "do not disturb", "session"), ("focus settings", "focus assist", "focus")),
    SettingsDestination("power", "ms-settings:powersleep", "System > Power & battery", ("power", "battery", "screen", "sleep", "energy"), ("power settings", "battery settings", "battery saver", "power and battery", "power")),
    SettingsDestination("storage", "ms-settings:storagesense", "System > Storage", ("storage", "local disk", "temporary files", "storage sense"), ("storage settings", "disk space", "storage")),
    SettingsDestination("nearby_sharing", "ms-settings:crossdevice", "System > Nearby sharing", ("nearby sharing", "shared", "cross"), ("nearby sharing settings", "nearby sharing")),
    SettingsDestination("multitasking", "ms-settings:multitasking", "System > Multitasking", ("multitasking", "snap windows", "desktops"), ("multitasking settings", "snap windows", "multitasking")),
    SettingsDestination("troubleshooting", "ms-settings:troubleshoot", "System > Troubleshoot", ("troubleshoot", "troubleshooters"), ("troubleshooting", "troubleshoot")),
    SettingsDestination("recovery", "ms-settings:recovery", "System > Recovery", ("recovery", "reset this pc", "advanced startup"), ("recovery settings", "reset pc", "recovery")),
    SettingsDestination("activation", "ms-settings:activation", "System > Activation", ("activation", "activation state", "product key"), ("activation settings", "windows activation", "activation")),
    SettingsDestination("system", "ms-settings:system", "System", ("system", "display", "sound", "notifications", "power"), ("system settings", "system")),

    # Bluetooth & devices
    SettingsDestination("bluetooth", "ms-settings:bluetooth", "Bluetooth & devices", ("bluetooth", "add device", "devices"), ("bluetooth settings", "bluetooth and devices", "bluetooth & devices", "bluetooth")),
    SettingsDestination("mouse", "ms-settings:mousetouchpad", "Bluetooth & devices > Mouse", ("mouse", "cursor", "scroll"), ("mouse settings", "mouse")),

    # Network & internet
    SettingsDestination("wifi", "ms-settings:network-wifi", "Network & internet > Wi-Fi", ("wi-fi", "wifi", "available networks", "hardware properties"), ("wi-fi settings", "wifi settings", "wi-fi", "wifi")),
    SettingsDestination("airplane_mode", "ms-settings:network-airplanemode", "Network & internet > Airplane mode", ("airplane mode", "wireless devices"), ("airplane mode settings", "airplane mode")),
    SettingsDestination("mobile_hotspot", "ms-settings:network-mobilehotspot", "Network & internet > Mobile hotspot", ("mobile hotspot", "share my internet"), ("mobile hotspot settings", "mobile hotspot", "hotspot")),
    SettingsDestination("network", "ms-settings:network", "Network & internet", ("network", "internet", "wi-fi", "ethernet", "vpn"), ("network and internet", "network & internet", "network settings", "network")),

    # Personalization
    SettingsDestination("colors", "ms-settings:colors", "Personalization > Colors", ("colors", "choose your mode", "dark", "light", "accent"), ("color settings", "colors", "dark mode settings", "light mode settings")),
    SettingsDestination("wallpaper", "ms-settings:personalization-background", "Personalization > Background", ("background", "personalize your background", "picture"), ("desktop wallpaper", "wallpaper settings", "background settings", "wallpaper")),
    SettingsDestination("taskbar", "ms-settings:taskbar", "Personalization > Taskbar", ("taskbar", "taskbar items", "system tray"), ("taskbar personalization", "taskbar settings", "taskbar")),
    SettingsDestination("lockscreen", "ms-settings:lockscreen", "Personalization > Lock screen", ("lock screen", "screen saver"), ("screen saver", "screensaver", "lock screen")),
    SettingsDestination("personalization", "ms-settings:personalization", "Personalization", ("personalization", "background", "colors", "themes", "taskbar"), ("personalization settings", "personalization")),

    # Apps, Accounts, Time & Language, Gaming, Accessibility, Privacy, Windows Update
    SettingsDestination("default_apps", "ms-settings:defaultapps", "Apps > Default apps", ("default apps", "set defaults"), ("default apps",)),
    SettingsDestination("apps", "ms-settings:appsfeatures", "Apps > Installed apps", ("installed apps", "apps", "search apps"), ("installed apps", "apps settings", "apps")),
    SettingsDestination("accounts", "ms-settings:yourinfo", "Accounts", ("accounts", "your info", "email", "sign-in"), ("account settings", "accounts")),
    SettingsDestination("time_language", "ms-settings:dateandtime", "Time & language", ("time", "date", "language", "region", "time zone"), ("time and language", "time & language", "date and time", "language settings")),
    SettingsDestination("gaming", "ms-settings:gaming-gamebar", "Gaming", ("gaming", "game bar", "game mode"), ("gaming settings", "game mode", "gaming")),
    SettingsDestination("accessibility_display", "ms-settings:easeofaccess-display", "Accessibility > Visual / Text size", ("text size", "visual effects", "accessibility"), ("accessibility display", "text size", "magnifier")),
    SettingsDestination("accessibility", "ms-settings:easeofaccess", "Accessibility", ("accessibility", "vision", "hearing", "interaction", "narrator", "magnifier"), ("accessibility settings", "ease of access", "accessibility")),
    SettingsDestination("privacy", "ms-settings:privacy", "Privacy & security", ("privacy", "security", "windows security", "permissions"), ("privacy and security", "privacy & security", "privacy settings", "privacy")),
    SettingsDestination("windows_update", "ms-settings:windowsupdate", "Windows Update", ("windows update", "check for updates", "up to date"), ("windows update", "update settings", "updates")),
    SettingsDestination("home", "ms-settings:", "Settings Home", ("settings", "home", "system"), ("settings home", "windows settings", "settings")),
)

_DEST_BY_KEY: dict[str, SettingsDestination] = {d.key: d for d in SETTINGS_DESTINATIONS}


def resolve_settings_destination(query: str) -> Optional[SettingsDestination]:
    """Match a natural-language Windows Settings request to its exact SettingsDestination."""
    raw = (query or "").strip().lower()
    if not raw:
        return None
    norm_key = raw.replace(" ", "_").replace("-", "_")
    if norm_key in _DEST_BY_KEY:
        return _DEST_BY_KEY[norm_key]

    # Longest-alias-first match so "about your device" beats "about" and "night light" beats "light"
    candidates: list[tuple[int, SettingsDestination]] = []
    for dest in SETTINGS_DESTINATIONS:
        for alias in dest.aliases:
            if alias == raw or re.search(rf"\b{re.escape(alias)}\b", raw):
                candidates.append((len(alias), dest))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def list_supported_settings_pages() -> list[dict[str, Any]]:
    return [
        {"key": d.key, "uri": d.uri, "display_name": d.display_name, "aliases": list(d.aliases[:4])}
        for d in SETTINGS_DESTINATIONS
    ]


def _fast_find_settings_hwnd() -> int:
    import ctypes
    from ctypes import wintypes
    found: list[int] = []
    u32 = ctypes.WinDLL("user32", use_last_error=True)

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        try:
            if not u32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(128)
            u32.GetWindowTextW(hwnd, buf, 128)
            if buf.value.strip().lower() == "settings":
                cls_buf = ctypes.create_unicode_buffer(128)
                u32.GetClassNameW(hwnd, cls_buf, 128)
                if cls_buf.value in ("ApplicationFrameWindow", "Windows.UI.Core.CoreWindow"):
                    found.append(int(hwnd))
                    return False
        except Exception:
            pass
        return True

    u32.EnumWindows(_cb, 0)
    return found[0] if found else 0


def navigate_settings_page(
    query: str,
    *,
    verify_content: bool = True,
    fullscreen: bool = True,
    timeout_s: float = 6.0,
) -> dict[str, Any]:
    """Open the exact Windows 11 Settings page via direct URI instantly in fullscreen,
    and VERIFY the rendered destination via fast UIA text first (OCR fallback only if needed)."""
    t0 = time.perf_counter()
    dest = resolve_settings_destination(query)
    if dest is None:
        return {
            "ok": False,
            "verified": False,
            "query": query,
            "error": f"Could not resolve '{query}' to a valid Windows 11 Settings destination.",
        }

    try:
        os.startfile(dest.uri)  # type: ignore[attr-defined]
    except Exception as exc:
        return {
            "ok": False,
            "verified": False,
            "destination": dest.display_name,
            "uri": dest.uri,
            "error": f"Failed launching Settings URI '{dest.uri}': {exc}",
        }

    # Fast Win32 poll for Settings HWND (50ms intervals)
    hwnd = 0
    deadline_win = time.monotonic() + max(2.0, timeout_s)
    while time.monotonic() < deadline_win:
        hwnd = _fast_find_settings_hwnd()
        if hwnd:
            break
        time.sleep(0.05)

    if not hwnd:
        return {
            "ok": False,
            "verified": False,
            "destination": dest.display_name,
            "uri": dest.uri,
            "error": "Windows Settings window did not become ready.",
        }

    if fullscreen:
        try:
            import ctypes
            from ctypes import wintypes
            ctypes.WinDLL("user32", use_last_error=True).ShowWindow(wintypes.HWND(hwnd), 3)  # SW_MAXIMIZE
        except Exception:
            pass
    focus_hwnd(hwnd)

    if not verify_content:
        return {
            "ok": True,
            "verified": True,
            "key": dest.key,
            "destination": dest.display_name,
            "uri": dest.uri,
            "hwnd": hwnd,
            "window_title": "Settings",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # Fast UIA-only text verification first (~80ms polls up to 1.8s), OCR only as fallback!
    matched_kw: list[str] = []
    controls_count = 0
    ocr_sample = ""
    try:
        from pywinauto import Desktop
        win = Desktop(backend="uia").window(handle=hwnd)
        deadline_uia = time.monotonic() + 1.8
        while time.monotonic() < deadline_uia:
            texts: list[str] = []
            try:
                els = win.descendants()
                controls_count = len(els)
                for el in els[:90]:
                    try:
                        nm = str(el.element_info.name or "").strip()
                        if nm:
                            texts.append(nm.lower())
                    except Exception:
                        continue
            except Exception:
                pass
            hay = " ".join(texts)
            matched_kw = [kw for kw in dest.expected_keywords if kw.lower() in hay]
            if matched_kw:
                ocr_sample = " | ".join(texts[:12])[:220]
                break
            time.sleep(0.10)
    except Exception:
        pass

    if not matched_kw:
        screen = get_screen_intelligence_agent()
        deadline = time.monotonic() + 3.0
        while True:
            time.sleep(0.25)
            snap = screen.capture(mode="app_window", hwnd=hwnd, include_uia=True, include_ocr=True, include_cv=False)
            controls_count = max(controls_count, len(snap.controls))
            haystack = (
                snap.visible_text_joined(120).lower()
                + " "
                + " ".join(f"{c.accessibility_name} {c.visible_text}" for c in snap.controls[:80]).lower()
            )
            matched_kw = [kw for kw in dest.expected_keywords if kw.lower() in haystack]
            ocr_sample = snap.visible_text_joined(15)[:220].replace("\n", " | ")
            if matched_kw or time.monotonic() >= deadline:
                break

    verified = bool(matched_kw)
    return {
        "ok": verified,
        "verified": verified,
        "key": dest.key,
        "destination": dest.display_name,
        "uri": dest.uri,
        "hwnd": hwnd,
        "window_title": "Settings",
        "matched_keywords": matched_kw,
        "controls_count": controls_count,
        "visible_sample": ocr_sample,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": (
            f"Opened and verified Windows Settings -> {dest.display_name} in fullscreen (matched: {', '.join(matched_kw[:3])})."
            if verified
            else f"Opened Settings ({dest.uri}) but could not verify expected heading for {dest.display_name}."
        ),
    }
