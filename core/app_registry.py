"""
core/app_registry.py — Centralized Windows Application Registry, Process Discovery,
Window State Inspection, Graceful Lifecycle Management & Chrome Tab Controller.

Shared by:
  - actions/open_app.py
  - actions/process_manager.py
  - actions/browser_control.py
  - actions/notepad_control.py
  - actions/screen_processor.py
  - main.py

Key design rules:
  1. Never rely solely on the foreground window; always enumerate top-level
     visible AND minimized/background windows plus live processes via Win32 + psutil.
  2. Never kill Windows system processes or shell explorer.exe. For File Explorer
     and Recycle Bin, only close their CabinetWClass/ExploreWClass folder windows.
  3. Record opened PIDs/HWNDs in memory and re-verify live Win32/psutil state before
     reporting open, closed, minimized, restored, focused, or refreshed.
  4. Use graceful WM_CLOSE shutdown first; only use controlled termination on
     clearly identified, non-system, user-requested app processes as fallback.
  5. Use official website URLs for web apps (WhatsApp Web, ChatGPT, YouTube, Gmail)
     and distinguish single-tab, website-tab, all-tabs, and full Chrome close.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

_OS = platform.system()
_WIN = _OS == "Windows"

if _WIN:
    import win32con
    import win32gui
    import win32process
    try:
        import win32com.client
        _WIN32COM = True
    except ImportError:
        _WIN32COM = False
    try:
        import pywinauto
        _PYWINAUTO = True
    except ImportError:
        _PYWINAUTO = False
else:
    _WIN32COM = False
    _PYWINAUTO = False

# ── Safety: Processes that must NEVER be terminated blindly ───────────────────
_SYSTEM_PROCESSES: frozenset[str] = frozenset({
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "services.exe", "lsass.exe", "lsm.exe", "winlogon.exe",
    "fontdrvhost.exe", "dwm.exe", "sihost.exe", "svchost.exe", "taskhostw.exe",
    "runtimebroker.exe", "searchhost.exe", "startmenuexperiencehost.exe",
    "shellexperiencehost.exe", "ctfmon.exe", "dllhost.exe", "conhost.exe",
    "spoolsv.exe", "securityhealthservice.exe", "msmpeng.exe", "audiodg.exe",
    "wlanext.exe", "wudfhost.exe", "dashost.exe", "memory compression",
    "secure system", "textinputhost.exe", "widgetservice.exe", "widgets.exe",
})

# Browser subprocesses that must not be killed as "unrelated" or blindly wiped
_BROWSER_EXECUTABLES: frozenset[str] = frozenset({
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
    "opera.exe", "vivaldi.exe", "msedgewebview2.exe",
})

# Known Windows shell folder GUIDs for reliable OneDrive-aware resolution
_KNOWN_FOLDER_GUIDS: dict[str, str] = {
    "desktop":   "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "pictures":  "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music":     "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos":    "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}


def get_known_folder(name: str) -> Path:
    """Resolve the REAL Windows 11 Known Folder (handles OneDrive redirection)."""
    key = (name or "").lower().strip()
    if key == "home":
        return Path.home()
    if key not in _KNOWN_FOLDER_GUIDS:
        return Path(name).expanduser()

    if _WIN:
        # 1. Primary: SHGetKnownFolderPath (authoritative Windows Shell API)
        try:
            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", ctypes.wintypes.DWORD),
                    ("Data2", ctypes.wintypes.WORD),
                    ("Data3", ctypes.wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]
            import uuid
            u = uuid.UUID(_KNOWN_FOLDER_GUIDS[key])
            g = GUID()
            g.Data1 = u.time_low
            g.Data2 = u.time_mid
            g.Data3 = u.time_hi_version
            for i, b in enumerate(u.bytes[8:]):
                g.Data4[i] = b
            path_ptr = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(g), 0, None, ctypes.byref(path_ptr)
            )
            if hr == 0 and path_ptr.value:
                p = Path(path_ptr.value)
                ctypes.windll.ole32.CoTaskMemFree(path_ptr)
                if p.exists():
                    return p
        except Exception:
            pass

        # 2. Fallback: User Shell Folders registry
        reg_names = {
            "desktop": "Desktop",
            "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
            "documents": "Personal",
            "pictures": "My Pictures",
            "music": "My Music",
            "videos": "My Video",
        }
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            )
            val, _ = winreg.QueryValueEx(k, reg_names[key])
            winreg.CloseKey(k)
            expanded = os.path.expandvars(str(val))
            p = Path(expanded)
            if p.exists():
                return p
        except Exception:
            pass

        # 3. Fallback: OneDrive subdir check
        onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer") or ""
        sub_map = {
            "desktop": "Desktop", "documents": "Documents",
            "pictures": "Pictures", "downloads": "Downloads",
            "music": "Music", "videos": "Videos",
        }
        if onedrive and key in ("desktop", "documents", "pictures"):
            cand = Path(onedrive) / sub_map[key]
            if cand.exists():
                return cand

    # Standard cross-platform fallback
    if _OS == "Linux":
        xdg = os.environ.get(f"XDG_{key.upper()}_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / key.capitalize()


# ── App Registry Specification ────────────────────────────────────────────────
@dataclass
class AppSpec:
    key: str
    display_name: str
    aliases: tuple[str, ...] = ()
    app_type: str = "native"            # native | uwp | website | browser | explorer | shell_folder
    process_names: tuple[str, ...] = ()
    exe_candidates: tuple[str, ...] = ()
    aumid: str = ""
    uri: str = ""
    url: str = ""
    browser: str = "chrome"
    window_title_patterns: tuple[str, ...] = ()
    window_class_patterns: tuple[str, ...] = ()
    protected_system: bool = False      # e.g. explorer.exe shell must never be killed
    refresh_supported: bool = False
    close_strategy: str = "wm_close"    # wm_close | uwp_close | explorer_windows | browser_window | website_tab


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    ppid: int
    process_name: str
    exe_path: str
    title: str
    class_name: str
    visible: bool
    minimized: bool
    maximized: bool
    foreground: bool
    responding: bool
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    is_dialog: bool = False
    dialog_kind: str = ""               # "" | "save" | "confirm" | "error" | "dialog"
    hosted_title: str = ""


@dataclass
class AppRuntimeRecord:
    key: str
    display_name: str
    pids: list[int] = field(default_factory=list)
    hwnds: list[int] = field(default_factory=list)
    exe_path: str = ""
    last_url: str = ""
    last_launched_ts: float = 0.0
    last_verified_ts: float = 0.0
    running: bool = False


# ── Centralized Verified Official Websites (Chrome Fallback ONLY if not installed locally) ──
OFFICIAL_WEBSITES: dict[str, dict[str, object]] = {
    "whatsapp web": {"display_name": "WhatsApp Web", "url": "https://web.whatsapp.com/", "title_patterns": ("whatsapp",), "aliases": ("whatsapp web", "web whatsapp", "wa web"), "web_only": True},
    "chatgpt": {"display_name": "ChatGPT", "url": "https://chatgpt.com/", "title_patterns": ("chatgpt", "openai"), "aliases": ("chatgpt", "chat gpt", "openai chatgpt")},
    "instagram": {"display_name": "Instagram", "url": "https://www.instagram.com/", "title_patterns": ("instagram",), "aliases": ("instagram", "insta", "ig")},
    "youtube": {"display_name": "YouTube", "url": "https://www.youtube.com/", "title_patterns": ("youtube",), "aliases": ("youtube", "yt", "you tube")},
    "gmail": {"display_name": "Gmail", "url": "https://mail.google.com/", "title_patterns": ("gmail", "inbox", "google mail"), "aliases": ("gmail", "google mail", "g mail")},
    "google": {"display_name": "Google", "url": "https://www.google.com/", "title_patterns": ("google",), "aliases": ("google", "google search"), "web_only": True},
    "github": {"display_name": "GitHub", "url": "https://github.com/", "title_patterns": ("github",), "aliases": ("github", "git hub")},
    "facebook": {"display_name": "Facebook", "url": "https://www.facebook.com/", "title_patterns": ("facebook",), "aliases": ("facebook", "fb")},
    "twitter": {"display_name": "X (Twitter)", "url": "https://x.com/", "title_patterns": ("x", "twitter"), "aliases": ("twitter", "x.com")},
    "linkedin": {"display_name": "LinkedIn", "url": "https://www.linkedin.com/", "title_patterns": ("linkedin",), "aliases": ("linkedin",)},
    "reddit": {"display_name": "Reddit", "url": "https://www.reddit.com/", "title_patterns": ("reddit",), "aliases": ("reddit",)},
    "spotify": {"display_name": "Spotify", "url": "https://open.spotify.com/", "title_patterns": ("spotify",), "aliases": ("spotify", "spotify web")},
    "netflix": {"display_name": "Netflix", "url": "https://www.netflix.com/", "title_patterns": ("netflix",), "aliases": ("netflix",)},
    "amazon": {"display_name": "Amazon", "url": "https://www.amazon.in/", "title_patterns": ("amazon",), "aliases": ("amazon",)},
    "flipkart": {"display_name": "Flipkart", "url": "https://www.flipkart.com/", "title_patterns": ("flipkart",), "aliases": ("flipkart",)},
    "canva": {"display_name": "Canva", "url": "https://www.canva.com/", "title_patterns": ("canva",), "aliases": ("canva",)},
    "figma": {"display_name": "Figma", "url": "https://www.figma.com/", "title_patterns": ("figma",), "aliases": ("figma",)},
    "notion": {"display_name": "Notion", "url": "https://www.notion.so/", "title_patterns": ("notion",), "aliases": ("notion",)},
    "claude": {"display_name": "Claude", "url": "https://claude.ai/", "title_patterns": ("claude",), "aliases": ("claude", "claude ai")},
    "gemini": {"display_name": "Google Gemini", "url": "https://gemini.google.com/", "title_patterns": ("gemini",), "aliases": ("gemini", "google gemini")},
    "google maps": {"display_name": "Google Maps", "url": "https://maps.google.com/", "title_patterns": ("google maps", "maps"), "aliases": ("google maps", "maps")},
    "google drive": {"display_name": "Google Drive", "url": "https://drive.google.com/", "title_patterns": ("google drive", "drive"), "aliases": ("google drive", "drive")},
    "google docs": {"display_name": "Google Docs", "url": "https://docs.google.com/", "title_patterns": ("google docs", "docs"), "aliases": ("google docs", "docs")},
    "google calendar": {"display_name": "Google Calendar", "url": "https://calendar.google.com/", "title_patterns": ("google calendar", "calendar"), "aliases": ("google calendar",)},
    "google meet": {"display_name": "Google Meet", "url": "https://meet.google.com/", "title_patterns": ("google meet", "meet"), "aliases": ("google meet", "meet")},
    "discord": {"display_name": "Discord", "url": "https://discord.com/app", "title_patterns": ("discord",), "aliases": ("discord", "discord web")},
    "telegram": {"display_name": "Telegram", "url": "https://web.telegram.org/", "title_patterns": ("telegram",), "aliases": ("telegram", "telegram web")},
    "pinterest": {"display_name": "Pinterest", "url": "https://www.pinterest.com/", "title_patterns": ("pinterest",), "aliases": ("pinterest",)},
    "twitch": {"display_name": "Twitch", "url": "https://www.twitch.tv/", "title_patterns": ("twitch",), "aliases": ("twitch",)},
    "wikipedia": {"display_name": "Wikipedia", "url": "https://www.wikipedia.org/", "title_patterns": ("wikipedia",), "aliases": ("wikipedia", "wiki")},
    "stackoverflow": {"display_name": "Stack Overflow", "url": "https://stackoverflow.com/", "title_patterns": ("stack overflow",), "aliases": ("stackoverflow", "stack overflow")},
}

_OFFICIAL_WEB_ALIAS_MAP: dict[str, str] = {}
for _wk, _wmeta in OFFICIAL_WEBSITES.items():
    _OFFICIAL_WEB_ALIAS_MAP[_wk.lower()] = _wk
    for _wal in _wmeta.get("aliases", ()):
        _OFFICIAL_WEB_ALIAS_MAP[str(_wal).lower()] = _wk


# ── Centralized Registry Definitions ──────────────────────────────────────────
_REGISTRY_SPECS: list[AppSpec] = [
    AppSpec(
        key="whatsapp",
        display_name="WhatsApp",
        aliases=("whatsapp", "whatsapp desktop", "whats app", "wp", "wa"),
        app_type="uwp",
        process_names=("whatsapp.root.exe", "whatsapp.exe"),
        aumid="5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
        uri="whatsapp:",
        window_title_patterns=("whatsapp",),
        window_class_patterns=("winuidesktopwin32windowclass", "applicationframewindow"),
        close_strategy="uwp_close",
    ),
    AppSpec(
        key="whatsapp_web",
        display_name="WhatsApp Web",
        aliases=("whatsapp web", "web whatsapp", "wa web"),
        app_type="website",
        url="https://web.whatsapp.com/",
        browser="chrome",
        window_title_patterns=("whatsapp",),
        refresh_supported=True,
        close_strategy="website_tab",
    ),
    AppSpec(
        key="chrome",
        display_name="Google Chrome",
        aliases=("chrome", "google chrome", "googlechrome", "browser"),
        app_type="browser",
        process_names=("chrome.exe",),
        exe_candidates=(
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ),
        window_title_patterns=("google chrome", "chrome"),
        window_class_patterns=("chrome_widgetwin_1",),
        refresh_supported=True,
        close_strategy="browser_window",
    ),
    AppSpec(
        key="youtube",
        display_name="YouTube",
        aliases=("youtube", "yt", "you tube"),
        app_type="website",
        url="https://www.youtube.com/",
        browser="chrome",
        window_title_patterns=("youtube",),
        refresh_supported=True,
        close_strategy="website_tab",
    ),
    AppSpec(
        key="gmail",
        display_name="Gmail",
        aliases=("gmail", "google mail", "g mail"),
        app_type="website",
        url="https://mail.google.com/",
        browser="chrome",
        window_title_patterns=("gmail", "inbox"),
        refresh_supported=True,
        close_strategy="website_tab",
    ),
    AppSpec(
        key="microsoft_store",
        display_name="Microsoft Store",
        aliases=("microsoft store", "ms store", "windows store", "store"),
        app_type="uwp",
        process_names=("winstore.app.exe",),
        aumid="Microsoft.WindowsStore_8wekyb3d8bbwe!App",
        uri="ms-windows-store:",
        window_title_patterns=("microsoft store",),
        window_class_patterns=("applicationframewindow", "winuidesktopwin32windowclass"),
        close_strategy="uwp_close",
    ),
    AppSpec(
        key="file_explorer",
        display_name="File Explorer",
        aliases=("file explorer", "file manager", "explorer", "windows explorer", "files", "my computer", "this pc", "finder"),
        app_type="explorer",
        process_names=("explorer.exe",),
        exe_candidates=(r"C:\Windows\explorer.exe",),
        window_title_patterns=("file explorer", "this pc", "home", "desktop", "downloads", "documents", "pictures", "videos", "music", "local disk"),
        window_class_patterns=("cabinetwclass", "explorewclass"),
        protected_system=True,
        refresh_supported=True,
        close_strategy="explorer_windows",
    ),
    AppSpec(
        key="recycle_bin",
        display_name="Recycle Bin",
        aliases=("recycle bin", "trash", "bin", "recyclebin"),
        app_type="shell_folder",
        process_names=("explorer.exe",),
        uri="shell:RecycleBinFolder",
        window_title_patterns=("recycle bin",),
        window_class_patterns=("cabinetwclass", "explorewclass"),
        protected_system=True,
        refresh_supported=True,
        close_strategy="explorer_windows",
    ),
    AppSpec(
        key="notepad",
        display_name="Notepad",
        aliases=("notepad", "note pad", "text editor", "textedit"),
        app_type="native",
        process_names=("notepad.exe",),
        exe_candidates=(
            os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\notepad.exe"),
            r"C:\Windows\System32\notepad.exe",
        ),
        window_title_patterns=("notepad",),
        window_class_patterns=("notepad",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="vscode",
        display_name="Visual Studio Code",
        aliases=("vscode", "vs code", "visual studio code", "code"),
        app_type="native",
        process_names=("code.exe",),
        exe_candidates=(
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
            r"C:\Program Files\Microsoft VS Code\Code.exe",
        ),
        window_title_patterns=("visual studio code",),
        window_class_patterns=("chrome_widgetwin_1",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="antigravity",
        display_name="Antigravity",
        aliases=("antigravity", "anti gravity", "google antigravity"),
        app_type="native",
        process_names=("antigravity.exe",),
        exe_candidates=(
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe"),
            r"C:\Program Files\Antigravity\Antigravity.exe",
            os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Antigravity.lnk"),
            os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Antigravity\Antigravity.lnk"),
        ),
        window_title_patterns=("antigravity",),
        window_class_patterns=("chrome_widgetwin_1",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="calculator",
        display_name="Calculator",
        aliases=("calculator", "calc"),
        app_type="uwp",
        process_names=("calculatorapp.exe", "calc.exe"),
        exe_candidates=(r"C:\Windows\System32\calc.exe",),
        aumid="Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
        uri="calculator:",
        window_title_patterns=("calculator",),
        window_class_patterns=("applicationframewindow",),
        close_strategy="uwp_close",
    ),
    AppSpec(
        key="settings",
        display_name="Settings",
        aliases=("settings", "windows settings", "system settings", "control panel settings"),
        app_type="uwp",
        process_names=("systemsettings.exe",),
        aumid="windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel",
        uri="ms-settings:",
        window_title_patterns=("settings",),
        window_class_patterns=("applicationframewindow",),
        close_strategy="uwp_close",
    ),
    # ── Additional common apps (preserving everything in old open_app.py) ────
    AppSpec(
        key="edge",
        display_name="Microsoft Edge",
        aliases=("edge", "microsoft edge", "ms edge", "msedge"),
        app_type="browser",
        process_names=("msedge.exe",),
        exe_candidates=(
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
        window_title_patterns=("microsoft edge",),
        window_class_patterns=("chrome_widgetwin_1",),
        refresh_supported=True,
        close_strategy="browser_window",
    ),
    AppSpec(
        key="firefox",
        display_name="Firefox",
        aliases=("firefox", "mozilla firefox"),
        app_type="browser",
        process_names=("firefox.exe",),
        exe_candidates=(r"C:\Program Files\Mozilla Firefox\firefox.exe",),
        window_title_patterns=("firefox",),
        refresh_supported=True,
        close_strategy="browser_window",
    ),
    AppSpec(
        key="brave",
        display_name="Brave",
        aliases=("brave", "brave browser"),
        app_type="browser",
        process_names=("brave.exe",),
        exe_candidates=(
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        ),
        window_title_patterns=("brave",),
        window_class_patterns=("chrome_widgetwin_1",),
        refresh_supported=True,
        close_strategy="browser_window",
    ),
    AppSpec(
        key="opera",
        display_name="Opera",
        aliases=("opera", "opera gx"),
        app_type="browser",
        process_names=("opera.exe",),
        window_title_patterns=("opera",),
        window_class_patterns=("chrome_widgetwin_1",),
        refresh_supported=True,
        close_strategy="browser_window",
    ),
    AppSpec(
        key="telegram",
        display_name="Telegram",
        aliases=("telegram", "telegram desktop"),
        app_type="native",
        process_names=("telegram.exe",),
        exe_candidates=(
            os.path.expandvars(r"%APPDATA%\Telegram Desktop\Telegram.exe"),
        ),
        window_title_patterns=("telegram",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="discord",
        display_name="Discord",
        aliases=("discord",),
        app_type="native",
        process_names=("discord.exe",),
        window_title_patterns=("discord",),
        window_class_patterns=("chrome_widgetwin_1",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="slack",
        display_name="Slack",
        aliases=("slack",),
        app_type="native",
        process_names=("slack.exe",),
        window_title_patterns=("slack",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="zoom",
        display_name="Zoom",
        aliases=("zoom", "zoom workplace"),
        app_type="native",
        process_names=("zoom.exe",),
        exe_candidates=(
            os.path.expandvars(r"%APPDATA%\Zoom\bin\Zoom.exe"),
        ),
        window_title_patterns=("zoom",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="teams",
        display_name="Microsoft Teams",
        aliases=("teams", "microsoft teams", "msteams"),
        app_type="uwp",
        process_names=("ms-teams.exe", "teams.exe"),
        uri="msteams:",
        window_title_patterns=("microsoft teams", "teams"),
        close_strategy="uwp_close",
    ),
    AppSpec(
        key="spotify",
        display_name="Spotify",
        aliases=("spotify",),
        app_type="native",
        process_names=("spotify.exe",),
        exe_candidates=(
            os.path.expandvars(r"%APPDATA%\Spotify\Spotify.exe"),
        ),
        uri="spotify:",
        window_title_patterns=("spotify",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="vlc",
        display_name="VLC",
        aliases=("vlc", "vlc media player"),
        app_type="native",
        process_names=("vlc.exe",),
        exe_candidates=(
            r"C:\Program Files\VideoLAN\VLC\vlc.exe",
            r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
        ),
        window_title_patterns=("vlc",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="terminal",
        display_name="Windows Terminal",
        aliases=("terminal", "windows terminal", "wt"),
        app_type="uwp",
        process_names=("windowsterminal.exe",),
        exe_candidates=(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe"),),
        window_title_patterns=("windows powershell", "command prompt", "terminal", "pwsh"),
        window_class_patterns=("cascadia_hosting_window_class",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="cmd",
        display_name="Command Prompt",
        aliases=("cmd", "command prompt"),
        app_type="native",
        process_names=("cmd.exe",),
        exe_candidates=(r"C:\Windows\System32\cmd.exe",),
        window_title_patterns=("command prompt", "cmd.exe"),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="powershell",
        display_name="PowerShell",
        aliases=("powershell", "pwsh"),
        app_type="native",
        process_names=("powershell.exe", "pwsh.exe"),
        exe_candidates=(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",),
        window_title_patterns=("powershell",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="task_manager",
        display_name="Task Manager",
        aliases=("task manager", "taskmgr"),
        app_type="native",
        process_names=("taskmgr.exe",),
        exe_candidates=(r"C:\Windows\System32\Taskmgr.exe",),
        window_title_patterns=("task manager",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="paint",
        display_name="Paint",
        aliases=("paint", "mspaint"),
        app_type="native",
        process_names=("mspaint.exe",),
        exe_candidates=(
            os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\mspaint.exe"),
            r"C:\Windows\System32\mspaint.exe",
        ),
        window_title_patterns=("paint",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="word",
        display_name="Microsoft Word",
        aliases=("word", "microsoft word", "winword"),
        app_type="native",
        process_names=("winword.exe",),
        window_title_patterns=("word",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="excel",
        display_name="Microsoft Excel",
        aliases=("excel", "microsoft excel"),
        app_type="native",
        process_names=("excel.exe",),
        window_title_patterns=("excel",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="powerpoint",
        display_name="Microsoft PowerPoint",
        aliases=("powerpoint", "microsoft powerpoint", "ppt"),
        app_type="native",
        process_names=("powerpnt.exe",),
        window_title_patterns=("powerpoint",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="notion",
        display_name="Notion",
        aliases=("notion",),
        app_type="native",
        process_names=("notion.exe",),
        window_title_patterns=("notion",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="obsidian",
        display_name="Obsidian",
        aliases=("obsidian",),
        app_type="native",
        process_names=("obsidian.exe",),
        window_title_patterns=("obsidian",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="steam",
        display_name="Steam",
        aliases=("steam",),
        app_type="native",
        process_names=("steam.exe",),
        window_title_patterns=("steam",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="github_desktop",
        display_name="GitHub Desktop",
        aliases=("github desktop",),
        app_type="native",
        process_names=("githubdesktop.exe",),
        window_title_patterns=("github desktop",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="postman",
        display_name="Postman",
        aliases=("postman",),
        app_type="native",
        process_names=("postman.exe",),
        window_title_patterns=("postman",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="figma",
        display_name="Figma",
        aliases=("figma",),
        app_type="native",
        process_names=("figma.exe",),
        window_title_patterns=("figma",),
        close_strategy="wm_close",
    ),
    AppSpec(
        key="blender",
        display_name="Blender",
        aliases=("blender",),
        app_type="native",
        process_names=("blender.exe",),
        window_title_patterns=("blender",),
        close_strategy="wm_close",
    ),
]

_SPECS_BY_KEY: dict[str, AppSpec] = {s.key: s for s in _REGISTRY_SPECS}
_ALIAS_MAP: dict[str, AppSpec] = {}
for _s in _REGISTRY_SPECS:
    _ALIAS_MAP[_s.key.replace("_", " ")] = _s
    _ALIAS_MAP[_s.display_name.lower()] = _s
    for _al in _s.aliases:
        _ALIAS_MAP[_al.lower()] = _s


# ── Runtime State Registry (records opened PIDs/HWNDs) ────────────────────────
class _AppStateStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[str, AppRuntimeRecord] = {}
        self._start_apps_cache: dict[str, str] | None = None
        self._lnk_cache: dict[str, Path] | None = None
        self._uninstall_cache: dict[str, str] | None = None

    def record(self, spec: AppSpec, windows: list[WindowInfo], pids: list[int],
               launched: bool = False, url: str = "") -> AppRuntimeRecord:
        now = time.time()
        with self._lock:
            rec = self._records.get(spec.key)
            if rec is None:
                rec = AppRuntimeRecord(key=spec.key, display_name=spec.display_name)
                self._records[spec.key] = rec
            rec.pids = sorted(set(pids) | {w.pid for w in windows if w.pid})
            rec.hwnds = [w.hwnd for w in windows if w.hwnd]
            if windows and windows[0].exe_path:
                rec.exe_path = windows[0].exe_path
            if url:
                rec.last_url = url
            if launched:
                rec.last_launched_ts = now
            rec.last_verified_ts = now
            rec.running = bool(windows or pids)
            return rec

    def get(self, key: str) -> Optional[AppRuntimeRecord]:
        with self._lock:
            return self._records.get(key)

    def clear_running(self, key: str) -> None:
        with self._lock:
            rec = self._records.get(key)
            if rec:
                rec.running = False
                rec.pids = []
                rec.hwnds = []
                rec.last_verified_ts = time.time()

    def get_start_apps(self) -> dict[str, str]:
        with self._lock:
            if self._start_apps_cache is not None:
                return self._start_apps_cache
        mapping: dict[str, str] = {}
        if _WIN:
            try:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     "Get-StartApps | ConvertTo-Json -Compress"],
                    capture_output=True, text=True, timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                import json
                data = json.loads(res.stdout or "[]")
                if isinstance(data, dict):
                    data = [data]
                for item in data:
                    name = str(item.get("Name") or "").strip().lower()
                    appid = str(item.get("AppID") or "").strip()
                    if name and appid:
                        mapping[name] = appid
            except Exception:
                pass
        with self._lock:
            self._start_apps_cache = mapping
        return mapping

    def get_start_menu_shortcuts(self) -> dict[str, Path]:
        with self._lock:
            if self._lnk_cache is not None:
                return self._lnk_cache
        found: dict[str, Path] = {}
        if _WIN:
            roots = [
                Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                get_known_folder("desktop"),
            ]
            for root in roots:
                if not root.exists():
                    continue
                try:
                    for p in root.rglob("*.lnk"):
                        nm = p.stem.lower().strip()
                        if nm and nm not in found:
                            found[nm] = p
                except Exception:
                    continue
        with self._lock:
            self._lnk_cache = found
        return found

    def get_installed_registry_apps(self) -> dict[str, str]:
        """Discover installed desktop applications from Windows Uninstall Registry keys."""
        with self._lock:
            if self._uninstall_cache is not None:
                return self._uninstall_cache
        found: dict[str, str] = {}
        if _WIN:
            try:
                import winreg
                reg_paths = (
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                )
                for hive, sub in reg_paths:
                    try:
                        root_key = winreg.OpenKey(hive, sub)
                    except OSError:
                        continue
                    try:
                        n_sub = winreg.QueryInfoKey(root_key)[0]
                        for i in range(n_sub):
                            try:
                                sk_name = winreg.EnumKey(root_key, i)
                                sk = winreg.OpenKey(root_key, sk_name)
                                try:
                                    disp, _ = winreg.QueryValueEx(sk, "DisplayName")
                                    dname = str(disp or "").strip().lower()
                                except OSError:
                                    dname = ""
                                if not dname or dname in found:
                                    winreg.CloseKey(sk)
                                    continue
                                exe_path = ""
                                for val_name in ("DisplayIcon", "InstallLocation"):
                                    try:
                                        v, _ = winreg.QueryValueEx(sk, val_name)
                                        vs = str(v or "").strip().strip('"')
                                        if "," in vs:
                                            vs = vs.split(",", 1)[0].strip().strip('"')
                                        if vs.lower().endswith(".exe") and Path(vs).exists():
                                            exe_path = vs
                                            break
                                    except OSError:
                                        continue
                                winreg.CloseKey(sk)
                                if exe_path:
                                    found[dname] = exe_path
                            except OSError:
                                continue
                    finally:
                        winreg.CloseKey(root_key)
            except Exception:
                pass
        with self._lock:
            self._uninstall_cache = found
        return found


_STATE = _AppStateStore()


def _lookup_official_website(query_low: str) -> Optional[dict[str, object]]:
    if query_low in _OFFICIAL_WEB_ALIAS_MAP:
        return OFFICIAL_WEBSITES[_OFFICIAL_WEB_ALIAS_MAP[query_low]]
    return None


def _discover_installed_dynamic_spec(q: str, raw_name: str) -> Optional[AppSpec]:
    """Search installed desktop / UWP / Start Menu / Registry apps on Windows FIRST."""
    exe = find_exe_path_windows(q)
    aumid = ""
    if _WIN and not exe:
        start_apps = _STATE.get_start_apps()
        if q in start_apps:
            aumid = start_apps[q]
        else:
            for nm, aid in start_apps.items():
                if (nm == q or (len(q) >= 4 and re.search(rf"\b{re.escape(q)}\b", nm))) and not aid.startswith("http"):
                    aumid = aid
                    break
    if not exe and not aumid and _WIN:
        reg_apps = _STATE.get_installed_registry_apps()
        if q in reg_apps:
            exe = reg_apps[q]
        else:
            for nm, ep in reg_apps.items():
                if len(q) >= 4 and re.search(rf"\b{re.escape(q)}\b", nm):
                    exe = ep
                    break
    if exe or aumid:
        inferred_procs: tuple[str, ...] = ()
        if exe:
            el = exe.lower()
            if el.endswith(".exe"):
                inferred_procs = (Path(exe).name.lower(),)
            elif el.endswith(".lnk") and _WIN:
                # Resolve real target .exe of Start Menu .lnk shortcuts so verification matches
                # by process_name even when the app's window title shows a project/document name!
                resolved_target_exe = ""
                try:
                    import win32com.client  # type: ignore
                    sh = win32com.client.Dispatch("WScript.Shell")
                    tp = str(sh.CreateShortCut(exe).Targetpath or "").strip()
                    if tp.lower().endswith(".exe"):
                        resolved_target_exe = Path(tp).name.lower()
                except Exception:
                    pass
                stem_exe = f"{Path(exe).stem.lower()}.exe"
                cands_p = []
                for p_nm in (resolved_target_exe, stem_exe):
                    if p_nm and p_nm not in cands_p:
                        cands_p.append(p_nm)
                inferred_procs = tuple(cands_p)
        return AppSpec(
            key=re.sub(r"[^a-z0-9_]+", "_", q).strip("_") or "custom_app",
            display_name=raw_name.strip(),
            aliases=(q,),
            app_type="uwp" if (aumid and not exe) else "native",
            process_names=inferred_procs,
            exe_candidates=(exe,) if exe else (),
            aumid=aumid,
            window_title_patterns=(q,),
            close_strategy="uwp_close" if (aumid and not exe) else "wm_close",
        )
    return None


# ── App Resolution (Phase 10: Installed Desktop Priority FIRST -> Official Website Fallback) ──
def resolve_app_spec(raw_name: str) -> Optional[AppSpec]:
    """Resolve app name with Installed-App-First priority and verified Official Website fallback."""
    q = re.sub(r"\s+", " ", (raw_name or "").lower().strip())
    q = re.sub(r"[.!?,]+$", "", q).strip()
    if not q:
        return None

    web_entry = _lookup_official_website(q)

    # 0. Strict YouTube Chrome-Tab vs. Installed YouTube App (PWA) routing (User Decision 1):
    #    - "youtube in chrome" / "chrome youtube" / "youtube tab" -> ALWAYS real Chrome tab
    #    - "youtube app" / "youtube desktop" / "youtube pwa"      -> ALWAYS installed YouTube PWA
    #    - plain "youtube" -> reuse whichever is already open; default to real Chrome tab if neither is open
    if re.search(r"\byoutube\b", q):
        _yt_web_spec = AppSpec(
            key="youtube",
            display_name="YouTube",
            aliases=("youtube", "youtube in chrome", "youtube.com"),
            app_type="website",
            url="https://www.youtube.com/",
            browser="chrome",
            window_title_patterns=("youtube", "youtu.be"),
            refresh_supported=True,
            close_strategy="website_tab",
        )
        if re.search(r"\b(?:chrome|browser|tab|web(?:site)?)\b", q):
            return _yt_web_spec
        if re.search(r"\b(?:app|desktop|pwa)\b", q):
            dyn_yt = _discover_installed_dynamic_spec("youtube", "YouTube")
            return dyn_yt or _yt_web_spec
        if q in ("youtube", "yt", "you tube"):
            # Reuse whichever YouTube (PWA or Chrome tab) is already open; otherwise default to real Chrome tab
            if _WIN:
                for w in enumerate_windows(include_invisible=False, fast=True):
                    if (w.process_name or "").lower() == "chrome.exe" and "youtube" in (w.title or "").lower():
                        if " - google chrome" not in (w.title or "").lower():
                            dyn_yt = _discover_installed_dynamic_spec("youtube", "YouTube")
                            if dyn_yt is not None:
                                return dyn_yt
                        else:
                            return _yt_web_spec
            return _yt_web_spec

    # 1. Explicit web-only requests ('whatsapp web', 'google')
    if web_entry and web_entry.get("web_only"):
        return AppSpec(
            key=re.sub(r"[^a-z0-9_]+", "_", q).strip("_") or "web_app",
            display_name=str(web_entry["display_name"]),
            aliases=tuple(str(a) for a in web_entry.get("aliases", (q,))),
            app_type="website",
            url=str(web_entry["url"]),
            browser="chrome",
            window_title_patterns=tuple(str(p) for p in web_entry.get("title_patterns", (q,))),
            refresh_supported=True,
            close_strategy="website_tab",
        )

    # 2. Known local/native/UWP specs when installed or running
    known_spec: Optional[AppSpec] = _ALIAS_MAP.get(q)
    if known_spec is None:
        for alias in sorted(_ALIAS_MAP.keys(), key=len, reverse=True):
            if len(alias) >= 4 and re.search(rf"\b{re.escape(alias)}\b", q):
                known_spec = _ALIAS_MAP[alias]
                break

    if known_spec is not None and known_spec.app_type != "website":
        if known_spec.app_type in ("explorer", "shell_folder") or find_app_windows(known_spec) or _resolve_spec_exe(known_spec) or known_spec.aumid or known_spec.uri:
            return known_spec
        if web_entry is None:
            web_entry = _lookup_official_website(known_spec.key)
            if web_entry is None:
                return known_spec

    # 3. Dynamic Windows installed-app discovery FIRST (ChatGPT Desktop, Start Menu, Registry, UWP)
    dyn_spec = _discover_installed_dynamic_spec(q, raw_name)
    if dyn_spec is not None:
        return dyn_spec

    # 4. Verified Official Website fallback in Chrome (Instagram, ChatGPT, Canva, Claude, etc.)
    if web_entry is not None:
        return AppSpec(
            key=re.sub(r"[^a-z0-9_]+", "_", q).strip("_") or "web_app",
            display_name=str(web_entry["display_name"]),
            aliases=tuple(str(a) for a in web_entry.get("aliases", (q,))),
            app_type="website",
            url=str(web_entry["url"]),
            browser="chrome",
            window_title_patterns=tuple(str(p) for p in web_entry.get("title_patterns", (q,))),
            refresh_supported=True,
            close_strategy="website_tab",
        )

    if known_spec is not None:
        return known_spec

    return None


def find_exe_path_windows(app_name: str) -> str:
    """Locate an executable on Windows via PATH, App Paths registry, or Start Menu."""
    if not _WIN:
        return ""
    q = (app_name or "").strip().strip('"')
    if not q:
        return ""
    p = Path(q)
    if p.exists() and p.is_file():
        return str(p)
    w = shutil.which(q) or shutil.which(q.split(".")[0])
    if w:
        return w
    # Registry App Paths
    try:
        import winreg
        exe_key = q if q.lower().endswith(".exe") else f"{q}.exe"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                k = winreg.OpenKey(
                    hive,
                    rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_key}",
                )
                val = str(winreg.QueryValue(k, None)).strip().strip('"')
                winreg.CloseKey(k)
                if val and Path(val).exists():
                    return val
            except Exception:
                continue
    except Exception:
        pass
    # Start Menu shortcut match
    shortcuts = _STATE.get_start_menu_shortcuts()
    ql = q.lower()
    if ql in shortcuts:
        return str(shortcuts[ql])
    for nm, lnk in shortcuts.items():
        if len(ql) >= 4 and ql in nm:
            return str(lnk)
    return ""


def find_chrome_exe() -> str:
    """Return the installed Google Chrome executable path on Windows (fast cached candidate lookup)."""
    spec = _SPECS_BY_KEY.get("chrome")
    if spec is not None:
        exe = _resolve_spec_exe(spec)
        if exe:
            return exe
    return find_exe_path_windows("chrome.exe")


def _resolve_spec_exe(spec: AppSpec) -> str:
    for cand in spec.exe_candidates:
        if cand and Path(cand).exists():
            return cand
    for pn in spec.process_names:
        found = find_exe_path_windows(pn)
        if found:
            return found
    return ""


# ── Process & Window Classification & Discovery ───────────────────────────────
def classify_process(proc_name: str, ppid: int = 0, has_visible_window: bool = False) -> str:
    """Classify a process into: system | browser_subprocess | helper | app | unrelated."""
    nm = (proc_name or "").lower().strip()
    if not nm:
        return "unrelated"
    if nm in _SYSTEM_PROCESSES:
        return "system"
    if nm == "explorer.exe" and not has_visible_window:
        return "system"
    if nm in ("msedgewebview2.exe", "crashpad_handler.exe", "googleupdate.exe", "updater.exe"):
        return "helper"
    if nm in _BROWSER_EXECUTABLES:
        return "app" if has_visible_window else "browser_subprocess"
    if has_visible_window:
        return "app"
    return "helper" if any(k in nm for k in ("helper", "service", "update", "broker", "daemon", "agent")) else "app"


def _is_window_responding(hwnd: int) -> bool:
    if not _WIN:
        return True
    try:
        # SMTO_ABORTIFHUNG = 0x0002, WM_NULL = 0x0000
        res = ctypes.c_size_t(0)
        ok = ctypes.windll.user32.SendMessageTimeoutW(
            hwnd, 0x0000, 0, 0, 0x0002, 80, ctypes.byref(res)
        )
        return bool(ok)
    except Exception:
        return True


def _detect_dialog_kind(title: str, class_name: str, child_texts: str = "") -> tuple[bool, str]:
    cls = (class_name or "").lower()
    t = (title or "").lower()
    combined = f"{t} {child_texts.lower()}"
    is_dlg = cls in ("#32770", "contentdialog", "taskdialog") or (
        any(k in t for k in ("save as", "confirm", "error", "warning", "do you want to save", "properties"))
    )
    if not is_dlg:
        return False, ""
    if any(k in combined for k in ("save changes", "do you want to save", "unsaved", "save as")):
        return True, "save"
    if any(k in combined for k in ("error", "failed", "cannot", "denied", "not responding")):
        return True, "error"
    if any(k in combined for k in ("confirm", "are you sure", "delete", "replace", "overwrite")):
        return True, "confirm"
    return True, "dialog"


def _get_proc_info(pid: int, *, include_exe: bool = True) -> tuple[str, int, str]:
    if not _PSUTIL or pid <= 0:
        return "", 0, ""
    try:
        p = psutil.Process(pid)
        name = p.name() or ""
        ppid = p.ppid() or 0 if include_exe else 0
        exe = ""
        if include_exe:
            try:
                exe = p.exe() or ""
            except Exception:
                pass
        return name, ppid, exe
    except Exception:
        return "", 0, ""


def enumerate_windows(include_invisible: bool = False, *, fast: bool = False) -> list[WindowInfo]:
    """Enumerate live Windows top-level windows (foreground, visible, minimized, background).
    When `fast=True`, skips per-window SendMessageTimeoutW and psutil.exe() calls for ~5-12ms latency."""
    if not _WIN:
        return []
    fg_hwnd = win32gui.GetForegroundWindow()
    results: list[WindowInfo] = []
    proc_cache: dict[int, tuple[str, int, str]] = {}

    def _cb(hwnd: int, _extra) -> bool:
        try:
            if not win32gui.IsWindow(hwnd):
                return True
            visible = bool(win32gui.IsWindowVisible(hwnd))
            if not visible and not include_invisible:
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            cls = (win32gui.GetClassName(hwnd) or "").strip()
            # Skip completely empty/cloaked helper windows unless explicitly requested
            if not include_invisible and not title and cls not in (
                "CabinetWClass", "ExploreWClass", "Notepad", "Chrome_WidgetWin_1"
            ):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid not in proc_cache:
                proc_cache[pid] = _get_proc_info(pid, include_exe=(not fast))
            pname, ppid, exe = proc_cache[pid]
            minimized = bool(win32gui.IsIconic(hwnd))
            maximized = bool(ctypes.windll.user32.IsZoomed(hwnd))
            rect = win32gui.GetWindowRect(hwnd)
            responding = True if fast else _is_window_responding(hwnd)

            # Inspect hosted UWP title inside ApplicationFrameWindow
            hosted_title = ""
            if cls == "ApplicationFrameWindow":
                def _child_cb(ch, _):
                    nonlocal hosted_title
                    try:
                        ccls = win32gui.GetClassName(ch)
                        if ccls == "Windows.UI.Core.CoreWindow":
                            ct = (win32gui.GetWindowText(ch) or "").strip()
                            if ct:
                                hosted_title = ct
                                return False
                    except Exception:
                        pass
                    return True
                try:
                    win32gui.EnumChildWindows(hwnd, _child_cb, None)
                except Exception:
                    pass

            is_dlg, dlg_kind = _detect_dialog_kind(title, cls)
            results.append(WindowInfo(
                hwnd=hwnd,
                pid=pid,
                ppid=ppid,
                process_name=pname,
                exe_path=exe,
                title=title,
                class_name=cls,
                visible=visible,
                minimized=minimized,
                maximized=maximized,
                foreground=(hwnd == fg_hwnd),
                responding=responding,
                rect=rect,
                is_dialog=is_dlg,
                dialog_kind=dlg_kind,
                hosted_title=hosted_title,
            ))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return results


def _window_matches_spec(w: WindowInfo, spec: AppSpec) -> bool:
    pname = (w.process_name or "").lower()
    title = (w.title or "").lower()
    htitle = (w.hosted_title or "").lower()
    cls = (w.class_name or "").lower()
    spec_procs = {p.lower() for p in spec.process_names}

    # Special: File Explorer vs Recycle Bin (both are CabinetWClass/explorer.exe!)
    if spec.key == "recycle_bin":
        return cls in ("cabinetwclass", "explorewclass") and "recycle bin" in title
    if spec.key == "file_explorer":
        return cls in ("cabinetwclass", "explorewclass") and "recycle bin" not in title

    # Special: websites inside Chrome
    if spec.app_type == "website":
        if pname != "chrome.exe" and "chrome" not in pname:
            return False
        return any(pat in title for pat in spec.window_title_patterns)

    # Special: VS Code vs Chrome (both use Chrome_WidgetWin_1!)
    if spec.key == "vscode":
        return pname == "code.exe"
    if spec.key == "chrome":
        return pname == "chrome.exe" and cls == "chrome_widgetwin_1" and bool(title)

    # Exact process match
    if pname and pname in spec_procs:
        if spec.window_class_patterns and cls:
            if any(cp in cls for cp in spec.window_class_patterns):
                return True
        if title or htitle:
            return True

    # UWP ApplicationFrameHost wrapper match (e.g. Calculator, Settings, Microsoft Store, WhatsApp)
    if pname == "applicationframehost.exe" or cls == "applicationframewindow":
        combined = f"{title} {htitle}"
        if any(pat in combined for pat in spec.window_title_patterns):
            return True

    # Chrome / Edge installed PWA shortcuts (e.g. Start Menu\Programs\Chrome Apps\YouTube.lnk):
    # These launch as standalone Chrome_WidgetWin_1 windows inside chrome.exe / msedge.exe
    # whose title matches the app name ("YouTube", "<Video> - YouTube") without a dedicated .exe.
    is_browser_pwa = (
        spec.key in ("youtube", "whatsapp_web", "chatgpt", "gmail", "instagram")
        or any(
            ("chrome apps" in c.lower() or "edge apps" in c.lower() or "chrome_proxy" in c.lower())
            for c in (spec.exe_candidates or ())
        )
    )
    if is_browser_pwa and pname in _BROWSER_EXECUTABLES and spec.window_title_patterns:
        if any(pat in title for pat in spec.window_title_patterns):
            return True

    # Fallback: title match only if non-browser or spec allows
    if spec.app_type != "browser" and spec.window_title_patterns:
        if pname not in _BROWSER_EXECUTABLES and any(pat in title for pat in spec.window_title_patterns):
            # Avoid matching Notepad editing a file called "WhatsApp.txt" or Chrome tab titled "WhatsApp"
            if spec.key not in ("notepad",) and pname == "notepad.exe":
                return False
            return True
    return False


def find_app_windows(spec: AppSpec, include_invisible: bool = False, *, fast: bool = False) -> list[WindowInfo]:
    wins = enumerate_windows(include_invisible=include_invisible, fast=fast)
    matched = [w for w in wins if _window_matches_spec(w, spec)]
    # Sort: foreground first, then standalone PWA window (no " - google chrome" suffix) ahead of generic tabs,
    # then visible non-minimized, then minimized
    matched.sort(key=lambda w: (not w.foreground, w.minimized, not w.visible, " - google chrome" in (w.title or "").lower()))
    return matched


def find_app_processes(spec: AppSpec) -> list[psutil.Process]:
    if not _PSUTIL or spec.app_type in ("website", "explorer", "shell_folder"):
        return []
    targets = {p.lower() for p in spec.process_names}
    if not targets:
        return []
    out: list[psutil.Process] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            nm = (p.info.get("name") or "").lower()
            if nm in targets and nm not in _SYSTEM_PROCESSES:
                out.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return out


# ── Window Manipulation Helpers ───────────────────────────────────────────────
def _force_foreground(hwnd: int) -> bool:
    if not _WIN or not win32gui.IsWindow(hwnd):
        return False
    try:
        iconic = bool(win32gui.IsIconic(hwnd))
        fg = win32gui.GetForegroundWindow()
        if fg == hwnd and not iconic:
            return True
        if iconic:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.05)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

        fg = win32gui.GetForegroundWindow()
        if fg == hwnd:
            return True
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid, _ = win32process.GetWindowThreadProcessId(fg) if fg else (0, 0)
        tgt_tid, _ = win32process.GetWindowThreadProcessId(hwnd)
        if fg_tid and fg_tid != cur_tid:
            ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, True)
        if tgt_tid and tgt_tid != cur_tid:
            ctypes.windll.user32.AttachThreadInput(tgt_tid, cur_tid, True)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if fg_tid and fg_tid != cur_tid:
                ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, False)
            if tgt_tid and tgt_tid != cur_tid:
                ctypes.windll.user32.AttachThreadInput(tgt_tid, cur_tid, False)
        for _ in range(4):
            if win32gui.GetForegroundWindow() == hwnd:
                return True
            time.sleep(0.015)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception:
        return False


def _send_hotkey_vk(vk_mods: list[int], vk_key: int) -> None:
    if not _WIN:
        return
    KEYEVENTF_KEYUP = 0x0002
    for m in vk_mods:
        ctypes.windll.user32.keybd_event(m, 0, 0, 0)
    time.sleep(0.03)
    ctypes.windll.user32.keybd_event(vk_key, 0, 0, 0)
    time.sleep(0.04)
    ctypes.windll.user32.keybd_event(vk_key, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.03)
    for m in reversed(vk_mods):
        ctypes.windll.user32.keybd_event(m, 0, KEYEVENTF_KEYUP, 0)


def _find_child_dialogs(pid: int) -> list[WindowInfo]:
    """Find any open dialog boxes (#32770 / Save / Confirm / Error) owned by PID."""
    return [
        w for w in enumerate_windows(include_invisible=False)
        if w.pid == pid and w.is_dialog
    ]


# ── Launchers ─────────────────────────────────────────────────────────────────
def _launch_spec(spec: AppSpec, extra_url: str = "") -> tuple[bool, str]:
    """Launch an AppSpec on Windows using the most reliable supported mechanism."""
    if not _WIN:
        return False, "Non-Windows launch not handled by app_registry."

    # Website → open strictly in Chrome with official URL
    if spec.app_type == "website":
        url = extra_url or spec.url
        return open_website_in_chrome(url, spec.window_title_patterns, spec.display_name)

    # Recycle Bin shell folder
    if spec.app_type == "shell_folder" and spec.uri:
        try:
            subprocess.Popen(["explorer.exe", spec.uri])
            return True, spec.uri
        except Exception as e:
            return False, str(e)

    # File Explorer
    if spec.app_type == "explorer":
        try:
            subprocess.Popen(["explorer.exe"])
            return True, "explorer.exe"
        except Exception as e:
            return False, str(e)

    # Explicit executable (Chrome, VS Code, Notepad, Calc, etc.)
    exe = _resolve_spec_exe(spec)
    if exe and spec.app_type in ("native", "browser"):
        try:
            if exe.lower().endswith(".lnk"):
                os.startfile(exe)
                return True, f"shortcut:{exe}"
            args = [exe, extra_url] if (extra_url and spec.app_type == "browser") else [exe]
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return True, f"exe:{exe}"
        except Exception as e:
            return False, str(e)

    # UWP / Store App via shell:AppsFolder\<AUMID>
    if spec.aumid:
        try:
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{spec.aumid}"])
            return True, f"aumid:{spec.aumid}"
        except Exception:
            pass

    # URI protocol fallback (ms-settings:, ms-windows-store:, whatsapp:, calculator:)
    if spec.uri:
        try:
            os.startfile(spec.uri)
            return True, f"uri:{spec.uri}"
        except Exception as e:
            return False, str(e)

    # Last fallback: executable if present even for UWP
    if exe:
        try:
            if exe.lower().endswith(".lnk"):
                os.startfile(exe)
            else:
                subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"exe:{exe}"
        except Exception as e:
            return False, str(e)

    return False, f"No valid launch target found for '{spec.display_name}'."


@dataclass
class AppReadinessResult:
    """Structured result from Phase 10.4 adaptive application readiness waiting."""
    ready: bool
    hwnd: int = 0
    title: str = ""
    elapsed_ms: float = 0.0
    already_ready: bool = False
    stage: str = ""
    reason: str = ""


def wait_for_app_ready(
    spec_or_name: AppSpec | str,
    *,
    ui_probe=None,
    launch_if_needed: bool = True,
    timeout_s: float = 18.0,
    fast_poll_s: float = 0.12,
    max_poll_s: float = 0.42,
) -> AppReadinessResult:
    """Adaptive Phase 10.4 application readiness engine (zero artificial delay when ready!).

    1. Checks immediately (t=0) whether the application is already open, responsive, and
       passes `ui_probe(hwnd) -> (state, detail)` where state in {'ready', 'loading', 'blocked'}.
       If ready immediately, returns right away with `already_ready=True` (0ms extra wait!).
    2. If not running and `launch_if_needed=True`, launches ONCE (never duplicate instances!).
    3. If still loading (slow system / splash screen / hydrating web app), polls adaptively
       (`fast_poll_s` -> `max_poll_s`) until `ui_probe` reports 'ready', 'blocked', or timeout.
    """
    t0 = time.perf_counter()
    spec = spec_or_name if isinstance(spec_or_name, AppSpec) else resolve_app_spec(str(spec_or_name))
    if spec is None:
        return AppReadinessResult(False, elapsed_ms=(time.perf_counter() - t0) * 1000.0, reason=f"Unknown application '{spec_or_name}'.")

    def _eval_once() -> tuple[str, Optional[WindowInfo], str]:
        wins = find_app_windows(spec, include_invisible=False)
        if not wins:
            return "loading", None, "waiting for window"
        w = wins[0]
        if not w.responding:
            return "loading", w, "window not yet responding"
        if ui_probe is None:
            return "ready", w, "window_ready"
        try:
            st, detail = ui_probe(w.hwnd)
            return str(st), w, str(detail)
        except Exception as exc:
            return "loading", w, f"probe pending ({exc})"

    # 1. Zero-delay immediate readiness check when already running!
    st0, w0, d0 = _eval_once()
    if st0 == "ready" and w0 is not None:
        _force_foreground(w0.hwnd)
        return AppReadinessResult(
            ready=True,
            hwnd=w0.hwnd,
            title=w0.title or spec.display_name,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            already_ready=True,
            stage=d0,
        )
    if st0 == "blocked" and w0 is not None:
        return AppReadinessResult(
            ready=False,
            hwnd=w0.hwnd,
            title=w0.title or spec.display_name,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            stage="blocked",
            reason=d0,
        )

    # 2. Launch ONCE only if no window/process exists yet
    if w0 is None and launch_if_needed:
        ok_l, msg_l = _launch_spec(spec)
        if not ok_l:
            return AppReadinessResult(
                ready=False,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                stage="launch_failed",
                reason=f"Failed to launch {spec.display_name}: {msg_l}",
            )

    # 3. Adaptive smart waiting loop (no fixed long delay!)
    deadline = time.perf_counter() + max(1.0, float(timeout_s))
    poll = max(0.05, float(fast_poll_s))
    last_stage = d0
    last_w = w0
    focused_once = False
    while time.perf_counter() < deadline:
        st, w, detail = _eval_once()
        if w is not None:
            last_w = w
            if not focused_once:
                _force_foreground(w.hwnd)
                focused_once = True
        if st == "ready" and w is not None:
            _force_foreground(w.hwnd)
            return AppReadinessResult(
                ready=True,
                hwnd=w.hwnd,
                title=w.title or spec.display_name,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                already_ready=False,
                stage=detail,
            )
        if st == "blocked":
            return AppReadinessResult(
                ready=False,
                hwnd=w.hwnd if w else 0,
                title=(w.title if w else spec.display_name),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                stage="blocked",
                reason=detail,
            )
        last_stage = detail
        time.sleep(poll)
        poll = min(float(max_poll_s), poll * 1.18)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return AppReadinessResult(
        ready=False,
        hwnd=last_w.hwnd if last_w else 0,
        title=(last_w.title if last_w else spec.display_name),
        elapsed_ms=elapsed_ms,
        stage=last_stage,
        reason=f"{spec.display_name} did not become ready within {timeout_s:.1f}s ({last_stage}).",
    )


def _wait_for_app_windows(spec: AppSpec, timeout_s: float = 8.0, poll_s: float = 0.25) -> list[WindowInfo]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        wins = find_app_windows(spec, include_invisible=False)
        if wins:
            return wins
        time.sleep(poll_s)
    return []


# ── Public Universal App Operations ───────────────────────────────────────────
def open_application_structured(
    raw_name: str,
    focus_if_running: bool = True,
    timeout_s: float = 8.0,
    new_window: bool = False,
) -> dict:
    """Fast, event-driven Windows app launcher returning verified window metadata & real latency.

    Reuse policy:
      - Focus/activate existing window for Chrome, WhatsApp, Paint, Notepad, etc. (when `new_window=False`).
      - Open a new window for File Explorer OR when `new_window=True` is explicitly requested.
      - Skips expensive full `psutil.process_iter` scans whenever Win32 HWND already verifies PID & readiness.
      - Uses 40ms adaptive polling for near-instant completion & immediate controller release.
    """
    t0 = time.perf_counter()
    spec = resolve_app_spec(raw_name)
    if spec is None:
        return {
            "ok": False,
            "app": raw_name,
            "already_running": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Could not identify application '{raw_name}'. Please check the app name.",
        }

    if spec.app_type == "website":
        ok, detail = open_website_in_chrome(spec.url, spec.window_title_patterns, spec.display_name, new_tab=new_window)
        return {
            "ok": bool(ok),
            "app": spec.display_name,
            "app_type": "website",
            "already_running": "switched to existing" in detail.lower(),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": detail if ok else f"Failed to open {spec.display_name}: {detail}",
        }

    existing = find_app_windows(spec, include_invisible=False, fast=True)
    allow_reuse = focus_if_running and (not new_window) and spec.app_type not in ("explorer",)
    if existing and allow_reuse:
        w = existing[0]
        _force_foreground(w.hwnd)
        _STATE.record(spec, existing, [w.pid])
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": True,
            "app": spec.display_name,
            "already_running": True,
            "hwnd": w.hwnd,
            "pid": w.pid,
            "title": w.hosted_title or w.title or spec.display_name,
            "elapsed_ms": elapsed,
            "message": f"{spec.display_name} is already running — brought to foreground (PID {w.pid}, {elapsed:.0f}ms).",
        }

    before_hwnds = {w.hwnd for w in existing}
    ok, method = _launch_spec(spec)
    if not ok:
        web_fb = _lookup_official_website((raw_name or "").strip().lower()) or _lookup_official_website(spec.key)
        if web_fb is not None:
            wok, wdetail = open_website_in_chrome(
                str(web_fb["url"]),
                tuple(str(p) for p in web_fb.get("title_patterns", ())),
                str(web_fb["display_name"]),
            )
            elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
            if wok:
                return {
                    "ok": True,
                    "app": str(web_fb["display_name"]),
                    "already_running": False,
                    "elapsed_ms": elapsed,
                    "message": f"{spec.display_name} desktop app is not installed — opened official website in Chrome: {wdetail}",
                }
        return {
            "ok": False,
            "app": spec.display_name,
            "already_running": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "message": f"Failed to open {spec.display_name}: {method}",
        }

    # Fast adaptive HWND readiness polling (25ms initial -> 75ms after 2s) — ZERO arbitrary long sleeps!
    deadline = time.perf_counter() + max(1.0, float(timeout_s))
    fast_phase_until = time.perf_counter() + 2.0
    wins: list[WindowInfo] = []
    while time.perf_counter() < deadline:
        cur = find_app_windows(spec, include_invisible=False, fast=True)
        new_wins = [w for w in cur if w.hwnd not in before_hwnds]
        if new_wins:
            wins = new_wins
            break
        if cur and not new_window and spec.app_type != "explorer":
            wins = cur
            break
        # Fast foreground-title or foreground-process check for PWAs / redirected / shortcut-launched apps
        if _WIN and (spec.window_title_patterns or spec.process_names):
            try:
                fg_h = win32gui.GetForegroundWindow()
                if fg_h and fg_h not in before_hwnds:
                    fg_t = (win32gui.GetWindowText(fg_h) or "").strip()
                    _, fg_pid = win32process.GetWindowThreadProcessId(fg_h)
                    fg_pname, _, _ = _get_proc_info(fg_pid, include_exe=False)
                    fg_pname_l = (fg_pname or "").lower()
                    proc_hit = bool(spec.process_names and fg_pname_l in {p.lower() for p in spec.process_names})
                    title_hit = bool(fg_t and spec.window_title_patterns and any(pat in fg_t.lower() for pat in spec.window_title_patterns))
                    if (proc_hit or title_hit) and (fg_pname_l != "notepad.exe" or spec.key == "notepad"):
                        fg_cls = (win32gui.GetClassName(fg_h) or "").strip()
                        wins = [WindowInfo(
                            hwnd=fg_h, pid=fg_pid, ppid=0, process_name=fg_pname, exe_path="",
                            title=fg_t or spec.display_name, class_name=fg_cls, visible=True, minimized=False,
                            maximized=bool(ctypes.windll.user32.IsZoomed(fg_h)), foreground=True,
                            responding=True, rect=win32gui.GetWindowRect(fg_h),
                        )]
                        break
            except Exception:
                pass
        time.sleep(0.025 if time.perf_counter() < fast_phase_until else 0.075)

    if wins:
        w0 = wins[0]
        _force_foreground(w0.hwnd)
        _STATE.record(spec, wins, [w0.pid], launched=True)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        title_str = w0.hosted_title or w0.title or spec.display_name
        return {
            "ok": True,
            "app": spec.display_name,
            "already_running": False,
            "hwnd": w0.hwnd,
            "pid": w0.pid,
            "title": title_str,
            "elapsed_ms": elapsed,
            "message": f"Opened {spec.display_name} (verified window: '{title_str}', PID {w0.pid}, {elapsed:.0f}ms).",
        }

    # Fallback: only scan psutil processes if NO visible window appeared within timeout
    procs = find_app_processes(spec)
    elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
    if procs:
        _STATE.record(spec, [], [p.pid for p in procs], launched=True)
        return {
            "ok": True,
            "app": spec.display_name,
            "already_running": False,
            "hwnd": 0,
            "pid": procs[0].pid,
            "title": spec.display_name,
            "elapsed_ms": elapsed,
            "message": f"Launched {spec.display_name} (running in background, PID {procs[0].pid}, {elapsed:.0f}ms).",
        }
    return {
        "ok": False,
        "app": spec.display_name,
        "already_running": False,
        "elapsed_ms": elapsed,
        "message": f"Could not verify that {spec.display_name} opened (launch method: {method}, {elapsed:.0f}ms).",
    }


