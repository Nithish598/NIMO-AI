# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
memory/nimo_memory_db.py — Dedicated SQLite + FTS5 Local Persistent Memory Database.

Features:
  - Isolated per-user local storage under `<user_data_root>/data/memory/`
  - Separate logical categories: personal, conversation, preferences, research, search_history, knowledge
  - Instant ranked full-text recall via SQLite FTS5 (+ safe LIKE fallback)
  - Deterministic personal-fact extraction ("My name is Gautham. I study at ABC College.")
  - SHA-256 verified Backup & Restore (ZIP snapshot + manifest)
  - Selective per-entry deletion, category reset, and full clear with explicit confirmation
  - Enforces 20 GB StorageBudgetManager ceiling without ever auto-deleting personal memory
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from memory.storage_manager import CATEGORY_DIRS, StorageBudgetManager, get_storage_manager

VALID_CATEGORIES = ("personal", "conversation", "preferences", "research", "search_history", "knowledge")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_fts_query(query: str) -> str:
    toks = [t for t in re.findall(r"[\w\u0B80-\u0BFF]+", (query or "").lower()) if len(t) >= 2]
    stop = {"what", "where", "when", "who", "how", "is", "are", "my", "me", "the", "and", "do", "does", "did", "tell", "about", "remember", "am", "in", "at", "of", "to", "for"}
    core = [t for t in toks if t not in stop]
    if not core:
        return ""
    synonyms = {
        "name": ("name", "user_name"),
        "study": ("study", "college", "university", "education"),
        "college": ("college", "university", "education"),
        "work": ("work", "job"),
        "job": ("work", "job"),
        "live": ("location", "city"),
        "goal": ("career_goal", "goal"),
    }
    expanded: list[str] = []
    seen: set[str] = set()
    for t in core[:8]:
        for s in synonyms.get(t, (t,)):
            if s not in seen:
                seen.add(s)
                expanded.append(f'"{s}"*')
    return " OR ".join(expanded)


def extract_personal_facts(text: str) -> list[tuple[str, str, str]]:
    """Deterministically extract durable personal facts from user statements.

    Returns list of `(category, key, value)` tuples; never captures random chatter.
    """
    raw = (text or "").strip()
    if not raw or raw.endswith("?"):
        return []
    out: list[tuple[str, str, str]] = []

    m_name = re.search(r"\bmy\s+name\s+is\s+([A-Za-z][A-Za-z .'-]{1,40}?)(?:[.,;!\n]|$)", raw, re.I)
    if m_name:
        out.append(("personal", "user_name", m_name.group(1).strip()))

    m_college = re.search(
        r"\b(?:i\s+study\s+at|i\s+am\s+studying\s+at|my\s+college\s+is|my\s+university\s+is)\s+([A-Za-z0-9& .'-]{2,80}?)(?:[.,;!\n]|$)",
        raw,
        re.I,
    )
    if m_college:
        out.append(("personal", "college", m_college.group(1).strip()))

    m_work = re.search(
        r"\b(?:i\s+work\s+at|i\s+work\s+as|my\s+job\s+is)\s+(?:a\s+|an\s+)?([A-Za-z0-9& .'-]{2,80}?)(?:[.,;!\n]|$)",
        raw,
        re.I,
    )
    if m_work:
        out.append(("personal", "work", m_work.group(1).strip()))

    m_goal = re.search(
        r"\b(?:my\s+goal\s+is\s+to\s+become|i\s+want\s+to\s+become)\s+(?:a\s+|an\s+)?([A-Za-z0-9& .'-]{2,60}?)(?:[.,;!\n]|$)",
        raw,
        re.I,
    )
    if m_goal:
        out.append(("personal", "career_goal", m_goal.group(1).strip()))

    m_city = re.search(
        r"\b(?:i\s+live\s+in|i\s+am\s+from)\s+([A-Za-z][A-Za-z .'-]{1,50}?)(?:[.,;!\n]|$)",
        raw,
        re.I,
    )
    if m_city:
        out.append(("personal", "location", m_city.group(1).strip()))

    return out


