import os
import shutil
import platform
from pathlib import Path
from datetime import datetime

try:
    import send2trash
    _SEND2TRASH = True
except ImportError:
    _SEND2TRASH = False

from core.undo import push_undo

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"

# Undo keeps a file's previous contents in memory so `write` can be reversed.
# Above this size it does not — a 200 MB log would sit in RAM for the rest of
# the session to protect an edit nobody is going to take back.
_UNDO_CONTENT_LIMIT = 1_000_000


def _undo_move(src: Path, dst: Path):
    """Reverse of a move: put it back where it came from."""
    def _fn():
        if not dst.exists():
            return f"'{dst.name}' is no longer there — nothing moved back."
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        return f"'{src.name}' is back in {src.parent.name}/."
    return _fn


def _undo_create(target: Path):
    """Reverse of a create: remove what we made — and only if we still made it.

    Deliberately refuses to touch a directory that has since been filled: the
    undo for 'create a folder' is not 'delete whatever ended up in it'."""
    def _fn():
        if not target.exists():
            return f"'{target.name}' is already gone."
        if target.is_dir():
            if any(target.iterdir()):
                return (f"'{target.name}' is not empty any more — "
                        f"leaving it alone rather than deleting your files.")
            target.rmdir()
        else:
            target.unlink()
        return f"Removed '{target.name}'."
    return _fn


def _undo_write(target: Path, previous: str | None):
    """Reverse of a write: restore the old contents, or remove a file that did
    not exist before the write created it."""
    def _fn():
        if previous is None:
            if target.exists():
                target.unlink()
                return f"Removed '{target.name}' — it did not exist before."
            return f"'{target.name}' is already gone."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(previous, encoding="utf-8")
        return f"Restored the previous contents of '{target.name}'."
    return _fn


def _restore_from_trash(original: Path) -> str:
    """Best-effort undelete using extension-hidden aware Recycle Bin restore."""
    if _OS == "Windows":
        return restore_from_recycle_bin(original.name, original_folder=str(original.parent))
    return (f"'{original.name}' is in the Recycle Bin — I could not pull it back "
            f"automatically, but it is there and can be restored by hand.")


_SAFE_ROOTS: list[Path] = [
    Path.home(),
]

def _is_safe_path(target: Path) -> bool:
    """Is the given path inside _SAFE_ROOTS? Enforced strictly on ALL write/modify/delete operations."""
    try:
        resolved = target.resolve()
        return any(
            resolved == root.resolve() or resolved.is_relative_to(root.resolve())
            for root in _SAFE_ROOTS
        )
    except Exception:
        return False


def _is_safe_browse_path(target: Path) -> bool:
    """Read-only navigation/listing allowance: permits _SAFE_ROOTS plus existing local Windows drives
    (e.g. C:\\, D:\\, E:\\) for read-only open/list ONLY. NEVER used for create/write/move/delete!"""
    if _is_safe_path(target):
        return True
    if _OS != "Windows":
        return False
    try:
        resolved = target.resolve()
        s = str(resolved)
        # Reject UNC network paths (\\server\share); allow local mounted drive paths (e.g. C:\, D:\...)
        if s.startswith("\\\\"):
            return False
        if len(s) >= 2 and s[0].isalpha() and s[1] == ":" and resolved.exists() and resolved.is_dir():
            return True
    except Exception:
        return False
    return False

_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_WIN_INVALID_CHARS = set('<>:"/\\|?*')

# Stateful staging slot for natural "Cut/Copy this file" -> "Paste it into Downloads"
_FILE_CLIPBOARD: dict[str, object] = {"mode": "", "paths": []}


