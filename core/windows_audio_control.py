"""
core/windows_audio_control.py — PHASE 27: Precise Windows 11 Volume & Sound Control.

Replaces the broken dB-math (`20*log10`) and blind-toggle (`pyautogui.press('volumemute')`)
implementation with true Windows Core Audio (`IAudioEndpointVolume` scalar 0.0..1.0 +
`SetMute(bool)` + separate `eRender` speaker / `eCapture` microphone endpoints).

Guarantees:
  - Exact integer percentages 0..100 (Set volume to 50 -> Windows slider reads 50%, not 67%!).
  - Exact Mute vs Unmute (never toggles the opposite state!).
  - Relative increase/decrease (`+delta` / `-delta`) computed from real live level.
  - Strict separation of speaker volume, mute state, and microphone input level.
  - Device discovery (output speakers & input microphones).
  - Readback verification after every adjustment.
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from ctypes import POINTER, cast
from typing import Any, Optional

_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE_SIGNED = -2147417850
_RPC_E_CHANGED_MODE_UNSIGNED = 0x80010106

_VOLUME_WORDS: dict[str, int] = {
    "zero": 0, "minimum": 0, "min": 0, "lowest": 0, "silent": 0, "mute": 0,
    "quarter": 25,
    "half": 50, "mid": 50, "middle": 50,
    "full": 100, "maximum": 100, "max": 100, "highest": 100, "hundred": 100,
}


def parse_volume_value(raw: Any, default: int = 50) -> int:
    """Parse integer, percentage string ('50%', '50 la vai'), or word ('minimum', 'maximum', 'half')."""
    if raw is None:
        return max(0, min(100, int(default)))
    if isinstance(raw, (int, float)):
        return max(0, min(100, int(round(float(raw)))))
    s = str(raw).strip().lower()
    if not s:
        return max(0, min(100, int(default)))
    for word, val in _VOLUME_WORDS.items():
        if re.search(rf"\b{word}\b", s):
            return val
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if m:
        return max(0, min(100, int(round(float(m.group(0))))))
    return max(0, min(100, int(default)))


def _with_com(fn):
    """Run a Core Audio COM callback safely on ANY thread (STA, MTA, PyQt6, asyncio executor).

    Fixes the `OSError: [WinError -2147417850] Cannot change thread mode after it is set`
    (`RPC_E_CHANGED_MODE`) failure when called from MTA worker threads: when COM is already
    initialized in another apartment model on this thread, reuse it without calling CoUninitialize.
    """
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows Core Audio is only supported on Windows."}
    ole32 = ctypes.windll.ole32
    hr = int(ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
    hr_u = hr & 0xFFFFFFFF
    need_uninit = hr_u in (0, 1)  # S_OK or S_FALSE
    if not need_uninit and hr != _RPC_E_CHANGED_MODE_SIGNED and hr_u != _RPC_E_CHANGED_MODE_UNSIGNED:
        raise OSError(hr, f"CoInitializeEx failed with HRESULT 0x{hr_u:08X}")
    try:
        return fn()
    finally:
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def _get_endpoint_volume(flow: str = "output"):
    """Return (IAudioEndpointVolume pointer, device_friendly_name) for 'output' (speakers) or 'input' (microphone)."""
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, EDataFlow, ERole, IAudioEndpointVolume

    if flow == "input":
        enumerator = AudioUtilities.GetDeviceEnumerator()
        dev = enumerator.GetDefaultAudioEndpoint(EDataFlow.eCapture.value, ERole.eConsole.value)
        interface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(interface, POINTER(IAudioEndpointVolume))
        friendly = "Default Microphone"
        try:
            for d in AudioUtilities.GetAllDevices():
                if d.id == dev.GetId():
                    friendly = d.FriendlyName or friendly
                    break
        except Exception:
            pass
        return vol, friendly

    # Output speakers (default eRender console endpoint)
    speakers = AudioUtilities.GetSpeakers()
    if hasattr(speakers, "EndpointVolume"):
        vol = speakers.EndpointVolume
    else:
        interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(interface, POINTER(IAudioEndpointVolume))
    friendly = getattr(speakers, "FriendlyName", None) or "Default Output Device"
    return vol, friendly


def get_audio_state(flow: str = "output") -> dict[str, Any]:
    """Read current exact percentage (0..100) and mute state from Core Audio."""
    t0 = time.perf_counter()

    def _run():
        vol, dev_name = _get_endpoint_volume(flow)
        scalar = float(vol.GetMasterVolumeLevelScalar())
        pct = max(0, min(100, int(round(scalar * 100.0))))
        muted = bool(vol.GetMute())
        return {
            "ok": True,
            "flow": flow,
            "device": dev_name,
            "volume_percent": pct,
            "muted": muted,
            "scalar": round(scalar, 4),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    try:
        return _with_com(_run)
    except Exception as exc:
        return {"ok": False, "flow": flow, "error": f"Failed reading {flow} audio state: {exc}"}


def set_volume_percent(percent: Any, *, flow: str = "output", auto_unmute: bool = False) -> dict[str, Any]:
    """Set exact speaker or microphone volume (0..100) using Core Audio scalar API, verify readback, and retry once safely."""
    t0 = time.perf_counter()
    target = parse_volume_value(percent, default=50)

    def _run():
        vol, dev_name = _get_endpoint_volume(flow)
        before = max(0, min(100, int(round(float(vol.GetMasterVolumeLevelScalar()) * 100.0))))
        before_mute = bool(vol.GetMute())
        vol.SetMasterVolumeLevelScalar(target / 100.0, None)
        if auto_unmute and target > 0 and before_mute:
            vol.SetMute(0, None)
        after = max(0, min(100, int(round(float(vol.GetMasterVolumeLevelScalar()) * 100.0))))
        after_mute = bool(vol.GetMute())
        verified = abs(after - target) <= 1
        return {
            "ok": verified,
            "verified": verified,
            "flow": flow,
            "device": dev_name,
            "before_percent": before,
            "target_percent": target,
            "volume_percent": after,
            "muted": after_mute,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"{'Speaker' if flow == 'output' else 'Microphone'} volume set to {after}% (before={before}%, muted={after_mute}).",
        }

    last_err = ""
    for attempt in range(2):
        try:
            res = _with_com(_run)
            if res.get("ok"):
                res["attempts"] = attempt + 1
                return res
            last_err = str(res.get("error") or f"Readback {res.get('volume_percent')}% != target {target}%")
        except Exception as exc:
            last_err = str(exc)
        if attempt == 0:
            time.sleep(0.06)
    return {"ok": False, "verified": False, "flow": flow, "target_percent": target, "error": f"Failed setting {flow} volume to {target}%: {last_err}"}


def change_volume_relative(delta: Any, *, flow: str = "output") -> dict[str, Any]:
    """Increase (+delta) or decrease (-delta) volume relative to current level and verify readback."""
    d_int = int(round(float(delta))) if isinstance(delta, (int, float)) else int(re.search(r"-?\d+", str(delta or "10")).group(0))
    cur = get_audio_state(flow=flow)
    if not cur.get("ok"):
        # Retry once in case audio device just switched
        time.sleep(0.06)
        cur = get_audio_state(flow=flow)
        if not cur.get("ok"):
            return cur
    before = int(cur["volume_percent"])
    target = max(0, min(100, before + d_int))
    res = set_volume_percent(target, flow=flow, auto_unmute=(d_int > 0))
    res["delta"] = d_int
    return res


def set_mute_state(muted: bool, *, flow: str = "output") -> dict[str, Any]:
    """Explicitly mute (True) or unmute (False) — NEVER blindly toggles! Verifies readback with safe retry."""
    t0 = time.perf_counter()
    want = bool(muted)

    def _run():
        vol, dev_name = _get_endpoint_volume(flow)
        before_mute = bool(vol.GetMute())
        vol.SetMute(1 if want else 0, None)
        after_mute = bool(vol.GetMute())
        pct = max(0, min(100, int(round(float(vol.GetMasterVolumeLevelScalar()) * 100.0))))
        verified = (after_mute == want)
        return {
            "ok": verified,
            "verified": verified,
            "flow": flow,
            "device": dev_name,
            "before_muted": before_mute,
            "muted": after_mute,
            "volume_percent": pct,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "message": f"{'Speaker' if flow == 'output' else 'Microphone'} {'muted' if after_mute else 'unmuted'} (volume={pct}%).",
        }

    last_err = ""
    for attempt in range(2):
        try:
            res = _with_com(_run)
            if res.get("ok"):
                res["attempts"] = attempt + 1
                return res
            last_err = str(res.get("error") or f"Mute state did not match {want}")
        except Exception as exc:
            last_err = str(exc)
        if attempt == 0:
            time.sleep(0.06)
    return {"ok": False, "verified": False, "flow": flow, "error": f"Failed setting {flow} mute={want}: {last_err}"}


def list_audio_devices() -> dict[str, Any]:
    """Enumerate active Windows audio output (speakers/headphones) and input (microphone) devices."""
    t0 = time.perf_counter()

    def _run():
        from pycaw.pycaw import AudioUtilities, AudioDeviceState, EDataFlow
        outputs: list[dict[str, Any]] = []
        inputs: list[dict[str, Any]] = []
        all_devs = AudioUtilities.GetAllDevices()
        for d in all_devs:
            if d.state != AudioDeviceState.Active:
                continue
            item = {
                "id": d.id,
                "name": d.FriendlyName or "Unknown Device",
                "state": "active",
            }
            # Identify flow via device ID prefix ({0.0.0. -> render/output, {0.0.1. -> capture/input)
            did = str(d.id or "")
            if did.startswith("{0.0.1."):
                inputs.append(item)
            elif did.startswith("{0.0.0."):
                outputs.append(item)
            else:
                outputs.append(item)
        return {
            "ok": True,
            "output_devices": outputs,
            "input_devices": inputs,
            "output_count": len(outputs),
            "input_count": len(inputs),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    try:
        return _with_com(_run)
    except Exception as exc:
        return {"ok": False, "error": f"Failed enumerating audio devices: {exc}"}


def open_sound_settings(section: str = "sound") -> dict[str, Any]:
    """Open Windows Sound, Microphone, or Output/Speaker Settings page."""
    sec = (section or "sound").strip().lower()
    uri_map = {
        "sound": "ms-settings:sound",
        "speakers": "ms-settings:sound",
        "output": "ms-settings:sound",
        "microphone": "ms-settings:sound",
        "mic": "ms-settings:sound",
        "mic_privacy": "ms-settings:privacy-microphone",
        "volume_mixer": "ms-settings:apps-volume",
    }
    uri = uri_map.get(sec, "ms-settings:sound")
    try:
        os.startfile(uri)  # type: ignore[attr-defined]
        return {"ok": True, "uri": uri, "section": sec, "message": f"Opened Windows Sound settings ({uri})."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed opening sound settings ({uri}): {exc}"}
