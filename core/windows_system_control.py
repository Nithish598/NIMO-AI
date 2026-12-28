"""
core/windows_system_control.py — PHASES 26, 28, 29: Reliable Windows 11 Quick Settings,
Wi-Fi, Bluetooth, Airplane Mode, Brightness, Dark/Light Mode & Night Light Control.

Fixes all root causes in the legacy implementation:
  - Wi-Fi ON/OFF/Status: Uses native WinRT `Windows.Devices.Radios.Radio` (`RadioKind.WiFi`)
    which works WITHOUT Administrator elevation on Windows 11 (unlike `Disable-NetAdapter`!).
    Strictly distinguishes radio state from SSID network connection.
  - Bluetooth ON/OFF/Status/Devices: Uses native WinRT `RadioKind.Bluetooth` + PnP device list.
    Strictly distinguishes Bluetooth radio power from per-device pairing/connection.
  - Airplane Mode ON/OFF/Status: Reads `HKLM\\SYSTEM\\CurrentControlSet\\Control\\RadioManagement\\SystemRadioState`
    and toggles via Windows 11 Quick Settings (`Win+A`) UIA verification — never conflates Wi-Fi alone with Airplane Mode!
  - Windows Quick Settings (`Win+A`): Dynamic tile discovery & toggling via `ScreenIntelligenceAgent`.
  - Precise Brightness: Hardware capability detection + absolute/relative 0..100% + mandatory readback.
  - Dark / Light Mode: Explicit `dark` vs `light` (fixes blind toggle flip!), sets both Apps & System
    theme keys, broadcasts `WM_SETTINGCHANGE("ImmersiveColorSet")`, verifies registry readback.
  - Night Light: Direct Windows 11 CloudStore binary state read/write + readback verification
    (never confuses Night Light with Brightness or Dark Mode!).
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import winreg
from typing import Any, Optional

from core.windows_display_registry import (
    get_brightness_percent,
    get_display_state,
    set_display_brightness,
)

_WIN_HIDE = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}

# WinRT PowerShell helper snippet for Windows.Devices.Radios.Radio (built into Windows 10/11, zero Admin!)
_PS_WINRT_RADIO_PREAMBLE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioKind,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
"""


def _run_ps_json(script: str, timeout_s: float = 12.0) -> tuple[bool, Any, str]:
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            **_WIN_HIDE,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if not out:
            return False, None, err or f"PowerShell exited {proc.returncode} with empty output."
        # Parse last JSON object/array from output
        idx_obj = out.find("{")
        idx_arr = out.find("[")
        starts = [i for i in (idx_obj, idx_arr) if i >= 0]
        raw_json = out[min(starts):] if starts else out
        return True, json.loads(raw_json), err
    except subprocess.TimeoutExpired:
        return False, None, f"PowerShell WinRT command timed out after {timeout_s}s."
    except Exception as exc:
        return False, None, str(exc)


# ─────────────────────────────────────────────────────────────────────────────
# 26.1 & 26.2 — WinRT Radios: Wi-Fi & Bluetooth (Zero Admin Required!)
# ─────────────────────────────────────────────────────────────────────────────

