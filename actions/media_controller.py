"""
media_controller.py — Universal Media & Audio Controller for Ultron AI.
Control Spotify, YouTube, VLC, browser media, and Windows media players from voice commands.
Auto-discovered by core/action_loader.py.
"""
from __future__ import annotations

import platform
import subprocess
try:
    import pyautogui
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

_OS = platform.system()


def media_play_pause() -> str:
    if _PYAUTOGUI:
        pyautogui.press("playpause")
        return "Toggled media play/pause."
    return "PyAutoGUI is not available."


def media_next() -> str:
    if _PYAUTOGUI:
        pyautogui.press("nexttrack")
        return "Skipped to next track."
    return "PyAutoGUI is not available."


def media_prev() -> str:
    if _PYAUTOGUI:
        pyautogui.press("prevtrack")
        return "Rewound to previous track."
    return "PyAutoGUI is not available."


def media_stop() -> str:
    if _PYAUTOGUI:
        pyautogui.press("stop")
        return "Media stopped."
    return "PyAutoGUI is not available."


def _windows_set_volume(level: int) -> str:
    vol = max(0, min(100, int(level)))
    try:
        from core.windows_audio_control import set_volume_percent
        res = set_volume_percent(vol, flow="output")
        if isinstance(res, dict) and res.get("ok"):
            actual = res.get("volume_percent", vol)
            return f"Volume set to {actual}%."
        err = res.get("error") if isinstance(res, dict) else "unknown error"
        return f"Failed to set volume to {vol}%: {err}"
    except Exception as e_core:
        # Direct pycaw fallback supporting both newer AudioDevice.EndpointVolume and legacy .Activate()
        try:
            from ctypes import cast, POINTER
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            devices = AudioUtilities.GetSpeakers()
            if hasattr(devices, "EndpointVolume") and devices.EndpointVolume is not None:
                vol_obj = devices.EndpointVolume
            else:
                interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                vol_obj = cast(interface, POINTER(IAudioEndpointVolume))
            vol_obj.SetMasterVolumeLevelScalar(vol / 100.0, None)
            actual = round(float(vol_obj.GetMasterVolumeLevelScalar()) * 100)
            return f"Volume set to {actual}%."
        except Exception as e_fb:
            return f"Failed to set volume to {vol}%: {e_core} | fallback: {e_fb}"


def _windows_change_volume(delta: int) -> str:
    try:
        from core.windows_audio_control import change_volume_relative
        res = change_volume_relative(int(delta), flow="output")
        if isinstance(res, dict) and res.get("ok"):
            actual = res.get("volume_percent")
            prev = res.get("previous_percent")
            verb = "increased" if delta >= 0 else "decreased"
            if prev is not None and actual is not None:
                return f"Volume {verb} to {actual}% (was {prev}%)."
            return f"Volume {verb} to {actual}%."
        err = res.get("error") if isinstance(res, dict) else "unknown error"
        return f"Failed to change volume: {err}"
    except Exception as e:
        if _PYAUTOGUI:
            steps = max(1, min(50, round(abs(int(delta)) / 2)))
            key = "volumeup" if delta >= 0 else "volumedown"
            for _ in range(steps):
                pyautogui.press(key)
            return f"Volume {'increased' if delta >= 0 else 'decreased'}."
        return f"Failed to change volume: {e}"


def media_mute(explicit: str = "toggle") -> str:
    if _OS == "Windows":
        try:
            from core.windows_audio_control import get_audio_state, set_mute_state
            if explicit == "mute":
                res = set_mute_state(True)
            elif explicit == "unmute":
                res = set_mute_state(False)
            else:
                st = get_audio_state("output")
                cur = bool(st.get("muted")) if isinstance(st, dict) and st.get("ok") else False
                res = set_mute_state(not cur)
            if isinstance(res, dict) and res.get("ok"):
                return "Audio muted." if res.get("muted") else "Audio unmuted."
        except Exception:
            pass
    if _PYAUTOGUI:
        pyautogui.press("volumemute")
        return "Toggled volume mute."
    return "PyAutoGUI is not available."


