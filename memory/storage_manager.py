# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
memory/storage_manager.py — Configurable 20 GB Local Storage Budget & Alert Manager.

Never pre-allocates 20 GB on disk — strictly measures actual category directory sizes,
raises tiered alerts at 70% / 85% / 95% / 100%, blocks nonessential growth at 100%,
and NEVER automatically deletes personal memory.
"""
from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any, Optional

DEFAULT_BUDGET_BYTES = 20 * 1024 * 1024 * 1024  # 20 GiB ceiling

CATEGORY_DIRS: dict[str, str] = {
    "personal": "personal_memory",
    "conversation": "conversation_memory",
    "preferences": "preferences",
    "research": "research_memory",
    "search_history": "search_history",
    "knowledge": "knowledge_memory",
    "memory_index": "memory_index",
    "backups": "backups",
    "temp_files": "temp_files",
}

NONESSENTIAL_ON_FULL = frozenset({"conversation", "research", "search_history", "knowledge", "temp_files"})


def _human_size(num_bytes: int) -> str:
    b = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024.0 or unit == "TB":
            return f"{b:.0f} B" if unit == "B" else f"{b:.2f} {unit}"
        b /= 1024.0
    return f"{num_bytes} B"


def _dir_size_bytes(path: Path) -> int:
    if not path.is_dir():
        return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                continue
    return total


def evaluate_storage_alert(used_bytes: int, budget_bytes: int) -> tuple[str, float, str]:
    """Return `(level, percent, message)` for the configured storage thresholds."""
    cap = max(1, int(budget_bytes))
    pct = round(max(0.0, used_bytes) * 100.0 / cap, 2)
    if pct >= 100.0:
        return (
            "FULL",
            pct,
            "NIMO Memory Storage is full (100%). Nonessential growth is paused; personal memory is preserved. Clean up research files, history, or backups.",
        )
    if pct >= 95.0:
        return (
            "CRITICAL",
            pct,
            "NIMO Memory Storage is almost full. Review your research files, conversation history, and backups.",
        )
    if pct >= 85.0:
        return (
            "WARNING",
            pct,
            "NIMO Memory Storage is getting full (85%+). Consider backing up and cleaning old history or temp files.",
        )
    if pct >= 70.0:
        return (
            "INFO",
            pct,
            "NIMO Memory Storage reached 70%+ of your storage limit.",
        )
    return ("OK", pct, "Storage usage is healthy.")


class StorageBudgetManager:
    """Thread-safe local memory storage budget tracker and selective cleanup controller."""

    def __init__(self, base_dir: Optional[Path] = None, budget_bytes: Optional[int] = None) -> None:
        self._lock = threading.Lock()
        if base_dir is None:
            from core.nimo_branding import get_user_data_root
            self._base_dir = get_user_data_root() / "data" / "memory"
        else:
            self._base_dir = Path(base_dir).resolve()
        self._explicit_budget = int(budget_bytes) if budget_bytes is not None else None
        self.ensure_layout()

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def get_budget_bytes(self) -> int:
        if self._explicit_budget is not None:
            return max(1024, self._explicit_budget)
        try:
            from memory.config_manager import get_storage_budget_gb
            gb = float(get_storage_budget_gb())
            return max(100 * 1024 * 1024, int(gb * (1024 ** 3)))
        except Exception:
            return DEFAULT_BUDGET_BYTES

    def ensure_layout(self) -> None:
        for sub in CATEGORY_DIRS.values():
            (self._base_dir / sub).mkdir(parents=True, exist_ok=True)

    def category_path(self, category: str) -> Path:
        sub = CATEGORY_DIRS.get(category, category)
        p = self._base_dir / sub
        p.mkdir(parents=True, exist_ok=True)
        return p

    def get_usage_report(self) -> dict[str, Any]:
        with self._lock:
            self.ensure_layout()
            cats: dict[str, dict[str, Any]] = {}
            total = 0
            for cat, sub in CATEGORY_DIRS.items():
                sz = _dir_size_bytes(self._base_dir / sub)
                total += sz
                cats[cat] = {"dir": sub, "bytes": sz, "human": _human_size(sz)}
            budget = self.get_budget_bytes()
            level, pct, msg = evaluate_storage_alert(total, budget)
            return {
                "ok": True,
                "base_dir": str(self._base_dir),
                "categories": cats,
                "total_bytes": total,
                "total_human": _human_size(total),
                "budget_bytes": budget,
                "budget_human": _human_size(budget),
                "usage_percent": pct,
                "alert_level": level,
                "alert_message": msg,
            }

    def can_write(self, category: str, extra_bytes: int = 0) -> tuple[bool, str]:
        """At >=100% budget, pause nonessential growth; NEVER block/delete personal memory."""
        rep = self.get_usage_report()
        projected = rep["total_bytes"] + max(0, int(extra_bytes))
        level, _pct, msg = evaluate_storage_alert(projected, rep["budget_bytes"])
        if level == "FULL" and category in NONESSENTIAL_ON_FULL:
            return False, msg
        return True, ""

    def estimate_cleanup(self, categories: list[str]) -> dict[str, Any]:
        rep = self.get_usage_report()
        selected: dict[str, dict[str, Any]] = {}
        reclaim = 0
        for raw in categories:
            c = str(raw or "").strip().lower()
            if c in rep["categories"]:
                selected[c] = rep["categories"][c]
                reclaim += int(rep["categories"][c]["bytes"])
        return {
            "ok": True,
            "selected_categories": selected,
            "estimated_reclaim_bytes": reclaim,
            "estimated_reclaim_human": _human_size(reclaim),
        }

    def cleanup_categories(self, categories: list[str], *, confirmed: bool = False) -> dict[str, Any]:
        """Delete files ONLY for explicitly selected & confirmed categories (never whole DB)."""
        if not confirmed:
            est = self.estimate_cleanup(categories)
            return {
                "ok": False,
                "needs_confirmation": True,
                "message": f"Confirm deletion to reclaim {est['estimated_reclaim_human']} from: {', '.join(categories)}.",
                **est,
            }

        reclaimed = 0
        cleaned: list[str] = []
        with self._lock:
            for raw in categories:
                cat = str(raw or "").strip().lower()
                if cat not in CATEGORY_DIRS or cat == "memory_index":
                    continue
                cdir = self._base_dir / CATEGORY_DIRS[cat]
                if not cdir.is_dir():
                    continue
                for item in list(cdir.iterdir()):
                    try:
                        if item.is_file():
                            reclaimed += item.stat().st_size
                            item.unlink(missing_ok=True)
                        elif item.is_dir():
                            reclaimed += _dir_size_bytes(item)
                            shutil.rmtree(item, ignore_errors=True)
                    except OSError:
                        continue
                cleaned.append(cat)

        return {
            "ok": True,
            "cleaned_categories": cleaned,
            "reclaimed_bytes": reclaimed,
            "reclaimed_human": _human_size(reclaimed),
            "usage_after": self.get_usage_report(),
        }


_STORAGE_SINGLETON: Optional[StorageBudgetManager] = None
_STORAGE_LOCK = threading.Lock()


def get_storage_manager() -> StorageBudgetManager:
    global _STORAGE_SINGLETON
    if _STORAGE_SINGLETON is None:
        with _STORAGE_LOCK:
            if _STORAGE_SINGLETON is None:
                _STORAGE_SINGLETON = StorageBudgetManager()
    return _STORAGE_SINGLETON