def get_all_radios() -> dict[str, Any]:
    """Query all Windows 11 hardware radios (Wi-Fi, Bluetooth, MobileBroadband) via WinRT Radio API."""
    t0 = time.perf_counter()
    script = _PS_WINRT_RADIO_PREAMBLE + r"""
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$list = @()
foreach ($r in $radios) {
    $list += [PSCustomObject]@{
        name = $r.Name
        kind = $r.Kind.ToString()
        state = $r.State.ToString()
    }
}
@{ ok = $true; radios = $list } | ConvertTo-Json -Depth 4 -Compress
"""
    ok, data, err = _run_ps_json(script, timeout_s=10.0)
    if not ok or not isinstance(data, dict):
        return {"ok": False, "radios": [], "error": err or "WinRT Radio query failed."}
    radios = data.get("radios") or []
    if isinstance(radios, dict):
        radios = [radios]
    return {
        "ok": True,
        "radios": radios,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _set_winrt_radio(kind: str, turn_on: bool) -> dict[str, Any]:
    """Set a WinRT radio ('WiFi' or 'Bluetooth') to On or Off, only changing if needed, and verify readback."""
    t0 = time.perf_counter()
    target_state = "On" if turn_on else "Off"
    script = _PS_WINRT_RADIO_PREAMBLE + rf"""
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$radio = $radios | Where-Object {{ $_.Kind.ToString() -eq '{kind}' }} | Select-Object -First 1
if (-not $radio) {{
    @{{ ok = $false; found = $false; access = $access.ToString(); error = "No {kind} hardware radio found on this device." }} | ConvertTo-Json -Compress
    exit 0
}}
$before = $radio.State.ToString()
$changed = $false
$setStatus = 'SkippedAlreadyInTargetState'
if ($before -ne '{target_state}') {{
    $setStatus = (Await ($radio.SetStateAsync([Windows.Devices.Radios.RadioState]::{target_state})) ([Windows.Devices.Radios.RadioAccessStatus])).ToString()
    $changed = $true
    Start-Sleep -Milliseconds 350
}}
# Re-query fresh radio instance to verify actual OS state!
$radiosAfter = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$radioAfter = $radiosAfter | Where-Object {{ $_.Kind.ToString() -eq '{kind}' }} | Select-Object -First 1
$after = if ($radioAfter) {{ $radioAfter.State.ToString() }} else {{ $radio.State.ToString() }}
$verified = ($after -eq '{target_state}')
@{{
    ok = $verified
    verified = $verified
    found = $true
    kind = '{kind}'
    adapter_name = $radio.Name
    access = $access.ToString()
    set_status = $setStatus
    before_state = $before
    target_state = '{target_state}'
    state = $after
    changed = $changed
}} | ConvertTo-Json -Compress
"""
    ok, data, err = _run_ps_json(script, timeout_s=14.0)
    if not ok or not isinstance(data, dict):
        return {"ok": False, "verified": False, "kind": kind, "error": err or f"Failed setting {kind} to {target_state}."}
    data["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    if data.get("ok"):
        data["message"] = f"{kind} ({data.get('adapter_name', kind)}) is now {data.get('state')} (before={data.get('before_state')}, verified=True)."
    else:
        data["message"] = data.get("error") or f"{kind} did not reach {target_state} (actual={data.get('state')}, access={data.get('access')})."
    return data


def get_wifi_status() -> dict[str, Any]:
    """Read Wi-Fi radio state AND separate wireless network connection status (never confuses adapter vs SSID)."""
    t0 = time.perf_counter()
    radios_res = get_all_radios()
    wifi_radio = next((r for r in (radios_res.get("radios") or []) if r.get("kind") == "WiFi"), None)

    ssid = ""
    conn_state = "disconnected"
    adapter_desc = ""
    try:
        proc = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=5, **_WIN_HIDE)
        for line in (proc.stdout or "").splitlines():
            if ":" not in line:
                continue
            k, v = [p.strip() for p in line.split(":", 1)]
            kl = k.lower()
            if kl == "description" and not adapter_desc:
                adapter_desc = v
            elif kl == "state":
                conn_state = v
            elif kl == "ssid" and not ssid:
                ssid = v
    except Exception:
        pass

    if wifi_radio is None:
        return {"ok": False, "supported": False, "error": "No Wi-Fi hardware radio found on this PC."}
    state_str = str(wifi_radio.get("state") or "Unknown")
    return {
        "ok": True,
        "supported": True,
        "adapter_name": wifi_radio.get("name") or adapter_desc or "Wi-Fi",
        "adapter_description": adapter_desc,
        "radio_state": state_str,
        "is_on": state_str.lower() == "on",
        "network_connection_state": conn_state,
        "connected_ssid": ssid,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": f"Wi-Fi radio is {state_str}" + (f" (connected to '{ssid}')" if ssid and state_str.lower() == "on" else f" (network: {conn_state})"),
    }


def set_wifi_state(turn_on: bool) -> dict[str, Any]:
    return _set_winrt_radio("WiFi", bool(turn_on))


def get_bluetooth_status(include_devices: bool = True) -> dict[str, Any]:
    """Read Bluetooth radio state and optionally discover paired/available Bluetooth devices."""
    t0 = time.perf_counter()
    radios_res = get_all_radios()
    bt_radio = next((r for r in (radios_res.get("radios") or []) if r.get("kind") == "Bluetooth"), None)
    if bt_radio is None:
        return {"ok": False, "supported": False, "error": "No Bluetooth hardware radio found on this PC."}

    devices: list[dict[str, Any]] = []
    if include_devices:
        script = r"""
$devs = Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | Where-Object {
    $_.FriendlyName -and $_.FriendlyName -notmatch 'Enumerator|Protocol|RFCOMM|Adapter|Generic Bluetooth'
} | Select-Object -First 20 FriendlyName, Status, Present
@{ devices = @($devs) } | ConvertTo-Json -Depth 3 -Compress
"""
        ok_d, data_d, _ = _run_ps_json(script, timeout_s=6.0)
        if ok_d and isinstance(data_d, dict):
            raw_d = data_d.get("devices") or []
            if isinstance(raw_d, dict):
                raw_d = [raw_d]
            for d in raw_d:
                if isinstance(d, dict) and d.get("FriendlyName"):
                    devices.append({
                        "name": str(d.get("FriendlyName")),
                        "status": str(d.get("Status") or ""),
                        "present": bool(d.get("Present")),
                    })

    state_str = str(bt_radio.get("state") or "Unknown")
    return {
        "ok": True,
        "supported": True,
        "adapter_name": bt_radio.get("name") or "Bluetooth",
        "radio_state": state_str,
        "is_on": state_str.lower() == "on",
        "devices": devices,
        "devices_count": len(devices),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": f"Bluetooth radio is {state_str} ({len(devices)} known device(s)).",
    }


def set_bluetooth_state(turn_on: bool) -> dict[str, Any]:
    return _set_winrt_radio("Bluetooth", bool(turn_on))


# ─────────────────────────────────────────────────────────────────────────────
# 26.3 & 26.4 — Airplane Mode & Dynamic Windows 11 Quick Settings
# ─────────────────────────────────────────────────────────────────────────────

def get_airplane_mode_status() -> dict[str, Any]:
    """Read authoritative Windows 11 Airplane Mode state from RadioManagement\\SystemRadioState."""
    t0 = time.perf_counter()
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows only."}
    try:
        key_path = r"SYSTEM\CurrentControlSet\Control\RadioManagement\SystemRadioState"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, "")
        is_on = int(val) == 1
        return {
            "ok": True,
            "supported": True,
            "airplane_mode_on": is_on,
            "state": "On" if is_on else "Off",
            "raw_value": int(val),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Airplane Mode is {'On' if is_on else 'Off'} (SystemRadioState={val}).",
        }
    except Exception as exc:
        return {"ok": False, "supported": False, "error": f"Could not read SystemRadioState: {exc}"}


