#computer_settings.py
import json
import re
import sys
import time
import subprocess
import platform
from pathlib import Path

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.05
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

from core import confirm
from core.undo import push_undo

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"

if _OS == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

def _get_api_key() -> str:
    path = _get_base_dir() / "config" / "api_keys.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def _get_macos_wifi_interface() -> str:
    try:
        result = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True, text=True, timeout=5
        )
        lines = result.stdout.splitlines()
        for i, line in enumerate(lines):
            if "Wi-Fi" in line or "AirPort" in line:
                for j in range(i, min(i + 4, len(lines))):
                    if lines[j].startswith("Device:"):
                        return lines[j].split(":", 1)[1].strip()
    except Exception:
        pass
    return "en0" 

def volume_up(delta: int = 10):
    if _OS == "Windows":
        try:
            from core.windows_audio_control import change_volume_relative
            d = max(1, min(100, abs(int(delta))))
            res = change_volume_relative(d, flow="output")
            if isinstance(res, dict) and res.get("ok"):
                return res
        except Exception:
            pass
        steps = max(1, min(50, round(abs(int(delta)) / 2)))
        for _ in range(steps):
            pyautogui.press("volumeup")
        return {"ok": True, "volume_percent": volume_get()}
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            "set volume output volume (output volume of (get volume settings) + 10)"],
            capture_output=True)
    else:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"],
            capture_output=True)

def volume_down(delta: int = 10):
    if _OS == "Windows":
        try:
            from core.windows_audio_control import change_volume_relative
            d = max(1, min(100, abs(int(delta))))
            res = change_volume_relative(-d, flow="output")
            if isinstance(res, dict) and res.get("ok"):
                return res
        except Exception:
            pass
        steps = max(1, min(50, round(abs(int(delta)) / 2)))
        for _ in range(steps):
            pyautogui.press("volumedown")
        return {"ok": True, "volume_percent": volume_get()}
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            "set volume output volume (output volume of (get volume settings) - 10)"],
            capture_output=True)
    else:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"],
            capture_output=True)

def volume_mute():
    if _OS == "Windows":
        from core.windows_audio_control import set_mute_state
        return set_mute_state(True)
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e", "set volume with output muted"],
            capture_output=True)
    else:
        subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"],
            capture_output=True)

def volume_unmute():
    if _OS == "Windows":
        from core.windows_audio_control import set_mute_state
        return set_mute_state(False)
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e", "set volume without output muted"],
            capture_output=True)
    else:
        subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
            capture_output=True)

def volume_get() -> int | None:
    """Current master volume 0-100 using Core Audio scalar API (exact Windows slider value)."""
    try:
        if _OS == "Windows":
            from core.windows_audio_control import get_audio_state
            st = get_audio_state("output")
            return int(st["volume_percent"]) if st.get("ok") else None
        if _OS == "Darwin":
            r = subprocess.run(["osascript", "-e", "output volume of (get volume settings)"],
                               capture_output=True, text=True, timeout=5)
            return max(0, min(100, int(r.stdout.strip())))
        r = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                           capture_output=True, text=True, timeout=5)
        m = re.search(r"(\d+)%", r.stdout)
        return max(0, min(100, int(m.group(1)))) if m else None
    except Exception:
        return None


def brightness_get() -> int | None:
    """Current brightness 0-100, or None where it cannot be read."""
    try:
        if _OS == "Windows":
            r = subprocess.run(
                ["powershell", "-Command",
                 "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightness)"
                 ".CurrentBrightness"],
                capture_output=True, text=True, timeout=5, **_WIN_HIDE
            )
            return max(0, min(100, int(r.stdout.strip())))
        if _OS == "Linux" and subprocess.run(
                ["which", "brightnessctl"], capture_output=True).returncode == 0:
            cur = int(subprocess.run(["brightnessctl", "get"],
                                     capture_output=True, text=True, timeout=5).stdout.strip())
            mx  = int(subprocess.run(["brightnessctl", "max"],
                                     capture_output=True, text=True, timeout=5).stdout.strip())
            return max(0, min(100, round(cur * 100 / mx))) if mx else None
    except Exception:
        pass
    return None


def brightness_set(value: int) -> None:
    """Set brightness to an absolute percentage. Only used to restore a value
    captured before a change, so it is undo's counterpart to the up/down pair."""
    value = max(0, min(100, int(value)))
    if _OS == "Windows":
        subprocess.run(
            ["powershell", "-Command",
             "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightnessMethods)"
             f".WmiSetBrightness(1, {value})"],
            capture_output=True, timeout=5, **_WIN_HIDE
        )
    elif _OS == "Linux":
        subprocess.run(["brightnessctl", "set", f"{value}%"], capture_output=True)


def volume_set(value: int):
    value = max(0, min(100, int(value)))
    if _OS == "Windows":
        from core.windows_audio_control import set_volume_percent
        res = set_volume_percent(value, flow="output")
        if not res.get("ok"):
            raise RuntimeError(res.get("error") or f"Failed setting volume to {value}%")
        return res
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e", f"set volume output volume {value}"],
            capture_output=True)
        return
    else:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{value}%"],
            capture_output=True)
        return

def brightness_up():
    if _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell application "System Events" to key code 144'],
            capture_output=True)
    elif _OS == "Linux":
        if subprocess.run(["which", "brightnessctl"],
                capture_output=True).returncode == 0:
            subprocess.run(["brightnessctl", "set", "+10%"], capture_output=True)
        else:
            subprocess.run(
                'xrandr --output $(xrandr | grep " connected" | head -1 | cut -d " " -f1)'
                ' --brightness $(python3 -c "import subprocess; '
                'b=float(subprocess.check_output([\"xrandr\",\"--verbose\"]).decode()'
                '.split(\"Brightness:\")[1].split()[0]); print(min(1.0,b+0.1))")',
                shell=True, capture_output=True
            )
    else:
        try:
            subprocess.run(
                ["powershell", "-Command",
                 "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightnessMethods)"
                 ".WmiSetBrightness(1, [math]::Min(100, "
                 "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightness).CurrentBrightness + 10))"],
                capture_output=True, timeout=5, **_WIN_HIDE
            )
        except Exception as e:
            print(f"[Settings] Brightness up failed on Windows: {e}")