def _validate_windows_name(raw: str) -> tuple[bool, str]:
    nm = (raw or "").strip()
    if not nm:
        return False, "Name is empty."
    if any(ch in _WIN_INVALID_CHARS for ch in nm):
        return False, f"'{nm}' contains invalid Windows filename characters (< > : \" / \\ | ? *)."
    if nm.endswith(".") or nm.endswith(" "):
        return False, f"'{nm}' cannot end with a period or space on Windows."
    stem = nm.split(".")[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        return False, f"'{nm}' is a reserved Windows device name."
    return True, nm


def _get_desktop() -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder("desktop")
    except Exception:
        return Path.home() / "Desktop"


def _get_downloads() -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder("downloads")
    except Exception:
        return Path.home() / "Downloads"


def _get_documents() -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder("documents")
    except Exception:
        return Path.home() / "Documents"


def _get_pictures() -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder("pictures")
    except Exception:
        return Path.home() / "Pictures"


def _get_music() -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder("music")
    except Exception:
        return Path.home() / "Music"


def _get_videos() -> Path:
    try:
        from core.app_registry import get_known_folder
        return get_known_folder("videos")
    except Exception:
        return Path.home() / "Videos"


def _user_search_roots() -> list[Path]:
    """Safe user library roots (skips protected system folders)."""
    roots = [
        _get_desktop(), _get_downloads(), _get_documents(),
        _get_pictures(), _get_videos(), _get_music(),
    ]
    # Include legacy non-OneDrive Desktop/Documents/Pictures only if different & exist
    for sub in ("Desktop", "Documents", "Pictures"):
        leg = Path.home() / sub
        if leg.exists():
            roots.append(leg)
    seen: set[Path] = set()
    unique: list[Path] = []
    for r in roots:
        try:
            rr = r.resolve()
            if rr not in seen and r.exists():
                seen.add(rr)
                unique.append(r)
        except Exception:
            continue
    return unique


def _resolve_path(raw: str) -> Path:
    shortcuts: dict[str, Path] = {
        "desktop":   _get_desktop(),
        "downloads": _get_downloads(),
        "download":  _get_downloads(),
        "documents": _get_documents(),
        "document":  _get_documents(),
        "docs":      _get_documents(),
        "pictures":  _get_pictures(),
        "picture":   _get_pictures(),
        "photos":    _get_pictures(),
        "images":    _get_pictures(),
        "music":     _get_music(),
        "videos":    _get_videos(),
        "video":     _get_videos(),
        "home":      Path.home(),
    }
    raw   = raw.strip().strip('"').strip("'")
    lower = raw.lower()
    if lower in shortcuts:
        return shortcuts[lower]

    # Recognize natural local Windows drive references ('local disk c', 'c drive', 'c:', 'd drive')
    import re as _re_drv
    m_drv = _re_drv.match(r"^(?:local\s+disk\s+|new\s+volume\s+|drive\s+)?\(?([a-z])(?::|\\|\))?(?:\s+drive)?$", lower)
    if m_drv and _OS == "Windows":
        return Path(f"{m_drv.group(1).upper()}:\\")

    head, sep, rest = raw.replace("\\", "/").partition("/")
    if sep and head.lower() in shortcuts:
        rest = rest.strip("/")
        return shortcuts[head.lower()] / rest if rest else shortcuts[head.lower()]

    return Path(raw).expanduser()

def _format_size(b: int) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"

def _safe_trash(target: Path) -> str:

    if not _SEND2TRASH:
        return (
            "send2trash is not installed. "
            "Run: pip install send2trash — "
            "Permanent deletion is disabled for safety."
        )
    send2trash.send2trash(str(target))
    return f"Moved to Trash: {target.name}"


def list_files(path: str = "desktop", show_hidden: bool = False) -> str:
    try:
        target = _resolve_path(path)
        if not _is_safe_browse_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Path not found: {target}"
        if not target.is_dir():
            return f"Not a directory: {target}"

        items = []
        for item in sorted(target.iterdir()):
            if not show_hidden and item.name.startswith("."):
                continue
            if item.is_dir():
                items.append(f"📁 {item.name}/")
            else:
                size = _format_size(item.stat().st_size)
                items.append(f"📄 {item.name} ({size})")

        if not items:
            return f"Directory is empty: {target.name}/"

        return f"Contents of {target.name}/ ({len(items)} items):\n" + "\n".join(items)

    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as e:
        return f"Error listing files: {e}"


def create_file(path: str, name: str = "", content: str = "", overwrite: bool = False) -> str:
    try:
        base   = _resolve_path(path)
        if name:
            ok, msg = _validate_windows_name(name)
            if not ok:
                return f"Invalid file name: {msg}"
            name = msg
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        if existed and not overwrite:
            return (
                f"CONFLICT: A file named '{target.name}' already exists at {target}. "
                f"Ask the user whether to overwrite it, rename it, or cancel."
            )
        previous = None
        if existed:
            try:
                previous = target.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                previous = None
        target.write_text(content, encoding="utf-8")
        if not (target.exists() and target.is_file()):
            return f"Failed to verify file creation at {target}."
        push_undo(f"created {target.name}",
                  _undo_write(target, previous) if existed else _undo_create(target))
        return f"File created and verified: {target}"
    except Exception as e:
        return f"Could not create file: {e}"


def create_folder(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        if name:
            ok, msg = _validate_windows_name(name)
            if not ok:
                return f"Invalid folder name: {msg}"
            name = msg
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if target.exists():
            if target.is_dir():
                return (
                    f"ALREADY_EXISTS: A folder named '{target.name}' already exists at {target}. "
                    f"Ask whether to use the existing folder or choose a different name."
                )
            return f"CONFLICT: A file named '{target.name}' already exists at {target}."
        target.mkdir(parents=True, exist_ok=False)
        if not (target.exists() and target.is_dir()):
            return f"Failed to verify folder creation at {target}."
        push_undo(f"created folder {target.name}", _undo_create(target))
        return f"Folder created and verified: {target}"
    except Exception as e:
        return f"Could not create folder: {e}"


def delete_file(path: str, name: str = "", permanent: bool = False) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target}"

        # Safe-directory check — protect critical user folders
        protected = {
            _get_desktop(), _get_downloads(), _get_documents(),
            _get_pictures(), _get_music(), _get_videos(), Path.home()
        }
        if target.resolve() in {p.resolve() for p in protected}:
            return f"Protected directory, cannot delete: {target.name}"

        if permanent:
            return (
                f"Permanent deletion is blocked by default for safety. "
                f"Confirm explicitly or move '{target.name}' to the Recycle Bin instead."
            )

        original = target.resolve()
        result   = _safe_trash(target)
        if result.startswith("Moved to Trash"):
            if target.exists():
                return f"Delete requested for '{target.name}', but it still exists at {target}."
            push_undo(f"deleted {original.name}",
                      lambda p=original: _restore_from_trash(p))
            return f"Moved to Recycle Bin and verified: '{original.name}' (from {original.parent})."
        return result

    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as e:
        return f"Could not delete: {e}"


def move_file(path: str, name: str = "", destination: str = "", conflict: str = "ask") -> str:
    try:
        base   = _resolve_path(path)
        src    = (base / name) if name else base
        dst    = _resolve_path(destination) if destination else None

        if not src.exists():
            return f"Source not found: {src}"
        if dst is None:
            return "No destination specified."
        if not _is_safe_path(src):
            return f"Access denied (source): {src}"
        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"

        if dst.is_dir() or (not dst.exists() and not dst.suffix):
            dst.mkdir(parents=True, exist_ok=True)
            dst = dst / src.name
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)

        if src.resolve() == dst.resolve():
            return f"'{src.name}' is already at {dst}."

        if dst.exists():
            mode = (conflict or "ask").lower()
            if mode == "cancel":
                return f"Move cancelled — '{dst.name}' already exists at {dst.parent}."
            if mode == "rename":
                dst = _unique_path(dst)
            elif mode != "overwrite":
                return (
                    f"CONFLICT: '{dst.name}' already exists at {dst.parent}. "
                    f"Ask the user whether to replace, rename, or cancel."
                )

        origin = src.resolve()
        shutil.move(str(src), str(dst))
        if not dst.exists() or origin.exists():
            return f"Move verification failed for '{src.name}' → {dst}."
        push_undo(f"moved {origin.name} to {dst.parent.name}/",
                  _undo_move(origin, dst.resolve()))
        return f"Moved and verified: {origin.name} → {dst}"

    except Exception as e:
        return f"Could not move: {e}"