def open_application(
    raw_name: str,
    focus_if_running: bool = True,
    timeout_s: float = 8.0,
    new_window: bool = False,
) -> str:
    """Open an app or official website, verify readiness immediately, and record PID/HWND."""
    res = open_application_structured(
        raw_name,
        focus_if_running=focus_if_running,
        timeout_s=timeout_s,
        new_window=new_window,
    )
    return str(res.get("message") or f"Opened {raw_name}.")


def close_application(raw_name: str, force: bool = False, discard_unsaved: bool = False,
                      timeout_s: float = 5.0) -> str:
    """Close an app reliably (foreground, minimized, or background) with verification."""
    spec = resolve_app_spec(raw_name)
    if spec is None:
        return f"Could not identify application '{raw_name}'."

    # Website → close matching Chrome tab (never kill entire Chrome!)
    if spec.app_type == "website":
        return chrome_tab_action("close_website", website_name=spec.display_name,
                                 title_patterns=spec.window_title_patterns)

    # Check both visible/minimized windows AND background processes
    windows = find_app_windows(spec, include_invisible=False)
    procs = find_app_processes(spec)
    rec = _STATE.get(spec.key)
    # Include hidden/tray windows owned by known app PIDs (e.g. WhatsApp running in tray)
    hidden_wins: list[WindowInfo] = []
    if not windows and procs:
        hidden_wins = find_app_windows(spec, include_invisible=True)

    if not windows and not procs and not hidden_wins:
        _STATE.clear_running(spec.key)
        return f"{spec.display_name} is already closed."

    # File Explorer & Recycle Bin: ONLY close CabinetWClass folder windows — NEVER kill shell!
    if spec.close_strategy == "explorer_windows":
        closed = 0
        for w in windows:
            try:
                win32gui.PostMessage(w.hwnd, win32con.WM_CLOSE, 0, 0)
                closed += 1
            except Exception:
                pass
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            remaining = find_app_windows(spec, include_invisible=False)
            if not remaining:
                _STATE.clear_running(spec.key)
                return f"Closed {spec.display_name} ({closed} window(s) closed and verified)."
            time.sleep(0.2)
        remaining = find_app_windows(spec, include_invisible=False)
        return f"Requested close on {spec.display_name}, but {len(remaining)} window(s) remain open."

    # Chrome browser: close top-level browser windows gracefully first (multi-window safe)
    if spec.close_strategy == "browser_window":
        # For "chrome", target regular browser windows first (or all matching windows if only PWA exists)
        if spec.key == "chrome":
            reg_chrome = [w for w in windows if _is_regular_chrome_window(w)]
            if reg_chrome:
                windows = reg_chrome
        target_hwnds = [w.hwnd for w in windows]
        for hwnd in target_hwnds:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            all_targets_gone = bool(target_hwnds) and all(
                (not win32gui.IsWindow(h)) or (not win32gui.IsWindowVisible(h))
                for h in target_hwnds
            )
            if all_targets_gone:
                _STATE.clear_running(spec.key)
                return f"Closed {spec.display_name} ({len(target_hwnds)} window(s) closed and verified)."
            rem_w = find_app_windows(spec, include_invisible=False, fast=True)
            if not rem_w:
                _STATE.clear_running(spec.key)
                return f"Closed {spec.display_name} ({len(target_hwnds)} window(s) closed and verified)."
            time.sleep(0.08)
        if force:
            killed = _terminate_app_procs(procs, spec)
            time.sleep(0.35)
            rem_w = find_app_windows(spec, include_invisible=False, fast=True)
            if not rem_w:
                _STATE.clear_running(spec.key)
                return f"Force-closed {spec.display_name} ({killed} process(es) stopped)."
        return f"Could not verify {spec.display_name} closed; some windows are still open (possibly showing a confirmation dialog)."

    # Standard native / UWP apps (WhatsApp, Notepad, VS Code, Calculator, Settings, Store...)
    target_windows = windows or hidden_wins
    # Send graceful WM_CLOSE to all matching windows first
    for w in target_windows:
        try:
            win32gui.PostMessage(w.hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass

    # Poll for graceful shutdown OR unsaved-changes dialog (e.g. Notepad)
    deadline = time.time() + timeout_s
    target_pids = {w.pid for w in target_windows if w.pid} | {p.pid for p in procs}
    while time.time() < deadline:
        # Check for Save / Confirm prompt owned by this app
        if not discard_unsaved:
            for pid in target_pids:
                dlgs = _find_child_dialogs(pid)
                if any(d.dialog_kind in ("save", "confirm") for d in dlgs):
                    dlg = next(d for d in dlgs if d.dialog_kind in ("save", "confirm"))
                    _force_foreground(dlg.hwnd)
                    return (
                        f"UNSAVED_PROMPT: {spec.display_name} is asking '{dlg.title or 'Save changes?'}'. "
                        f"Please choose Save, Discard, or Cancel before closing."
                    )
        rem_w = find_app_windows(spec, include_invisible=False)
        rem_p = find_app_processes(spec)
        if not rem_w and not rem_p:
            _STATE.clear_running(spec.key)
            return f"Closed {spec.display_name} (verified)."
        # For UWP/tray apps (like WhatsApp), if window closed but background process lingers after 1.5s, allow clean terminate
        if not rem_w and spec.app_type == "uwp" and (time.time() > deadline - timeout_s + 1.5):
            break
        time.sleep(0.2)

    # Check again: if visible windows are gone and only background helpers remain (e.g. WhatsApp tray), or force=True
    rem_w = find_app_windows(spec, include_invisible=False)
    rem_p = find_app_processes(spec)

    if rem_w and not force:
        # Check once more for Windows 11 modern Notepad WinUI unsaved indicator
        if spec.key == "notepad" and not discard_unsaved:
            if any("*" in (w.title or "") or "•" in (w.title or "") for w in rem_w):
                _force_foreground(rem_w[0].hwnd)
                return (
                    f"UNSAVED_CHANGES: {spec.display_name} has unsaved changes. "
                    f"Ask the user whether to save, discard, or cancel."
                )
        # Controlled fallback termination ONLY for clearly identified user-requested app process
        if spec.key in ("whatsapp", "calculator", "settings", "microsoft_store", "notepad", "vscode"):
            killed = _terminate_app_procs(rem_p, spec)
            time.sleep(0.45)
            rem_w2 = find_app_windows(spec, include_invisible=False)
            rem_p2 = find_app_processes(spec)
            if not rem_w2 and not rem_p2:
                _STATE.clear_running(spec.key)
                return f"Closed {spec.display_name} (graceful close did not finish; stopped {killed} app process(es) and verified)."
        return f"Could not close {spec.display_name}: window '{rem_w[0].title}' is still open."

    if rem_p and not spec.protected_system:
        # Terminate lingering background app process (e.g. WhatsApp.Root.exe in tray)
        killed = _terminate_app_procs(rem_p, spec)
        time.sleep(0.35)
        rem_w2 = find_app_windows(spec, include_invisible=False)
        rem_p2 = find_app_processes(spec)
        if not rem_w2 and not rem_p2:
            _STATE.clear_running(spec.key)
            return f"Closed {spec.display_name} including background process ({killed} stopped, verified)."
        return f"Closed {spec.display_name} window, but {len(rem_p2)} background process(es) remain."

    _STATE.clear_running(spec.key)
    return f"Closed {spec.display_name} (verified)."


def _terminate_app_procs(procs: list[psutil.Process], spec: AppSpec) -> int:
    if spec.protected_system:
        return 0
    allowed = {p.lower() for p in spec.process_names}
    count = 0
    for p in procs:
        try:
            nm = (p.name() or "").lower()
            if nm in _SYSTEM_PROCESSES or nm not in allowed:
                continue
            p.terminate()
            count += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    deadline = time.time() + 2.0
    while time.time() < deadline:
        alive = []
        for p in procs:
            try:
                if p.is_running() and (p.name() or "").lower() in allowed:
                    alive.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if not alive:
            break
        time.sleep(0.15)
    for p in procs:
        try:
            nm = (p.name() or "").lower()
            if p.is_running() and nm in allowed and nm not in _SYSTEM_PROCESSES:
                p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return count


def window_action(raw_name: str, op: str) -> str:
    """Perform minimize | maximize | restore | focus | refresh | status on an app."""
    spec = resolve_app_spec(raw_name)
    if spec is None:
        return f"Could not identify application '{raw_name}'."
    op = (op or "").lower().strip()
    windows = find_app_windows(spec, include_invisible=False)
    procs = find_app_processes(spec)

    if op == "status":
        running = bool(windows or procs)
        visible = any(w.visible and not w.minimized for w in windows)
        minimized = bool(windows) and all(w.minimized for w in windows)
        responding = all(w.responding for w in windows) if windows else True
        bg_only = bool(procs) and not windows
        pids = sorted({w.pid for w in windows} | {p.pid for p in procs})
        state_str = (
            "NOT RUNNING" if not running
            else "RUNNING IN BACKGROUND (no visible window)" if bg_only
            else "MINIMIZED" if minimized
            else "VISIBLE" if visible
            else "OPEN"
        )
        return (
            f"{spec.display_name}: {state_str} | "
            f"Windows: {len(windows)} | PIDs: {pids or 'none'} | "
            f"Responding: {'yes' if responding else 'no'}"
            + (f" | Title: '{windows[0].title}'" if windows else "")
        )

    if not windows:
        if procs:
            return f"{spec.display_name} is running in the background (PID {procs[0].pid}) with no visible window to {op}."
        return f"{spec.display_name} is not running."

    w = windows[0]
    try:
        if op == "minimize":
            win32gui.ShowWindow(w.hwnd, win32con.SW_MINIMIZE)
            time.sleep(0.15)
            return f"Minimized {spec.display_name}." if win32gui.IsIconic(w.hwnd) else f"Requested minimize for {spec.display_name}."
        if op == "maximize":
            _force_foreground(w.hwnd)
            win32gui.ShowWindow(w.hwnd, win32con.SW_MAXIMIZE)
            time.sleep(0.15)
            return f"Maximized {spec.display_name}."
        if op == "restore":
            win32gui.ShowWindow(w.hwnd, win32con.SW_RESTORE)
            _force_foreground(w.hwnd)
            return f"Restored {spec.display_name}."
        if op in ("focus", "switch_to", "foreground"):
            _force_foreground(w.hwnd)
            return f"Switched to {spec.display_name} ('{w.title}')."
        if op == "refresh":
            if not spec.refresh_supported:
                return f"Refresh is not directly supported for {spec.display_name}."
            if spec.app_type == "explorer" or spec.app_type == "shell_folder":
                _force_foreground(w.hwnd)
                _send_hotkey_vk([], win32con.VK_F5)
                return f"Refreshed {spec.display_name}."
            _force_foreground(w.hwnd)
            _send_hotkey_vk([win32con.VK_CONTROL], ord("R"))
            return f"Refreshed {spec.display_name}."
        return f"Unsupported window operation '{op}'."
    except Exception as e:
        return f"Window operation '{op}' failed for {spec.display_name}: {e}"


# ── Official Websites & Native Chrome Tab Controller ──────────────────────────
def _is_regular_chrome_window(w: WindowInfo) -> bool:
    """True for a normal multi-tab Google Chrome browser window (NOT a standalone Chrome PWA like 'YouTube')."""
    if (w.process_name or "").lower() != "chrome.exe":
        return False
    if (w.class_name or "").lower() != "chrome_widgetwin_1":
        return False
    tl = (w.title or "").strip().lower()
    return (" - google chrome" in tl) or (tl == "google chrome")


def open_website_in_chrome(
    url: str,
    title_patterns: tuple[str, ...] = (),
    display_name: str = "",
    *,
    new_tab: bool = False,
) -> tuple[bool, str]:
    """PHASE 9 & Phase 5: Open a website strictly in a REAL Google Chrome browser window (never hijacking a standalone PWA!).
    - When a regular Chrome window is ALREADY running and `new_tab=False` (DEFAULT):
      1) If a tab matching `title_patterns` is already open, switch to that existing tab.
      2) Otherwise REUSE the current active Chrome tab via Ctrl+L -> exact URL -> Enter (ZERO unwanted new tabs!).
    - Only opens a new tab when `new_tab=True` (explicit user request).
    - Never uses os.startfile(url) when Chrome exists (prevents Edge/MSN redirects)."""
    url = (url or "").strip()
    if not url:
        return False, "No URL provided."
    if "://" not in url:
        url = "https://" + url
    label = display_name or url
    chrome_spec = _SPECS_BY_KEY["chrome"]
    chrome_exe = _resolve_spec_exe(chrome_spec)
    pats = tuple(p.lower() for p in (title_patterns or ()))

    # Strictly match REGULAR Google Chrome browser windows (never confuse standalone YouTube PWA with Chrome!)
    existing_wins = [
        w for w in (find_app_windows(chrome_spec, include_invisible=False, fast=True) if _WIN else [])
        if _is_regular_chrome_window(w)
    ]
    if _WIN and existing_wins:
        target_w = next((w for w in existing_wins if w.foreground), existing_wins[0])
        hwnd = target_w.hwnd
        if target_w.minimized:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        _force_foreground(hwnd)
        time.sleep(0.06)

        # If reusing existing tabs and a tab already matches this site, select it directly!
        if not new_tab and pats:
            for w in existing_wins:
                if any(p in (w.title or "").lower() for p in pats):
                    _force_foreground(w.hwnd)
                    _STATE.record(chrome_spec, existing_wins, [], launched=False, url=url)
                    return True, f"Switched to existing {label} tab in Chrome ('{w.title}')."
                tabs = _get_chrome_tabs_uia(w.hwnd)
                for t in tabs:
                    if any(p in t["title"].lower() for p in pats):
                        try:
                            _force_foreground(w.hwnd)
                            t["item"].select()
                            time.sleep(0.08)
                            _STATE.record(chrome_spec, existing_wins, [], launched=False, url=url)
                            return True, f"Switched to existing {label} tab in Chrome ('{t['title']}')."
                        except Exception:
                            pass

        # Reuse current tab (Ctrl+L) OR open new tab ONLY if explicitly requested (Ctrl+T -> Ctrl+L)!
        if new_tab:
            _send_hotkey_vk([win32con.VK_CONTROL], ord("T"))
            time.sleep(0.12)
        _send_hotkey_vk([win32con.VK_CONTROL], ord("L"))
        time.sleep(0.06)
        try:
            from actions._whatsapp_driver import enter_unicode_text
            enter_unicode_text(url, method="clipboard_ctrl_v")
        except Exception:
            import pyperclip
            pyperclip.copy(url)
            _send_hotkey_vk([win32con.VK_CONTROL], ord("V"))
        time.sleep(0.05)
        _send_hotkey_vk([], win32con.VK_RETURN)

        deadline = time.time() + 5.5
        matched_title = ""
        while time.time() < deadline:
            cur_t = win32gui.GetWindowText(hwnd) or ""
            if pats and any(p in cur_t.lower() for p in pats):
                matched_title = cur_t
                break
            time.sleep(0.06)
        final_title = matched_title or (win32gui.GetWindowText(hwnd) or "")
        _STATE.record(chrome_spec, existing_wins, [], launched=False, url=url)
        tab_mode = "new tab" if new_tab else "current tab"
        return True, f"Navigated to {label} in Chrome ({tab_mode}, title: '{final_title}')."

    if not chrome_exe:
        return False, f"Google Chrome executable not found to open {label}."

    try:
        subprocess.Popen(
            [chrome_exe, "--new-window", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception as e:
        return False, str(e)

    # Poll REGULAR Chrome window titles for page load verification
    deadline = time.time() + 10.0
    matched_title = ""
    chrome_hwnd = 0
    while time.time() < deadline:
        wins = [w for w in find_app_windows(chrome_spec, include_invisible=False, fast=True) if _is_regular_chrome_window(w)]
        if wins:
            chrome_hwnd = wins[0].hwnd
            for w in wins:
                tl = (w.title or "").lower()
                if pats and any(p in tl for p in pats):
                    matched_title = w.title
                    chrome_hwnd = w.hwnd
                    break
            if matched_title:
                break
        time.sleep(0.08)

    if chrome_hwnd:
        _force_foreground(chrome_hwnd)
        _STATE.record(chrome_spec, find_app_windows(chrome_spec), [], launched=False, url=url)
    if matched_title:
        return True, f"Opened {label} in Chrome (verified tab: '{matched_title}')."
    if chrome_hwnd:
        return True, f"Opened {label} ({url}) in Chrome (page loading)."
    return False, f"Launched Chrome for {url}, but could not verify the Chrome window."


def _get_chrome_tabs_uia(hwnd: int) -> list[dict]:
    """Read Chrome tab titles & close buttons on a specific Chrome HWND via UIA."""
    if not (_WIN and _PYWINAUTO):
        return []
    tabs: list[dict] = []
    try:
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        for ti in win.descendants(control_type="TabItem"):
            try:
                name = (ti.window_text() or "").strip()
                if name:
                    close_btn = None
                    for b in ti.descendants(control_type="Button"):
                        bn = (b.window_text() or "").lower()
                        if "close" in bn:
                            close_btn = b
                            break
                    tabs.append({"title": name, "item": ti, "close_btn": close_btn})
            except Exception:
                continue
    except Exception:
        pass
    return tabs


def chrome_tab_action(
    action: str,
    *,
    url: str = "",
    website_name: str = "",
    title_patterns: tuple[str, ...] = (),
    window_hwnd: int | None = None,
) -> str:
    """Reliable native Google Chrome tab & window management without killing unrelated apps."""
    if not _WIN:
        return "Native Chrome tab management is Windows-only."

    chrome_spec = _SPECS_BY_KEY["chrome"]
    all_chrome_wins = find_app_windows(chrome_spec, include_invisible=False, fast=True)
    reg_wins = [w for w in all_chrome_wins if _is_regular_chrome_window(w)]
    act = (action or "").lower().strip()
    # Prefer regular multi-tab Chrome windows for tab operations; allow PWA fallback only for close_website/close_tab
    wins = reg_wins if (reg_wins or act not in ("close_website", "close_tab")) else all_chrome_wins

    if act == "close_chrome":
        return close_application("chrome", force=False)

    if not wins:
        if act == "new_tab":
            target_url = url.strip() or "chrome://newtab"
            ok, msg = open_website_in_chrome(target_url, display_name=target_url)
            return msg if ok else f"Could not open Chrome: {msg}"
        return "Google Chrome is not currently running."

    # Pick requested HWND, or foreground Chrome window, or most recent
    target = next((w for w in wins if window_hwnd and w.hwnd == window_hwnd), wins[0])
    if len(wins) > 1 and act == "close_all_tabs" and not window_hwnd:
        fg_chrome = [w for w in wins if w.foreground]
        if fg_chrome:
            target = fg_chrome[0]

    hwnd = target.hwnd
    _force_foreground(hwnd)

    if act == "new_tab":
        if url:
            ok, msg = open_website_in_chrome(url, title_patterns, display_name=website_name or url, new_tab=True)
            return msg if ok else f"Failed to open tab: {msg}"
        _send_hotkey_vk([win32con.VK_CONTROL], ord("T"))
        return "Opened a new tab in Chrome."

    if act == "close_tab":
        tabs_before = _get_chrome_tabs_uia(hwnd)
        title_before = win32gui.GetWindowText(hwnd) or ""
        _send_hotkey_vk([win32con.VK_CONTROL], ord("W"))
        # Adaptive polling up to 1.2s (returns in ~80-150ms when instant; prevents false failure when Chrome
        # takes 300-700ms to finish destroying the window after closing its last tab!)
        deadline_ct = time.perf_counter() + 1.20
        while time.perf_counter() < deadline_ct:
            time.sleep(0.06)
            if (not win32gui.IsWindow(hwnd)) or (not win32gui.IsWindowVisible(hwnd)):
                return f"Closed tab '{title_before}' (Chrome window closed and verified)."
            title_after = win32gui.GetWindowText(hwnd) or ""
            if title_after and title_after != title_before:
                return f"Closed tab '{title_before}' (active tab is now '{title_after}')."
            if tabs_before:
                tabs_after = _get_chrome_tabs_uia(hwnd)
                if len(tabs_after) < len(tabs_before):
                    return f"Closed current Chrome tab ('{title_before}') — {len(tabs_after)} tab(s) remaining open."
        # Final check right at deadline
        if (not win32gui.IsWindow(hwnd)) or (not win32gui.IsWindowVisible(hwnd)):
            return f"Closed tab '{title_before}' (Chrome window closed and verified)."
        tabs_after = _get_chrome_tabs_uia(hwnd)
        if tabs_before and len(tabs_after) < len(tabs_before):
            return f"Closed current Chrome tab ('{title_before}') — {len(tabs_after)} tab(s) remaining open."
        title_after = win32gui.GetWindowText(hwnd) or ""
        if title_after != title_before:
            return f"Closed tab '{title_before}' (active tab is now '{title_after}')."
        return "Could not verify that the Chrome tab closed."

    if act == "close_website":
        pats = tuple(p.lower() for p in (title_patterns or ((website_name.lower(),) if website_name else ())))
        if not pats:
            return "No website name specified to close."
        # 1. Check regular Chrome tabs first (closes ONLY the matching tab, preserving all other tabs!)
        for w in reg_wins:
            tabs_before = _get_chrome_tabs_uia(w.hwnd)
            for t in tabs_before:
                if any(p in t["title"].lower() for p in pats):
                    try:
                        closed_title = t["title"]
                        if t["close_btn"] is not None:
                            t["close_btn"].click_input()
                        else:
                            _force_foreground(w.hwnd)
                            t["item"].select()
                            time.sleep(0.06)
                            _send_hotkey_vk([win32con.VK_CONTROL], ord("W"))
                        time.sleep(0.18)
                        if not win32gui.IsWindow(w.hwnd):
                            return f"Closed '{closed_title}' tab in Chrome (last tab in window)."
                        tabs_after = _get_chrome_tabs_uia(w.hwnd)
                        if len(tabs_after) < len(tabs_before):
                            return f"Closed '{closed_title}' tab in Chrome ({len(tabs_after)} other tab(s) kept open)."
                        return f"Closed '{closed_title}' tab in Chrome."
                    except Exception:
                        pass
            if any(p in (w.title or "").lower() for p in pats):
                _force_foreground(w.hwnd)
                _send_hotkey_vk([win32con.VK_CONTROL], ord("W"))
                time.sleep(0.18)
                rem = len(_get_chrome_tabs_uia(w.hwnd)) if win32gui.IsWindow(w.hwnd) else 0
                return f"Closed active '{website_name or pats[0]}' tab in Chrome ({rem} tab(s) remaining)."
        # 2. Fallback: standalone PWA window matching website name (e.g. YouTube PWA)
        for w in all_chrome_wins:
            if not _is_regular_chrome_window(w) and any(p in (w.title or "").lower() for p in pats):
                win32gui.PostMessage(w.hwnd, win32con.WM_CLOSE, 0, 0)
                time.sleep(0.20)
                if not win32gui.IsWindow(w.hwnd):
                    return f"Closed standalone {website_name or w.title} app window."
        return f"No open Chrome tab matching '{website_name or pats[0]}' was found."

    if act == "close_all_tabs":
        # Close all tabs in the active regular Chrome window cleanly (leaves other Chrome windows untouched!)
        before_title = target.title
        tab_count = len(_get_chrome_tabs_uia(hwnd))
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                rem = len([w for w in find_app_windows(chrome_spec, include_invisible=False, fast=True) if _is_regular_chrome_window(w)])
                extra = f" ({rem} other Chrome window(s) left untouched.)" if rem else ""
                info = f"{tab_count} tab(s)" if tab_count else f"'{before_title}'"
                return f"Closed all tabs in the active Chrome window ({info}) and verified window closed.{extra}"
            time.sleep(0.08)
        return "Requested closing all Chrome tabs, but the window is still open."

    if act == "next_tab":
        _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_TAB)
        time.sleep(0.15)
        return f"Switched to next tab ('{win32gui.GetWindowText(hwnd)}')."

    if act == "prev_tab":
        _send_hotkey_vk([win32con.VK_CONTROL, win32con.VK_SHIFT], win32con.VK_TAB)
        time.sleep(0.15)
        return f"Switched to previous tab ('{win32gui.GetWindowText(hwnd)}')."

    if act in ("reload", "refresh"):
        _send_hotkey_vk([win32con.VK_CONTROL], ord("R"))
        return f"Refreshed current Chrome tab ('{win32gui.GetWindowText(hwnd)}')."

    if act == "list_tabs":
        out = []
        for idx, w in enumerate(wins, 1):
            tabs = _get_chrome_tabs_uia(w.hwnd)
            if tabs:
                out.append(f"Window {idx} ({len(tabs)} tabs): " + ", ".join(t["title"][:40] for t in tabs[:12]))
            else:
                out.append(f"Window {idx}: {w.title}")
        return "\n".join(out)

    return f"Unknown Chrome tab action: '{action}'."


# ── System-Wide Window & Dialog Inspector (Module 15) ─────────────────────────
def get_window_snapshot(include_background: bool = True) -> dict:
    """Return structured Win32 snapshot: foreground window, visible apps, background apps, dialogs."""
    wins = enumerate_windows(include_invisible=False)
    fg = next((w for w in wins if w.foreground), None)
    dialogs = [w for w in wins if w.is_dialog]

    visible_apps = []
    for w in wins:
        if w.is_dialog:
            continue
        visible_apps.append({
            "hwnd": w.hwnd,
            "pid": w.pid,
            "process": w.process_name,
            "title": w.hosted_title or w.title,
            "minimized": w.minimized,
            "maximized": w.maximized,
            "foreground": w.foreground,
            "responding": w.responding,
            "type": classify_process(w.process_name, w.ppid, True),
        })

    bg_apps = []
    if include_background and _PSUTIL:
        visible_pids = {w.pid for w in wins}
        seen_names: set[str] = set()
        for spec in _REGISTRY_SPECS:
            if spec.app_type in ("website", "explorer", "shell_folder"):
                continue
            for p in find_app_processes(spec):
                if p.pid not in visible_pids and spec.display_name not in seen_names:
                    seen_names.add(spec.display_name)
                    bg_apps.append({
                        "app": spec.display_name,
                        "pid": p.pid,
                        "process": spec.process_names[0] if spec.process_names else "",
                    })

    return {
        "foreground": {
            "hwnd": fg.hwnd,
            "pid": fg.pid,
            "process": fg.process_name,
            "title": fg.hosted_title or fg.title,
            "responding": fg.responding,
        } if fg else None,
        "visible_windows": visible_apps,
        "background_apps": bg_apps,
        "dialogs": [
            {
                "hwnd": d.hwnd,
                "pid": d.pid,
                "process": d.process_name,
                "title": d.title,
                "kind": d.dialog_kind,
            }
            for d in dialogs
        ],
    }


def format_window_snapshot() -> str:
    snap = get_window_snapshot(include_background=True)
    lines = []
    fg = snap["foreground"]
    if fg:
        lines.append(f"Active / Foreground: {fg['title']} ({fg['process']}, PID {fg['pid']}, responding={'yes' if fg['responding'] else 'no'})")
    else:
        lines.append("Active / Foreground: none detected")
    if snap["dialogs"]:
        lines.append(f"Open Dialogs ({len(snap['dialogs'])}):")
        for d in snap["dialogs"][:8]:
            lines.append(f"  • [{d['kind'].upper()}] {d['title']} ({d['process']}, PID {d['pid']})")
    lines.append(f"Visible / Minimized Windows ({len(snap['visible_windows'])}):")
    for w in snap["visible_windows"][:20]:
        st = "MIN" if w["minimized"] else "MAX" if w["maximized"] else "FG" if w["foreground"] else "BG"
        resp = "" if w["responding"] else " [NOT RESPONDING]"
        lines.append(f"  • [{st}] {w['title'][:60]} ({w['process']}, PID {w['pid']}){resp}")
    if snap["background_apps"]:
        lines.append(f"Background Registered Apps ({len(snap['background_apps'])}):")
        for b in snap["background_apps"]:
            lines.append(f"  • {b['app']} ({b['process']}, PID {b['pid']})")
    return "\n".join(lines)
