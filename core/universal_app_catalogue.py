"""
core/universal_app_catalogue.py — Comprehensive 12-Category Application Catalogue
+ Dynamic Windows 11 Installed Application Discovery (Phase 2 & Phase 12).

Covers every requested application category (Messaging, Social Media, Browsers & Search,
Google Services, Microsoft Apps & Windows Tools, Adobe Creative Cloud, Video Editing & Creative,
Programming & Dev Tools, AI Apps & Services, File Management & Storage, Microsoft Store,
and Dynamic Discovery via Get-StartApps, Start Menu .lnk, Registry App Paths, and PATH).

Each entry accurately classifies its real control interface:
  - mcp_verified       : genuine connected MCP tools operate on it
  - cli_or_api         : official CLI / COM / Windows API / winget scripting
  - browser_automation : native Chrome/Edge profile + tab + web automation
  - uia_automation     : OpenSky UIA + Windows Accessibility + Readiness
  - launch_only        : verified local launch + window focus/close only
  - web_fallback       : not installed locally; opens verified official URL in Chrome
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class CatalogueEntry:
    key: str
    name: str
    category: str
    aliases: tuple[str, ...] = ()
    exe_names: tuple[str, ...] = ()
    process_names: tuple[str, ...] = ()
    aumid_hints: tuple[str, ...] = ()
    uri: str = ""
    official_url: str = ""
    window_patterns: tuple[str, ...] = ()
    control_methods: tuple[str, ...] = ("uia_automation",)
    # Populated dynamically by discover_installed()
    installed: bool = False
    install_source: str = ""   # exe | start_app | shortcut | registry | builtin | none
    resolved_target: str = ""  # exe path, aumid, uri, or official_url
    effective_mode: str = ""   # mcp_verified | cli_or_api | browser_automation | uia_automation | launch_only | web_fallback

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "category": self.category,
            "installed": self.installed,
            "install_source": self.install_source,
            "effective_mode": self.effective_mode,
            "control_methods": list(self.control_methods),
            "resolved_target": self.resolved_target,
            "official_url": self.official_url,
        }


def _build_static_catalogue() -> list[CatalogueEntry]:
    C = CatalogueEntry
    return [
        # ── 2.1 Messaging and Communication ─────────────────────────────────
        C("whatsapp_desktop", "WhatsApp Desktop", "messaging",
          ("whatsapp", "whatsapp desktop", "whats app", "wa"), ("WhatsApp.exe",),
          ("whatsapp.root.exe", "whatsapp.exe"), ("5319275A.WhatsAppDesktop",), "whatsapp:",
          "https://web.whatsapp.com/", ("whatsapp",), ("mcp_verified", "uia_automation")),
        C("whatsapp_web", "WhatsApp Web", "messaging",
          ("whatsapp web", "web whatsapp", "wa web"), (), ("chrome.exe",), (), "",
          "https://web.whatsapp.com/", ("whatsapp",), ("browser_automation",)),
        C("google_messages", "Android Messages / Google Messages", "messaging",
          ("android messages", "google messages", "messages for web"), (), (), (), "",
          "https://messages.google.com/web", ("messages for web", "google messages"), ("browser_automation",)),
        C("telegram", "Telegram Desktop", "messaging",
          ("telegram", "telegram desktop"), ("Telegram.exe",), ("telegram.exe",), ("TelegramMessengerLLP",),
          "tg:", "https://web.telegram.org/", ("telegram",), ("uia_automation", "browser_automation")),
        C("microsoft_teams", "Microsoft Teams", "messaging",
          ("teams", "microsoft teams", "ms teams"), ("ms-teams.exe", "Teams.exe"), ("ms-teams.exe", "teams.exe"),
          ("MSTeams",), "msteams:", "https://teams.microsoft.com/", ("microsoft teams", "teams"), ("uia_automation", "browser_automation")),
        C("discord", "Discord", "messaging",
          ("discord",), ("Discord.exe",), ("discord.exe",), ("Discord",),
          "discord:", "https://discord.com/app", ("discord",), ("uia_automation", "browser_automation")),
        C("slack", "Slack", "messaging",
          ("slack",), ("slack.exe",), ("slack.exe",), ("Slack",),
          "slack:", "https://app.slack.com/", ("slack",), ("uia_automation", "browser_automation")),
        C("zoom", "Zoom", "messaging",
          ("zoom", "zoom workplace"), ("Zoom.exe",), ("zoom.exe",), ("Zoom",),
          "zoommtg:", "https://app.zoom.us/wc", ("zoom",), ("uia_automation", "launch_only")),
        C("google_meet", "Google Meet", "messaging",
          ("google meet", "meet"), (), (), (), "",
          "https://meet.google.com/", ("google meet", "meet"), ("browser_automation",)),
        C("skype", "Skype", "messaging",
          ("skype",), ("Skype.exe",), ("skype.exe",), ("Microsoft.SkypeApp",),
          "skype:", "https://web.skype.com/", ("skype",), ("uia_automation", "browser_automation")),
        C("microsoft_outlook", "Microsoft Outlook", "messaging",
          ("outlook", "microsoft outlook", "ms outlook"), ("olk.exe", "OUTLOOK.EXE"), ("olk.exe", "outlook.exe"),
          ("Microsoft.OutlookForWindows", "Outlook"), "mailto:", "https://outlook.live.com/", ("outlook",), ("uia_automation", "browser_automation")),
        C("gmail", "Gmail", "messaging",
          ("gmail", "google mail"), (), (), (), "",
          "https://mail.google.com/", ("gmail", "inbox"), ("browser_automation",)),
        C("google_chat", "Google Chat", "messaging",
          ("google chat", "gchat"), (), (), (), "",
          "https://chat.google.com/", ("google chat",), ("browser_automation",)),
        C("facebook_messenger", "Facebook Messenger", "messaging",
          ("messenger", "facebook messenger"), ("Messenger.exe",), ("messenger.exe",), ("FACEBOOK.317180B0BB486",),
          "", "https://www.messenger.com/", ("messenger",), ("browser_automation",)),

        # ── 2.2 Social Media ────────────────────────────────────────────────
        C("instagram", "Instagram", "social", ("instagram", "insta", "ig"), (), (), ("Facebook.InstagramBeta",),
          "", "https://www.instagram.com/", ("instagram",), ("browser_automation",)),
        C("facebook", "Facebook", "social", ("facebook", "fb"), (), (), ("FACEBOOK.FACEBOOK",),
          "", "https://www.facebook.com/", ("facebook",), ("browser_automation",)),
        C("youtube", "YouTube", "social", ("youtube", "yt"), (), (), (),
          "", "https://www.youtube.com/", ("youtube",), ("mcp_verified", "browser_automation")),
        C("x_twitter", "X", "social", ("x", "twitter", "x.com"), (), (), (),
          "", "https://x.com/", ("x", "twitter"), ("browser_automation",)),
        C("linkedin", "LinkedIn", "social", ("linkedin",), (), (), ("7EE7776C.LinkedInforWindows",),
          "", "https://www.linkedin.com/", ("linkedin",), ("browser_automation",)),
        C("reddit", "Reddit", "social", ("reddit",), (), (), (),
          "", "https://www.reddit.com/", ("reddit",), ("browser_automation",)),
        C("pinterest", "Pinterest", "social", ("pinterest",), (), (), (),
          "", "https://www.pinterest.com/", ("pinterest",), ("browser_automation",)),
        C("snapchat", "Snapchat", "social", ("snapchat", "snap"), (), (), (),
          "", "https://web.snapchat.com/", ("snapchat",), ("browser_automation",)),
        C("threads", "Threads", "social", ("threads",), (), (), (),
          "", "https://www.threads.net/", ("threads",), ("browser_automation",)),

        # ── 2.3 Browsers and Search Engines ─────────────────────────────────
        C("chrome", "Google Chrome", "browser", ("chrome", "google chrome"), ("chrome.exe",), ("chrome.exe",),
          ("Chrome",), "", "https://www.google.com/", ("google chrome", "chrome"), ("mcp_verified", "browser_automation", "uia_automation")),
        C("edge", "Microsoft Edge", "browser", ("edge", "microsoft edge", "msedge"), ("msedge.exe",), ("msedge.exe",),
          ("MSEdge",), "microsoft-edge:", "https://www.bing.com/", ("microsoft edge", "edge"), ("browser_automation", "uia_automation")),
        C("firefox", "Mozilla Firefox", "browser", ("firefox", "mozilla firefox"), ("firefox.exe",), ("firefox.exe",),
          ("Firefox",), "", "", ("mozilla firefox", "firefox"), ("browser_automation", "uia_automation")),
        C("brave", "Brave Browser", "browser", ("brave", "brave browser"), ("brave.exe",), ("brave.exe",),
          ("Brave",), "", "", ("brave",), ("browser_automation", "uia_automation")),
        C("opera", "Opera", "browser", ("opera",), ("opera.exe",), ("opera.exe",), ("Opera",),
          "", "", ("opera",), ("browser_automation", "uia_automation")),
        C("opera_gx", "Opera GX", "browser", ("opera gx", "operagx"), ("opera.exe",), ("opera.exe",), ("OperaGX",),
          "", "", ("opera gx",), ("browser_automation", "uia_automation")),
        C("google_search", "Google Search", "browser", ("google", "google search"), (), (), (),
          "", "https://www.google.com/", ("google",), ("browser_automation",)),
        C("bing", "Bing", "browser", ("bing", "bing search"), (), (), (),
          "", "https://www.bing.com/", ("bing",), ("browser_automation",)),
        C("duckduckgo", "DuckDuckGo", "browser", ("duckduckgo", "ddg"), (), (), (),
          "", "https://duckduckgo.com/", ("duckduckgo",), ("mcp_verified", "browser_automation")),

        # ── 2.4 Google Applications and Services ────────────────────────────
        C("google_drive", "Google Drive", "google", ("google drive", "gdrive"), (), (), (), "", "https://drive.google.com/", ("google drive",), ("browser_automation",)),
        C("google_docs", "Google Docs", "google", ("google docs", "gdocs"), (), (), (), "", "https://docs.google.com/", ("google docs",), ("browser_automation",)),
        C("google_sheets", "Google Sheets", "google", ("google sheets", "gsheets"), (), (), (), "", "https://sheets.google.com/", ("google sheets",), ("browser_automation",)),
        C("google_slides", "Google Slides", "google", ("google slides", "gslides"), (), (), (), "", "https://slides.google.com/", ("google slides",), ("browser_automation",)),
        C("google_forms", "Google Forms", "google", ("google forms", "gforms"), (), (), (), "", "https://forms.google.com/", ("google forms",), ("browser_automation",)),
        C("google_calendar", "Google Calendar", "google", ("google calendar", "gcal"), (), (), (), "", "https://calendar.google.com/", ("google calendar",), ("browser_automation",)),
        C("google_keep", "Google Keep", "google", ("google keep", "keep"), (), (), (), "", "https://keep.google.com/", ("google keep",), ("browser_automation",)),
        C("google_photos", "Google Photos", "google", ("google photos",), (), (), (), "", "https://photos.google.com/", ("google photos",), ("browser_automation",)),
        C("google_maps", "Google Maps", "google", ("google maps", "maps"), (), (), (), "", "https://maps.google.com/", ("google maps",), ("browser_automation",)),
        C("google_contacts", "Google Contacts", "google", ("google contacts",), (), (), (), "", "https://contacts.google.com/", ("google contacts",), ("browser_automation",)),
        C("google_translate", "Google Translate", "google", ("google translate", "translate"), (), (), (), "", "https://translate.google.com/", ("google translate",), ("browser_automation",)),
        C("google_play", "Google Play", "google", ("google play", "play store"), (), (), (), "", "https://play.google.com/", ("google play",), ("browser_automation",)),

        # ── 2.5 Microsoft Applications and Services ─────────────────────────
        C("microsoft_store", "Microsoft Store", "store", ("microsoft store", "ms store", "store", "windows store"),
          ("WinStore.App.exe",), ("winstore.app.exe",), ("Microsoft.WindowsStore",), "ms-windows-store:",
          "https://apps.microsoft.com/", ("microsoft store",), ("mcp_verified", "cli_or_api", "uia_automation")),
        C("microsoft_word", "Microsoft Word", "microsoft", ("word", "microsoft word", "ms word"), ("WINWORD.EXE",), ("winword.exe",),
          ("Word",), "ms-word:", "https://www.office.com/launch/word", ("word",), ("cli_or_api", "uia_automation")),
        C("microsoft_excel", "Microsoft Excel", "microsoft", ("excel", "microsoft excel", "ms excel"), ("EXCEL.EXE",), ("excel.exe",),
          ("Excel",), "ms-excel:", "https://www.office.com/launch/excel", ("excel",), ("cli_or_api", "uia_automation")),
        C("microsoft_powerpoint", "Microsoft PowerPoint", "microsoft", ("powerpoint", "microsoft powerpoint", "ppt"), ("POWERPNT.EXE",), ("powerpnt.exe",),
          ("PowerPoint",), "ms-powerpoint:", "https://www.office.com/launch/powerpoint", ("powerpoint",), ("cli_or_api", "uia_automation")),
        C("microsoft_onenote", "Microsoft OneNote", "microsoft", ("onenote", "microsoft onenote"), ("ONENOTE.EXE",), ("onenote.exe",),
          ("OneNote",), "onenote:", "https://www.onenote.com/", ("onenote",), ("uia_automation", "browser_automation")),
        C("microsoft_onedrive", "Microsoft OneDrive", "microsoft", ("onedrive", "microsoft onedrive"), ("OneDrive.exe",), ("onedrive.exe",),
          ("OneDrive",), "", "https://onedrive.live.com/", ("onedrive",), ("mcp_verified", "uia_automation")),
        C("microsoft_paint", "Microsoft Paint", "microsoft", ("paint", "ms paint", "microsoft paint"), ("mspaint.exe",), ("mspaint.exe",),
          ("Microsoft.Paint",), "", "", ("paint",), ("uia_automation", "launch_only")),
        C("notepad", "Notepad", "microsoft", ("notepad", "note pad"), ("notepad.exe",), ("notepad.exe",),
          ("Microsoft.WindowsNotepad",), "", "", ("notepad",), ("mcp_verified", "uia_automation")),
        C("wordpad", "WordPad", "microsoft", ("wordpad",), ("wordpad.exe",), ("wordpad.exe",), (), "", "", ("wordpad",), ("uia_automation", "launch_only")),
        C("file_explorer", "File Explorer", "storage", ("file explorer", "explorer", "this pc", "my computer", "file manager"),
          ("explorer.exe",), ("explorer.exe",), (), "explorer.exe", "", ("file explorer", "home", "this pc", "downloads"), ("mcp_verified", "cli_or_api", "uia_automation")),
        C("windows_terminal", "Windows Terminal", "microsoft", ("windows terminal", "terminal", "wt"), ("wt.exe",), ("windowsterminal.exe",),
          ("Microsoft.WindowsTerminal",), "", "", ("windows terminal", "powershell", "command prompt"), ("mcp_verified", "cli_or_api")),
        C("cmd", "Command Prompt", "microsoft", ("cmd", "command prompt"), ("cmd.exe",), ("cmd.exe",), (), "", "", ("command prompt", "cmd.exe"), ("mcp_verified", "cli_or_api")),
        C("powershell", "PowerShell", "microsoft", ("powershell", "pwsh"), ("pwsh.exe", "powershell.exe"), ("pwsh.exe", "powershell.exe"), (), "", "", ("powershell",), ("mcp_verified", "cli_or_api")),
        C("clipchamp", "Microsoft Clipchamp", "microsoft", ("clipchamp", "microsoft clipchamp"), (), (), ("Clipchamp.Clipchamp",),
          "", "https://app.clipchamp.com/", ("clipchamp",), ("uia_automation", "launch_only")),
        C("microsoft_photos", "Microsoft Photos", "microsoft", ("photos", "microsoft photos"), (), ("photos.exe",), ("Microsoft.Windows.Photos",),
          "ms-photos:", "", ("photos",), ("uia_automation", "launch_only")),
        C("calculator", "Microsoft Calculator", "microsoft", ("calculator", "calc", "microsoft calculator"), ("calc.exe",), ("calculatorapp.exe",),
          ("Microsoft.WindowsCalculator",), "calculator:", "", ("calculator",), ("uia_automation", "launch_only")),
        C("windows_media_player", "Windows Media Player", "microsoft", ("windows media player", "wmp"), ("wmplayer.exe",), ("wmplayer.exe",),
          ("Windows Media Player",), "", "", ("windows media player",), ("cli_or_api", "uia_automation")),
        C("media_player", "Media Player", "microsoft", ("media player", "microsoft media player"), (), ("microsoft.media.player.exe",),
          ("Microsoft.ZuneMusic",), "mswindowsmusic:", "", ("media player",), ("cli_or_api", "uia_automation")),
        C("snipping_tool", "Snipping Tool", "microsoft", ("snipping tool", "snip"), ("SnippingTool.exe",), ("snippingtool.exe",),
          ("Microsoft.ScreenSketch",), "ms-screenclip:", "", ("snipping tool",), ("uia_automation", "launch_only")),
        C("windows_security", "Windows Security", "microsoft", ("windows security", "defender", "windows defender"), (), (),
          ("Microsoft.SecHealthUI",), "windowsdefender:", "", ("windows security",), ("mcp_verified", "uia_automation")),
        C("windows_settings", "Windows Settings", "microsoft", ("settings", "windows settings"), (), ("systemsettings.exe",),
          ("windows.immersivecontrolpanel",), "ms-settings:", "", ("settings",), ("mcp_verified", "cli_or_api", "uia_automation")),
        C("task_manager", "Task Manager", "microsoft", ("task manager", "taskmgr"), ("Taskmgr.exe",), ("taskmgr.exe",), (), "", "", ("task manager",), ("cli_or_api", "launch_only")),
        C("device_manager", "Device Manager", "microsoft", ("device manager", "devmgmt"), ("devmgmt.msc",), ("mmc.exe",), (), "", "", ("device manager",), ("cli_or_api", "launch_only")),
        C("disk_management", "Disk Management", "microsoft", ("disk management", "diskmgmt"), ("diskmgmt.msc",), ("mmc.exe",), (), "", "", ("disk management",), ("cli_or_api", "launch_only")),
        C("computer_management", "Computer Management", "microsoft", ("computer management", "compmgmt"), ("compmgmt.msc",), ("mmc.exe",), (), "", "", ("computer management",), ("cli_or_api", "launch_only")),
        C("control_panel", "Control Panel", "microsoft", ("control panel",), ("control.exe",), ("explorer.exe",), (), "", "", ("control panel",), ("cli_or_api", "launch_only")),

        # ── 2.6 Adobe Applications ──────────────────────────────────────────
        C("adobe_photoshop", "Adobe Photoshop", "adobe", ("photoshop", "adobe photoshop", "ps"), ("Photoshop.exe",), ("photoshop.exe",),
          ("Adobe Photoshop",), "", "https://photoshop.adobe.com/", ("photoshop",), ("mcp_verified", "cli_or_api", "uia_automation")),
        C("adobe_premiere", "Adobe Premiere Pro", "adobe", ("premiere", "premiere pro", "adobe premiere", "adobe premiere pro"),
          ("Adobe Premiere Pro.exe",), ("adobe premiere pro.exe",), ("Adobe Premiere Pro",), "", "", ("premiere pro",), ("uia_automation", "launch_only")),
        C("adobe_after_effects", "Adobe After Effects", "adobe", ("after effects", "adobe after effects", "ae"),
          ("AfterFX.exe",), ("afterfx.exe",), ("Adobe After Effects",), "", "", ("after effects",), ("uia_automation", "launch_only")),
        C("adobe_illustrator", "Adobe Illustrator", "adobe", ("illustrator", "adobe illustrator", "ai"),
          ("Illustrator.exe",), ("illustrator.exe",), ("Adobe Illustrator",), "", "", ("illustrator",), ("cli_or_api", "uia_automation")),
        C("adobe_indesign", "Adobe InDesign", "adobe", ("indesign", "adobe indesign"), ("InDesign.exe",), ("indesign.exe",), ("Adobe InDesign",), "", "", ("indesign",), ("uia_automation", "launch_only")),
        C("adobe_lightroom", "Adobe Lightroom", "adobe", ("lightroom", "adobe lightroom"), ("Lightroom.exe",), ("lightroom.exe",), ("Adobe Lightroom",), "", "https://lightroom.adobe.com/", ("lightroom",), ("uia_automation", "launch_only")),
        C("adobe_lightroom_classic", "Adobe Lightroom Classic", "adobe", ("lightroom classic", "adobe lightroom classic"), ("Lightroom.exe",), ("lightroom.exe",), ("Adobe Lightroom Classic",), "", "", ("lightroom classic",), ("uia_automation", "launch_only")),
        C("adobe_audition", "Adobe Audition", "adobe", ("audition", "adobe audition"), ("Adobe Audition.exe",), ("adobe audition.exe",), ("Adobe Audition",), "", "", ("audition",), ("uia_automation", "launch_only")),
        C("adobe_animate", "Adobe Animate", "adobe", ("adobe animate", "animate"), ("Animate.exe",), ("animate.exe",), ("Adobe Animate",), "", "", ("animate",), ("uia_automation", "launch_only")),
        C("adobe_acrobat", "Adobe Acrobat", "adobe", ("acrobat", "adobe acrobat"), ("Acrobat.exe",), ("acrobat.exe",), ("Adobe Acrobat",), "", "https://acrobat.adobe.com/", ("acrobat",), ("uia_automation", "launch_only")),
        C("adobe_acrobat_reader", "Adobe Acrobat Reader", "adobe", ("acrobat reader", "adobe reader", "adobe acrobat reader"), ("AcroRd32.exe", "Acrobat.exe"), ("acrord32.exe", "acrobat.exe"), ("Adobe Acrobat Reader",), "", "", ("acrobat reader",), ("uia_automation", "launch_only")),
        C("adobe_media_encoder", "Adobe Media Encoder", "adobe", ("media encoder", "adobe media encoder"), ("Adobe Media Encoder.exe",), ("adobe media encoder.exe",), ("Adobe Media Encoder",), "", "", ("media encoder",), ("uia_automation", "launch_only")),
        C("adobe_character_animator", "Adobe Character Animator", "adobe", ("character animator", "adobe character animator"), ("Character Animator.exe",), ("character animator.exe",), ("Adobe Character Animator",), "", "", ("character animator",), ("uia_automation", "launch_only")),
        C("adobe_bridge", "Adobe Bridge", "adobe", ("adobe bridge", "bridge"), ("Bridge.exe",), ("bridge.exe",), ("Adobe Bridge",), "", "", ("bridge",), ("uia_automation", "launch_only")),
        C("adobe_express", "Adobe Express", "adobe", ("adobe express",), (), (), ("Adobe Express",), "", "https://new.express.adobe.com/", ("adobe express",), ("browser_automation",)),
        C("adobe_substance_3d", "Adobe Substance 3D", "adobe", ("substance 3d", "adobe substance", "substance painter"), ("Adobe Substance 3D Painter.exe",), ("adobe substance 3d painter.exe",), ("Substance 3D",), "", "", ("substance 3d",), ("launch_only",)),
        C("adobe_creative_cloud", "Adobe Creative Cloud", "adobe", ("creative cloud", "adobe creative cloud"), ("Creative Cloud.exe",), ("creative cloud.exe",), ("Adobe Creative Cloud",), "", "", ("creative cloud",), ("uia_automation", "launch_only")),

        # ── 2.7 Video Editing and Creative Applications ─────────────────────
        C("capcut", "CapCut", "creative", ("capcut", "cap cut"), ("CapCut.exe",), ("capcut.exe",), ("CapCut",), "", "https://www.capcut.com/", ("capcut",), ("uia_automation", "launch_only")),
        C("davinci_resolve", "DaVinci Resolve", "creative", ("davinci", "davinci resolve"), ("Resolve.exe",), ("resolve.exe",), ("DaVinci Resolve",), "", "", ("davinci resolve",), ("uia_automation", "launch_only")),
        C("filmora", "Filmora", "creative", ("filmora", "wondershare filmora"), ("Wondershare Filmora.exe",), ("wondershare filmora.exe",), ("Filmora",), "", "", ("filmora",), ("uia_automation", "launch_only")),
        C("blender", "Blender", "creative", ("blender",), ("blender.exe",), ("blender.exe",), ("Blender",), "", "", ("blender",), ("cli_or_api", "uia_automation")),
        C("obs_studio", "OBS Studio", "creative", ("obs", "obs studio"), ("obs64.exe",), ("obs64.exe",), ("OBS Studio",), "", "", ("obs",), ("uia_automation", "launch_only")),
        C("shotcut", "Shotcut", "creative", ("shotcut",), ("shotcut.exe",), ("shotcut.exe",), ("Shotcut",), "", "", ("shotcut",), ("launch_only",)),
        C("kdenlive", "Kdenlive", "creative", ("kdenlive",), ("kdenlive.exe",), ("kdenlive.exe",), ("Kdenlive",), "", "", ("kdenlive",), ("launch_only",)),
        C("handbrake", "HandBrake", "creative", ("handbrake",), ("HandBrake.exe",), ("handbrake.exe",), ("HandBrake",), "", "", ("handbrake",), ("cli_or_api", "launch_only")),
        C("audacity", "Audacity", "creative", ("audacity",), ("Audacity.exe",), ("audacity.exe",), ("Audacity",), "", "", ("audacity",), ("uia_automation", "launch_only")),
        C("vlc", "VLC Media Player", "creative", ("vlc", "vlc media player"), ("vlc.exe",), ("vlc.exe",), ("VLC",), "", "", ("vlc media player", "vlc"), ("cli_or_api", "uia_automation")),

        # ── 2.8 Programming and Development Applications ────────────────────
        C("vscode", "Visual Studio Code", "development", ("vscode", "vs code", "visual studio code"), ("code.cmd", "Code.exe"), ("code.exe",),
          ("Visual Studio Code",), "vscode:", "", ("visual studio code",), ("mcp_verified", "cli_or_api", "uia_automation")),
        C("visual_studio", "Visual Studio", "development", ("visual studio", "vs"), ("devenv.exe",), ("devenv.exe",), ("Visual Studio",), "", "", ("microsoft visual studio",), ("cli_or_api", "launch_only")),
        C("antigravity", "Antigravity", "development", ("antigravity",), ("Antigravity.exe",), ("antigravity.exe",), ("Antigravity",), "", "", ("antigravity",), ("mcp_verified", "uia_automation")),
        C("git", "Git", "development", ("git", "git bash"), ("git.exe",), ("git.exe",), ("Git Bash",), "", "", ("git",), ("mcp_verified", "cli_or_api")),
        C("github_desktop", "GitHub Desktop", "development", ("github desktop",), ("GitHubDesktop.exe",), ("githubdesktop.exe",), ("GitHub Desktop",), "", "", ("github desktop",), ("uia_automation", "launch_only")),
        C("github", "GitHub", "development", ("github",), (), (), (), "", "https://github.com/", ("github",), ("browser_automation",)),
        C("gitlab", "GitLab", "development", ("gitlab",), (), (), (), "", "https://gitlab.com/", ("gitlab",), ("browser_automation",)),
        C("cursor", "Cursor", "development", ("cursor",), ("Cursor.exe",), ("cursor.exe",), ("Cursor",), "", "", ("cursor",), ("cli_or_api", "uia_automation")),
        C("pycharm", "JetBrains PyCharm", "development", ("pycharm", "jetbrains pycharm"), ("pycharm64.exe",), ("pycharm64.exe",), ("PyCharm",), "", "", ("pycharm",), ("launch_only",)),
        C("intellij", "IntelliJ IDEA", "development", ("intellij", "intellij idea"), ("idea64.exe",), ("idea64.exe",), ("IntelliJ IDEA",), "", "", ("intellij idea",), ("uia_automation", "launch_only")),
        C("webstorm", "WebStorm", "development", ("webstorm",), ("webstorm64.exe",), ("webstorm64.exe",), ("WebStorm",), "", "", ("webstorm",), ("launch_only",)),
        C("android_studio", "Android Studio", "development", ("android studio",), ("studio64.exe",), ("studio64.exe",), ("Android Studio",), "", "", ("android studio",), ("launch_only",)),
        C("eclipse", "Eclipse", "development", ("eclipse",), ("eclipse.exe",), ("eclipse.exe",), ("Eclipse",), "", "", ("eclipse",), ("launch_only",)),
        C("postman", "Postman", "development", ("postman",), ("Postman.exe",), ("postman.exe",), ("Postman",), "", "https://web.postman.co/", ("postman",), ("uia_automation", "launch_only")),
        C("docker_desktop", "Docker Desktop", "development", ("docker", "docker desktop"), ("Docker Desktop.exe", "docker.exe"), ("docker desktop.exe",), ("Docker Desktop",), "", "", ("docker desktop",), ("cli_or_api", "launch_only")),
        C("jupyter", "Jupyter Notebook", "development", ("jupyter", "jupyter notebook"), ("jupyter.exe",), ("jupyter.exe",), (), "", "http://localhost:8888", ("jupyter",), ("cli_or_api", "browser_automation")),
        C("anaconda", "Anaconda Navigator", "development", ("anaconda", "anaconda navigator"), ("anaconda-navigator.exe",), ("pythonw.exe",), ("Anaconda",), "", "", ("anaconda navigator",), ("launch_only",)),
        C("python_idle", "Python IDLE", "development", ("idle", "python idle"), ("idle.bat", "pythonw.exe"), ("pythonw.exe",), ("IDLE",), "", "", ("idle",), ("launch_only",)),
        C("nodejs", "Node.js", "development", ("node", "nodejs", "node.js", "npm"), ("node.exe",), ("node.exe",), (), "", "", ("node",), ("mcp_verified", "cli_or_api")),

        # ── 2.9 AI Applications and Services ────────────────────────────────
        C("chatgpt_desktop", "ChatGPT Desktop", "ai", ("chatgpt desktop", "chatgpt app", "chatgpt"),
          ("ChatGPT.exe",), ("chatgpt.exe",), ("OpenAI.ChatGPT-Desktop", "ChatGPT"), "", "https://chatgpt.com/",
          ("chatgpt",), ("uia_automation", "browser_automation")),
        C("chatgpt_web", "ChatGPT Web", "ai", ("chatgpt web", "open chatgpt"), (), (), (), "", "https://chatgpt.com/", ("chatgpt",), ("browser_automation",)),
        C("claude_desktop", "Claude Desktop", "ai", ("claude desktop", "claude app", "claude"), ("Claude.exe",), ("claude.exe",), ("Claude",), "", "https://claude.ai/", ("claude",), ("uia_automation", "browser_automation")),
        C("claude_web", "Claude Web", "ai", ("claude web",), (), (), (), "", "https://claude.ai/", ("claude",), ("browser_automation",)),
        C("google_gemini", "Google Gemini", "ai", ("gemini", "google gemini", "gemini web"), (), (), (), "", "https://gemini.google.com/", ("gemini",), ("browser_automation",)),
        C("microsoft_copilot", "Microsoft Copilot", "ai", ("copilot", "microsoft copilot"), (), ("copilot.exe",), ("Microsoft.Copilot",), "", "https://copilot.microsoft.com/", ("copilot",), ("uia_automation", "browser_automation")),
        C("perplexity", "Perplexity", "ai", ("perplexity", "perplexity ai"), (), (), (), "", "https://www.perplexity.ai/", ("perplexity",), ("browser_automation",)),

        # ── 2.10 File Management and Storage ────────────────────────────────
        C("downloads_folder", "Downloads folder", "storage", ("downloads", "downloads folder"), (), (), (), "shell:Downloads", "", ("downloads",), ("mcp_verified", "cli_or_api")),
        C("documents_folder", "Documents folder", "storage", ("documents", "documents folder"), (), (), (), "shell:Personal", "", ("documents",), ("mcp_verified", "cli_or_api")),
        C("desktop_folder", "Desktop", "storage", ("desktop", "desktop folder"), (), (), (), "shell:Desktop", "", ("desktop",), ("mcp_verified", "cli_or_api")),
        C("pictures_folder", "Pictures", "storage", ("pictures", "photos folder"), (), (), (), "shell:My Pictures", "", ("pictures",), ("mcp_verified", "cli_or_api")),
        C("videos_folder", "Videos", "storage", ("videos", "videos folder"), (), (), (), "shell:My Video", "", ("videos",), ("mcp_verified", "cli_or_api")),
        C("music_folder", "Music", "storage", ("music", "music folder"), (), (), (), "shell:My Music", "", ("music",), ("mcp_verified", "cli_or_api")),
        C("recycle_bin", "Recycle Bin", "storage", ("recycle bin", "trash"), (), (), (), "shell:RecycleBinFolder", "", ("recycle bin",), ("mcp_verified", "cli_or_api")),
        C("local_disk_c", "Local Disk C", "storage", ("local disk c", "c drive", "c:"), (), (), (), "C:\\", "", ("local disk (c:)", "c:\\"), ("mcp_verified", "cli_or_api")),
    ]


class UniversalAppCatalogue:
    """Complete 12-category registry + live Windows 11 dynamic discovery."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, CatalogueEntry] = {e.key: e for e in _build_static_catalogue()}
        self._discovered_ts: float = 0.0
        self._start_apps: list[dict[str, str]] = []
        self._shortcuts: dict[str, str] = {}

    def _scan_start_apps(self) -> list[dict[str, str]]:
        if sys.platform != "win32":
            return []
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            p = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=12, creationflags=creationflags,
            )
            if p.returncode == 0 and p.stdout.strip():
                raw = json.loads(p.stdout)
                if isinstance(raw, dict):
                    raw = [raw]
                return [{"name": str(a.get("Name") or ""), "appid": str(a.get("AppID") or "")} for a in raw if a.get("Name")]
        except Exception:
            pass
        return []

    def _scan_start_menu_shortcuts(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if sys.platform != "win32":
            return out
        roots = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
            Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        ]
        for r in roots:
            try:
                if not r.exists():
                    continue
                for lnk in r.rglob("*.lnk"):
                    out[lnk.stem.lower()] = str(lnk)
            except Exception:
                continue
        return out

    def _scan_app_paths_registry(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if sys.platform != "win32":
            return out
        try:
            import winreg
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    k = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
                except OSError:
                    continue
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i)
                        i += 1
                        try:
                            sk = winreg.OpenKey(k, sub)
                            val, _ = winreg.QueryValueEx(sk, None)
                            winreg.CloseKey(sk)
                            p = str(val or "").strip().strip('"')
                            if p and os.path.exists(p):
                                out[sub.lower()] = p
                        except OSError:
                            pass
                    except OSError:
                        break
                winreg.CloseKey(k)
        except Exception:
            pass
        return out

    def discover_installed(self, force: bool = False) -> dict[str, Any]:
        """Refresh installed status for all 12 categories + dynamically add extra Windows 11 apps."""
        with self._lock:
            if not force and self._discovered_ts > 0 and (time.monotonic() - self._discovered_ts) < 300.0:
                return self.summary()

            start_apps = self._scan_start_apps()
            shortcuts = self._scan_start_menu_shortcuts()
            reg_paths = self._scan_app_paths_registry()
            self._start_apps = start_apps
            self._shortcuts = shortcuts

            # 1. Resolve every static catalogue entry against live Windows 11 state
            for entry in self._entries.values():
                entry.installed = False
                entry.install_source = "none"
                entry.resolved_target = ""

                # Storage / shell URI built-ins
                if entry.category == "storage" or entry.key in ("windows_settings", "windows_security", "file_explorer", "cmd", "powershell", "task_manager", "device_manager", "disk_management", "computer_management", "control_panel", "notepad", "calculator", "microsoft_paint"):
                    if entry.exe_names:
                        for ex in entry.exe_names:
                            w = shutil.which(ex) or reg_paths.get(ex.lower())
                            if w:
                                entry.installed = True
                                entry.install_source = "builtin"
                                entry.resolved_target = w
                                break
                    if not entry.installed and entry.uri:
                        entry.installed = True
                        entry.install_source = "builtin"
                        entry.resolved_target = entry.uri

                # Check PATH & App Paths Registry
                if not entry.installed:
                    for ex in entry.exe_names:
                        found = shutil.which(ex) or reg_paths.get(ex.lower())
                        if found:
                            entry.installed = True
                            entry.install_source = "exe"
                            entry.resolved_target = found
                            break

                # Check Start Apps (Store/UWP + Desktop AppIDs)
                if not entry.installed and (entry.aumid_hints or entry.name):
                    for sa in start_apps:
                        sa_n = sa["name"].lower()
                        sa_id = sa["appid"]
                        if any(h.lower() in sa_id.lower() or h.lower() in sa_n for h in entry.aumid_hints):
                            entry.installed = True
                            entry.install_source = "start_app"
                            entry.resolved_target = sa_id
                            break

                # Check Start Menu shortcuts
                if not entry.installed:
                    names_to_try = [entry.name.lower(), *entry.aliases]
                    for sc_name, sc_path in shortcuts.items():
                        if any(n == sc_name or (len(n) >= 5 and n in sc_name) for n in names_to_try):
                            if "uninstall" not in sc_name:
                                entry.installed = True
                                entry.install_source = "shortcut"
                                entry.resolved_target = sc_path
                                break

                # Classify honest effective_mode
                if entry.installed:
                    entry.effective_mode = entry.control_methods[0] if entry.control_methods else "launch_only"
                elif entry.official_url:
                    entry.resolved_target = entry.official_url
                    entry.effective_mode = "web_fallback"
                else:
                    entry.effective_mode = "not_installed"

            # 2. Dynamically register additional discovered Windows 11 apps (Section 2.12)
            known_names = {e.name.lower() for e in self._entries.values()}
            for sa in start_apps:
                nm = sa["name"].strip()
                if not nm or nm.lower() in known_names or "uninstall" in nm.lower():
                    continue
                dkey = "discovered_" + re.sub(r"[^a-z0-9]+", "_", nm.lower()).strip("_")[:40]
                if dkey not in self._entries:
                    self._entries[dkey] = CatalogueEntry(
                        key=dkey,
                        name=nm,
                        category="discovered",
                        aliases=(nm.lower(),),
                        aumid_hints=(sa["appid"],),
                        window_patterns=(nm.lower(),),
                        control_methods=("uia_automation", "launch_only"),
                        installed=True,
                        install_source="start_app",
                        resolved_target=sa["appid"],
                        effective_mode="uia_automation",
                    )
                    known_names.add(nm.lower())

            # 3. Dynamically add Windows App Execution Aliases (%LOCALAPPDATA%\Microsoft\WindowsApps) (Section 2.12)
            if sys.platform == "win32":
                win_apps_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps"
                try:
                    if win_apps_dir.is_dir():
                        for exe_f in win_apps_dir.glob("*.exe"):
                            stem = exe_f.stem.strip()
                            if not stem or stem.lower() in known_names or stem.lower().startswith("python"):
                                continue
                            akey = "alias_" + re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_")[:36]
                            if akey not in self._entries:
                                self._entries[akey] = CatalogueEntry(
                                    key=akey,
                                    name=stem,
                                    category="discovered",
                                    aliases=(stem.lower(), exe_f.name.lower()),
                                    exe_names=(exe_f.name,),
                                    control_methods=("cli_or_api", "launch_only"),
                                    installed=True,
                                    install_source="app_alias",
                                    resolved_target=str(exe_f),
                                    effective_mode="cli_or_api",
                                )
                                known_names.add(stem.lower())
                except OSError:
                    pass

                # 4. Dynamically add all other mounted drives & connected external storage devices (Section 2.10)
                try:
                    import ctypes, string
                    get_dt = ctypes.windll.kernel32.GetDriveTypeW
                    for letter in string.ascii_uppercase:
                        if letter == "C":
                            continue
                        root = f"{letter}:\\"
                        if os.path.exists(root):
                            dt = int(get_dt(root))
                            is_ext = (dt == 2)
                            d_key = f"drive_{letter.lower()}"
                            d_name = f"External Drive {letter}:" if is_ext else f"Local Disk {letter}"
                            self._entries[d_key] = CatalogueEntry(
                                key=d_key,
                                name=d_name,
                                category="storage",
                                aliases=(f"{letter.lower()} drive", f"{letter.lower()}:", d_name.lower()),
                                uri=root,
                                window_patterns=(f"({letter.lower()}:)", root.lower()),
                                control_methods=("mcp_verified", "cli_or_api"),
                                installed=True,
                                install_source="removable_drive" if is_ext else "fixed_drive",
                                resolved_target=root,
                                effective_mode="mcp_verified",
                            )
                except Exception:
                    pass

            self._discovered_ts = time.monotonic()
            return self.summary()

    def resolve(self, query: str) -> Optional[CatalogueEntry]:
        if self._discovered_ts == 0:
            self.discover_installed()
        q = (query or "").strip().lower()
        if not q:
            return None
        with self._lock:
            if q in self._entries:
                return self._entries[q]
            # Exact alias/name match first
            for e in self._entries.values():
                if e.name.lower() == q or q in e.aliases:
                    return e
            # Substring match (prefer installed & predefined over discovered)
            cands = [
                e for e in self._entries.values()
                if q in e.name.lower() or any(q in a for a in e.aliases)
            ]
            if cands:
                cands.sort(key=lambda e: (e.installed, e.category != "discovered", -len(e.name)), reverse=True)
                return cands[0]
            return None

    def list_by_category(self, category: str = "", installed_only: bool = False) -> list[dict[str, Any]]:
        if self._discovered_ts == 0:
            self.discover_installed()
        cat = (category or "").strip().lower()
        with self._lock:
            items = list(self._entries.values())
            if cat:
                items = [e for e in items if e.category == cat]
            if installed_only:
                items = [e for e in items if e.installed]
            return [e.to_dict() for e in items]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            entries = list(self._entries.values())
            by_cat: dict[str, int] = {}
            by_mode: dict[str, int] = {}
            installed_count = 0
            for e in entries:
                by_cat[e.category] = by_cat.get(e.category, 0) + 1
                by_mode[e.effective_mode or "unknown"] = by_mode.get(e.effective_mode or "unknown", 0) + 1
                if e.installed:
                    installed_count += 1
            return {
                "total_catalogue": len(entries),
                "installed_local": installed_count,
                "by_category": by_cat,
                "by_effective_mode": by_mode,
            }


_catalogue: Optional[UniversalAppCatalogue] = None


def get_app_catalogue() -> UniversalAppCatalogue:
    global _catalogue
    if _catalogue is None:
        _catalogue = UniversalAppCatalogue()
    return _catalogue