def copy_file(path: str, name: str = "", destination: str = "", conflict: str = "ask") -> str:
    try:
        base = _resolve_path(path)
        src  = (base / name) if name else base
        dst  = _resolve_path(destination) if destination else None

        if not src.exists():
            return f"Source not found: {src}"
        if dst is None:
            return "No destination specified."
        if not _is_safe_path(src):
            return f"Access denied (source): {src}"
        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"

        if dst.is_dir() or (not dst.exists() and not dst.suffix):
            dst.mkdir(parents=True, exist_ok=True)
            dst = dst / src.name
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)

        if dst.exists():
            mode = (conflict or "ask").lower()
            if mode == "cancel":
                return f"Copy cancelled — '{dst.name}' already exists at {dst.parent}."
            if mode == "rename":
                dst = _unique_path(dst)
            elif mode != "overwrite":
                return (
                    f"CONFLICT: '{dst.name}' already exists at {dst.parent}. "
                    f"Ask the user whether to replace, rename, or cancel."
                )

        if src.is_dir():
            shutil.copytree(str(src), str(dst), dirs_exist_ok=(conflict == "overwrite"))
        else:
            shutil.copy2(str(src), str(dst))

        if not dst.exists():
            return f"Copy verification failed: destination missing at {dst}."

        _copy = dst.resolve()
        def _undo_copy():
            if not _copy.exists():
                return f"The copy '{_copy.name}' is already gone."
            if _copy.is_dir():
                shutil.rmtree(_copy)
            else:
                _copy.unlink()
            return f"Removed the copy in {_copy.parent.name}/."
        push_undo(f"copied {src.name} to {dst.parent.name}/", _undo_copy)

        return f"Copied and verified: {src.name} → {dst}"

    except Exception as e:
        return f"Could not copy: {e}"


def _unique_path(target: Path) -> Path:
    stem, suffix = (target.name, "") if target.is_dir() else (target.stem, target.suffix)
    n = 1
    cand = target.parent / f"{stem}_copy{suffix}"
    while cand.exists():
        n += 1
        cand = target.parent / f"{stem}_copy_{n}{suffix}"
    return cand


def duplicate_item(path: str, name: str = "") -> str:
    base = _resolve_path(path)
    src = (base / name) if name else base
    if not _is_safe_path(src):
        return f"Access denied: {src}"
    if not src.exists():
        return f"Not found: {src}"
    dst = _unique_path(src)
    return copy_file(str(src.parent), name=src.name, destination=str(dst), conflict="rename")


def rename_file(path: str, name: str = "", new_name: str = "") -> str:
    try:
        base     = _resolve_path(path)
        target   = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target}"
        if not new_name:
            return "No new name provided."
        ok, msg = _validate_windows_name(new_name)
        if not ok:
            return f"Invalid new name: {msg}"
        new_name = msg

        new_path = target.parent / new_name
        if new_path.exists():
            return f"CONFLICT: An item named '{new_name}' already exists in {target.parent}."

        old_path = target.resolve()
        target.rename(new_path)
        if not new_path.exists() or old_path.exists():
            return f"Rename verification failed for '{old_path.name}' → '{new_name}'."
        push_undo(f"renamed {old_path.name} to {new_name}",
                  _undo_move(old_path, new_path.resolve()))
        return f"Renamed and verified: {old_path.name} → {new_path}"

    except Exception as e:
        return f"Could not rename: {e}"


def read_file(path: str, name: str = "", max_chars: int = 4000) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"File not found: {target.name}"
        if not target.is_file():
            return f"Not a file: {target.name}"

        content = target.read_text(encoding="utf-8", errors="ignore")
        if len(content) > max_chars:
            content = content[:max_chars] + f"\n\n[Truncated — {len(content)} total chars]"
        return content

    except Exception as e:
        return f"Could not read file: {e}"