class NimoMemoryDB:
    """Persistent per-user SQLite + FTS5 local memory store with SHA-256 backup/restore."""

    def __init__(
        self,
        storage_manager: Optional[StorageBudgetManager] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._storage = storage_manager or get_storage_manager()
        self._storage.ensure_layout()
        self._db_path = self._storage.category_path("memory_index") / "nimo_memory.db"
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._fts5_enabled = False
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def storage(self) -> StorageBudgetManager:
        return self._storage

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    tags TEXT DEFAULT '',
                    source TEXT DEFAULT 'user',
                    confidence REAL DEFAULT 1.0,
                    pinned INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    UNIQUE(category, key)
                );
                """
            )
            try:
                self._conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
                    USING fts5(key, value, tags, category, content='memories', content_rowid='id');
                    """
                )
                self._conn.executescript(
                    """
                    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                        INSERT INTO memories_fts(rowid, key, value, tags, category)
                        VALUES (new.id, new.key, new.value, new.tags, new.category);
                    END;
                    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, key, value, tags, category)
                        VALUES ('delete', old.id, old.key, old.value, old.tags, old.category);
                    END;
                    CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, key, value, tags, category)
                        VALUES ('delete', old.id, old.key, old.value, old.tags, old.category);
                        INSERT INTO memories_fts(rowid, key, value, tags, category)
                        VALUES (new.id, new.key, new.value, new.tags, new.category);
                    END;
                    """
                )
                self._fts5_enabled = True
            except sqlite3.OperationalError:
                self._fts5_enabled = False
            self._conn.commit()

    def _sync_category_snapshot(self, category: str) -> None:
        if category not in VALID_CATEGORIES:
            return
        rows = self._conn.execute(
            "SELECT key, value, tags, source, updated_at FROM memories WHERE category = ? ORDER BY updated_at DESC",
            (category,),
        ).fetchall()
        payload = {r["key"]: {"value": r["value"], "tags": r["tags"], "source": r["source"], "updated_at": r["updated_at"]} for r in rows}
        out_f = self._storage.category_path(category) / f"{category}.json"
        if payload:
            out_f.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        elif out_f.exists():
            out_f.unlink(missing_ok=True)

    def save_entry(
        self,
        category: str,
        key: str,
        value: str,
        *,
        tags: str = "",
        source: str = "user",
        confidence: float = 1.0,
        pinned: bool = False,
    ) -> dict[str, Any]:
        cat = (category or "personal").strip().lower()
        if cat not in VALID_CATEGORIES:
            cat = "knowledge"
        k = (key or "").strip()[:160]
        v = str(value or "").strip()
        if not k or not v:
            return {"ok": False, "error": "Memory key and value must not be empty."}
        sz = len(k.encode("utf-8")) + len(v.encode("utf-8")) + len((tags or "").encode("utf-8"))
        allowed, reason = self._storage.can_write(cat, extra_bytes=sz)
        if not allowed:
            return {"ok": False, "storage_full": True, "error": reason}

        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO memories(category, key, value, tags, source, confidence, pinned, created_at, updated_at, size_bytes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, key) DO UPDATE SET
                    value = excluded.value,
                    tags = excluded.tags,
                    source = excluded.source,
                    confidence = excluded.confidence,
                    pinned = excluded.pinned,
                    updated_at = excluded.updated_at,
                    size_bytes = excluded.size_bytes
                """,
                (cat, k, v, tags or "", source or "user", float(confidence), int(bool(pinned)), now, now, sz),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT id FROM memories WHERE category = ? AND key = ?", (cat, k)).fetchone()
            self._sync_category_snapshot(cat)
        return {"ok": True, "id": int(row["id"]) if row else 0, "category": cat, "key": k, "value": v, "updated_at": now}

    def ingest_user_statement(self, text: str) -> list[dict[str, Any]]:
        """Extract durable personal facts from text and save them into `personal` memory."""
        saved: list[dict[str, Any]] = []
        for cat, k, v in extract_personal_facts(text):
            res = self.save_entry(cat, k, v, tags="auto_extracted", source="conversation", pinned=True)
            if res.get("ok"):
                saved.append(res)
        return saved

    def search(self, query: str, *, category: Optional[str] = None, limit: int = 10) -> list[dict[str, Any]]:
        """Search local memory honestly — never invents facts when no row matches."""
        q = (query or "").strip()
        if not q:
            return self.list_entries(category=category, limit=limit)
        cat_filter = (category or "").strip().lower() or None
        lim = max(1, min(100, int(limit)))

        with self._lock:
            rows = []
            if self._fts5_enabled:
                fq = _safe_fts_query(q)
                if fq:
                    try:
                        if cat_filter:
                            rows = self._conn.execute(
                                """
                                SELECT m.* FROM memories_fts f
                                JOIN memories m ON m.id = f.rowid
                                WHERE memories_fts MATCH ? AND m.category = ?
                                ORDER BY bm25(memories_fts), m.pinned DESC, m.updated_at DESC
                                LIMIT ?
                                """,
                                (fq, cat_filter, lim),
                            ).fetchall()
                        else:
                            rows = self._conn.execute(
                                """
                                SELECT m.* FROM memories_fts f
                                JOIN memories m ON m.id = f.rowid
                                WHERE memories_fts MATCH ?
                                ORDER BY bm25(memories_fts), m.pinned DESC, m.updated_at DESC
                                LIMIT ?
                                """,
                                (fq, lim),
                            ).fetchall()
                    except sqlite3.OperationalError:
                        rows = []

            if not rows:
                # Token LIKE fallback strictly matching meaningful tokens (no wild hallucination!)
                toks = [t for t in re.findall(r"[\w\u0B80-\u0BFF]+", q.lower()) if len(t) >= 2]
                stop = {"what", "where", "when", "who", "how", "is", "are", "my", "me", "the", "and", "do", "does", "did", "tell", "about", "in", "at", "of", "to", "for"}
                core = [t for t in toks if t not in stop] or toks
                if not core:
                    return []
                clauses = " OR ".join(["LOWER(key) LIKE ? OR LOWER(value) LIKE ? OR LOWER(tags) LIKE ?"] * len(core[:6]))
                params: list[Any] = []
                for t in core[:6]:
                    p = f"%{t}%"
                    params.extend([p, p, p])
                sql = f"SELECT * FROM memories WHERE ({clauses})"
                if cat_filter:
                    sql += " AND category = ?"
                    params.append(cat_filter)
                sql += " ORDER BY pinned DESC, updated_at DESC LIMIT ?"
                params.append(lim)
                rows = self._conn.execute(sql, tuple(params)).fetchall()

        return [dict(r) for r in rows]

    def list_entries(self, *, category: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(500, int(limit)))
        with self._lock:
            if category and category in VALID_CATEGORIES:
                rows = self._conn.execute(
                    "SELECT * FROM memories WHERE category = ? ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (category, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM memories ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [dict(r) for r in rows]

    def delete_entry(self, entry_id: int) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT category, key FROM memories WHERE id = ?", (int(entry_id),)).fetchone()
            if row is None:
                return {"ok": False, "error": f"Memory entry {entry_id} not found."}
            self._conn.execute("DELETE FROM memories WHERE id = ?", (int(entry_id),))
            self._conn.commit()
            self._sync_category_snapshot(str(row["category"]))
        return {"ok": True, "deleted_id": int(entry_id), "category": str(row["category"]), "key": str(row["key"])}

    def reset_category(self, category: str, *, confirmed: bool = False) -> dict[str, Any]:
        cat = (category or "").strip().lower()
        if cat not in VALID_CATEGORIES:
            return {"ok": False, "error": f"Unknown category '{category}'. Valid: {', '.join(VALID_CATEGORIES)}."}
        if not confirmed:
            return {"ok": False, "needs_confirmation": True, "error": f"Confirmation required to reset '{cat}' memory."}
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE category = ?", (cat,))
            deleted = int(cur.rowcount or 0)
            self._conn.commit()
            self._sync_category_snapshot(cat)
            self._conn.execute("VACUUM")
        return {"ok": True, "category": cat, "deleted_count": deleted}

    def clear_all(self, *, confirmed: bool = False) -> dict[str, Any]:
        if not confirmed:
            return {"ok": False, "needs_confirmation": True, "error": "Confirmation required to clear all local memory."}
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories")
            deleted = int(cur.rowcount or 0)
            self._conn.commit()
            for cat in VALID_CATEGORIES:
                self._sync_category_snapshot(cat)
            self._conn.execute("VACUUM")
        return {"ok": True, "deleted_count": deleted}

    def import_legacy_long_term_json(self, json_path: Path) -> int:
        if not json_path.is_file():
            return 0
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if not isinstance(data, dict):
            return 0
        cat_map = {
            "identity": "personal",
            "relationships": "personal",
            "projects": "knowledge",
            "wishes": "personal",
            "notes": "knowledge",
            "preferences": "preferences",
            "historical_facts": "knowledge",
            "current_facts": "research",
        }
        imported = 0
        for legacy_cat, items in data.items():
            if not isinstance(items, dict):
                continue
            target_cat = cat_map.get(legacy_cat, "knowledge")
            for k, entry in items.items():
                val = entry.get("value") if isinstance(entry, dict) else entry
                if val is None or not str(val).strip():
                    continue
                res = self.save_entry(target_cat, f"{legacy_cat}:{k}", str(val), tags=f"legacy,{legacy_cat}", source="legacy_import")
                if res.get("ok"):
                    imported += 1
        return imported

    def backup_memory(self, dest_path: Optional[Path] = None) -> dict[str, Any]:
        """Export full memory DB + JSON snapshot into a SHA-256 verified ZIP archive."""
        bdir = self._storage.category_path("backups")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_zip = Path(dest_path) if dest_path else (bdir / f"nimo_memory_backup_{stamp}.zip")
        out_zip.parent.mkdir(parents=True, exist_ok=True)

        entries = self.list_entries(limit=500)
        export_bytes = json.dumps(entries, indent=2, ensure_ascii=False).encode("utf-8")
        with self._lock:
            self._conn.commit()
            tmp_db = self._storage.category_path("temp_files") / f"snap_{stamp}.db"
            dst_con = sqlite3.connect(str(tmp_db))
            self._conn.backup(dst_con)
            dst_con.close()
        db_bytes = tmp_db.read_bytes()
        tmp_db.unlink(missing_ok=True)

        manifest = {
            "app": "NIMO",
            "created_at": _utc_now(),
            "entry_count": len(entries),
            "sha256": {
                "memories_export.json": hashlib.sha256(export_bytes).hexdigest(),
                "nimo_memory.db": hashlib.sha256(db_bytes).hexdigest(),
            },
        }
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("memories_export.json", export_bytes)
            zf.writestr("nimo_memory.db", db_bytes)
            zf.writestr("sha256_manifest.json", json.dumps(manifest, indent=2))

        return {
            "ok": True,
            "backup_path": str(out_zip),
            "entry_count": len(entries),
            "size_bytes": out_zip.stat().st_size,
            "manifest": manifest,
        }

    def restore_memory(self, backup_path: Path | str, *, verify_checksum: bool = True) -> dict[str, Any]:
        """Restore local memory from a backup ZIP after validating SHA-256 checksums."""
        zp = Path(backup_path)
        if not zp.is_file():
            return {"ok": False, "error": f"Backup file not found: {zp}"}
        try:
            with zipfile.ZipFile(zp, "r") as zf:
                names = set(zf.namelist())
                if "memories_export.json" not in names or "sha256_manifest.json" not in names:
                    return {"ok": False, "error": "Invalid NIMO backup archive (missing export or manifest)."}
                manifest = json.loads(zf.read("sha256_manifest.json").decode("utf-8"))
                export_bytes = zf.read("memories_export.json")
                if verify_checksum:
                    exp_json = (manifest.get("sha256") or {}).get("memories_export.json", "")
                    got_json = hashlib.sha256(export_bytes).hexdigest()
                    if not exp_json or got_json != exp_json:
                        return {"ok": False, "error": "Backup checksum mismatch — archive may be corrupted."}
                    if "nimo_memory.db" in names:
                        exp_db = (manifest.get("sha256") or {}).get("nimo_memory.db", "")
                        got_db = hashlib.sha256(zf.read("nimo_memory.db")).hexdigest()
                        if exp_db and got_db != exp_db:
                            return {"ok": False, "error": "Backup SQLite checksum mismatch — archive may be corrupted."}
                rows = json.loads(export_bytes.decode("utf-8"))
        except Exception as exc:
            return {"ok": False, "error": f"Failed reading backup archive: {exc}"}

        if not isinstance(rows, list):
            return {"ok": False, "error": "Backup export payload is malformed."}

        restored = 0
        with self._lock:
            self._conn.execute("DELETE FROM memories")
            for r in rows:
                if not isinstance(r, dict):
                    continue
                cat = str(r.get("category") or "knowledge")
                if cat not in VALID_CATEGORIES:
                    cat = "knowledge"
                k = str(r.get("key") or "").strip()
                v = str(r.get("value") or "").strip()
                if not k or not v:
                    continue
                now = str(r.get("updated_at") or _utc_now())
                cr = str(r.get("created_at") or now)
                tags = str(r.get("tags") or "")
                sz = len(k.encode("utf-8")) + len(v.encode("utf-8")) + len(tags.encode("utf-8"))
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO memories(category, key, value, tags, source, confidence, pinned, created_at, updated_at, size_bytes)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cat, k, v, tags, str(r.get("source") or "restored"), float(r.get("confidence", 1.0)), int(bool(r.get("pinned", False))), cr, now, sz),
                )
                restored += 1
            self._conn.commit()
            for cat in VALID_CATEGORIES:
                self._sync_category_snapshot(cat)
        return {"ok": True, "restored_count": restored, "backup_path": str(zp)}

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


_DB_SINGLETON: Optional[NimoMemoryDB] = None
_DB_LOCK = threading.Lock()


def get_nimo_memory_db() -> NimoMemoryDB:
    global _DB_SINGLETON
    if _DB_SINGLETON is None:
        with _DB_LOCK:
            if _DB_SINGLETON is None:
                _DB_SINGLETON = NimoMemoryDB()
    return _DB_SINGLETON