def discover_quick_settings(*, keep_open: bool = False) -> dict[str, Any]:
    """Open Windows 11 Quick Settings (`Win+A`) and dynamically discover all available hardware tiles."""
    t0 = time.perf_counter()
    from core.input_control_agent import get_input_control_agent
    from core.screen_intelligence_agent import get_screen_intelligence_agent

    inp = get_input_control_agent()
    screen = get_screen_intelligence_agent()
    inp.hotkey(["win", "a"])
    time.sleep(0.55)
    snap = screen.capture(mode="active_window", include_uia=True, include_ocr=True)
    tiles = [
        {
            "name": c.accessibility_name or c.visible_text,
            "control_type": c.control_type,
            "state": c.current_state,
            "enabled": c.enabled,
            "rect": c.bounding_rect,
        }
        for c in snap.controls
        if c.identification_method.startswith("uia") and (c.accessibility_name or c.visible_text)
    ]
    if not keep_open:
        inp.press_key("escape")
        time.sleep(0.2)
    return {
        "ok": len(tiles) > 0,
        "window_title": snap.active_window.title if snap.active_window else "",
        "tiles_count": len(tiles),
        "tiles": tiles,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def toggle_quick_setting(tile_name: str, desired_on: Optional[bool] = None) -> dict[str, Any]:
    """Open Windows 11 Quick Settings (`Win+A`), dynamically locate `tile_name` (Wi-Fi, Bluetooth,
    Airplane mode, Energy saver, Night light, Accessibility, Nearby sharing, Mobile hotspot),
    set desired state only if needed, verify UIA toggle readback, and close Quick Settings."""
    t0 = time.perf_counter()
    from core.input_control_agent import get_input_control_agent
    from core.screen_intelligence_agent import get_screen_intelligence_agent

    inp = get_input_control_agent()
    screen = get_screen_intelligence_agent()
    inp.hotkey(["win", "a"])
    time.sleep(0.6)
    try:
        snap = screen.capture(mode="active_window", include_uia=True, include_ocr=True)
        match = screen.find_target(tile_name, snapshot=snap)
        if not match.found or match.target is None:
            return {
                "ok": False,
                "tile": tile_name,
                "error": f"Quick Settings tile '{tile_name}' was not found on this Windows 11 panel.",
                "available_tiles": [c.accessibility_name or c.visible_text for c in snap.controls if c.identification_method.startswith("uia")][:15],
            }
        ctrl = match.target
        before_checked = ctrl.current_state.get("checked")
        if desired_on is not None and before_checked is not None and bool(before_checked) == bool(desired_on):
            return {
                "ok": True,
                "verified": True,
                "tile": ctrl.accessibility_name or tile_name,
                "before_on": bool(before_checked),
                "is_on": bool(before_checked),
                "changed": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "message": f"Quick Settings '{ctrl.accessibility_name or tile_name}' is already {'On' if before_checked else 'Off'}.",
            }
        inp.click(ctrl.bounding_rect["cx"], ctrl.bounding_rect["cy"], description=f"Quick Settings {tile_name}")
        time.sleep(0.45)
        after_snap = screen.capture(mode="active_window", include_uia=True, include_ocr=False)
        after_m = screen.find_target(tile_name, snapshot=after_snap)
        after_checked = after_m.target.current_state.get("checked") if (after_m.found and after_m.target) else None
        verified = (
            (desired_on is not None and after_checked is not None and bool(after_checked) == bool(desired_on))
            or (desired_on is None and after_checked is not None and after_checked != before_checked)
        )
        return {
            "ok": verified,
            "verified": verified,
            "tile": ctrl.accessibility_name or tile_name,
            "before_on": before_checked,
            "is_on": after_checked,
            "changed": after_checked != before_checked,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Quick Settings '{ctrl.accessibility_name or tile_name}' -> {'On' if after_checked else 'Off'} (verified={verified}).",
        }
    finally:
        inp.press_key("escape")
        time.sleep(0.2)


def set_airplane_mode(turn_on: bool) -> dict[str, Any]:
    """Set real Windows 11 Airplane Mode ON or OFF via Quick Settings UIA and verify SystemRadioState readback.
    Never equates toggling Wi-Fi alone with Airplane Mode."""
    t0 = time.perf_counter()
    before = get_airplane_mode_status()
    if not before.get("ok"):
        return before
    want = bool(turn_on)
    if bool(before.get("airplane_mode_on")) == want:
        return {
            "ok": True,
            "verified": True,
            "before_state": before["state"],
            "state": before["state"],
            "airplane_mode_on": want,
            "changed": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Airplane Mode is already {before['state']}.",
        }

    qs = toggle_quick_setting("Airplane mode", desired_on=want)
    time.sleep(0.6)
    after = get_airplane_mode_status()
    verified = bool(after.get("ok") and bool(after.get("airplane_mode_on")) == want)
    return {
        "ok": verified,
        "verified": verified,
        "before_state": before["state"],
        "state": after.get("state", "Unknown"),
        "airplane_mode_on": after.get("airplane_mode_on"),
        "changed": bool(after.get("airplane_mode_on")) != bool(before.get("airplane_mode_on")),
        "quick_settings": qs,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": f"Airplane Mode set to {after.get('state', 'Unknown')} (before={before['state']}, verified={verified}).",
    }


# ─────────────────────────────────────────────────────────────────────────────
# 28 — Precise Brightness Control (Hardware Capability + Absolute/Relative)
# ─────────────────────────────────────────────────────────────────────────────

def get_brightness_status() -> dict[str, Any]:
    t0 = time.perf_counter()
    b = get_brightness_percent()
    if b is None:
        return {
            "ok": False,
            "supported": False,
            "brightness": None,
            "error": "Display hardware does not expose WMI brightness control on this monitor.",
        }
    return {
        "ok": True,
        "supported": True,
        "brightness": int(b),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": f"Current screen brightness is {b}%.",
    }


def set_brightness_exact(percent: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    cur = get_brightness_percent()
    if cur is None:
        return {
            "ok": False,
            "verified": False,
            "supported": False,
            "error": "Display hardware does not expose WMI brightness control; brightness was NOT changed.",
        }
    res = set_display_brightness(max(0, min(100, int(percent))))
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return res


def change_brightness_relative(delta: int) -> dict[str, Any]:
    cur = get_brightness_percent()
    if cur is None:
        return {
            "ok": False,
            "verified": False,
            "supported": False,
            "error": "Display hardware does not expose WMI brightness control.",
        }
    target = max(0, min(100, int(cur) + int(delta)))
    res = set_brightness_exact(target)
    res["delta"] = int(delta)
    return res


# ─────────────────────────────────────────────────────────────────────────────
# 29 — Dark Mode / Light Mode & Night Light (Real Verified Windows 11 State)
# ─────────────────────────────────────────────────────────────────────────────

_THEME_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize"
_NIGHT_LIGHT_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current"
    r"\default$windows.data.bluelightreduction.bluelightreductionstate"
    r"\windows.data.bluelightreduction.bluelightreductionstate"
)


def _broadcast_setting_change(section: str = "ImmersiveColorSet") -> None:
    if sys.platform != "win32":
        return
    try:
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        res = ctypes.c_ulong(0)
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            ctypes.c_wchar_p(section),
            SMTO_ABORTIFHUNG,
            500,
            ctypes.byref(res),
        )
    except Exception:
        pass