def write_file(path: str, name: str = "", content: str = "",
               append: bool = False) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        target.parent.mkdir(parents=True, exist_ok=True)

        # Snapshot before writing. None means "did not exist", which is a
        # different undo (delete it) from "existed and had this in it".
        previous: str | None = None
        undoable = True
        if target.exists():
            try:
                if target.stat().st_size > _UNDO_CONTENT_LIMIT:
                    undoable = False       # too large to hold in memory
                else:
                    previous = target.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                undoable = False           # binary, locked, unreadable

        mode = "a" if append else "w"
        with open(target, mode, encoding="utf-8") as f:
            f.write(content)

        action = "Appended to" if append else "Written to"
        if undoable:
            push_undo(f"wrote to {target.name}", _undo_write(target, previous))
            return f"{action}: {target.name}"
        return (f"{action}: {target.name}. "
                f"(Too large to keep a copy of the old contents, so this one "
                f"cannot be undone.)")
    except Exception as e:
        return f"Could not write file: {e}"


def find_files(name: str = "", extension: str = "",
               path: str = "auto", max_results: int = 25,
               include_folders: bool = True) -> str:
    try:
        ext_norm = extension.strip().lower()
        if ext_norm and not ext_norm.startswith("."):
            ext_norm = "." + ext_norm

        p_low = (path or "auto").strip().lower()
        if p_low in ("auto", "user", "all", ""):
            roots = _user_search_roots()
        else:
            sp = _resolve_path(path)
            if not _is_safe_path(sp):
                return f"Access denied: {sp}"
            if not sp.exists():
                return f"Search path not found: {sp}"
            roots = [sp]

        q_low = (name or "").strip().lower()
        exact_matches: list[Path] = []
        partial_matches: list[Path] = []
        seen_resolved: set[Path] = set()
        skip_dirs = {"node_modules", ".git", "__pycache__", ".venv", "venv", "appdata"}

        for root in roots:
            dir_count = 0
            for cur_root, dirs, files in os.walk(str(root)):
                dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith("$")]
                dir_count += 1
                if dir_count > 600:
                    break
                cur_p = Path(cur_root)
                if include_folders and not ext_norm:
                    for d in dirs:
                        if q_low and q_low not in d.lower():
                            continue
                        fp = cur_p / d
                        try:
                            rp = fp.resolve()
                            if rp in seen_resolved:
                                continue
                            seen_resolved.add(rp)
                        except Exception:
                            continue
                        if q_low and d.lower() == q_low:
                            exact_matches.append(fp)
                        else:
                            partial_matches.append(fp)
                for fn in files:
                    fp = cur_p / fn
                    if ext_norm and fp.suffix.lower() != ext_norm:
                        continue
                    if q_low and q_low not in fn.lower():
                        continue
                    try:
                        rp = fp.resolve()
                        if rp in seen_resolved:
                            continue
                        seen_resolved.add(rp)
                    except Exception:
                        continue
                    if q_low and (fn.lower() == q_low or fp.stem.lower() == q_low):
                        exact_matches.append(fp)
                    else:
                        partial_matches.append(fp)
                if len(exact_matches) + len(partial_matches) >= max_results * 2:
                    break

        combined = (exact_matches + partial_matches)[:max_results]
        if not combined:
            query = name or ext_norm or "items"
            where = ", ".join(r.name for r in roots[:4])
            return f"No {query} found in {where}."

        lines = []
        for item in combined:
            try:
                if item.is_dir():
                    lines.append(f"📁 {item.name}/ — {item}")
                else:
                    lines.append(f"📄 {item.name} ({_format_size(item.stat().st_size)}) — {item}")
            except Exception:
                lines.append(f"• {item}")
        return f"Found {len(combined)} match(es):\n" + "\n".join(lines)

    except Exception as e:
        return f"Search error: {e}"


def open_item(path: str = "auto", name: str = "") -> str:
    """Open a named folder or file accurately (refuses to guess when ambiguous)."""
    try:
        p_low = (path or "auto").strip().lower()
        target: Path | None = None

        if p_low == "recycle bin":
            from core.app_registry import open_application
            return open_application("recycle bin")

        if p_low in ("this pc", "my computer", "computer"):
            if _OS == "Windows":
                import subprocess as _sp
                _sp.Popen(["explorer.exe", "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"], shell=False)
                return "Opened This PC in File Explorer."
            return "This PC is only available on Windows."

        if name:
            if p_low not in ("auto", "user", ""):
                base = _resolve_path(path)
                cand = base / name
                if cand.exists():
                    target = cand
            if target is None:
                # Search exact/case-insensitive across user folders
                roots = _user_search_roots() if p_low in ("auto", "user", "") else [_resolve_path(path)]
                exact, partial = [], []
                nl = name.strip().lower()
                skip_dirs = {"node_modules", ".git", "__pycache__", ".venv", "venv", "appdata"}
                for root in roots:
                    if not root.exists():
                        continue
                    count = 0
                    for cur_root, dirs, files in os.walk(str(root)):
                        dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith("$")]
                        count += 1
                        if count > 400:
                            break
                        for entry in (*dirs, *files):
                            el = entry.lower()
                            ep = Path(cur_root) / entry
                            if el == nl or Path(entry).stem.lower() == nl:
                                exact.append(ep)
                            elif nl in el:
                                partial.append(ep)
                # Deduplicate by resolved path
                def _dedup(lst):
                    seen, out = set(), []
                    for x in lst:
                        rx = x.resolve()
                        if rx not in seen:
                            seen.add(rx)
                            out.append(x)
                    return out
                exact = _dedup(exact)
                partial = _dedup(partial)
                if len(exact) == 1:
                    target = exact[0]
                elif len(exact) > 1:
                    opts = "\n".join(f"• {x}" for x in exact[:6])
                    return f"AMBIGUOUS: Multiple items match '{name}'. Ask which one to open:\n{opts}"
                elif len(partial) == 1:
                    target = partial[0]
                elif len(partial) > 1:
                    opts = "\n".join(f"• {x}" for x in partial[:6])
                    return f"AMBIGUOUS: Multiple similar items match '{name}'. Ask which one to open:\n{opts}"
                else:
                    return f"Could not find '{name}' in user folders."
        else:
            target = _resolve_path(path or "desktop")

        if target is None or not target.exists():
            return f"Not found: {name or path}"
        if not _is_safe_browse_path(target):
            return f"Access denied: {target}"

        if _OS == "Windows":
            os.startfile(str(target))
        else:
            import subprocess
            subprocess.Popen(["open" if _OS == "Darwin" else "xdg-open", str(target)])
        kind = "folder" if target.is_dir() else "file"
        return f"Opened {kind}: {target}"
    except Exception as e:
        return f"Could not open item: {e}"