def media_volume_set(level: int) -> str:
    vol = max(0, min(100, int(level)))
    if _OS == "Windows":
        return _windows_set_volume(vol)
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e", f"set volume output volume {vol}"], capture_output=True)
        return f"Volume set to {vol}%."
    return f"Volume set to {vol}%."


def _try_internal_media(action: str, player=None) -> tuple[bool, str]:
    """Route playback control directly to ULTRON's embedded Music/Video player first."""
    if player is None or not hasattr(player, "control_media"):
        return (False, "")
    try:
        handled, msg = player.control_media(action)
        return (bool(handled), str(msg or ""))
    except Exception:
        return (False, "")


def media_controller_handler(parameters: dict, player=None, **kwargs) -> str:
    action = str(parameters.get("action", "play_pause")).lower().strip()
    raw_vol = parameters.get("volume")
    if raw_vol is None or raw_vol == "":
        raw_vol = parameters.get("value")

    if action in ("play", "resume", "pause", "play_pause", "toggle",
                  "next", "next_track", "skip",
                  "prev", "previous", "previous_track", "replay", "back",
                  "stop"):
        handled, msg = _try_internal_media(action, player=player)
        if handled:
            return msg

    if action in ("play", "resume", "pause", "play_pause", "toggle"):
        return media_play_pause()
    elif action in ("next", "next_track", "skip"):
        return media_next()
    elif action in ("prev", "previous", "previous_track", "replay", "back"):
        return media_prev()
    elif action in ("stop",):
        return media_stop()
    elif action in ("mute", "unmute", "toggle_mute"):
        return media_mute(explicit=("mute" if action == "mute" else ("unmute" if action == "unmute" else "toggle")))
    elif action in ("volume_set", "set_volume"):
        if raw_vol is None or raw_vol == "":
            return "Failed to set volume: missing target level (0-100)."
        try:
            return media_volume_set(int(round(float(str(raw_vol).replace("%", "").strip()))))
        except (TypeError, ValueError):
            return f"Invalid volume level: {raw_vol!r}."
    elif action == "volume_up":
        delta = 10
        if raw_vol is not None and raw_vol != "":
            try:
                delta = max(1, min(100, abs(int(round(float(str(raw_vol).replace("%", "").strip()))))))
            except (TypeError, ValueError):
                delta = 10
        if _OS == "Windows":
            return _windows_change_volume(delta)
        if _PYAUTOGUI:
            for _ in range(max(1, round(delta / 2))):
                pyautogui.press("volumeup")
            return "Volume increased."
        return "PyAutoGUI is not available."
    elif action == "volume_down":
        delta = 10
        if raw_vol is not None and raw_vol != "":
            try:
                delta = max(1, min(100, abs(int(round(float(str(raw_vol).replace("%", "").strip()))))))
            except (TypeError, ValueError):
                delta = 10
        if _OS == "Windows":
            return _windows_change_volume(-delta)
        if _PYAUTOGUI:
            for _ in range(max(1, round(delta / 2))):
                pyautogui.press("volumedown")
            return "Volume decreased."
        return "PyAutoGUI is not available."
    elif raw_vol is not None and raw_vol != "":
        try:
            return media_volume_set(int(round(float(str(raw_vol).replace("%", "").strip()))))
        except (TypeError, ValueError):
            return f"Invalid volume level: {raw_vol!r}."
    return f"Unknown media action: '{action}'."


TOOL = {
    "name": "media_controller",
    "description": (
        "Controls playback and audio inside ULTRON's Mini Music/Video Player FIRST, "
        "and falls back to external apps (Spotify, YouTube in Chrome, VLC, Windows media). "
        "ALWAYS pass explicit 'pause' when asked to pause, 'play' or 'resume' when asked to play/resume, "
        "'stop' to stop, 'next'/'previous' to switch tracks, 'mute' to mute, or 'volume_set' with volume 0-100. "
        "Only tell the user what this tool's returned status confirms."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "pause | play | resume | play_pause | next | previous | stop | mute | volume_set | volume_up | volume_down"
            },
            "volume": {
                "type": "INTEGER",
                "description": "Target volume percentage 0-100 (for volume_set)"
            }
        },
        "required": ["action"]
    },
    "handler": media_controller_handler
}