def get_theme_mode() -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY, 0, winreg.KEY_READ) as k:
            apps_light, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            sys_light, _ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
        mode = "light" if int(apps_light) == 1 else "dark"
        return {
            "ok": True,
            "mode": mode,
            "apps_use_light_theme": int(apps_light),
            "system_uses_light_theme": int(sys_light),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Windows theme is currently {mode.title()} Mode.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Failed reading Windows theme mode: {exc}"}


def set_theme_mode(mode: str) -> dict[str, Any]:
    """Explicitly set Windows 11 Dark Mode ('dark') or Light Mode ('light') and verify readback."""
    t0 = time.perf_counter()
    want = (mode or "").strip().lower()
    if want not in ("dark", "light"):
        return {"ok": False, "error": f"Invalid theme mode '{mode}'. Use 'dark' or 'light'."}
    before = get_theme_mode()
    val = 0 if want == "dark" else 1
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
            winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)
        _broadcast_setting_change("ImmersiveColorSet")
        after = get_theme_mode()
        verified = bool(after.get("ok") and after.get("mode") == want and after.get("apps_use_light_theme") == val and after.get("system_uses_light_theme") == val)
        return {
            "ok": verified,
            "verified": verified,
            "before_mode": before.get("mode"),
            "mode": after.get("mode"),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Windows theme switched to {want.title()} Mode (before={before.get('mode')}, verified={verified}).",
        }
    except Exception as exc:
        return {"ok": False, "verified": False, "error": f"Failed setting {want} mode: {exc}"}


def _parse_night_light_enabled(blob: bytes) -> bool:
    """Windows 10/11 CloudStore bluelightreductionstate binary parser:
    When enabled, bytes [18] == 0x15 (length 43) and bytes [23:25] == b'\\x10\\x00';
    when disabled, bytes [18] == 0x13 (length 41) and those 2 bytes are omitted."""
    if not blob or len(blob) < 25:
        return False
    return bool(blob[18] == 0x15 and blob[23] == 0x10 and blob[24] == 0x00)


def _toggle_night_light_blob(blob: bytes, want_on: bool) -> bytes:
    """Mutate Windows 11 CloudStore bluelightreductionstate blob cleanly & bump internal timestamp."""
    cur_on = _parse_night_light_enabled(blob)
    if cur_on == want_on:
        return blob
    arr = bytearray(blob)
    # Bump CloudStore sequence bytes at [10..14] so Windows Shell picks up change immediately
    for idx in range(10, 15):
        if arr[idx] != 0xFF:
            arr[idx] = (arr[idx] + 1) & 0xFF
            break
    if want_on:
        # Transition OFF (0x13, 41 bytes) -> ON (0x15, 43 bytes): insert 0x10, 0x00 at offset 23
        arr[18] = 0x15
        out = bytes(arr[:23]) + b"\x10\x00" + bytes(arr[23:])
        return out
    else:
        # Transition ON (0x15, 43 bytes) -> OFF (0x13, 41 bytes): remove 2 bytes at offset 23..25
        arr[18] = 0x13
        out = bytes(arr[:23]) + bytes(arr[25:])
        return out


def get_night_light_status() -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _NIGHT_LIGHT_KEY, 0, winreg.KEY_READ) as k:
            blob, _ = winreg.QueryValueEx(k, "Data")
        if not isinstance(blob, (bytes, bytearray)):
            return {"ok": False, "error": "Night Light CloudStore Data value was not binary."}
        is_on = _parse_night_light_enabled(bytes(blob))
        return {
            "ok": True,
            "night_light_on": is_on,
            "state": "On" if is_on else "Off",
            "blob_len": len(blob),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Windows Night Light is {'On' if is_on else 'Off'}.",
        }
    except FileNotFoundError:
        return {"ok": False, "supported": True, "error": "Night Light CloudStore key not yet initialized (open ms-settings:nightlight once)."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed reading Night Light status: {exc}"}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 2 (UPGRADE) — Windows 11 Battery Saver / Energy Saver Control
# ─────────────────────────────────────────────────────────────────────────────

class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),  # 1 = Battery Saver / Energy Saver ON, 0 = OFF
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def get_battery_saver_status() -> dict[str, Any]:
    """Read live Windows 11 Battery Saver / Energy Saver state via direct Win32 GetSystemPowerStatus (<0.2ms)."""
    t0 = time.perf_counter()
    if sys.platform != "win32":
        return {"ok": False, "supported": False, "error": "Battery Saver control is supported on Windows only."}
    try:
        sps = _SYSTEM_POWER_STATUS()
        ok = bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)))
        if not ok:
            return {"ok": False, "error": "GetSystemPowerStatus returned failure."}
        has_battery = (int(sps.BatteryFlag) != 128)  # 128 = no system battery
        is_on = bool(sps.SystemStatusFlag == 1)
        ac_online = bool(sps.ACLineStatus == 1)
        pct = int(sps.BatteryLifePercent) if int(sps.BatteryLifePercent) <= 100 else None
        return {
            "ok": True,
            "supported": True,
            "battery_saver_on": is_on,
            "state": "On" if is_on else "Off",
            "battery_percent": pct,
            "on_ac_power": ac_online,
            "has_battery": has_battery,
            "method": "win32_GetSystemPowerStatus",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": (
                f"Battery Saver (Energy Saver) is {'On' if is_on else 'Off'}"
                + (f" (battery {pct}%, {'plugged in' if ac_online else 'on battery'})." if pct is not None else ".")
            ),
        }
    except Exception as exc:
        return {"ok": False, "error": f"Failed reading Battery Saver state: {exc}"}