def stage_file_op(mode: str, path: str, name: str = "") -> str:
    """Stage a file/folder for natural 'Cut/Copy this file' → 'Paste into Downloads'."""
    base = _resolve_path(path)
    target = (base / name) if name else base
    if not target.exists():
        return f"Not found: {target}"
    if not _is_safe_path(target):
        return f"Access denied: {target}"
    _FILE_CLIPBOARD["mode"] = mode
    _FILE_CLIPBOARD["paths"] = [str(target.resolve())]
    verb = "Cut (ready to move)" if mode == "cut" else "Copied (ready to paste)"
    return f"{verb}: {target.name} ({target})"


def paste_staged_op(destination: str, conflict: str = "ask") -> str:
    mode = str(_FILE_CLIPBOARD.get("mode") or "")
    paths = list(_FILE_CLIPBOARD.get("paths") or [])
    if not mode or not paths:
        return "Nothing is currently cut or copied in the file staging buffer."
    results = []
    for p_str in paths:
        src = Path(p_str)
        if mode == "cut":
            res = move_file(str(src.parent), name=src.name, destination=destination, conflict=conflict)
        else:
            res = copy_file(str(src.parent), name=src.name, destination=destination, conflict=conflict)
        results.append(res)
    if mode == "cut" and all("verified" in r for r in results):
        _FILE_CLIPBOARD["mode"] = ""
        _FILE_CLIPBOARD["paths"] = []
    return "\n".join(results)


def restore_from_recycle_bin(name: str, original_folder: str = "") -> str:
    """Restore a named item from the Windows Recycle Bin and verify it returned.

    Handles Windows Explorer's 'hide extensions for known file types' behavior
    where item.Name is 'ultron_renamed' even when the file was 'ultron_renamed.txt'.
    """
    if _OS != "Windows":
        return f"Recycle Bin restore is not supported on {_OS}."
    raw_target = (name or "").strip()
    if not raw_target:
        return "No file or folder name provided to restore."
    target_low = raw_target.lower()
    target_stem = Path(raw_target).stem.lower()
    target_ext = Path(raw_target).suffix.lower()
    orig_dir_low = str(_resolve_path(original_folder)).lower() if original_folder else ""
    try:
        import win32com.client
        shell = win32com.client.Dispatch("Shell.Application")
        bin_folder = shell.NameSpace(10)
        matches = []
        for item in bin_folder.Items():
            iname = str(item.Name).strip()
            iname_low = iname.lower()
            istem_low = Path(iname).stem.lower()
            iorig = str(bin_folder.GetDetailsOf(item, 1)).strip()
            # Match full name, extension-hidden display name, or stem
            name_hit = (
                iname_low == target_low
                or istem_low == target_low
                or iname_low == target_stem
                or istem_low == target_stem
            )
            if name_hit and (not orig_dir_low or iorig.lower() == orig_dir_low):
                matches.append((item, iname, iorig))
        if not matches:
            return f"Could not find '{name}' in the Recycle Bin."
        if len(matches) > 1:
            unique_dirs = {orig.lower() for _, _, orig in matches}
            if len(unique_dirs) > 1:
                opts = "\n".join(f"• {nm} (from {orig})" for _, nm, orig in matches[:6])
                return f"AMBIGUOUS: Multiple items named '{name}' in Recycle Bin:\n{opts}"
            # Same filename & same original folder → restore the most recently deleted entry
            matches.sort(key=lambda t: str(bin_folder.GetDetailsOf(t[0], 2)), reverse=True)
        item, iname, iorig = matches[0]
        # Build likely restored path (preserving requested extension when hidden by Explorer)
        orig_dir = Path(iorig)
        expected_name = raw_target if (target_ext and not Path(iname).suffix) else iname
        restored_path = orig_dir / expected_name
        item.InvokeVerb("UNDELETE")
        import time
        for _ in range(20):
            if restored_path.exists():
                return f"Restored from Recycle Bin and verified: {restored_path}"
            # Also handle case where extension was hidden and target didn't supply it
            if orig_dir.exists():
                hits = list(orig_dir.glob(f"{iname}.*")) + ([orig_dir / iname] if (orig_dir / iname).exists() else [])
                if hits:
                    return f"Restored from Recycle Bin and verified: {hits[0]}"
            time.sleep(0.15)
        return f"Sent restore command for '{iname}' (original location: {iorig})."
    except Exception as e:
        return f"Recycle Bin restore failed: {e}"