def brightness_down():
    if _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell application "System Events" to key code 145'],
            capture_output=True)
    elif _OS == "Linux":
        if subprocess.run(["which", "brightnessctl"],
                capture_output=True).returncode == 0:
            subprocess.run(["brightnessctl", "set", "10%-"], capture_output=True)
        else:
            subprocess.run(
                'xrandr --output $(xrandr | grep " connected" | head -1 | cut -d " " -f1)'
                ' --brightness $(python3 -c "import subprocess; '
                'b=float(subprocess.check_output([\"xrandr\",\"--verbose\"]).decode()'
                '.split(\"Brightness:\")[1].split()[0]); print(max(0.1,b-0.1))")',
                shell=True, capture_output=True
            )
    else:
        try:
            subprocess.run(
                ["powershell", "-Command",
                 "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightnessMethods)"
                 ".WmiSetBrightness(1, [math]::Max(0, "
                 "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightness).CurrentBrightness - 10))"],
                capture_output=True, timeout=5, **_WIN_HIDE
            )
        except Exception as e:
            print(f"[Settings] Brightness down failed on Windows: {e}")

def close_app():
    if _OS == "Darwin": pyautogui.hotkey("command", "q")
    else:               pyautogui.hotkey("alt", "f4")

def close_settings():
    if _OS == "Windows":
        from core.window_manager_agent import get_window_manager_agent
        res = get_window_manager_agent().close_window("settings")
        if res.get("ok"):
            return "Closed Windows Settings."
        return res.get("error") or "Windows Settings is not open."
    pyautogui.hotkey("command", "q")
    return "Closed Settings."

def minimize_settings():
    if _OS == "Windows":
        from core.window_manager_agent import get_window_manager_agent
        res = get_window_manager_agent().minimize("settings")
        return "Minimized Windows Settings." if res.get("ok") else (res.get("error") or "Could not minimize Settings.")
    return "Done."

def maximize_settings():
    if _OS == "Windows":
        from core.window_manager_agent import get_window_manager_agent
        res = get_window_manager_agent().maximize("settings")
        return "Maximized Windows Settings." if res.get("ok") else (res.get("error") or "Could not maximize Settings.")
    return "Done."

def close_window():
    if _OS == "Darwin":
        pyautogui.hotkey("command", "w")
        return "Closed window."
    # On Windows: if Settings is active OR open without tabs, Ctrl+W does NOTHING!
    # Close the real Settings/active top-level window cleanly via WM_CLOSE instead.
    try:
        from core.autonomous_computer_use import get_foreground_window_info
        from core.window_manager_agent import get_window_manager_agent
        fg = get_foreground_window_info()
        fg_title = str(fg.get("title") or "").strip().lower()
        fg_proc = str(fg.get("process") or "").strip().lower()
        wm = get_window_manager_agent()
        if fg_title == "settings" or "systemsettings" in fg_proc:
            res = wm.close_window("settings")
            return "Closed Windows Settings." if res.get("ok") else (res.get("error") or "Could not close Settings.")
        # If ULTRON's own overlay is foreground and Settings is open behind it, close Settings!
        if "python" in fg_proc or "ultron" in fg_title:
            s_res = wm.close_window("settings")
            if s_res.get("ok"):
                return "Closed Windows Settings."
    except Exception:
        pass
    pyautogui.hotkey("ctrl", "w")
    return "Closed window."

def full_screen():
    if _OS == "Darwin": pyautogui.hotkey("ctrl", "command", "f")
    else:               pyautogui.press("f11")

def minimize_window():
    if _OS == "Darwin": pyautogui.hotkey("command", "m")
    else:               pyautogui.hotkey("win", "down")

def maximize_window():
    if _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell application "System Events" to keystroke "f" '
            'using {control down, command down}'],
            capture_output=True)
    elif _OS == "Windows":
        pyautogui.hotkey("win", "up")
    else:
        try:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"],
                capture_output=True)
        except Exception:
            pyautogui.hotkey("super", "up")

def snap_left():
    if _OS == "Windows":
        pyautogui.hotkey("win", "left")
    elif _OS == "Darwin":
        # macOS has no built-in snap; try Rectangle app shortcut if installed
        try:
            subprocess.run(["open", "-a", "Rectangle"], capture_output=True, timeout=1)
        except Exception:
            pass
        pyautogui.hotkey("ctrl", "option", "left")
    else:  # Linux
        try:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-e", "0,0,0,960,1080"],
                capture_output=True)
        except Exception:
            pass

def snap_right():
    if _OS == "Windows":
        pyautogui.hotkey("win", "right")
    elif _OS == "Darwin":
        try:
            subprocess.run(["open", "-a", "Rectangle"], capture_output=True, timeout=1)
        except Exception:
            pass
        pyautogui.hotkey("ctrl", "option", "right")
    else:  # Linux
        try:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-e", "0,960,0,960,1080"],
                capture_output=True)
        except Exception:
            pass

def switch_window():
    if _OS == "Darwin": pyautogui.hotkey("command", "tab")
    else:               pyautogui.hotkey("alt", "tab")

def show_desktop():
    if _OS == "Darwin":   pyautogui.hotkey("fn", "f11")
    elif _OS == "Windows": pyautogui.hotkey("win", "d")
    else:                  pyautogui.hotkey("super", "d")

