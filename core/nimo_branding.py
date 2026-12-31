# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/nimo_branding.py — Centralized NIMO (நிமோ) Identity, Icon Generation,
and Safe Legacy-to-NIMO Data Migration.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

APP_NAME = "NIMO"
APP_NAME_TAMIL = "நிமோ"
APP_DISPLAY_NAME = "NIMO (நிமோ)"
APP_TAGLINE = "NIMO — Your Intelligent AI Companion"
APP_SHORT_TAGLINE = "Your Intelligent AI Companion"
APP_VERSION = "2.0.0"
APP_PUBLISHER = "Nithish"
APP_USER_MODEL_ID = "Nithish.NIMO.AICompanion.2.0"

GITHUB_OWNER = "Nithish598"
GITHUB_REPO = "astra"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"


def get_install_root() -> Path:
    """Return the application directory (frozen executable folder or repo root)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_user_data_root() -> Path:
    """Return the local data root directory for NIMO storage."""
    return get_install_root()


def ensure_nimo_icon(force: bool = False) -> Path:
    """Ensure multi-size `config/nimo.ico` exists using the original Kawaii character art."""
    root = get_install_root()
    ico_out = root / "config" / "nimo.ico"
    if ico_out.is_file() and ico_out.stat().st_size > 1024 and not force:
        return ico_out

    candidates = [
        root / "assets" / "kawaii" / "cache" / "ultron_profile_icon.png",
        root / "docs" / "assets" / "ultron_kawaii_character.png",
        root / "ultron_avatar.png",
    ]
    ico_out.parent.mkdir(parents=True, exist_ok=True)
    src_png = next((c for c in candidates if c.is_file() and c.stat().st_size > 1024), None)
    if src_png is not None:
        try:
            from PIL import Image
            with Image.open(src_png) as im:
                rgba = im.convert("RGBA")
                side = max(rgba.width, rgba.height)
                if rgba.width != rgba.height:
                    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                    canvas.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2))
                    rgba = canvas
                sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
                rgba.save(ico_out, format="ICO", sizes=sizes)
            return ico_out
        except Exception:
            pass

    legacy_ico = root / "config" / "ultron.ico"
    if legacy_ico.is_file() and legacy_ico.stat().st_size > 1024:
        try:
            shutil.copy2(legacy_ico, ico_out)
            return ico_out
        except Exception:
            return legacy_ico
    return ico_out


def migrate_legacy_ultron_data(data_root: Path | None = None) -> dict[str, Any]:
    """Non-destructively migrate legacy assistant identity/config files to NIMO.

    Never deletes existing user data, never modifies API keys, and only copies
    missing target files when migrating from a legacy directory layout.
    """
    target_root = (data_root or get_user_data_root()).resolve()
    install_root = get_install_root().resolve()
    report: dict[str, Any] = {
        "ok": True,
        "data_root": str(target_root),
        "assistant_name_migrated": False,
        "icon_ready": False,
        "copied_files": [],
    }

    # Ensure icon exists
    try:
        ico = ensure_nimo_icon()
        report["icon_ready"] = ico.is_file()
    except Exception:
        report["icon_ready"] = False

    # Copy legacy frozen/dev config & memory ONLY if running in a separate data root
    # and destination files do not already exist.
    if target_root != install_root:
        for rel in (
            Path("config") / "api_keys.json",
            Path("config") / "eye_gaze_calibration.json",
            Path("memory") / "long_term.json",
            Path("memory") / "conversation_history.json",
            Path("memory") / "cerebro_graph.db",
        ):
            src = install_root / rel
            dst = target_root / rel
            if src.is_file() and not dst.is_file():
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    report["copied_files"].append(str(rel))
                except Exception:
                    pass

    # Migrate stored assistant_name from legacy "Ultron" -> "NIMO" once without touching keys
    cfg_path = target_root / "config" / "api_keys.json"
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cur_name = str(raw.get("assistant_name") or "").strip()
                if cur_name.lower() in ("", "ultron") and not raw.get("migrated_from_ultron"):
                    raw["assistant_name"] = APP_NAME
                    raw["migrated_from_ultron"] = True
                    cfg_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
                    report["assistant_name_migrated"] = True
        except Exception:
            pass

    return report


def set_windows_app_user_model_id() -> None:
    """Register NIMO's Windows AppUserModelID so taskbar & Start Menu group cleanly."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