def list_recycle_bin() -> str:
    if _OS != "Windows":
        return f"Recycle Bin inspection is not supported on {_OS}."
    try:
        import win32com.client
        shell = win32com.client.Dispatch("Shell.Application")
        bin_folder = shell.NameSpace(10)
        items = list(bin_folder.Items())
        if not items:
            return "Recycle Bin is empty."
        lines = [f"Recycle Bin ({len(items)} item(s)):"]
        for item in items[:20]:
            orig = str(bin_folder.GetDetailsOf(item, 1)).strip()
            lines.append(f"• {item.Name} (from {orig})")
        return "\n".join(lines)
    except Exception as e:
        return f"Could not list Recycle Bin: {e}"


def empty_recycle_bin_safe() -> str:
    if _OS != "Windows":
        return f"Emptying Recycle Bin is not supported on {_OS}."
    from core import confirm
    ok = confirm.ask(
        "Empty Recycle Bin?",
        "This will permanently delete ALL items inside the Windows Recycle Bin. Proceed?",
        timeout=30,
    )
    if not ok:
        return "Empty Recycle Bin cancelled (confirmation required)."
    from actions.system_utility import empty_recycle_bin
    return empty_recycle_bin()


def refresh_desktop_or_explorer(target: str = "explorer") -> str:
    if _OS != "Windows":
        return f"Refresh is not supported on {_OS}."
    t = (target or "explorer").lower().strip()
    try:
        if t == "desktop":
            import ctypes
            # SHCNE_ASSOCCHANGED = 0x08000000, SHCNF_IDLIST = 0x0000
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
            return "Desktop refreshed."
        import win32com.client
        shell = win32com.client.Dispatch("Shell.Application")
        refreshed = 0
        for win in shell.Windows():
            try:
                win.Refresh()
                refreshed += 1
            except Exception:
                continue
        if refreshed:
            return f"Refreshed {refreshed} File Explorer window(s)."
        return "No open File Explorer windows to refresh."
    except Exception as e:
        return f"Refresh failed: {e}"


def open_properties(path: str, name: str = "") -> str:
    if _OS != "Windows":
        return get_file_info(path, name=name)
    base = _resolve_path(path)
    target = (base / name) if name else base
    if not _is_safe_path(target):
        return f"Access denied: {target}"
    if not target.exists():
        return f"Not found: {target}"
    try:
        import ctypes, ctypes.wintypes
        class SHELLEXECUTEINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.wintypes.DWORD),
                ("fMask", ctypes.c_ulong),
                ("hwnd", ctypes.wintypes.HWND),
                ("lpVerb", ctypes.c_wchar_p),
                ("lpFile", ctypes.c_wchar_p),
                ("lpParameters", ctypes.c_wchar_p),
                ("lpDirectory", ctypes.c_wchar_p),
                ("nShow", ctypes.c_int),
                ("hInstApp", ctypes.wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", ctypes.c_wchar_p),
                ("hkeyClass", ctypes.wintypes.HKEY),
                ("dwHotKey", ctypes.wintypes.DWORD),
                ("hIcon", ctypes.wintypes.HANDLE),
                ("hProcess", ctypes.wintypes.HANDLE),
            ]
        sei = SHELLEXECUTEINFO()
        sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFO)
        sei.fMask = 0x0000000C  # SEE_MASK_INVOKEIDLIST
        sei.lpVerb = "properties"
        sei.lpFile = str(target)
        sei.nShow = 5
        ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
        return f"Opened Properties dialog for: {target}"
    except Exception as e:
        return f"Could not open Properties: {e}"


def sort_directory(path: str = "desktop", sort_by: str = "name", descending: bool = False) -> str:
    target = _resolve_path(path)
    if not _is_safe_path(target) or not target.exists() or not target.is_dir():
        return f"Invalid directory: {target}"
    key_name = (sort_by or "name").lower().strip()
    entries = [x for x in target.iterdir() if not x.name.startswith(".")]
    if key_name in ("size", "largest"):
        entries.sort(key=lambda x: x.stat().st_size if x.is_file() else 0, reverse=descending)
    elif key_name in ("date", "modified", "newest", "time"):
        entries.sort(key=lambda x: x.stat().st_mtime, reverse=descending)
    elif key_name in ("type", "ext", "extension"):
        entries.sort(key=lambda x: (x.is_file(), x.suffix.lower(), x.name.lower()), reverse=descending)
    else:
        entries.sort(key=lambda x: (x.is_file(), x.name.lower()), reverse=descending)
    lines = [f"Sorted {target.name}/ by {key_name} ({'desc' if descending else 'asc'}):"]
    for item in entries[:30]:
        if item.is_dir():
            lines.append(f"📁 {item.name}/")
        else:
            lines.append(f"📄 {item.name} ({_format_size(item.stat().st_size)})")
    return "\n".join(lines)


def get_largest_files(path: str = "downloads", count: int = 10) -> str:
    count = min(count, 50)  # maksimum 50
    try:
        search_path = _resolve_path(path)
        if not _is_safe_path(search_path):
            return f"Access denied: {search_path}"
        if not search_path.exists():
            return f"Path not found: {path}"

        files = []
        for item in search_path.rglob("*"):
            if item.is_file():
                try:
                    files.append((item.stat().st_size, item))
                except Exception:
                    continue

        files.sort(reverse=True)
        top = files[:count]

        if not top:
            return "No files found."

        lines = [f"Top {len(top)} largest files in {search_path.name}/:"]
        for size, f in top:
            lines.append(f"  {_format_size(size):>10}  {f.name}  ({f.parent})")

        return "\n".join(lines)

    except Exception as e:
        return f"Error: {e}"


