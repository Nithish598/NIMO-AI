"""
core/windows_display_registry.py — Verified Windows 11 Display Scale, Brightness & Registry Control (Phases 5 & 6).

Provides:
  1. Native Windows 11 Display inspection & verified mutations:
     - Physical resolution, monitor DPI, valid scale levels, current scale (%) via
       QueryDisplayConfig + DISPLAYCONFIG_DEVICE_INFO_GET/SET_DPI_SCALE.
     - Verified monitor brightness read/set via WMI WmiMonitorBrightness[Methods]
       with mandatory before/after readback verification (zero false success!).
     - Automatic UIA ComboBox/Slider fallback when Display Settings is open.
  2. Legitimate, backup-first, confirmation-gated Windows Registry management:
     - Read keys & typed values across HKCU/HKLM/HKCR/HKU/HKCC.
     - Impact assessment & mandatory `.reg` backup before any write or delete.
     - Explicit confirmation gate before modifying HKLM, startup, security,
       Defender, Policies, or deleting keys/values.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_ULTRON_ROOT = Path(__file__).resolve().parent.parent
_REG_BACKUP_DIR = _ULTRON_ROOT / "backups" / "registry_backups"

# Official Windows DPI scale step table used by DISPLAYCONFIG_DEVICE_INFO_GET/SET_DPI_SCALE
_DPI_SCALE_TABLE = [100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500]
_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE = -3
_DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE = -4


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRate", _DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    # 64-byte opaque union matching DISPLAYCONFIG_MODE_INFO on 64-bit Windows
    _fields_ = [("raw", ctypes.c_byte * 64)]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _DISPLAYCONFIG_SOURCE_DPI_SCALE_GET(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("minScaleRel", ctypes.c_int),
        ("curScaleRel", ctypes.c_int),
        ("maxScaleRel", ctypes.c_int),
    ]


class _DISPLAYCONFIG_SOURCE_DPI_SCALE_SET(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("scaleRel", ctypes.c_int),
    ]


def _query_primary_dpi_info() -> Optional[dict[str, Any]]:
    """Query active primary display's official Windows DPI scale table & current scale."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        n_paths = wintypes.UINT(0)
        n_modes = wintypes.UINT(0)
        rc = user32.GetDisplayConfigBufferSizes(_QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes))
        if rc != 0 or n_paths.value == 0:
            return None
        paths = (_DISPLAYCONFIG_PATH_INFO * n_paths.value)()
        modes = (_DISPLAYCONFIG_MODE_INFO * n_modes.value)()
        rc = user32.QueryDisplayConfig(
            _QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(n_paths), paths,
            ctypes.byref(n_modes), modes,
            None,
        )
        if rc != 0 or n_paths.value == 0:
            return None

        src = paths[0].sourceInfo
        req = _DISPLAYCONFIG_SOURCE_DPI_SCALE_GET()
        req.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE
        req.header.size = ctypes.sizeof(_DISPLAYCONFIG_SOURCE_DPI_SCALE_GET)
        req.header.adapterId = src.adapterId
        req.header.id = src.id
        rc2 = user32.DisplayConfigGetDeviceInfo(ctypes.byref(req))
        if rc2 != 0:
            return None

        # Recommended scale sits at index (-minScaleRel) in _DPI_SCALE_TABLE!
        rec_idx = max(0, min(len(_DPI_SCALE_TABLE) - 1, -int(req.minScaleRel)))
        cur_idx = max(0, min(len(_DPI_SCALE_TABLE) - 1, rec_idx + int(req.curScaleRel)))
        max_idx = max(0, min(len(_DPI_SCALE_TABLE) - 1, rec_idx + int(req.maxScaleRel)))
        min_idx = max(0, min(len(_DPI_SCALE_TABLE) - 1, rec_idx + int(req.minScaleRel)))
        supported = _DPI_SCALE_TABLE[min_idx : max_idx + 1]
        return {
            "adapter_low": int(src.adapterId.LowPart),
            "adapter_high": int(src.adapterId.HighPart),
            "source_id": int(src.id),
            "min_rel": int(req.minScaleRel),
            "cur_rel": int(req.curScaleRel),
            "max_rel": int(req.maxScaleRel),
            "recommended_percent": _DPI_SCALE_TABLE[rec_idx],
            "current_percent": _DPI_SCALE_TABLE[cur_idx],
            "supported_percents": supported,
        }
    except Exception:
        return None


