# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
nimo.py — Official NIMO (நிமோ) Desktop Application Launcher.

Usage:
    python nimo.py
    python nimo.py --version
    python nimo.py --self-check
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _emit_cli(text: str, out_path: str = "") -> None:
    if out_path:
        try:
            Path(out_path).write_text(text + "\n", encoding="utf-8")
        except Exception:
            pass
    try:
        if sys.stdout is not None:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
    except Exception:
        pass


def _run_self_check(out_path: str = "") -> int:
    """Verify core NIMO modules, DPAPI, SQLite+FTS5, hardware profile, and icon without GUI."""
    from core.nimo_branding import (
        APP_NAME,
        APP_VERSION,
        get_install_root,
        get_user_data_root,
    )
    from core.hardware_profiler import detect_hardware_capabilities
    from core.performance_monitor import get_performance_monitor
    from core.secure_credentials import protect_secret, unprotect_secret
    from memory.storage_manager import StorageBudgetManager
    from memory.nimo_memory_db import NimoMemoryDB

    install_root = get_install_root()
    data_root = get_user_data_root()

    hw = detect_hardware_capabilities()
    snap = get_performance_monitor().get_snapshot()
    sample = "NIMO_SELF_CHECK_SECRET_0123456789"
    dpapi_ok = unprotect_secret(protect_secret(sample)) == sample

    with tempfile.TemporaryDirectory(prefix="nimo_sc_") as td:
        sm = StorageBudgetManager(base_dir=Path(td) / "memory", budget_bytes=20 * 1024 ** 3)
        db = NimoMemoryDB(storage_manager=sm)
        db.save_entry("personal", "check", "ok")
        hits = db.search("check")
        db_ok = len(hits) >= 1 and hits[0]["value"] == "ok"
        db.close()

    ico_ok = (install_root / "config" / "nimo.ico").is_file()
    kawaii_ok = (install_root / "assets" / "kawaii" / "cache" / "kawaii_scene.npz").is_file()

    payload = {
        "ok": bool(dpapi_ok and db_ok and ico_ok and kawaii_ok and hw.get("fts5_available")),
        "app": APP_NAME,
        "version": APP_VERSION,
        "install_root": str(install_root),
        "data_root": str(data_root),
        "dpapi_ok": dpapi_ok,
        "sqlite_fts5_ok": bool(db_ok and hw.get("fts5_available")),
        "icon_ok": ico_ok,
        "kawaii_assets_ok": kawaii_ok,
        "recommended_profile": hw.get("recommended_profile"),
        "gpu_name": hw.get("gpu_name"),
        "ram_total_gb": hw.get("ram_total_gb"),
        "perf_active_profile": snap.get("active_profile"),
    }
    _emit_cli(json.dumps(payload, indent=2, ensure_ascii=False), out_path=out_path)
    return 0 if payload["ok"] else 1


def launch(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out_path = ""
    if "--out" in args:
        idx = args.index("--out")
        if idx + 1 < len(args):
            out_path = args[idx + 1]
    from core.nimo_branding import (
        APP_DISPLAY_NAME,
        APP_SHORT_TAGLINE,
        APP_VERSION,
        migrate_legacy_assistant_data,
        set_windows_app_user_model_id,
    )

    if "--version" in args:
        _emit_cli(f"{APP_DISPLAY_NAME} v{APP_VERSION}", out_path=out_path)
        return 0
    if "--self-check" in args:
        return _run_self_check(out_path=out_path)

    set_windows_app_user_model_id()
    mig = migrate_legacy_assistant_data()
    print(f"[NIMO] Starting {APP_DISPLAY_NAME} — {APP_SHORT_TAGLINE} v{APP_VERSION}")
    if mig.get("assistant_name_migrated"):
        print("[NIMO] Migrated assistant branding cleanly from legacy configuration (all keys preserved).")

    import main as _nimo_main
    _nimo_main.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(launch())