def get_disk_usage(path: str = "home") -> str:
    try:
        target = _resolve_path(path)
        usage  = shutil.disk_usage(target)
        pct    = usage.used / usage.total * 100
        return (
            f"Disk usage ({target}):\n"
            f"  Total : {_format_size(usage.total)}\n"
            f"  Used  : {_format_size(usage.used)} ({pct:.1f}%)\n"
            f"  Free  : {_format_size(usage.free)}"
        )
    except Exception as e:
        return f"Could not get disk usage: {e}"


def organize_desktop() -> str:
    type_map = {
        "Images":    {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".ico", ".heic"},
        "Documents": {".pdf", ".doc", ".docx", ".txt", ".xls", ".xlsx",
                      ".ppt", ".pptx", ".csv", ".odt", ".ods", ".odp"},
        "Videos":    {".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".m4v"},
        "Music":     {".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a"},
        "Archives":  {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
        "Code":      {".py", ".js", ".ts", ".html", ".css", ".json", ".xml",
                      ".cpp", ".java", ".cs", ".go", ".rs", ".sh"},
    }

    desktop = _get_desktop()
    moved, skipped = [], []
    journal: list[tuple[Path, Path]] = []   # (where it was, where it went)

    try:
        for item in desktop.iterdir():
            # Leave folders, hidden files and organize-folders untouched
            if item.is_dir() or item.name.startswith("."):
                continue
            if item.name in {k for k in type_map}:
                continue

            ext        = item.suffix.lower()
            target_dir = desktop / "Others"
            for folder, exts in type_map.items():
                if ext in exts:
                    target_dir = desktop / folder
                    break

            target_dir.mkdir(exist_ok=True)
            new_path = target_dir / item.name

            if new_path.exists():
                skipped.append(item.name)
                continue

            origin = item.resolve()
            shutil.move(str(item), str(new_path))
            journal.append((origin, new_path.resolve()))
            moved.append(f"{item.name} → {target_dir.name}/")

        # One command, dozens of moves — so one undo that reverses all of them.
        # Without this, "organize my desktop" is the single least reversible
        # thing the assistant can do to a person's files, and it was completely
        # ungated.
        if journal:
            def _undo_organize(entries=tuple(journal)):
                restored = 0
                for origin, moved_to in entries:
                    try:
                        if moved_to.exists():
                            origin.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(moved_to), str(origin))
                            restored += 1
                    except Exception as e:
                        print(f"[file] undo organize: {moved_to.name}: {e}")
                # Clear away the folders we created, but only while they are
                # empty — anything the user put in since stays.
                for folder in {m.parent for _o, m in entries}:
                    try:
                        if folder.exists() and folder.is_dir() and not any(folder.iterdir()):
                            folder.rmdir()
                    except Exception:
                        pass
                return f"{restored} file(s) put back on the desktop."
            push_undo(f"organized the desktop ({len(journal)} files)", _undo_organize)

        result = f"Desktop organized: {len(moved)} files moved."
        if moved:
            preview = moved[:8]
            result += "\n" + "\n".join(preview)
            if len(moved) > 8:
                result += f"\n... and {len(moved) - 8} more."
        if skipped:
            result += f"\n{len(skipped)} file(s) skipped (name conflict)."
        return result

    except Exception as e:
        return f"Could not organize desktop: {e}"


def get_file_info(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"

        stat = target.stat()
        info = {
            "Name":      target.name,
            "Type":      "Folder" if target.is_dir() else "File",
            "Size":      _format_size(stat.st_size),
            "Location":  str(target.parent),
            "Created":   datetime.fromtimestamp(stat.st_ctime).strftime("%Y-%m-%d %H:%M"),
            "Modified":  datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "Extension": target.suffix or "—",
        }
        return "\n".join(f"  {k}: {v}" for k, v in info.items())

    except Exception as e:
        return f"Could not get file info: {e}"


def download_file(url: str, destination: str = "downloads", name: str = "") -> str:
    """Download a file from an HTTP/HTTPS URL directly to disk."""
    import urllib.parse
    import urllib.request
    import re

    url = (url or "").strip()
    if not url.startswith("http://") and not url.startswith("https://"):
        return "Invalid download URL. URL must start with http:// or https://"

    try:
        dest_base = _resolve_path(destination or "downloads")
        if dest_base.is_file():
            target = dest_base
        else:
            dest_base.mkdir(parents=True, exist_ok=True)
            filename = name.strip()
            if not filename:
                parsed_url = urllib.parse.urlparse(url)
                path_part = parsed_url.path.rstrip("/")
                if "/" in path_part:
                    candidate = path_part.split("/")[-1]
                    if "." in candidate:
                        filename = urllib.parse.unquote(candidate)
            if not filename:
                filename = "downloaded_file"

            target = dest_base / filename

        if not _is_safe_path(target):
            return f"Access denied: {target}"

        # If file exists, avoid overwriting by suffixing _1, _2 unless explicit name provided
        if target.exists() and not name:
            stem = target.stem
            suffix = target.suffix
            counter = 1
            while target.exists():
                target = target.parent / f"{stem}_{counter}{suffix}"
                counter += 1

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": url,
            "Accept": "*/*",
        }

        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            cd = resp.headers.get("Content-Disposition", "")
            if cd and "filename=" in cd and not name:
                m = re.search(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';]+)["\']?', cd, re.IGNORECASE)
                if m:
                    cd_name = urllib.parse.unquote(m.group(1).strip())
                    if cd_name and not ("/" in cd_name or "\\" in cd_name):
                        target = target.parent / cd_name

            target.parent.mkdir(parents=True, exist_ok=True)
            total_bytes = 0
            chunk_size = 64 * 1024  # 64 KB
            with open(target, "wb") as f:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    total_bytes += len(chunk)

        push_undo(f"downloaded '{target.name}'", _undo_create(target))
        return f"Successfully downloaded '{target.name}' ({_format_size(total_bytes)}) to {target.parent}."

    except Exception as e:
        return f"Download failed: {e}"


def file_controller(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()
    path   = params.get("path", "desktop")
    name   = params.get("name", "")

    if player:
        player.write_log(f"[file] {action} {name or path}")

    try:
        if action == "list":
            return list_files(path)

        elif action == "open":
            return open_item(path=params.get("path", "auto"), name=name)

        elif action == "create_file":
            return create_file(
                path, name=name,
                content=params.get("content", ""),
                overwrite=bool(params.get("overwrite", False)),
            )

        elif action == "create_folder":
            return create_folder(path, name=name)

        elif action == "delete":
            return delete_file(path, name=name, permanent=bool(params.get("permanent", False)))

        elif action == "restore":
            return restore_from_recycle_bin(name=name, original_folder=params.get("destination", "") or (path if path not in ("auto", "recycle bin") else ""))

        elif action == "list_recycle_bin":
            return list_recycle_bin()

        elif action == "empty_recycle_bin":
            return empty_recycle_bin_safe()

        elif action == "move":
            return move_file(
                path, name=name,
                destination=params.get("destination", ""),
                conflict=params.get("conflict", "ask"),
            )

        elif action == "copy":
            dest = params.get("destination", "")
            if not dest:
                return stage_file_op("copy", path, name=name)
            return copy_file(
                path, name=name,
                destination=dest,
                conflict=params.get("conflict", "ask"),
            )

        elif action == "cut":
            return stage_file_op("cut", path, name=name)

        elif action == "paste":
            return paste_staged_op(
                destination=params.get("destination", "") or path,
                conflict=params.get("conflict", "ask"),
            )

        elif action == "duplicate":
            return duplicate_item(path, name=name)

        elif action == "rename":
            return rename_file(path, name=name, new_name=params.get("new_name", ""))

        elif action == "refresh":
            return refresh_desktop_or_explorer(params.get("target", "") or path or "explorer")

        elif action == "properties":
            return open_properties(path, name=name)

        elif action == "sort":
            return sort_directory(
                path=path,
                sort_by=params.get("sort_by", "name"),
                descending=bool(params.get("descending", False)),
            )

        elif action == "select_all":
            if _OS == "Windows":
                from core.app_registry import resolve_app_spec, find_app_windows, _force_foreground, _send_hotkey_vk
                import win32con
                wins = find_app_windows(resolve_app_spec("file explorer"))
                if wins:
                    _force_foreground(wins[0].hwnd)
                    _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                    return f"Selected all items in '{wins[0].title}'."
                return "No open File Explorer window to select items in."
            return "Select all is only supported on Windows."

        elif action == "read":
            return read_file(path, name=name)

        elif action == "write":
            return write_file(
                path, name=name,
                content=params.get("content", ""),
                append=params.get("append", False)
            )

        elif action == "download":
            return download_file(
                url=params.get("url", ""),
                destination=params.get("destination", "") or params.get("path", "") or "downloads",
                name=name or params.get("filename", "")
            )

        elif action in ("find", "search"):
            return find_files(
                name=name or params.get("name", ""),
                extension=params.get("extension", ""),
                path=params.get("path", "auto"),
                max_results=min(int(params.get("max_results", 25)), 50),
            )

        elif action == "largest":
            return get_largest_files(
                path=path,
                count=int(params.get("count", 10)),
            )

        elif action == "disk_usage":
            return get_disk_usage(path)

        elif action == "organize_desktop":
            return organize_desktop()

        elif action == "info":
            return get_file_info(path, name=name)

        else:
            return f"Unknown action: '{action}'"

    except Exception as e:
        return f"File controller error ({action}): {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "file_controller",
    "description": "Complete Windows File Manager & Recycle Bin controller: list, open, create_file, create_folder, delete (to Recycle Bin), restore, list_recycle_bin, empty_recycle_bin (confirmed), move, copy, cut, paste, duplicate, rename, read, write, download, find/search (files & folders across OneDrive Desktop, Downloads, Documents, Pictures), refresh, properties, sort, select_all, largest, disk_usage, organize_desktop.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "list | open | create_file | create_folder | delete | restore | list_recycle_bin | empty_recycle_bin | move | copy | cut | paste | duplicate | rename | read | write | download | find | refresh | properties | sort | select_all | largest | disk_usage | organize_desktop | info"
            },
            "path": {
                "type": "STRING",
                "description": "File/folder path or shortcut: desktop, downloads, documents, pictures, videos, music, home, auto"
            },
            "url": {
                "type": "STRING",
                "description": "Direct HTTP/HTTPS URL for download action"
            },
            "destination": {
                "type": "STRING",
                "description": "Destination path for move/copy/download"
            },
            "new_name": {
                "type": "STRING",
                "description": "New name for rename"
            },
            "content": {
                "type": "STRING",
                "description": "Content for create_file/write"
            },
            "name": {
                "type": "STRING",
                "description": "File name to search for or save as"
            },
            "extension": {
                "type": "STRING",
                "description": "File extension to search (e.g. .pdf)"
            },
            "count": {
                "type": "INTEGER",
                "description": "Number of results for largest"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": file_controller,
}