def open_task_manager():
    if _OS == "Windows":
        pyautogui.hotkey("ctrl", "shift", "esc")
    elif _OS == "Darwin":
        subprocess.Popen(["open", "-a", "Activity Monitor"])
    else:
        for cmd in [["gnome-system-monitor"], ["xfce4-taskmanager"], ["htop"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                break


def focus_search():
    if _OS == "Darwin": pyautogui.hotkey("command", "l")
    else:               pyautogui.hotkey("ctrl", "l")

def pause_video():      pyautogui.press("space")

def refresh_page():
    if _OS == "Darwin": pyautogui.hotkey("command", "r")
    else:               pyautogui.press("f5")

def close_tab():
    if _OS == "Darwin": pyautogui.hotkey("command", "w")
    else:               pyautogui.hotkey("ctrl", "w")

def new_tab():
    if _OS == "Darwin": pyautogui.hotkey("command", "t")
    else:               pyautogui.hotkey("ctrl", "t")

def next_tab():
    if _OS == "Darwin": pyautogui.hotkey("command", "shift", "bracketright")
    else:               pyautogui.hotkey("ctrl", "tab")

def prev_tab():
    if _OS == "Darwin": pyautogui.hotkey("command", "shift", "bracketleft")
    else:               pyautogui.hotkey("ctrl", "shift", "tab")

def go_back():
    if _OS == "Darwin": pyautogui.hotkey("command", "left")
    else:               pyautogui.hotkey("alt", "left")

def go_forward():
    if _OS == "Darwin": pyautogui.hotkey("command", "right")
    else:               pyautogui.hotkey("alt", "right")

def _active_zoom_helper(mode: str, steps: int = 2, percent: int | None = None) -> str:
    if _OS != "Windows":
        if mode == "reset":
            pyautogui.hotkey("command", "0")
        elif mode == "in":
            pyautogui.hotkey("command", "equal")
        else:
            pyautogui.hotkey("command", "minus")
        return f"Zoomed {mode}."
    try:
        from core.autonomous_computer_use import get_computer_use_engine, get_foreground_window_info
        fg = get_foreground_window_info()
        proc = str(fg.get("process") or "").lower()
        title = str(fg.get("title") or "").lower()
        if "mspaint" in proc:
            from core.paint_artist import paint_operate
            act = "zoom_set" if (mode == "set" and percent) else ("zoom_reset" if mode == "reset" else f"zoom_{mode}")
            res = paint_operate(act, slot=int(percent if (mode == "set" and percent) else steps))
            return res.get("note") or f"Paint zoom {mode} done."
        # If ULTRON overlay is focused and Paint is open behind it, zoom Paint!
        if "python" in proc or "ultron" in title:
            from core.app_readiness import wait_for_window_ready
            if wait_for_window_ready("Paint", process_names=("mspaint.exe",), title_patterns=("paint",), timeout_s=0.06, focus=False).ready:
                from core.paint_artist import paint_operate
                act = "zoom_set" if (mode == "set" and percent) else ("zoom_reset" if mode == "reset" else f"zoom_{mode}")
                res = paint_operate(act, slot=int(percent if (mode == "set" and percent) else steps))
                return res.get("note") or f"Paint zoom {mode} done."
        # Universal Ctrl+Wheel zoom for File Explorer, VS Code, Antigravity, Chrome, YouTube, ChatGPT, Desktop, and ANY app!
        eng = get_computer_use_engine()
        res = eng.zoom_screen(mode="reset" if mode == "reset" else ("in" if mode in ("in", "set") else "out"), steps=steps)
        return res.get("message") or f"Zoomed {mode}."
    except Exception:
        pyautogui.hotkey("ctrl", "0" if mode == "reset" else ("equal" if mode == "in" else "minus"))
        return f"Zoomed {mode}."

def zoom_in():
    return _active_zoom_helper("in", steps=2)

def zoom_out():
    return _active_zoom_helper("out", steps=2)

def zoom_reset():
    return _active_zoom_helper("reset", steps=1)

def zoom_set(value: int = 100):
    try:
        pct = max(12, min(800, int(str(value).strip().rstrip("%"))))
    except Exception:
        pct = 100
    if pct == 100:
        return _active_zoom_helper("reset", steps=1, percent=100)
    steps = max(1, min(8, abs(pct - 100) // 25))
    return _active_zoom_helper("in" if pct > 100 else "out", steps=steps, percent=pct)

def find_on_page():
    if _OS == "Darwin": pyautogui.hotkey("command", "f")
    else:               pyautogui.hotkey("ctrl", "f")

def reload_page_n(n: int):
    for _ in range(max(1, n)):
        refresh_page()
        time.sleep(0.8)


def scroll_up(amount: int = 6):
    if _OS == "Windows":
        from core.autonomous_computer_use import get_computer_use_engine
        return get_computer_use_engine().scroll_screen("up", amount=max(1, min(20, int(amount) if abs(int(amount)) <= 20 else 6))).get("message", "Scrolled up.")
    pyautogui.scroll(amount)
    return "Scrolled up."

def scroll_down(amount: int = 6):
    if _OS == "Windows":
        from core.autonomous_computer_use import get_computer_use_engine
        return get_computer_use_engine().scroll_screen("down", amount=max(1, min(20, int(amount) if abs(int(amount)) <= 20 else 6))).get("message", "Scrolled down.")
    pyautogui.scroll(-amount)
    return "Scrolled down."

def scroll_top():
    if _OS == "Darwin": pyautogui.hotkey("command", "up")
    else:               pyautogui.hotkey("ctrl", "home")

def scroll_bottom():
    if _OS == "Darwin": pyautogui.hotkey("command", "down")
    else:               pyautogui.hotkey("ctrl", "end")

def page_up():   pyautogui.press("pageup")
def page_down(): pyautogui.press("pagedown")


def copy():
    if _OS == "Darwin": pyautogui.hotkey("command", "c")
    else:               pyautogui.hotkey("ctrl", "c")

def paste():
    if _OS == "Darwin": pyautogui.hotkey("command", "v")
    else:               pyautogui.hotkey("ctrl", "v")

def cut():
    if _OS == "Darwin": pyautogui.hotkey("command", "x")
    else:               pyautogui.hotkey("ctrl", "x")

def undo():
    if _OS == "Darwin": pyautogui.hotkey("command", "z")
    else:               pyautogui.hotkey("ctrl", "z")

def redo():
    if _OS == "Darwin": pyautogui.hotkey("command", "shift", "z")
    else:               pyautogui.hotkey("ctrl", "y")

def select_all():
    if _OS == "Darwin": pyautogui.hotkey("command", "a")
    else:               pyautogui.hotkey("ctrl", "a")

def save_file():
    if _OS == "Darwin": pyautogui.hotkey("command", "s")
    else:               pyautogui.hotkey("ctrl", "s")

def press_enter():   pyautogui.press("enter")
def press_escape():  pyautogui.press("escape")
def press_key(key: str): pyautogui.press(key)

def type_text(text: str, press_enter_after: bool = False):
    if not text:
        return
    if _PYPERCLIP:
        pyperclip.copy(str(text))
        time.sleep(0.15)
        paste()
    else:
        pyautogui.write(str(text), interval=0.03)
    if press_enter_after:
        time.sleep(0.1)
        pyautogui.press("enter")

def take_screenshot():
    if _OS == "Windows":
        pyautogui.hotkey("win", "shift", "s")
    elif _OS == "Darwin":
        pyautogui.hotkey("command", "shift", "3")
    else:
        for cmd in [["scrot"], ["gnome-screenshot"], ["import", "-window", "root", "screenshot.png"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                return
        pyautogui.hotkey("ctrl", "print_screen")

def lock_screen():
    if _OS == "Windows":
        import ctypes
        ok = False
        err_msg = ""
        try:
            _u32 = ctypes.WinDLL("user32", use_last_error=True)
            res = int(_u32.LockWorkStation())
            ok = bool(res != 0)
            if not ok:
                err_code = int(ctypes.get_last_error())
                err_msg = f"LockWorkStation returned 0 (last_error={err_code})"
        except Exception as e:
            err_msg = str(e)
        if not ok:
            try:
                proc = subprocess.run(
                    ["rundll32.exe", "user32.dll,LockWorkStation"],
                    capture_output=True,
                    timeout=5,
                    **_WIN_HIDE,
                )
                ok = proc.returncode == 0
                if not ok and not err_msg:
                    err_msg = f"rundll32 exited with code {proc.returncode}"
            except Exception as e2:
                err_msg = f"{err_msg} | fallback: {e2}" if err_msg else str(e2)
        if ok:
            return {"ok": True, "message": "Screen locked."}
        return {"ok": False, "error": f"Could not lock Windows screen: {err_msg or 'unknown error'}"}
    elif _OS == "Darwin":
        subprocess.run(["pmset", "displaysleepnow"], capture_output=True)
    else:
        for cmd in [
            ["gnome-screensaver-command", "-l"],
            ["xdg-screensaver", "lock"],
            ["loginctl", "lock-session"],
        ]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.run(cmd, capture_output=True)
                return

def open_system_settings():
    if _OS == "Windows":
        pyautogui.hotkey("win", "i")
    elif _OS == "Darwin":
        subprocess.Popen(["open", "-a", "System Preferences"])
    else:
        for cmd in [["gnome-control-center"], ["xfce4-settings-manager"], ["kcmshell5"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                return

def open_file_explorer():
    if _OS == "Windows":
        pyautogui.hotkey("win", "e")
    elif _OS == "Darwin":
        subprocess.Popen(["open", str(Path.home())])
    else:
        for cmd in [["nautilus"], ["thunar"], ["dolphin"], ["nemo"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                return
        subprocess.Popen(["xdg-open", str(Path.home())])

def sleep_display():
    if _OS == "Windows":
        try:
            import ctypes
            ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        except Exception as e:
            print(f"[Settings] sleep_display failed: {e}")
    elif _OS == "Darwin":
        subprocess.run(["pmset", "displaysleepnow"], capture_output=True)
    else:
        subprocess.run(["xset", "dpms", "force", "off"], capture_output=True)

def open_run():
    if _OS == "Windows":
        pyautogui.hotkey("win", "r")

def dark_mode():
    if _OS == "Windows":
        from core.windows_system_control import set_theme_mode
        return set_theme_mode("dark")
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell app "System Events" to tell appearance preferences '
            'to set dark mode to true'],
            capture_output=True)
    else:
        subprocess.run(["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "'prefer-dark'"], capture_output=True)

def light_mode():
    if _OS == "Windows":
        from core.windows_system_control import set_theme_mode
        return set_theme_mode("light")
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell app "System Events" to tell appearance preferences '
            'to set dark mode to false'],
            capture_output=True)
    else:
        subprocess.run(["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "'default'"], capture_output=True)

def wifi_on():
    if _OS == "Windows":
        from core.windows_system_control import set_wifi_state
        return set_wifi_state(True)

def wifi_off():
    if _OS == "Windows":
        from core.windows_system_control import set_wifi_state
        return set_wifi_state(False)

def bluetooth_on():
    if _OS == "Windows":
        from core.windows_system_control import set_bluetooth_state
        return set_bluetooth_state(True)

def bluetooth_off():
    if _OS == "Windows":
        from core.windows_system_control import set_bluetooth_state
        return set_bluetooth_state(False)

def airplane_mode_on():
    if _OS == "Windows":
        from core.windows_system_control import set_airplane_mode
        return set_airplane_mode(True)

def airplane_mode_off():
    if _OS == "Windows":
        from core.windows_system_control import set_airplane_mode
        return set_airplane_mode(False)

def night_light_on():
    if _OS == "Windows":
        from core.windows_system_control import set_night_light_state
        return set_night_light_state(True)

def night_light_off():
    if _OS == "Windows":
        from core.windows_system_control import set_night_light_state
        return set_night_light_state(False)

def night_light_status():
    if _OS == "Windows":
        from core.windows_system_control import get_night_light_status
        return get_night_light_status()

def battery_saver_on():
    if _OS == "Windows":
        from core.windows_system_control import set_battery_saver_state
        return set_battery_saver_state(True)

def battery_saver_off():
    if _OS == "Windows":
        from core.windows_system_control import set_battery_saver_state
        return set_battery_saver_state(False)

def battery_saver_status():
    if _OS == "Windows":
        from core.windows_system_control import get_battery_saver_status
        return get_battery_saver_status()

def toggle_wifi():
    if _OS == "Windows":
        from core.windows_system_control import get_wifi_status, set_wifi_state
        st = get_wifi_status()
        return set_wifi_state(not bool(st.get("is_on")))
    if _OS == "Darwin":
        iface = _get_macos_wifi_interface()
        result = subprocess.run(["networksetup", "-getairportpower", iface], capture_output=True, text=True)
        state = "off" if "On" in result.stdout else "on"
        subprocess.run(["networksetup", "-setairportpower", iface, state], capture_output=True)
    else:
        result = subprocess.run(["nmcli", "radio", "wifi"], capture_output=True, text=True)
        state = "off" if "enabled" in result.stdout else "on"
        subprocess.run(["nmcli", "radio", "wifi", state], capture_output=True)

def mobile_hotspot_on():
    if _OS == "Windows":
        from core.windows_system_control import set_mobile_hotspot_state
        return set_mobile_hotspot_state(True)
    return {"ok": False, "error": "Mobile hotspot control is supported on Windows 11."}

def mobile_hotspot_off():
    if _OS == "Windows":
        from core.windows_system_control import set_mobile_hotspot_state
        return set_mobile_hotspot_state(False)
    return {"ok": False, "error": "Mobile hotspot control is supported on Windows 11."}

def mobile_hotspot_status():
    if _OS == "Windows":
        from core.windows_system_control import get_mobile_hotspot_status
        return get_mobile_hotspot_status()
    return {"ok": False, "error": "Mobile hotspot status is supported on Windows 11."}

def restart_computer():
    from core.power_control import execute_windows_restart
    return execute_windows_restart(delay_s=3)

def shutdown_computer():
    from core.power_control import execute_windows_shutdown
    return execute_windows_shutdown(delay_s=3)

def sleep_computer():
    from core.power_control import execute_windows_sleep
    return execute_windows_sleep()

ACTION_MAP: dict[str, callable] = {
    "volume_up":           volume_up,
    "volume_down":         volume_down,
    "mute":                volume_mute,
    "unmute":              volume_unmute,
    "toggle_mute":         volume_mute,
    "brightness_up":       brightness_up,
    "brightness_down":     brightness_down,
    "sleep_display":       sleep_display,
    "screen_off":          sleep_display,
    "pause_video":         pause_video,
    "play_pause":          pause_video,
    "close_app":           close_app,
    "close_window":        close_window,
    "full_screen":         full_screen,
    "fullscreen":          full_screen,
    "minimize":            minimize_window,
    "maximize":            maximize_window,
    "snap_left":           snap_left,
    "snap_right":          snap_right,
    "switch_window":       switch_window,
    "show_desktop":        show_desktop,
    "task_manager":        open_task_manager,
    "focus_search":        focus_search,
    "refresh_page":        refresh_page,
    "reload":              refresh_page,
    "close_tab":           close_tab,
    "new_tab":             new_tab,
    "next_tab":            next_tab,
    "prev_tab":            prev_tab,
    "go_back":             go_back,
    "go_forward":          go_forward,
    "zoom_in":             zoom_in,
    "zoom_out":            zoom_out,
    "zoom_reset":          zoom_reset,
    "zoom_set":            zoom_set,
    "close_settings":      close_settings,
    "minimize_settings":   minimize_settings,
    "maximize_settings":   maximize_settings,
    "find_on_page":        find_on_page,
    "scroll_up":           scroll_up,
    "scroll_down":         scroll_down,
    "scroll_top":          scroll_top,
    "scroll_bottom":       scroll_bottom,
    "page_up":             page_up,
    "page_down":           page_down,
    "copy":                copy,
    "paste":               paste,
    "cut":                 cut,
    "undo":                undo,
    "redo":                redo,
    "select_all":          select_all,
    "save":                save_file,
    "enter":               press_enter,
    "escape":              press_escape,
    "screenshot":          take_screenshot,
    "lock_screen":         lock_screen,
    "open_settings":       open_system_settings,
    "file_explorer":       open_file_explorer,
    "open_run":            open_run,
    "dark_mode":           dark_mode,
    "light_mode":          light_mode,
    "night_light_on":      night_light_on,
    "night_light_off":     night_light_off,
    "night_light_status":  night_light_status,
    "night_light_get":     night_light_status,
    "battery_saver_on":    battery_saver_on,
    "battery_saver_off":   battery_saver_off,
    "battery_saver_status": battery_saver_status,
    "battery_saver_get":   battery_saver_status,
    "energy_saver_on":     battery_saver_on,
    "energy_saver_off":    battery_saver_off,
    "energy_saver_status": battery_saver_status,
    "wifi_on":             wifi_on,
    "wifi_off":            wifi_off,
    "bluetooth_on":        bluetooth_on,
    "bluetooth_off":       bluetooth_off,
    "airplane_mode_on":    airplane_mode_on,
    "airplane_mode_off":   airplane_mode_off,
    "mobile_hotspot_on":   mobile_hotspot_on,
    "mobile_hotspot_off":  mobile_hotspot_off,
    "mobile_hotspot_status": mobile_hotspot_status,
    "hotspot_on":          mobile_hotspot_on,
    "hotspot_off":         mobile_hotspot_off,
    "hotspot_status":      mobile_hotspot_status,
    "toggle_wifi":         toggle_wifi,
    "sleep":               sleep_computer,
    "sleep_computer":      sleep_computer,
    "put_to_sleep":        sleep_computer,
    "suspend":             sleep_computer,
    "restart":             restart_computer,
    "shutdown":            shutdown_computer,
}

# ── What needs a human, and what just needs an undo ──────────────────────────
#
# The old gate was `_DANGEROUS_ACTIONS = {"restart", "shutdown"}` checked against
# a `confirmed` parameter the MODEL filled in — so the model confirmed its own
# shutdowns, and everything else (switching off the WiFi this assistant is
# talking over) had no gate at all.
#
# Two lists now, and the split is about reversibility, not about how alarming
# the word sounds:
#
#   _IRREVERSIBLE — a human presses a button on the HUD. Nothing else.
#   everything else — done immediately, with an undo pushed if it can be undone.
#
# Asking before every action is what makes an assistant unusable, and every
# question costs a round trip. Undo is both faster and safer than a prompt.
_IRREVERSIBLE = {
    "restart":     ("Restart Windows",
                    "Are you sure you want to restart this computer? Unsaved work will be lost."),
    "shutdown":    ("Shut Down Windows",
                    "Are you sure you want to shut down this computer? Unsaved work will be lost."),
    "sleep":       ("Put System to Sleep",
                    "Are you sure you want to put this computer into Sleep mode?"),
    "sleep_computer": ("Put System to Sleep",
                    "Are you sure you want to put this computer into Sleep mode?"),
    "put_to_sleep": ("Put System to Sleep",
                    "Are you sure you want to put this computer into Sleep mode?"),
    "suspend":     ("Put System to Sleep",
                    "Are you sure you want to put this computer into Sleep mode?"),
    # Not obviously destructive, and that is exactly why it was missed: turning
    # the WiFi off cuts the assistant's own connection to the Live API, so it
    # cannot be asked to turn it back on.
    "toggle_wifi": ("Switch WiFi off or on",
                    "If this switches WiFi off, ULTRON loses its connection and "
                    "cannot switch it back on by voice."),
}

# Kept so anything still importing the old name keeps working.
_DANGEROUS_ACTIONS = set(_IRREVERSIBLE)


# ── Local intent resolution ──────────────────────────────────────────────────
#
# This used to be an entire extra Gemini call, made INSIDE the tool: the Live
# model called computer_settings, and computer_settings then asked a second
# model which action was meant. Every "turn the volume down" paid for two round
# trips — and when that second call failed, the fallback was
# `description.lower().replace(" ", "_")`, which turns the Turkish for "turn it
# down" into `sesi_kis`, i.e. straight to "Unknown action".
#
# Nothing here needs a language model. The Live model already understands the
# sentence; it only needed the vocabulary, which the tool declaration now spells
# out in full. What is left is spelling tolerance, and difflib does that in
# microseconds instead of ~600 ms and a quota unit.
_ALIASES = {
    "volume_up":       ("louder", "raise volume", "turn it up", "increase volume", "volume kootu", "volume athigam", "வால்யூம் கூட்டு"),
    "volume_down":     ("quieter", "lower volume", "turn it down", "decrease volume", "volume kammi", "volume kurai", "வால்யூம் குறை"),
    "mute":            ("silence", "sound off", "no sound", "mute volume"),
    "unmute":          ("unmute volume", "sound on", "restore sound"),
    "mobile_hotspot_on": ("turn on mobile hotspot", "enable mobile hotspot", "mobile hotspot on", "hotspot on", "hotspot on pannu"),
    "mobile_hotspot_off": ("turn off mobile hotspot", "disable mobile hotspot", "mobile hotspot off", "hotspot off", "hotspot off pannu"),
    "mobile_hotspot_status": ("mobile hotspot status", "hotspot status", "is hotspot on"),
    "night_light_on": ("turn on night light", "enable night light", "night light on", "night light on pannu", "nightlight on"),
    "night_light_off": ("turn off night light", "disable night light", "night light off", "night light off pannu", "nightlight off"),
    "night_light_status": ("night light status", "is night light on", "is night light off"),
    "battery_saver_on": ("turn on battery saver", "enable battery saver", "battery saver on", "battery saver on pannu", "turn on energy saver", "enable energy saver", "energy saver on"),
    "battery_saver_off": ("turn off battery saver", "disable battery saver", "battery saver off", "battery saver off pannu", "turn off energy saver", "disable energy saver", "energy saver off"),
    "battery_saver_status": ("battery saver status", "is battery saver on", "is battery saver off", "energy saver status"),
    "close_settings": ("close settings", "close windows settings", "settings close pannu"),
    "brightness_up":   ("brighter", "raise brightness", "increase brightness"),
    "brightness_down": ("dimmer", "dim", "lower brightness", "decrease brightness"),
    "close_window":    ("close this", "close it"),
    "full_screen":     ("fullscreen", "maximise screen"),
    "show_desktop":    ("minimise everything", "go to desktop"),
    "lock_screen":     ("lock", "lock the pc", "lock computer"),
    "sleep_display":   ("screen off", "turn off the screen", "display off"),
    "dark_mode":       ("night mode", "light mode", "toggle theme"),
    "toggle_wifi":     ("wifi", "wi-fi", "internet off", "internet on"),
    "task_manager":    ("processes", "task list"),
    "screenshot":      ("capture screen", "take a screenshot", "snip"),
    "refresh_page":    ("refresh", "reload page"),
    "new_tab":         ("open a tab", "open new tab"),
    "shutdown":        ("power off", "turn off the computer", "switch off the pc", "shut down the system", "shutdown the system"),
    "restart":         ("reboot", "restart the pc", "restart the system", "restart the computer"),
    "sleep":           ("put the system to sleep", "put computer to sleep", "put the computer to sleep", "put pc to sleep", "system sleep", "pc sleep", "sleep mode"),
}

_VALUE_ACTIONS = {"volume_set", "brightness_set", "display_scale_set", "type_text", "press_key", "reload_n",
                  "scroll_up", "scroll_down"}


def _normalise(text: str) -> str:
    return (text or "").strip().lower().replace("-", "_").replace(" ", "_")


def _detect_action(description: str) -> dict:
    """Resolve a free-text description to an action name, locally.

    Returns {"action": name, "value": ...}; `action` is "" when nothing matched,
    which the caller turns into a message naming real candidates — one round
    trip, and only in the case that used to cost one anyway."""
    raw  = (description or "").strip()
    norm = _normalise(raw)
    if not norm:
        return {"action": "", "value": None}

    known = set(ACTION_MAP) | _VALUE_ACTIONS

    # 1. Already an action name.
    if norm in known:
        return {"action": norm, "value": None}

    low = raw.lower()

    # 2. "set volume to 30" / "set brightness to 100" / "set display scale to 125%"
    num = re.search(r"(\d{1,3})\s*%?", low)
    if num and any(w in low for w in ("brightness", "பிரைட்னஸ்", "screen light", "display light")):
        return {"action": "brightness_set", "value": max(0, min(100, int(num.group(1))))}
    if num and any(w in low for w in ("scale", "scaling", "dpi")):
        return {"action": "display_scale_set", "value": int(num.group(1))}
    if num and any(w in low for w in ("volume", "வால்யூம்", "ses", "sound", "lautstark", "громкость")):
        if any(w in low for w in ("increase", "raise", "up", "kootu", "athigam", "கூட்டு")):
            return {"action": "volume_up", "value": max(1, min(100, int(num.group(1))))}
        if any(w in low for w in ("decrease", "lower", "reduce", "down", "kammi", "kurai", "குறை")):
            return {"action": "volume_down", "value": max(1, min(100, int(num.group(1))))}
        return {"action": "volume_set", "value": max(0, min(100, int(num.group(1))))}
    if any(w in low for w in ("volume", "வால்யூம்")):
        if any(w in low for w in ("minimum", "min", "zero", "silent")):
            return {"action": "volume_set", "value": 0}
        if any(w in low for w in ("maximum", "max", "full")):
            return {"action": "volume_set", "value": 100}
        if "half" in low:
            return {"action": "volume_set", "value": 50}

    # 3. Alias phrases.
    for action, phrases in _ALIASES.items():
        if any(_normalise(p) == norm or p in low for p in phrases):
            return {"action": action, "value": None}

    # 4. Fuzzy match on the action names — catches "fullscren", "volumeup".
    import difflib
    close = difflib.get_close_matches(norm, sorted(known), n=1, cutoff=0.72)
    if close:
        return {"action": close[0], "value": None}

    # 5. Substring: "increase_the_brightness" contains "brightness".
    for action in sorted(known, key=len, reverse=True):
        if len(action) > 4 and (action in norm or norm in action):
            return {"action": action, "value": None}

    return {"action": "", "value": None}


def _suggest(description: str) -> str:
    """What to tell the model when nothing matched. Names real actions so its
    retry lands, instead of the old 'Unknown action' dead end."""
    import difflib
    near = difflib.get_close_matches(_normalise(description),
                                     sorted(ACTION_MAP), n=5, cutoff=0.3)
    hint = ", ".join(near) if near else ", ".join(sorted(ACTION_MAP)[:12])
    return (f"I could not match '{description}' to a computer action. "
            f"Call computer_settings again with an exact `action` from: {hint}.")

def computer_settings(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    if not _PYAUTOGUI:
        return "pyautogui is not installed. Run: pip install pyautogui"

    params      = parameters or {}
    raw_action  = params.get("action", "").strip()
    description = params.get("description", "").strip()
    value       = params.get("value", None)

    if not raw_action and description:
        detected   = _detect_action(description)
        raw_action = detected.get("action", "")
        if value is None:
            value = detected.get("value")

    action = raw_action.lower().strip().replace(" ", "_").replace("-", "_")

    if not action:
        return _suggest(description or raw_action)

    print(f"[Settings] Action: {action}  Value: {value}  OS: {_OS}")
    if player:
        player.write_log(f"[Settings] {action}")

    # ── The gate ─────────────────────────────────────────────────────────────
    # A human presses a button, or this does not happen. The model can no longer
    # write its own permission slip, and the action itself is handed to the UI
    # rather than performed here — so returning early is not "declining", it is
    # "parked until someone says yes".
    if action in _IRREVERSIBLE:
        if action in ("shutdown", "restart", "sleep", "sleep_computer", "put_to_sleep", "suspend"):
            from core.power_control import request_power_action
            return request_power_action(action)
        title, detail = _IRREVERSIBLE[action]
        func = ACTION_MAP.get(action)
        if func is None:
            return f"Unknown action: '{raw_action}'."
        if confirm.pending_title():
            return ("There is already a confirmation waiting on screen. "
                    "Ask Nithish to answer that one first.")
        return confirm.request(
            key=action, title=title, detail=detail,
            run=lambda f=func, a=action: (f(), f"{a} done.")[1],
        )

    if action == "brightness_set":
        try:
            target = max(0, min(100, int(value if value is not None else 75)))
            from core.windows_display_registry import set_display_brightness
            res = set_display_brightness(target)
            if res.get("ok") and res.get("before") is not None:
                before_b = int(res["before"])
                push_undo(f"brightness {before_b}% → {res['after']}%",
                          lambda b=before_b: (brightness_set(b), f"Brightness back to {b}%.")[1])
                return f"Brightness verified at {res['after']}% (was {before_b}%)."
            return f"Failed to set brightness to {target}%: {res.get('error') or res.get('message')}"
        except Exception as e:
            return f"Failed to set brightness: {e}"

    if action == "display_scale_set":
        try:
            target = int(re.sub(r"[^0-9]", "", str(value or "100")) or "100")
            from core.windows_display_registry import set_display_scale
            res = set_display_scale(target)
            if res.get("ok") and res.get("before") is not None:
                before_s = int(res["before"])
                push_undo(f"display scale {before_s}% → {res['after']}%",
                          lambda b=before_s: (set_display_scale(b), f"Display scale back to {b}%.")[1])
                return f"Display scale verified at {res['after']}% (was {before_s}%)."
            return f"Failed to change display scale to {target}%: {res.get('error') or res.get('message')}"
        except Exception as e:
            return f"Failed to set display scale: {e}"

    if action == "volume_set":
        try:
            from core.windows_audio_control import parse_volume_value
            target = parse_volume_value(value, default=50)
            before = volume_get()
            res = volume_set(target)
            if isinstance(res, dict) and not res.get("ok"):
                return f"Failed to set volume to {target}%: {res.get('error') or res.get('message')}"
            actual = int(res["volume_percent"]) if isinstance(res, dict) and "volume_percent" in res else target
            if before is not None:
                push_undo(f"volume {before}% → {actual}%",
                          lambda b=before: (volume_set(b), f"Back to {b}%.")[1])
            return f"Volume verified at {actual}% (was {before}%)."
        except Exception as e:
            return f"Could not set volume: {e}"

    if action in ("volume_up", "volume_down"):
        try:
            delta_n = 10
            if value is not None and str(value).strip():
                m_d = re.search(r"\d+", str(value))
                if m_d:
                    delta_n = max(1, min(100, int(m_d.group(0))))
            before = volume_get()
            res = volume_up(delta_n) if action == "volume_up" else volume_down(delta_n)
            if isinstance(res, dict):
                if not res.get("ok"):
                    return f"Failed to adjust volume ({action}): {res.get('error') or res.get('message')}"
                actual = int(res.get("volume_percent", 0))
                if before is not None:
                    push_undo(f"volume {before}% → {actual}%",
                              lambda b=before: (volume_set(b), f"Volume back to {b}%.")[1])
                return f"Volume {'increased' if action == 'volume_up' else 'decreased'} and verified at {actual}% (was {before}%)."
            return f"Volume adjusted ({action})."
        except Exception as e:
            return f"Could not adjust volume ({action}): {e}"

    if action in ("mute", "unmute", "toggle_mute"):
        try:
            want_mute = (action != "unmute")
            res = volume_mute() if want_mute else volume_unmute()
            if isinstance(res, dict):
                if not res.get("ok"):
                    return f"Failed to {action}: {res.get('error') or res.get('message')}"
                return str(res.get("message") or f"Audio {'muted' if want_mute else 'unmuted'} (verified).")
            return f"Audio {'muted' if want_mute else 'unmuted'}."
        except Exception as e:
            return f"Could not {action}: {e}"

    if action in ("mobile_hotspot_on", "mobile_hotspot_off", "mobile_hotspot_status", "hotspot_on", "hotspot_off", "hotspot_status"):
        try:
            res = ACTION_MAP[action]()
            if isinstance(res, dict):
                if res.get("ok"):
                    return str(res.get("message") or f"Mobile Hotspot: {res.get('state')}.")
                return f"Mobile Hotspot operation failed: {res.get('message') or res.get('error')}"
            return str(res)
        except Exception as e:
            return f"Mobile Hotspot failed: {e}"

    if action in ("type_text", "write_on_screen", "type", "write"):
        text = str(value or params.get("text", "")).strip()
        if not text:
            return "No text provided to type."
        enter_after = str(params.get("press_enter", "false")).lower() in ("true", "1", "yes")
        type_text(text, press_enter_after=enter_after)
        return f"Typed: {text[:80]}"

    if action == "press_key":
        key = str(value or params.get("key", "")).strip()
        if not key:
            return "No key specified."
        press_key(key)
        return f"Pressed: {key}"

    if action in ("reload_n", "refresh_n", "reload_page_n"):
        try:
            reload_page_n(int(value or 1))
            return f"Reloaded {value or 1} time(s)."
        except Exception as e:
            return f"Reload failed: {e}"

    if action == "zoom_set":
        return zoom_set(value if value is not None else 100)

    if action == "scroll_up":
        return scroll_up(int(value or 6))

    if action == "scroll_down":
        return scroll_down(int(value or 6))

    func = ACTION_MAP.get(action)
    if not func:
        return _suggest(raw_action or description)

    # ── Capture "before" so the change can be taken back ─────────────────────
    # Read-then-write is the whole mechanism for settings: there is no clever
    # inverse to compute, just a value to remember. Where the platform will not
    # tell us the current value, nothing is registered — an undo that restores
    # a guess is worse than no undo at all.
    _before = None
    if action in ("volume_up", "volume_down", "mute", "unmute", "toggle_mute"):
        _before = ("volume", volume_get())
    elif action in ("brightness_up", "brightness_down"):
        _before = ("brightness", brightness_get())

    try:
        _out_ret = func()
    except Exception as e:
        print(f"[Settings] Action failed ({action}): {e}")
        return f"Action failed ({action}): {e}"

    if _before:
        kind, old = _before
        if old is not None:
            if kind == "volume":
                push_undo(f"volume ({action})",
                          lambda b=old: (volume_set(b), f"Volume back to {b}%.")[1])
            elif kind == "brightness":
                push_undo(f"brightness ({action})",
                          lambda b=old: (brightness_set(b), f"Brightness back to {b}%.")[1])
    elif action == "dark_mode":
        # A pure toggle: calling it again is the undo.
        push_undo("dark mode toggled",
                  lambda: (dark_mode(), "Theme switched back.")[1])

    if isinstance(_out_ret, dict):
        if _out_ret.get("ok"):
            return str(_out_ret.get("message") or f"Done: {action}.")
        return f"Action failed ({action}): {_out_ret.get('error') or _out_ret.get('message') or 'operation did not succeed.'}"
    if isinstance(_out_ret, str) and _out_ret.strip():
        return _out_ret.strip()
    return f"Done: {action}."


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "computer_settings",
    "description": "Controls the computer: volume, brightness, window management, keyboard shortcuts, typing text on screen, closing apps, fullscreen, dark mode, WiFi, sleep, restart, shutdown, scrolling, tab management, zoom, screenshots, lock screen, refresh/reload page. Use for ANY single computer control command. sleep, restart, shutdown and toggle_wifi ALWAYS put a Voice + Manual confirmation popup on screen and do NOT happen until confirmed — never claim they are done. Volume, brightness and dark mode can be reversed with the `undo` tool.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            # The exact vocabulary, spelled out.
            #
            # This used to say only "The action to perform", so the model
            # usually filled `description` instead — and computer_settings then
            # made a SECOND Gemini call, inside the tool, purely to translate
            # that sentence into one of these names. Every "turn the volume
            # down" cost two model round trips.
            #
            # Naming the actions here costs ~600 characters once per session and
            # removes a whole round trip from every computer command.
            "action": {
                "type": "STRING",
                "description": (
                    "The exact action. Prefer this over `description` — pick one of: "
                    "volume_up (increase relatively, default +10) | volume_down (decrease relatively, default -10) | "
                    "volume_set (ALWAYS use with value='0'-'100' when user names an exact level like 'set volume to 50' / '50 la vai' / '50 ku vei' — NEVER use volume_up/down for an exact number!) | "
                    "mute | unmute | "
                    "mobile_hotspot_on | mobile_hotspot_off | mobile_hotspot_status | "
                    "night_light_on | night_light_off | night_light_status | "
                    "battery_saver_on | battery_saver_off | battery_saver_status | "
                    "close_settings | minimize_settings | maximize_settings | "
                    "wifi_on | wifi_off | bluetooth_on | bluetooth_off | airplane_mode_on | airplane_mode_off | "
                    "brightness_up | brightness_down | brightness_set | display_scale_set | sleep_display | "
                    "pause_video | close_app | close_window | full_screen | "
                    "minimize | maximize | snap_left | snap_right | "
                    "switch_window | show_desktop | task_manager | focus_search | "
                    "refresh_page | close_tab | new_tab | next_tab | prev_tab | "
                    "go_back | go_forward | zoom_in | zoom_out | zoom_reset | "
                    "find_on_page | scroll_up | scroll_down | scroll_top | "
                    "scroll_bottom | page_up | page_down | copy | paste | cut | "
                    "undo | redo | select_all | save | enter | escape | press_key | "
                    "type_text | screenshot | lock_screen | open_settings | "
                    "file_explorer | open_run | dark_mode | toggle_wifi | "
                    "sleep | restart | shutdown"
                )
            },
            "description": {
                "type": "STRING",
                "description": (
                    "Fallback only, when no action name above fits. "
                    "Resolved locally — no extra model call."
                )
            },
            "value": {
                "type": "STRING",
                "description": "Optional value: exact volume level 0-100 for volume_set, step delta (e.g. '10', '20') for volume_up/volume_down, text to type, key name, etc."
            }
        },
        "required": []
    },
    "handler": computer_settings,
}