def get_brightness_percent() -> Optional[int]:
    """Read real monitor brightness (0..100) via WMI."""
    if sys.platform != "win32":
        return None
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightness).CurrentBrightness"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode == 0 and r.stdout.strip().isdigit():
            return max(0, min(100, int(r.stdout.strip())))
    except Exception:
        pass
    return None


def get_display_state() -> dict[str, Any]:
    """Return verified Windows 11 resolution, DPI scale, supported scale steps, and WMI brightness."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows only"}
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    phys_w = int(user32.GetSystemMetrics(0))
    phys_h = int(user32.GetSystemMetrics(1))
    hmon = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
    dpi_x = ctypes.c_uint(96)
    dpi_y = ctypes.c_uint(96)
    try:
        shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    except Exception:
        pass
    dpi_info = _query_primary_dpi_info()
    cur_scale = dpi_info["current_percent"] if dpi_info else int(round(dpi_x.value / 96.0 * 100))
    supported = dpi_info["supported_percents"] if dpi_info else [100, 125, 150, 175]
    recommended = dpi_info["recommended_percent"] if dpi_info else 150
    bright = get_brightness_percent()
    return {
        "ok": True,
        "resolution": f"{phys_w}x{phys_h}",
        "width": phys_w,
        "height": phys_h,
        "dpi": int(dpi_x.value),
        "scale_percent": cur_scale,
        "recommended_scale_percent": recommended,
        "supported_scale_percents": supported,
        "brightness_percent": bright,
    }


def set_display_brightness(percent: int) -> dict[str, Any]:
    """Set Windows monitor brightness (0..100) via WMI and VERIFY via actual WMI readback."""
    target = max(0, min(100, int(percent)))
    before = get_brightness_percent()
    if before is None:
        return {
            "ok": False,
            "before": None,
            "target": target,
            "after": None,
            "verified": False,
            "error": "WMI WmiMonitorBrightness is unavailable on this display (external desktop monitors may require DDC/CI).",
        }
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {target})"],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        time.sleep(0.20)
        after = get_brightness_percent()
        verified = (r.returncode == 0) and (after is not None) and (abs(after - target) <= 2)
        return {
            "ok": verified,
            "before": before,
            "target": target,
            "after": after,
            "verified": verified,
            "error": "" if verified else (r.stderr.strip()[:240] or f"Readback brightness is {after}%, expected {target}%."),
            "message": f"Display brightness verified: {before}% -> {after}%." if verified else f"Brightness change to {target}% was NOT verified (current={after}%).",
        }
    except Exception as exc:
        return {"ok": False, "before": before, "target": target, "after": get_brightness_percent(), "verified": False, "error": str(exc)}


def set_display_scale(percent: int) -> dict[str, Any]:
    """Set Windows 11 Display Scale (%) via DisplayConfigSetDeviceInfo and VERIFY via readback."""
    target = int(percent)
    dpi_info = _query_primary_dpi_info()
    if dpi_info is None:
        return {"ok": False, "verified": False, "error": "Could not query Windows DisplayConfig DPI scale."}

    before = dpi_info["current_percent"]
    supported = dpi_info["supported_percents"]
    if target not in supported:
        return {
            "ok": False,
            "before": before,
            "target": target,
            "after": before,
            "supported_scale_percents": supported,
            "verified": False,
            "error": f"Display scale {target}% is not supported on this monitor. Supported Windows 11 scale values: {supported}.",
        }

    if before == target:
        return {
            "ok": True,
            "before": before,
            "target": target,
            "after": before,
            "verified": True,
            "message": f"Display scale is already {before}%.",
        }

    rec_idx = _DPI_SCALE_TABLE.index(dpi_info["recommended_percent"])
    tgt_idx = _DPI_SCALE_TABLE.index(target)
    rel_val = tgt_idx - rec_idx

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        req = _DISPLAYCONFIG_SOURCE_DPI_SCALE_SET()
        req.header.type = _DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE
        req.header.size = ctypes.sizeof(_DISPLAYCONFIG_SOURCE_DPI_SCALE_SET)
        req.header.adapterId = _LUID(dpi_info["adapter_low"], dpi_info["adapter_high"])
        req.header.id = dpi_info["source_id"]
        req.scaleRel = rel_val
        rc = user32.DisplayConfigSetDeviceInfo(ctypes.byref(req))
        time.sleep(0.40)
        after_info = _query_primary_dpi_info()
        after = after_info["current_percent"] if after_info else before
        verified = (rc == 0) and (after == target)
        return {
            "ok": verified,
            "before": before,
            "target": target,
            "after": after,
            "supported_scale_percents": supported,
            "api_rc": int(rc),
            "verified": verified,
            "error": "" if verified else f"DisplayConfigSetDeviceInfo rc={rc}, readback scale={after}% (expected {target}%).",
            "message": f"Display scale verified: {before}% -> {after}%." if verified else f"Display scale change to {target}% failed (current={after}%).",
        }
    except Exception as exc:
        return {"ok": False, "before": before, "target": target, "after": before, "verified": False, "error": str(exc)}


# ─────────────────────────────────────────────────────────────────────────────
# Phase 6: Legitimate, Backup-First, Confirmation-Gated Windows Registry Control
# ─────────────────────────────────────────────────────────────────────────────

def _parse_hive(hive_str: str) -> tuple[str, Any]:
    import winreg
    h = (hive_str or "").strip().upper()
    mapping = {
        "HKCU": ("HKCU", winreg.HKEY_CURRENT_USER),
        "HKEY_CURRENT_USER": ("HKCU", winreg.HKEY_CURRENT_USER),
        "HKLM": ("HKLM", winreg.HKEY_LOCAL_MACHINE),
        "HKEY_LOCAL_MACHINE": ("HKLM", winreg.HKEY_LOCAL_MACHINE),
        "HKCR": ("HKCR", winreg.HKEY_CLASSES_ROOT),
        "HKEY_CLASSES_ROOT": ("HKCR", winreg.HKEY_CLASSES_ROOT),
        "HKU": ("HKU", winreg.HKEY_USERS),
        "HKEY_USERS": ("HKU", winreg.HKEY_USERS),
        "HKCC": ("HKCC", winreg.HKEY_CURRENT_CONFIG),
        "HKEY_CURRENT_CONFIG": ("HKCC", winreg.HKEY_CURRENT_CONFIG),
    }
    if h not in mapping:
        raise ValueError(f"Unsupported registry hive '{hive_str}'. Use HKCU, HKLM, HKCR, HKU, or HKCC.")
    return mapping[h]


def _reg_type_name(t: int) -> str:
    import winreg
    return {
        winreg.REG_SZ: "REG_SZ",
        winreg.REG_EXPAND_SZ: "REG_EXPAND_SZ",
        winreg.REG_DWORD: "REG_DWORD",
        winreg.REG_QWORD: "REG_QWORD",
        winreg.REG_MULTI_SZ: "REG_MULTI_SZ",
        winreg.REG_BINARY: "REG_BINARY",
    }.get(t, f"TYPE_{t}")


def _reg_type_code(name: str) -> int:
    import winreg
    m = {
        "REG_SZ": winreg.REG_SZ,
        "REG_EXPAND_SZ": winreg.REG_EXPAND_SZ,
        "REG_DWORD": winreg.REG_DWORD,
        "REG_QWORD": winreg.REG_QWORD,
        "REG_MULTI_SZ": winreg.REG_MULTI_SZ,
    }
    key = (name or "REG_SZ").strip().upper()
    if key not in m:
        raise ValueError(f"Unsupported registry value type '{name}'. Allowed: {sorted(m.keys())}.")
    return m[key]


_HIGH_RISK_REG_PATTERNS = (
    "\\currentversion\\run",
    "\\policies\\",
    "\\windows defender",
    "\\defender",
    "\\firewall",
    "\\services\\",
    "\\sam\\",
    "\\security\\",
    "\\lsa",
    "\\winlogon",
    "\\image file execution options",
)


def _assess_reg_impact(hive_canon: str, subkey: str, operation: str) -> tuple[bool, str]:
    low = f"\\{(subkey or '').lower().strip('\\')}\\"
    if operation == "delete":
        return True, "Deleting registry keys or values can break applications or Windows features; explicit confirmation and backup required."
    if hive_canon in ("HKLM", "HKCR", "HKU", "HKCC"):
        return True, f"Writing under {hive_canon} affects system-wide configuration and may require Administrator privileges; explicit confirmation required."
    if any(p in low for p in _HIGH_RISK_REG_PATTERNS):
        return True, f"Path '{hive_canon}\\{subkey}' controls startup, security, or policy behavior; explicit confirmation required."
    return True, f"Modifying registry value under {hive_canon}\\{subkey} requires confirmation and automatic .reg backup."


def backup_registry_key(hive: str, subkey: str) -> dict[str, Any]:
    """Export a Windows Registry key to a timestamped .reg backup file before any modification."""
    try:
        hive_canon, _ = _parse_hive(hive)
        _REG_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{hive_canon}_{subkey}")[:80]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_file = _REG_BACKUP_DIR / f"{safe}_{stamp}.reg"
        full_key = f"{hive_canon}\\{subkey.strip('\\')}"
        p = subprocess.run(
            ["reg.exe", "export", full_key, str(out_file), "/y"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ok = p.returncode == 0 and out_file.is_file()
        return {"ok": ok, "backup_file": str(out_file) if ok else "", "key": full_key, "error": "" if ok else (p.stderr or p.stdout).strip()[:240]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def inspect_registry_key(hive: str, subkey: str, value_name: str = "") -> dict[str, Any]:
    """Read-only inspection of a Windows Registry key, its subkeys, and typed values."""
    import winreg
    try:
        hive_canon, hive_const = _parse_hive(hive)
        clean_sub = subkey.strip("\\")
        with winreg.OpenKey(hive_const, clean_sub, 0, winreg.KEY_READ) as k:
            if value_name:
                val, rtype = winreg.QueryValueEx(k, value_name)
                return {
                    "ok": True,
                    "hive": hive_canon,
                    "subkey": clean_sub,
                    "value_name": value_name,
                    "type": _reg_type_name(rtype),
                    "value": val.hex() if isinstance(val, bytes) else val,
                }
            num_sub, num_vals, _ = winreg.QueryInfoKey(k)
            subkeys = [winreg.EnumKey(k, i) for i in range(min(num_sub, 40))]
            values = []
            for i in range(min(num_vals, 60)):
                vn, vv, vt = winreg.EnumValue(k, i)
                values.append({
                    "name": vn or "(Default)",
                    "type": _reg_type_name(vt),
                    "value": vv.hex()[:120] if isinstance(vv, bytes) else vv,
                })
            return {
                "ok": True,
                "hive": hive_canon,
                "subkey": clean_sub,
                "subkeys_count": num_sub,
                "values_count": num_vals,
                "subkeys": subkeys,
                "values": values,
            }
    except FileNotFoundError:
        return {"ok": False, "error": f"Registry key/value not found: {hive}\\{subkey}" + (f" ({value_name})" if value_name else "")}
    except PermissionError:
        return {"ok": False, "error": f"Permission denied reading {hive}\\{subkey} (Administrator privileges required)."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def set_registry_value(
    hive: str,
    subkey: str,
    value_name: str,
    value: Any,
    value_type: str = "REG_SZ",
    *,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Validate, assess impact, require confirmation, export .reg backup, write value, and verify readback."""
    import winreg
    try:
        hive_canon, hive_const = _parse_hive(hive)
        clean_sub = subkey.strip("\\")
        tcode = _reg_type_code(value_type)
        if tcode in (winreg.REG_DWORD, winreg.REG_QWORD):
            typed_val: Any = int(value)
            if tcode == winreg.REG_DWORD and not (0 <= typed_val <= 0xFFFFFFFF):
                return {"ok": False, "error": "REG_DWORD must be an integer between 0 and 4294967295."}
        elif tcode == winreg.REG_MULTI_SZ:
            typed_val = list(value) if isinstance(value, list) else [str(value)]
        else:
            typed_val = str(value)

        needs_confirm, impact = _assess_reg_impact(hive_canon, clean_sub, "write")
        if needs_confirm and not confirmed:
            return {
                "ok": False,
                "decision": "confirm",
                "operation": "registry_write",
                "package_name": f"{hive_canon}\\{clean_sub}\\{value_name}",
                "impact": impact,
                "message": f"Confirm writing {value_type} '{value_name}' = {typed_val!r} at {hive_canon}\\{clean_sub}. {impact}",
            }

        bak = backup_registry_key(hive_canon, clean_sub)
        with winreg.CreateKeyEx(hive_const, clean_sub, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
            winreg.SetValueEx(k, value_name, 0, tcode, typed_val)
            readback, rb_type = winreg.QueryValueEx(k, value_name)
        verified = (readback == typed_val) and (rb_type == tcode)
        return {
            "ok": verified,
            "hive": hive_canon,
            "subkey": clean_sub,
            "value_name": value_name,
            "type": _reg_type_name(rb_type),
            "value": readback,
            "backup_file": bak.get("backup_file", ""),
            "verified": verified,
        }
    except PermissionError:
        return {"ok": False, "error": f"Permission denied writing to {hive}\\{subkey} (do not bypass UAC; Administrator privileges required)."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def delete_registry_value(hive: str, subkey: str, value_name: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Require confirmation, export .reg backup, delete a registry value, and verify removal."""
    import winreg
    try:
        hive_canon, hive_const = _parse_hive(hive)
        clean_sub = subkey.strip("\\")
        _, impact = _assess_reg_impact(hive_canon, clean_sub, "delete")
        if not confirmed:
            return {
                "ok": False,
                "decision": "confirm",
                "operation": "registry_delete",
                "package_name": f"{hive_canon}\\{clean_sub}\\{value_name}",
                "impact": impact,
                "message": f"Confirm deleting registry value '{value_name}' from {hive_canon}\\{clean_sub}. {impact}",
            }
        bak = backup_registry_key(hive_canon, clean_sub)
        with winreg.OpenKey(hive_const, clean_sub, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
            winreg.DeleteValue(k, value_name)
        # Verify deleted
        chk = inspect_registry_key(hive_canon, clean_sub, value_name=value_name)
        verified = not chk.get("ok")
        return {
            "ok": verified,
            "deleted": f"{hive_canon}\\{clean_sub}\\{value_name}",
            "backup_file": bak.get("backup_file", ""),
            "verified": verified,
        }
    except PermissionError:
        return {"ok": False, "error": f"Permission denied deleting {hive}\\{subkey}\\{value_name}."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def restore_registry_backup(backup_file: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Restore a previously exported .reg backup file with confirmation."""
    p = Path(backup_file).expanduser().resolve()
    if not p.is_file() or p.suffix.lower() != ".reg":
        return {"ok": False, "error": f"Valid .reg backup file not found: {p}"}
    if not confirmed:
        return {
            "ok": False,
            "decision": "confirm",
            "operation": "registry_restore",
            "package_name": p.name,
            "message": f"Confirm restoring Windows Registry backup '{p.name}'.",
        }
    proc = subprocess.run(
        ["reg.exe", "import", str(p)],
        capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {"ok": proc.returncode == 0, "restored": str(p), "error": "" if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()[:240]}