def set_battery_saver_state(turn_on: bool) -> dict[str, Any]:
    """Turn Windows 11 Battery Saver (Energy Saver) ON or OFF reliably and verify real state.
    - Never opens Settings if the requested state is already active.
    - Never closes a Settings window that the user already had open before this command.
    - Uses Windows 11's exact 'SystemSettings_PowerAndBattery_EnergySaverAlwaysOn_ToggleSwitch'
      inside Power & battery Settings (`ms-settings:powersleep`) and verifies via ToggleState +
      ValueTextBlock + Win32 GetSystemPowerStatus().
    """
    t0 = time.perf_counter()
    want = bool(turn_on)
    before = get_battery_saver_status()
    # On Windows 11 plugged in (ACLine=1), `GetSystemPowerStatus().SystemStatusFlag` stays 0 even when
    # 'Always use energy saver' ToggleSwitch is ON. Therefore we only short-circuit early when Win32 ALREADY
    # reports the desired ON state (or when turning OFF while on battery and Win32 reports OFF).
    if before.get("ok") and not bool(before.get("on_ac_power")) and bool(before.get("battery_saver_on")) == want:
        return {
            "ok": True,
            "verified": True,
            "battery_saver_on": want,
            "before_state": before["state"],
            "state": before["state"],
            "changed": False,
            "settings_opened": False,
            "settings_closed": False,
            "method": "win32_already_in_state",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Battery Saver (Energy Saver) is already {before['state']}.",
        }

    # Check if user ALREADY had Settings open before we touch it!
    existing_settings_hwnd = _find_settings_hwnd()
    opened_by_ultron = (existing_settings_hwnd == 0)
    hwnd = existing_settings_hwnd
    closed_by_ultron = False
    toggle_verified = False
    toggled_now = False
    before_toggle_state: Optional[int] = None
    text_state = ""

    try:
        from pywinauto import Desktop

        def _find_energy_controls(target_hwnd: int):
            grp = None
            tog = None
            val_txt = ""
            if not target_hwnd:
                return grp, tog, val_txt
            win_obj = Desktop(backend="uia").window(handle=target_hwnd)
            for el in win_obj.descendants():
                try:
                    info = el.element_info
                    ct = str(info.control_type or "")
                    nm = str(info.name or "").strip()
                    aid = str(info.automation_id or "").strip()
                    if aid == "SystemSettings_PowerAndBattery_EnergySaverAlwaysOn_ToggleSwitch":
                        tog = el
                    elif aid == "SystemSettings_PowerAndBattery_EnergySaver_ValueTextBlock":
                        val_txt = nm
                    elif ct == "Group" and nm.lower().startswith("energy saver"):
                        grp = el
                except Exception:
                    continue
            return grp, tog, val_txt

        # If user already has Settings open, check whether Energy Saver controls are already visible
        # before triggering a navigation URI (avoids disrupting an already-loaded Power & battery page).
        grp_el, tog_el, val_txt = (None, None, "")
        if hwnd:
            try:
                grp_el, tog_el, val_txt = _find_energy_controls(hwnd)
            except Exception:
                grp_el, tog_el, val_txt = (None, None, "")

        if grp_el is None and tog_el is None:
            os.startfile("ms-settings:powersleep")  # type: ignore[attr-defined]
            deadline_w = time.monotonic() + 5.0
            while time.monotonic() < deadline_w:
                cur_h = _find_settings_hwnd()
                if cur_h:
                    hwnd = cur_h
                    break
                time.sleep(0.05)

            if not hwnd:
                return {
                    "ok": False,
                    "verified": False,
                    "error": "Could not open Windows Power & battery Settings.",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            time.sleep(0.15)

            deadline_c = time.monotonic() + 6.0
            retried_deeplink = False
            while time.monotonic() < deadline_c:
                cur_h = _find_settings_hwnd()
                if cur_h:
                    hwnd = cur_h
                try:
                    grp_el, tog_el, val_txt = _find_energy_controls(hwnd)
                except Exception:
                    grp_el, tog_el, val_txt = (None, None, "")
                if tog_el is not None or grp_el is not None:
                    break
                # Windows 11 Settings may ignore the first ms-settings: URI while still finishing a prior WM_CLOSE;
                # re-issue the deep link once halfway through so it snaps directly to Power & battery.
                if not retried_deeplink and (deadline_c - time.monotonic()) < 3.5:
                    retried_deeplink = True
                    try:
                        os.startfile("ms-settings:powersleep")  # type: ignore[attr-defined]
                    except Exception:
                        pass
                    time.sleep(0.35)
                else:
                    time.sleep(0.15)

        if tog_el is None and grp_el is not None:
            try:
                grp_el.click_input()
            except Exception:
                r = grp_el.element_info.rectangle
                from core.autonomous_computer_use import get_computer_use_engine
                get_computer_use_engine().click_at((r.left + r.right) / 2.0, (r.top + r.bottom) / 2.0, description="Expand Energy saver")
            deadline_t = time.monotonic() + 2.5
            while time.monotonic() < deadline_t:
                time.sleep(0.10)
                _, tog_el, val_txt = _find_energy_controls(hwnd)
                if tog_el is not None:
                    break

        if tog_el is None:
            return {
                "ok": False,
                "verified": False,
                "supported": False,
                "error": "Windows Settings did not expose an Energy Saver / Battery Saver toggle on this device.",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        cur_toggle = None
        try:
            cur_toggle = int(tog_el.iface_toggle.CurrentToggleState)
        except Exception:
            cur_toggle = None
        before_toggle_state = cur_toggle

        if cur_toggle is not None and bool(cur_toggle == 1) == want:
            toggle_verified = True
        else:
            toggled_now = True
            try:
                tog_el.invoke()
            except Exception:
                try:
                    tog_el.iface_toggle.Toggle()
                except Exception:
                    tog_el.click_input()
            deadline_v = time.monotonic() + 2.0
            while time.monotonic() < deadline_v:
                time.sleep(0.10)
                _, tog_after, val_txt = _find_energy_controls(hwnd)
                try:
                    st_after = int(tog_after.iface_toggle.CurrentToggleState) if tog_after is not None else None
                except Exception:
                    st_after = None
                cs_now = get_battery_saver_status()
                if (st_after is not None and bool(st_after == 1) == want) or (cs_now.get("ok") and bool(cs_now.get("battery_saver_on")) == want):
                    toggle_verified = True
                    break
        text_state = val_txt
    except Exception as exc:
        return {
            "ok": False,
            "verified": False,
            "error": f"Failed toggling Battery Saver: {exc}",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    finally:
        # STRICT RULE: Close Settings ONLY if ULTRON opened it for this task!
        if opened_by_ultron and hwnd:
            closed_by_ultron = _close_settings_hwnd(hwnd, timeout_s=1.2)

    after = get_battery_saver_status()
    win32_matches = bool(after.get("ok") and bool(after.get("battery_saver_on")) == want)
    verified = bool(toggle_verified or win32_matches)
    final_lbl = "On" if want else "Off"
    before_lbl = (
        ("On" if before_toggle_state == 1 else "Off")
        if before_toggle_state in (0, 1)
        else before.get("state", "Unknown")
    )
    changed_actual = bool(verified and toggled_now)
    close_note = (
        "closed Settings"
        if closed_by_ultron
        else ("kept your open Settings" if not opened_by_ultron else "Settings open")
    )

    return {
        "ok": verified,
        "verified": verified,
        "battery_saver_on": bool(after.get("battery_saver_on")) if win32_matches else (want if verified else before.get("battery_saver_on")),
        "before_state": before_lbl,
        "state": after.get("state", final_lbl) if win32_matches else (final_lbl if verified else before_lbl),
        "settings_value_text": text_state,
        "win32_flag_verified": win32_matches,
        "toggle_verified": toggle_verified,
        "settings_opened": opened_by_ultron,
        "settings_closed": closed_by_ultron,
        "preserved_user_settings": not opened_by_ultron,
        "changed": changed_actual,
        "method": "win11_energy_saver_uia+win32",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": (
            (
                f"Battery Saver (Energy Saver) turned {final_lbl} (before={before_lbl}, verified={verified}, {close_note})."
                if changed_actual
                else f"Battery Saver (Energy Saver) is already {final_lbl} (verified={verified}, {close_note})."
            )
            if verified
            else f"Could not verify Battery Saver changed to {final_lbl} (Win32 state={after.get('state')})."
        ),
    }


def _is_window_cloaked(hwnd: int) -> bool:
    """Return True if a Win32 UWP/ApplicationFrameWindow is DWM-cloaked (suspended/hidden, not on screen)."""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes
        cloaked = wintypes.DWORD(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(14),  # DWMWA_CLOAKED
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return (hr == 0) and (int(cloaked.value) != 0)
    except Exception:
        return False


def _find_settings_hwnd() -> int:
    """Fast Win32 lookup for visible, uncloaked Windows 11 Settings top-level window."""
    if sys.platform != "win32":
        return 0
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
                    if not _is_window_cloaked(int(hwnd)):
                        found.append(int(hwnd))
                        return False
        except Exception:
            pass
        return True

    u32.EnumWindows(_cb, 0)
    return found[0] if found else 0


def _maximize_and_focus_settings(hwnd: int) -> bool:
    if not hwnd or sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.ShowWindow(wintypes.HWND(hwnd), 3)  # SW_MAXIMIZE
        try:
            from core.app_readiness import focus_hwnd
            focus_hwnd(hwnd)
        except Exception:
            u32.SetForegroundWindow(wintypes.HWND(hwnd))
        return bool(u32.IsZoomed(wintypes.HWND(hwnd)))
    except Exception:
        return False


def _close_settings_hwnd(hwnd: int, timeout_s: float = 1.5) -> bool:
    if not hwnd or sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE
        deadline = time.monotonic() + max(0.2, timeout_s)
        while time.monotonic() < deadline:
            if (
                not u32.IsWindow(wintypes.HWND(hwnd))
                or not u32.IsWindowVisible(wintypes.HWND(hwnd))
                or _is_window_cloaked(hwnd)
            ):
                return True
            time.sleep(0.05)
        return (not bool(u32.IsWindowVisible(wintypes.HWND(hwnd)))) or _is_window_cloaked(hwnd)
    except Exception:
        return False


def set_night_light_state(turn_on: bool, *, fullscreen: bool = True, auto_close: bool = True) -> dict[str, Any]:
    """Turn Windows 11 Night Light ON or OFF reliably and fast:
      1. Opens `ms-settings:nightlight` directly.
      2. Maximizes Settings to fullscreen immediately (`SW_MAXIMIZE`).
      3. Invokes the EXACT manual Night Light button (`ManualToggleOn_Button` / `ManualToggleOff_Button`)
         — NEVER clicks the Schedule toggle (`AutomaticOnSchedule*`).
      4. Verifies the real state change (button flip + CloudStore readback).
      5. Automatically closes Settings cleanly (`WM_CLOSE`).
    """
    t0 = time.perf_counter()
    want = bool(turn_on)
    before = get_night_light_status()
    want_aid = (
        "SystemSettings_Display_BlueLight_ManualToggleOn_Button"
        if want
        else "SystemSettings_Display_BlueLight_ManualToggleOff_Button"
    )
    opp_aid = (
        "SystemSettings_Display_BlueLight_ManualToggleOff_Button"
        if want
        else "SystemSettings_Display_BlueLight_ManualToggleOn_Button"
    )
    want_lbl = "turn on now" if want else "turn off now"
    opp_lbl = "turn off now" if want else "turn on now"

    hwnd = 0
    maximized = False
    closed = False
    clicked = False
    verified = False
    already_in_state = False
    method = "settings_nightlight_uia"

    try:
        os.startfile("ms-settings:nightlight")  # type: ignore[attr-defined]
        # Fast Win32 poll for Settings window (50ms intervals)
        deadline_win = time.monotonic() + 4.0
        while time.monotonic() < deadline_win:
            hwnd = _find_settings_hwnd()
            if hwnd:
                break
            time.sleep(0.05)

        if hwnd and fullscreen:
            maximized = _maximize_and_focus_settings(hwnd)

        if hwnd:
            from pywinauto import Desktop
            win = Desktop(backend="uia").window(handle=hwnd)

            def _scan_manual_btn():
                for el in win.descendants():
                    try:
                        if str(el.element_info.control_type or "") != "Button":
                            continue
                        aid = str(el.element_info.automation_id or "").strip()
                        nm = str(el.element_info.name or "").strip().lower()
                        if aid == want_aid or nm == want_lbl:
                            return ("want", el)
                        if aid == opp_aid or nm == opp_lbl:
                            return ("already", el)
                    except Exception:
                        continue
                return (None, None)

            # Fast poll for the Night Light button (up to 3.5s on cold Settings launch)
            deadline_btn = time.monotonic() + 3.5
            kind, target_el = None, None
            while time.monotonic() < deadline_btn:
                kind, target_el = _scan_manual_btn()
                if kind is not None:
                    break
                time.sleep(0.08)

            if kind == "already":
                already_in_state = True
                verified = True
            elif kind == "want" and target_el is not None:
                try:
                    target_el.invoke()
                except Exception:
                    r = target_el.element_info.rectangle
                    cx = int((r.left + r.right) / 2)
                    cy = int((r.top + r.bottom) / 2)
                    from core.autonomous_computer_use import get_computer_use_engine
                    get_computer_use_engine().click_at(cx, cy, description=f"Night light {want_lbl}")
                clicked = True

                # Verify button flipped OR CloudStore state updated (fast 60ms poll, <= 1.5s)
                deadline_ver = time.monotonic() + 1.5
                while time.monotonic() < deadline_ver:
                    time.sleep(0.08)
                    k_after, _ = _scan_manual_btn()
                    cs_after = get_night_light_status()
                    if k_after == "already" or (cs_after.get("ok") and bool(cs_after.get("night_light_on")) == want):
                        verified = True
                        break
    except Exception:
        pass
    finally:
        if auto_close and hwnd:
            closed = _close_settings_hwnd(hwnd, timeout_s=1.2)

    after = get_night_light_status()
    if after.get("ok") and bool(after.get("night_light_on")) == want:
        verified = True

    if not verified:
        # Last-resort CloudStore fallback if Settings UIA was completely unavailable
        if before.get("ok"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _NIGHT_LIGHT_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                    blob, rtype = winreg.QueryValueEx(k, "Data")
                    new_blob = _toggle_night_light_blob(bytes(blob), want)
                    winreg.SetValueEx(k, "Data", 0, rtype, new_blob)
                time.sleep(0.12)
                after = get_night_light_status()
                verified = bool(after.get("ok") and bool(after.get("night_light_on")) == want)
                method = "win11_cloudstore_fallback"
            except Exception:
                pass

    final_state = "On" if want else "Off"
    if after.get("ok"):
        final_state = str(after.get("state") or final_state)

    return {
        "ok": verified,
        "verified": verified,
        "method": method,
        "fullscreen_opened": maximized,
        "settings_closed": closed,
        "clicked": clicked,
        "changed": not already_in_state and verified,
        "before_state": before.get("state", "Unknown"),
        "state": final_state,
        "night_light_on": want if verified else after.get("night_light_on"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "message": (
            f"Night Light is already {final_state}."
            if already_in_state
            else f"Turned Night Light {final_state} in fullscreen Settings and closed Settings automatically (verified={verified}, {round((time.perf_counter()-t0)*1000)}ms)."
        ),
    }


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 6 — Windows 11 Mobile Hotspot Control (WinRT TetheringManager + UIA)
# ─────────────────────────────────────────────────────────────────────────────

_PS_WINRT_HOTSPOT_PREAMBLE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime] | Out-Null
[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null
[Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null
"""


def open_mobile_hotspot_settings() -> dict[str, Any]:
    """Open Windows 11 Mobile Hotspot settings page directly."""
    try:
        from core.windows_settings_navigator import navigate_settings_page
        return navigate_settings_page("mobile_hotspot", verify_content=True)
    except Exception:
        try:
            os.startfile("ms-settings:network-mobilehotspot")  # type: ignore[attr-defined]
            return {"ok": True, "uri": "ms-settings:network-mobilehotspot", "message": "Opened Mobile Hotspot settings."}
        except Exception as exc:
            return {"ok": False, "error": f"Failed opening Mobile Hotspot settings: {exc}"}


def get_mobile_hotspot_status() -> dict[str, Any]:
    """Read live Windows 11 Mobile Hotspot state, capability, client count, and icssvc status via WinRT."""
    t0 = time.perf_counter()
    script = _PS_WINRT_HOTSPOT_PREAMBLE + r"""
$svc = Get-Service -Name 'icssvc' -ErrorAction SilentlyContinue
$svcStatus = if ($svc) { $svc.Status.ToString() } else { 'NotFound' }
$profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
if (-not $profile) {
    $profiles = [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles()
    if ($profiles -and $profiles.Count -gt 0) { $profile = $profiles[0] }
}
if (-not $profile) {
    @{
        ok = $false
        supported = $false
        state = 'Unavailable'
        hotspot_on = $false
        service_status = $svcStatus
        error = 'No active internet/network connection profile available to share via Mobile Hotspot.'
    } | ConvertTo-Json -Compress
    exit 0
}
try {
    $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($profile)
    $cap = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::GetTetheringCapabilityFromConnectionProfile($profile).ToString()
    $opState = $mgr.TetheringOperationalState.ToString()
    $cfg = $mgr.GetCurrentAccessPointConfiguration()
    @{
        ok = $true
        supported = ($cap -eq 'Enabled')
        capability = $cap
        state = $opState
        hotspot_on = ($opState -eq 'On')
        ssid = if ($cfg) { $cfg.Ssid } else { '' }
        client_count = [int]$mgr.ClientCount
        max_clients = [int]$mgr.MaxClientCount
        profile_name = $profile.ProfileName
        service_status = $svcStatus
    } | ConvertTo-Json -Compress
} catch {
    @{
        ok = $false
        supported = $false
        state = 'Error'
        hotspot_on = $false
        service_status = $svcStatus
        error = $_.Exception.Message
    } | ConvertTo-Json -Compress
}
"""
    ok, data, err = _run_ps_json(script, timeout_s=12.0)
    if not ok or not isinstance(data, dict):
        return {"ok": False, "supported": False, "hotspot_on": False, "state": "Unknown", "error": err or "Failed querying Windows Mobile Hotspot."}
    data["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    if data.get("ok"):
        st = data.get("state", "Unknown")
        ssid = data.get("ssid", "")
        data["message"] = (
            f"Mobile Hotspot is {st}"
            + (f" (SSID='{ssid}', clients={data.get('client_count', 0)}/{data.get('max_clients', 8)})" if ssid else "")
            + f" [capability={data.get('capability')}, icssvc={data.get('service_status')}]."
        )
    return data


def set_mobile_hotspot_state(turn_on: bool) -> dict[str, Any]:
    """Turn Windows 11 Mobile Hotspot ON or OFF via native WinRT NetworkOperatorTetheringManager
    (zero Admin needed!), with Quick Settings UIA fallback and mandatory real readback verification."""
    t0 = time.perf_counter()
    want = bool(turn_on)
    target_state = "On" if want else "Off"
    before = get_mobile_hotspot_status()
    if before.get("ok") and before.get("state") == target_state:
        return {
            "ok": True,
            "verified": True,
            "method": "winrt_tethering_manager",
            "before_state": before["state"],
            "state": before["state"],
            "hotspot_on": want,
            "changed": False,
            "ssid": before.get("ssid", ""),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"Mobile Hotspot is already {before['state']}" + (f" (SSID='{before.get('ssid')}')" if before.get("ssid") else "") + ".",
        }

    # Check Wi-Fi radio when turning ON (Windows requires Wi-Fi adapter powered on to broadcast hotspot)
    if want:
        wifi_st = get_wifi_status()
        if wifi_st.get("supported") and not wifi_st.get("is_on"):
            return {
                "ok": False,
                "verified": False,
                "state": "Off",
                "hotspot_on": False,
                "error": "Wi-Fi radio is currently OFF. Turn Wi-Fi ON before enabling Mobile Hotspot.",
            }

    method_call = "StartTetheringAsync" if want else "StopTetheringAsync"
    script = _PS_WINRT_HOTSPOT_PREAMBLE + rf"""
$profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
if (-not $profile) {{
    $profiles = [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles()
    if ($profiles -and $profiles.Count -gt 0) {{ $profile = $profiles[0] }}
}}
if (-not $profile) {{
    @{{ ok = $false; state = 'Unavailable'; error = 'No active network connection profile found for Mobile Hotspot.' }} | ConvertTo-Json -Compress
    exit 0
}}
try {{
    $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($profile)
    $cap = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::GetTetheringCapabilityFromConnectionProfile($profile).ToString()
    $before = $mgr.TetheringOperationalState.ToString()
    $opRes = Await ($mgr.{method_call}()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
    $statusStr = $opRes.Status.ToString()
    $errMsg = [string]$opRes.AdditionalErrorMessage
    # Poll until transition completes (up to 6s)
    $deadline = (Get-Date).AddSeconds(6)
    do {{
        Start-Sleep -Milliseconds 300
        $after = $mgr.TetheringOperationalState.ToString()
    }} while (($after -eq 'InTransition' -or $after -ne '{target_state}') -and (Get-Date) -lt $deadline)
    $cfg = $mgr.GetCurrentAccessPointConfiguration()
    $verified = ($after -eq '{target_state}')
    @{{
        ok = $verified
        verified = $verified
        capability = $cap
        api_status = $statusStr
        api_error = $errMsg
        before_state = $before
        state = $after
        hotspot_on = ($after -eq 'On')
        ssid = if ($cfg) {{ $cfg.Ssid }} else {{ '' }}
        client_count = [int]$mgr.ClientCount
        max_clients = [int]$mgr.MaxClientCount
    }} | ConvertTo-Json -Compress
}} catch {{
    @{{ ok = $false; verified = $false; state = 'Error'; hotspot_on = $false; error = $_.Exception.Message }} | ConvertTo-Json -Compress
}}
"""
    ok, data, err = _run_ps_json(script, timeout_s=18.0)
    if ok and isinstance(data, dict) and data.get("verified"):
        data["method"] = "winrt_tethering_manager"
        data["changed"] = data.get("before_state") != data.get("state")
        data["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        data["message"] = (
            f"Mobile Hotspot is now {data['state']} (before={data.get('before_state')}, verified=True"
            + (f", SSID='{data.get('ssid')}'" if data.get("ssid") else "")
            + ")."
        )
        return data

    # Fallback: Windows 11 Quick Settings ('Mobile hotspot' tile) + real WinRT readback verification!
    qs = toggle_quick_setting("Mobile hotspot", desired_on=want)
    time.sleep(0.8)
    after = get_mobile_hotspot_status()
    verified = bool(after.get("ok") and after.get("state") == target_state)
    api_err = ""
    if isinstance(data, dict):
        api_err = str(data.get("api_error") or data.get("error") or data.get("api_status") or "")
    return {
        "ok": verified,
        "verified": verified,
        "method": "quick_settings_uia_fallback" if verified else "winrt_and_uia_failed",
        "before_state": before.get("state", "Unknown"),
        "state": after.get("state", "Unknown"),
        "hotspot_on": bool(after.get("hotspot_on", False)),
        "ssid": after.get("ssid", ""),
        "capability": after.get("capability", ""),
        "quick_settings": qs,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "error": "" if verified else (api_err or err or after.get("error") or f"Mobile Hotspot stayed {after.get('state', 'Unknown')}."),
        "message": (
            f"Mobile Hotspot is now {after.get('state')} (verified=True)."
            if verified
            else f"Could not turn Mobile Hotspot {target_state}: actual state is {after.get('state', 'Unknown')} ({api_err or after.get('capability') or 'adapter/service prevented activation'})."
        ),
    }
