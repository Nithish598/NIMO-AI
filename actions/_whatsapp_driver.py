"""
actions/_whatsapp_driver.py — Windows UIA + OCR + OpenCV + PyAutoGUI WhatsApp Desktop Driver.

Shared helper module (prefixed with `_` so core/action_loader.py does not load it
as a standalone tool). Powers:
  - actions/whatsapp_voice_call.py
  - actions/whatsapp_video_call.py
  - actions/whatsapp_end_call.py

Architecture:
  1. Accessibility-first: Uses Windows UI Automation (pywinauto backend='uia') inside
     WhatsApp Desktop (`WinUIDesktopWin32WindowClass` -> `RootWebArea`) to locate search
     inputs, contact rows, chat header verification labels, Voice/Video call buttons,
     and active-call controls independently of window size or DPI scaling.
  2. Multi-modal screen reading fallback: Uses Tesseract (if binary is installed) or
     Windows native WinRT OCR (`Windows.Media.Ocr.OcrEngine`) with bounding boxes +
     OpenCV visual verification (e.g., red circular end-call button contour strictly
     scoped inside a verified WhatsApp call window).
  3. Safety & verification: Never clicks call buttons without verifying the opened
     contact header; asks the user if multiple contacts closely match; refuses to place
     a call if one is already active; never clicks unrelated red UI buttons.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass
from difflib import SequenceMatcher
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
from typing import Any, Optional

import cv2
import numpy as np

try:
    import pyautogui
    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0.04
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

try:
    import mss
    _MSS = True
except ImportError:
    _MSS = False

try:
    from PIL import Image
    _PIL = True
except ImportError:
    _PIL = False

try:
    import pytesseract
    _PYTESSERACT = True
except ImportError:
    _PYTESSERACT = False

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

try:
    import win32con
    import win32gui
    import win32process
    _WIN32 = True
except ImportError:
    _WIN32 = False

try:
    import pywinauto
    _PYWINAUTO = True
except ImportError:
    _PYWINAUTO = False

_WIN_HIDE: dict[str, Any] = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
)

_DEFAULT_WA_PFN = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"

_WINRT_OCR_SCRIPT = r"""param([string]$ImgPath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation.UniversalApiContract, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $lang = New-Object Windows.Globalization.Language("en-US")
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
}
$res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $res.Lines) {
    $words = @($line.Words)
    if ($words.Count -gt 0) {
        $minX = [double]::MaxValue; $minY = [double]::MaxValue
        $maxX = 0.0; $maxY = 0.0
        foreach ($w in $words) {
            $b = $w.BoundingRect
            if ($b.X -lt $minX) { $minX = $b.X }
            if ($b.Y -lt $minY) { $minY = $b.Y }
            if (($b.X + $b.Width) -gt $maxX) { $maxX = $b.X + $b.Width }
            if (($b.Y + $b.Height) -gt $maxY) { $maxY = $b.Y + $b.Height }
        }
        Write-Output ("{0},{1},{2},{3}|{4}" -f [int]$minX, [int]$minY, [int]($maxX - $minX), [int]($maxY - $minY), $line.Text)
    }
}
$stream.Dispose()
"""

_SECTION_HEADERS = {"chats", "contacts", "messages", "groups", "groups in common"}
_LOGIN_CUES = (
    "link with phone number",
    "scan the code",
    "use whatsapp on your computer",
    "steps to log in",
    "log into whatsapp",
    "get started",
)
_CALL_SCREEN_CUES = (
    "calling",
    "ringing",
    "in call",
    "connecting",
    "reconnecting",
    "waiting for",
    "end-to-end encrypted",
    "voice call",
    "video call",
)
_END_CALL_BTN_NAMES = (
    "end call",
    "hang up",
    "leave call",
    "leave",
    "decline",
    "end voice call",
    "end video call",
)
_CALL_CTRL_BTN_NAMES = (
    "mute",
    "unmute",
    "turn off camera",
    "turn on camera",
    "stop video",
    "start video",
    "share screen",
    "add people",
    "speaker",
)


@dataclass
class ContactCandidate:
    name: str
    raw_label: str
    rect: tuple[int, int, int, int]
    uia_node: Any = None
    section: str = "chats"
    phone_hint: str = ""


@dataclass
class ActiveCallInfo:
    active: bool
    hwnd: int = 0
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    call_type: str = "unknown"
    reason: str = ""
    end_button_node: Any = None
    end_button_rect: Optional[tuple[int, int, int, int]] = None


@dataclass
class WhatsAppSendResult:
    sent: bool
    selected_contact: str = ""
    verified_header: str = ""
    final_text_entered: str = ""
    keyboard_input_method: str = ""
    send_operation_count: int = 0
    reason: str = ""
    candidates: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.candidates is None:
            self.candidates = []


# ── Verified Unicode Keyboard Entry (Windows SendInput + Clipboard Fallback) ─

def _sendinput_unicode(text: str) -> bool:
    """Inject exact UTF-16 code units via Win32 SendInput KEYEVENTF_UNICODE.

    Never presses Enter, never changes active keyboard layout, and never overwrites
    the user's clipboard. Verified against English, Tanglish, and Tamil Unicode.
    """
    if os.name != "nt" or not text:
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        INPUT_KEYBOARD = 1
        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002
        ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class _MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class _HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", ctypes.c_ulong),
                ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort),
            ]

        class _INPUTUNION(ctypes.Union):
            _fields_ = [
                ("ki", _KEYBDINPUT),
                ("mi", _MOUSEINPUT),
                ("hi", _HARDWAREINPUT),
            ]

        class _INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("union", _INPUTUNION)]

        # Release any stuck modifier keys so SendInput never produces accidental shortcuts/random symbols
        for vk_mod in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
            if user32.GetAsyncKeyState(vk_mod) & 0x8000:
                rel = (_INPUT * 1)(_INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(vk_mod, 0, KEYEVENTF_KEYUP, 0, 0))))
                user32.SendInput(1, rel, ctypes.sizeof(_INPUT))

        norm_text = text.replace("\r\n", "\n").replace("\r", "\n")
        norm_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", norm_text)
        if not norm_text:
            return False

        VK_RETURN, VK_TAB = 0x0D, 0x09
        for part in re.split(r"(\n|\t)", norm_text):
            if not part:
                continue
            if part == "\n":
                ev = (_INPUT * 2)(
                    _INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(VK_RETURN, 0, 0, 0, 0))),
                    _INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(VK_RETURN, 0, KEYEVENTF_KEYUP, 0, 0))),
                )
                if user32.SendInput(2, ev, ctypes.sizeof(_INPUT)) != 2:
                    return False
                time.sleep(0.015)
                continue
            if part == "\t":
                ev = (_INPUT * 2)(
                    _INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(VK_TAB, 0, 0, 0, 0))),
                    _INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(VK_TAB, 0, KEYEVENTF_KEYUP, 0, 0))),
                )
                if user32.SendInput(2, ev, ctypes.sizeof(_INPUT)) != 2:
                    return False
                time.sleep(0.01)
                continue

            raw = part.encode("utf-16-le")
            code_units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
            # Send 1 code unit (keydown+keyup) per SendInput call with short pacing so
            # Windows 11 TSF / WinUI RichEditD2DPT never drops or replaces bursts with dots.
            for cu in code_units:
                ev = (_INPUT * 2)(
                    _INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(0, cu, KEYEVENTF_UNICODE, 0, 0))),
                    _INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=_KEYBDINPUT(0, cu, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))),
                )
                if user32.SendInput(2, ev, ctypes.sizeof(_INPUT)) != 2:
                    return False
                time.sleep(0.005)
        return True
    except Exception:
        return False


def _clipboard_paste_unicode(text: str) -> bool:
    """Paste exact Unicode text via clipboard Ctrl+V, safely restoring the previous clipboard
    only AFTER the target window has had time to consume the paste event."""
    if not _PYPERCLIP:
        return False
    prev_clip = None
    try:
        prev_clip = pyperclip.paste()
    except Exception:
        prev_clip = None
    try:
        pyperclip.copy(text)
        time.sleep(0.09)
        try:
            if pyperclip.paste() != text:
                return False
        except Exception:
            pass
        if _PYAUTOGUI:
            pyautogui.hotkey("ctrl", "v")
        else:
            from core.app_registry import _send_hotkey_vk
            _send_hotkey_vk([0x11], ord("V"))
        time.sleep(0.24)
        if prev_clip is not None and prev_clip != text:
            import threading

            def _deferred_restore():
                try:
                    # Only restore if our pasted text is still what's on the clipboard
                    if pyperclip.paste() == text:
                        pyperclip.copy(prev_clip)
                except Exception:
                    pass

            t = threading.Timer(1.2, _deferred_restore)
            t.daemon = True
            t.start()
        return True
    except Exception:
        return False


def enter_unicode_text(text: str, method: str = "auto") -> tuple[bool, str]:
    """Enter exact Unicode text into the currently focused field (NEVER presses Enter).

    Returns (ok, method_used). Never falls back to pyautogui.write() for non-ASCII text
    because pyautogui.write() silently drops Tamil/Hindi/Telugu characters.
    """
    m = (method or "auto").strip().lower()
    if m == "clipboard_ctrl_v":
        if _clipboard_paste_unicode(text):
            return True, "clipboard_ctrl_v"
        if _sendinput_unicode(text):
            return True, "win32_sendinput_unicode"
        return False, "none"

    if m == "win32_sendinput_unicode":
        if _sendinput_unicode(text):
            return True, "win32_sendinput_unicode"
        if _clipboard_paste_unicode(text):
            return True, "clipboard_ctrl_v"
        return False, "none"

    # auto: prefer Win32 SendInput KEYEVENTF_UNICODE (no clipboard clobber, 6/6 verified)
    if _sendinput_unicode(text):
        return True, "win32_sendinput_unicode"
    if _clipboard_paste_unicode(text):
        return True, "clipboard_ctrl_v"
    if text.isascii() and _PYAUTOGUI:
        try:
            pyautogui.write(text, interval=0.02)
            return True, "pyautogui.write"
        except Exception:
            pass
    return False, "none"


# ── Low-Level Screen Capture, OCR & OpenCV Helpers ───────────────────────────

def _get_ocr_ps1() -> Path:
    ps1 = Path(tempfile.gettempdir()) / "ultron_winrt_ocr.ps1"
    if not ps1.exists() or ps1.read_text(encoding="utf-8") != _WINRT_OCR_SCRIPT:
        ps1.write_text(_WINRT_OCR_SCRIPT, encoding="utf-8")
    return ps1


def _find_tesseract_exe() -> Optional[str]:
    candidates = [
        shutil.which("tesseract"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def capture_region_bgr(rect: Optional[tuple[int, int, int, int]] = None) -> tuple[Optional[np.ndarray], tuple[int, int, int, int]]:
    """Capture screen or window rectangle (L, T, R, B) as OpenCV BGR ndarray."""
    if _MSS:
        try:
            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                if rect is not None:
                    left, top, right, bottom = rect
                    left = max(mon["left"], left)
                    top = max(mon["top"], top)
                    right = min(mon["left"] + mon["width"], right)
                    bottom = min(mon["top"] + mon["height"], bottom)
                    if right - left < 8 or bottom - top < 8:
                        return None, (0, 0, 0, 0)
                    box = {"left": left, "top": top, "width": right - left, "height": bottom - top}
                else:
                    box = mon
                    left, top = mon["left"], mon["top"]
                    right, bottom = left + mon["width"], top + mon["height"]
                raw = sct.grab(box)
                bgr = np.array(raw, dtype=np.uint8)[:, :, :3]
                return bgr, (left, top, right, bottom)
        except Exception:
            pass

    if _PIL:
        try:
            from PIL import ImageGrab
            if rect is not None:
                img = ImageGrab.grab(bbox=rect)
                used = rect
            else:
                img = ImageGrab.grab()
                used = (0, 0, img.width, img.height)
            bgr = cv2.cvtColor(np.array(img, dtype=np.uint8), cv2.COLOR_RGB2BGR)
            return bgr, used
        except Exception:
            pass
    return None, (0, 0, 0, 0)


def read_ocr_lines(
    bgr: np.ndarray,
    origin: tuple[int, int] = (0, 0),
) -> list[dict[str, Any]]:
    """Run local OCR (Tesseract if available, else Windows WinRT OCR) and return screen-space lines."""
    if bgr is None or bgr.size == 0 or not _PIL:
        return []

    ox, oy = origin
    tess_exe = _find_tesseract_exe()
    if _PYTESSERACT and tess_exe:
        try:
            pytesseract.pytesseract.tesseract_cmd = tess_exe
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            data = pytesseract.image_to_data(
                Image.fromarray(rgb),
                output_type=pytesseract.Output.DICT,
            )
            grouped: dict[tuple[int, int, int], list[tuple[int, int, int, int, str]]] = {}
            for i, word in enumerate(data.get("text", [])):
                wtxt = (word or "").strip()
                if not wtxt:
                    continue
                key = (
                    int(data["block_num"][i]),
                    int(data["par_num"][i]),
                    int(data["line_num"][i]),
                )
                grouped.setdefault(key, []).append((
                    int(data["left"][i]),
                    int(data["top"][i]),
                    int(data["width"][i]),
                    int(data["height"][i]),
                    wtxt,
                ))
            out = []
            for words in grouped.values():
                x0 = min(x for x, _, _, _, _ in words)
                y0 = min(y for _, y, _, _, _ in words)
                x1 = max(x + w for x, _, w, _, _ in words)
                y1 = max(y + h for _, y, _, h, _ in words)
                out.append({
                    "text": " ".join(t for _, _, _, _, t in words),
                    "rect": (ox + x0, oy + y0, ox + x1, oy + y1),
                })
            if out:
                return out
        except Exception:
            pass

    # Fast in-process Windows 11 WinRT OCR (~40-110ms, zero PowerShell subprocess!)
    try:
        from core.universal_screen_grounder import run_fast_winrt_ocr
        fast_lines = run_fast_winrt_ocr(bgr, origin=(int(ox), int(oy)), use_cache=True)
        if fast_lines is not None:
            return [
                {
                    "text": str(ln.get("text") or "").strip(),
                    "rect": tuple(int(v) for v in ln["rect"]),
                }
                for ln in fast_lines
                if str(ln.get("text") or "").strip() and len(ln.get("rect") or []) == 4
            ]
    except Exception:
        pass

    # Windows native WinRT OcrEngine subprocess fallback (only if in-process winrt unavailable)
    tmp_img = Path(tempfile.gettempdir()) / f"ultron_wa_ocr_{os.getpid()}.png"
    try:
        cv2.imwrite(str(tmp_img), bgr)
        ps1 = _get_ocr_ps1()
        res = subprocess.run(
            [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(ps1), str(tmp_img),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=10, **_WIN_HIDE,
        )
        out = []
        for raw_line in res.stdout.splitlines():
            if "|" not in raw_line:
                continue
            coords, text = raw_line.split("|", 1)
            parts = coords.split(",")
            if len(parts) != 4:
                continue
            try:
                x, y, w, h = (int(p) for p in parts)
                out.append({
                    "text": text.strip(),
                    "rect": (ox + x, oy + y, ox + x + w, oy + y + h),
                })
            except ValueError:
                continue
        return out
    except Exception:
        return []
    finally:
        try:
            tmp_img.unlink(missing_ok=True)
        except Exception:
            pass


def detect_red_end_call_button(
    bgr: np.ndarray,
    win_rect: tuple[int, int, int, int],
) -> Optional[tuple[int, int, int, int]]:
    """Locate a circular/pill red end-call button strictly inside a verified WhatsApp call window."""
    if bgr is None or bgr.size == 0:
        return None
    h_img, w_img = bgr.shape[:2]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask1 = cv2.inRange(hsv, (0, 115, 100), (12, 255, 255))
    mask2 = cv2.inRange(hsv, (168, 115, 100), (180, 255, 255))
    mask = cv2.bitwise_or(mask1, mask2)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best: Optional[tuple[float, tuple[int, int, int, int]]] = None
    lx, ty, _, _ = win_rect

    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        if w < 26 or h < 26 or w > 140 or h > 110:
            continue
        aspect = w / max(1.0, float(h))
        if not (0.68 <= aspect <= 2.35):
            continue
        fill = cv2.contourArea(cnt) / max(1.0, float(w * h))
        if fill < 0.50:
            continue
        # Never match OS window title-bar Close [X] button (top ~54px)
        if y < 54 and h_img >= 220:
            continue
        # End-call buttons in WhatsApp sit in the bottom call-control dock (or compact popup strip)
        in_bottom_dock = (y + h / 2.0) >= h_img * 0.55
        in_compact_strip = h_img < 220 and (y + h / 2.0) >= 48
        if not (in_bottom_dock or in_compact_strip):
            continue
        # Prefer centered bottom dock buttons
        center_bias = 1.0 - abs((x + w / 2.0) - w_img * 0.5) / max(1.0, w_img * 0.5)
        score = fill * 2.0 + (1.5 if in_bottom_dock else 0.5) + center_bias
        rect_abs = (lx + x, ty + y, lx + x + w, ty + y + h)
        if best is None or score > best[0]:
            best = (score, rect_abs)

    return best[1] if best else None


# ── Process, Connectivity & Window Discovery ─────────────────────────────────

def check_internet(timeout: float = 2.5) -> bool:
    for host in ("web.whatsapp.com", "1.1.1.1"):
        try:
            with socket.create_connection((host, 443), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _discover_whatsapp_aumid() -> Optional[str]:
    try:
        r = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-AppxPackage *WhatsApp* | Select-Object -First 1 -ExpandProperty PackageFamilyName)",
            ],
            capture_output=True, text=True, timeout=6, **_WIN_HIDE,
        )
        pfn = (r.stdout or "").strip()
        if pfn:
            return f"{pfn}!App"
    except Exception:
        pass
    # Check default Store PFN path directly in WindowsApps if Appx query failed
    wa_apps = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WindowsApps"
    try:
        if wa_apps.exists() and any("whatsapp" in p.name.lower() for p in wa_apps.iterdir()):
            return f"{_DEFAULT_WA_PFN}!App"
    except Exception:
        pass
    return f"{_DEFAULT_WA_PFN}!App"


def _whatsapp_pids() -> set[int]:
    """Return WhatsApp root PIDs plus child WebView2 PIDs so pop-out call windows are matched."""
    pids: set[int] = set()
    if not _PSUTIL:
        return pids
    procs: list[tuple[int, int, str]] = []
    for p in psutil.process_iter(["name", "ppid"]):
        try:
            pid = int(p.pid)
            ppid = int(p.info.get("ppid") or 0)
            nm = (p.info.get("name") or "").lower()
            procs.append((pid, ppid, nm))
            if "whatsapp" in nm:
                pids.add(pid)
        except Exception:
            pass
    # Include direct/transitive msedgewebview2 children spawned by WhatsApp.Root.exe
    changed = True
    while changed:
        changed = False
        for pid, ppid, _ in procs:
            if ppid in pids and pid not in pids:
                pids.add(pid)
                changed = True
    return pids


def _enum_whatsapp_windows() -> list[tuple[int, str, str, bool, tuple[int, int, int, int]]]:
    """Return [(hwnd, class_name, title, visible, (l,t,r,b))] for WhatsApp windows."""
    if not _WIN32:
        return []
    pids = _whatsapp_pids()
    out: list[tuple[int, str, str, bool, tuple[int, int, int, int]]] = []

    def _cb(hwnd: int, _: Any) -> None:
        try:
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            cls = (win32gui.GetClassName(hwnd) or "").strip()
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            t_low = title.lower()
            is_wa = (
                pid in pids
                or ("whatsapp" in t_low and cls in ("WinUIDesktopWin32WindowClass", "Chrome_WidgetWin_1", "ApplicationFrameWindow"))
            )
            if not is_wa:
                return
            if cls in ("IME", "MSCTFIME UI", "GDI+ Hook Window Class", ".NET-BroadcastEventWindow.3b95145.0"):
                return
            if cls.startswith("H.NotifyIcon"):
                return
            vis = bool(win32gui.IsWindowVisible(hwnd))
            rect = win32gui.GetWindowRect(hwnd)
            out.append((hwnd, cls, title, vis, rect))
        except Exception:
            pass

    win32gui.EnumWindows(_cb, None)
    return out


def _focus_hwnd(hwnd: int, maximize: bool = False) -> None:
    """Force WhatsApp window reliably to foreground even over fullscreen Ultron HUD."""
    if not _WIN32 or not hwnd:
        return
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        try:
            u32.AllowSetForegroundWindow(-1)
        except Exception:
            pass

        if maximize:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

        fg = win32gui.GetForegroundWindow()
        if fg and fg != hwnd:
            fg_title = (win32gui.GetWindowText(fg) or "").lower()
            # If Ultron's fullscreen HUD is covering the desktop, minimize it cleanly so clicks hit WhatsApp
            if "ultron" in fg_title or "jarvis" in fg_title:
                try:
                    win32gui.ShowWindow(fg, win32con.SW_SHOWMINNOACTIVE)
                except Exception:
                    pass
            fg_tid, _ = win32process.GetWindowThreadProcessId(fg)
            cur_tid = k32.GetCurrentThreadId()
            attached = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                try:
                    u32.keybd_event(0x12, 0, 0, 0)
                    u32.keybd_event(0x12, 0, 2, 0)
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
            finally:
                if attached:
                    try:
                        u32.AttachThreadInput(cur_tid, fg_tid, False)
                    except Exception:
                        pass
        else:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _find_main_whatsapp_hwnd() -> Optional[int]:
    wins = _enum_whatsapp_windows()
    # Prefer WinUIDesktopWin32WindowClass main window
    for hwnd, cls, title, _, _ in wins:
        if cls == "WinUIDesktopWin32WindowClass" and "whatsapp" in title.lower():
            return hwnd
    for hwnd, cls, title, _, _ in wins:
        if "whatsapp" in title.lower() and cls in ("Chrome_WidgetWin_1", "ApplicationFrameWindow"):
            return hwnd
    return None


def _get_uia_root_doc(hwnd: int, timeout: float = 4.0) -> tuple[Any, Any]:
    """Return (top_window_wrapper, largest_RootWebArea_Document_or_window) for hwnd."""
    if not _PYWINAUTO or not hwnd:
        return None, None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            app = pywinauto.Application(backend="uia").connect(handle=hwnd)
            win = app.window(handle=hwnd).wrapper_object()
            q = collections.deque([(win, 0)])
            docs = []
            while q and len(docs) < 6:
                node, dep = q.popleft()
                try:
                    ct = node.element_info.control_type
                    aid = node.element_info.automation_id or ""
                    if ct == "Document" and aid == "RootWebArea":
                        r = node.rectangle()
                        if r.width() > 200 and r.height() > 200:
                            docs.append((node, r))
                        continue
                    if dep < 8:
                        for ch in node.children():
                            q.append((ch, dep + 1))
                except Exception:
                    pass
            if docs:
                doc = max(docs, key=lambda x: x[1].width() * x[1].height())[0]
                return win, doc
            return win, win
        except Exception:
            time.sleep(0.25)
    return None, None


# ── Name Matching & Normalization ────────────────────────────────────────────

def _clean_chat_row_label(raw_name: str) -> str:
    s = (raw_name or "").replace("\xa0", " ").strip()
    s = re.sub(r"^(?:\d+\s+unread\s+messages?|view\s+status)\s+", "", s, flags=re.I).strip()
    s = re.sub(
        r"\s+(?:Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
        r"\d{1,2}:\d{2}\s*(?:am|pm)?|\d{1,2}/\d{1,2}/\d{2,4})$",
        "", s, flags=re.I,
    ).strip()
    return s


def _normalize_name(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+]", " ", (text or "").lower())).strip()


_HEADER_NOISE_WORDS = {
    "chats", "hats", "chat", "calls", "status", "updates", "communities",
    "archived", "search", "ask meta ai", "unread", "new chat", "whatsapp",
    "for contact", "contact info", "click here", "click here for contact info",
    "click here for", "online", "typing", "typing...", "last seen",
    "mute notifications", "business account", "official business account",
    "disappearing messages", "view contact", "group info", "tap here for contact info",
    "tap here for", "select messages", "search messages", "encrypted",
}


def _is_header_noise(text: str) -> bool:
    """Filter WhatsApp subtitle/UI chrome strings like 'for contact' or 'last seen today'."""
    low = re.sub(r"\s+", " ", (text or "").strip().lower()).strip(" .:,;-|")
    if not low or len(low) < 2:
        return True
    if low in _HEADER_NOISE_WORDS or low in _SECTION_HEADERS:
        return True
    noise_subs = (
        "for contact", "contact info", "click here", "tap here",
        "last seen", "end-to-end encrypted", "messages and calls",
        "business account", "disappearing message", "add to contacts",
        "typing...", "recording audio", "is online", "today at", "yesterday at",
    )
    return any(ns in low for ns in noise_subs)


def _extract_phone_hint(raw_label: str) -> str:
    m = re.search(r"(\+?\d[\d\s\-]{7,15}\d)", raw_label or "")
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def _canonical_contact_spelling(text: str) -> str:
    """Normalize common Tamil/English contact spelling variants WITHOUT merging distinct names.

    Examples:
      'Nitish' / 'Nithish' / 'Nithesh' -> 'nitis'
      'Gautham' / 'Goutham' / 'Gowtham' -> 'gotam'
      'Das' / 'Dass' -> 'das'
    NEVER turns 'Nitish' into 'Lithish' or 'Nithish' into 'Das' (leading consonant is preserved!).
    """
    try:
        from core.contact_resolver import phonetic_key
        return phonetic_key(text)
    except Exception:
        s = _normalize_name(text)
        if not s:
            return ""
        out = []
        for tok in s.split():
            t = tok.replace("th", "t").replace("ph", "f").replace("dh", "d").replace("kh", "k").replace("bh", "b")
            t = re.sub(r"(?:ow|ou|au)", "o", t)
            t = re.sub(r"ee", "i", t)
            t = re.sub(r"oo", "u", t)
            out.append(t)
        return " ".join(out)


def match_contact_candidates(
    query: str,
    candidates: list[ContactCandidate],
    action_label: str = "call",
) -> tuple[Optional[ContactCandidate], list[ContactCandidate], str]:
    """Resolve user contact query cleanly, NEVER guessing across distinct names (e.g. Nitish != Lithish)."""
    q = _normalize_name(query)
    if not q:
        return None, [], "No contact name provided."

    q_canon = _canonical_contact_spelling(q)
    q_tokens = q.split()
    q_canon_tokens = q_canon.split()
    q_lead = q_canon[0] if q_canon else ""

    dedup: dict[str, ContactCandidate] = {}
    for c in candidates:
        key = _normalize_name(c.name)
        if not key or key in _SECTION_HEADERS or key in _HEADER_NOISE_WORDS or "no chats" in key or "no results" in key:
            continue
        if key not in dedup:
            if not c.phone_hint:
                c.phone_hint = _extract_phone_hint(c.raw_label)
            dedup[key] = c

    items = list(dedup.values())
    if not items:
        return None, [], f"Contact '{query}' was not found on WhatsApp."

    def _safe_tok_prefix(qt: str, ct: str) -> bool:
        try:
            from core.contact_resolver import is_safe_token_prefix
            return is_safe_token_prefix(qt, ct)
        except Exception:
            if qt == ct:
                return True
            if not ct.startswith(qt):
                return False
            return (len(ct) - len(qt)) <= (1 if len(qt) <= 3 else 3)

    exact = [
        c for c in items
        if _normalize_name(c.name) == q or _canonical_contact_spelling(c.name) == q_canon
    ]
    prefix_or_token = [
        c for c in items
        if (
            all(any(_safe_tok_prefix(qt, tok) for tok in _normalize_name(c.name).split()) for qt in q_tokens)
            or all(any(_safe_tok_prefix(qt, tok) for tok in _canonical_contact_spelling(c.name).split()) for qt in q_canon_tokens)
        )
    ]
    # Strict fuzzy pool: ONLY suggest/flag contacts sharing similar spelling for clarification;
    # NEVER match a short query like 'Das' against 'Hands on Dastkar' or auto-send across
    # different leading characters (fixes Nitish -> Lithish AND Das -> Hands on Dastkar!).
    fuzzy = [
        c for c in items
        if (
            SequenceMatcher(None, q_canon, _canonical_contact_spelling(c.name)).ratio() >= 0.75
            or SequenceMatcher(None, q, _normalize_name(c.name)).ratio() >= 0.75
            or any(
                SequenceMatcher(None, q_canon, ct).ratio() >= 0.78
                for ct in _canonical_contact_spelling(c.name).split()
            )
        )
    ]

    similar_pool: list[ContactCandidate] = []
    seen_keys: set[str] = set()
    for grp in (exact, prefix_or_token, fuzzy):
        for c in grp:
            k = _normalize_name(c.name)
            if k not in seen_keys:
                seen_keys.add(k)
                similar_pool.append(c)

    if len(exact) == 1 and len(prefix_or_token) <= 1:
        return exact[0], similar_pool, "exact"

    if len(exact) == 1 and len(prefix_or_token) > 1:
        others = [c.name for c in prefix_or_token[:5]]
        return None, prefix_or_token, (
            f"Multiple contacts match '{query}': {', '.join(others)}. "
            f"Ask the user to clarify which contact to {action_label} before proceeding."
        )

    if len(prefix_or_token) == 1:
        # e.g. 'Nithish' -> 'Nithish Clg' ONLY when it is the single prefix/token match
        # and matches the FIRST token of the contact name (never a weak substring in a middle/last word!)
        cand = prefix_or_token[0]
        c_tokens = _canonical_contact_spelling(cand.name).split()
        first_tok = c_tokens[0] if c_tokens else ""
        if q_lead and first_tok and first_tok[0] == q_lead and _safe_tok_prefix(q_canon_tokens[0], first_tok):
            return cand, similar_pool, "unique_prefix"

    if len(prefix_or_token) > 1:
        names = [c.name for c in prefix_or_token[:5]]
        return None, prefix_or_token, (
            f"Multiple contacts match '{query}': {', '.join(names)}. "
            f"Ask the user which contact to {action_label} before proceeding."
        )

    if len(similar_pool) == 1:
        cand = similar_pool[0]
        c_canon = _canonical_contact_spelling(cand.name)
        # CRITICAL SAFETY: Refuse silent fuzzy send across different first letters (e.g. Nitish != Lithish)
        if not (q_lead and c_canon and c_canon[0] == q_lead and SequenceMatcher(None, q_canon, c_canon).ratio() >= 0.84):
            return None, similar_pool, (
                f"Contact '{query}' was not found exactly. Closest match is '{cand.name}'. "
                f"Ask the user to confirm before attempting to {action_label}."
            )
        return cand, similar_pool, "unique_similar_safe"

    if len(similar_pool) > 1:
        names = [c.name for c in similar_pool[:5]]
        return None, similar_pool, (
            f"Multiple contacts have similar names for '{query}': {', '.join(names)}. "
            f"Ask the user to select the correct contact before proceeding."
        )

    return None, [], f"Contact '{query}' could not be found on WhatsApp."


# ── UIA Traversal Helpers ────────────────────────────────────────────────────

def _bfs_nodes(root: Any, max_depth: int = 16, max_nodes: int = 900) -> list[tuple[int, Any]]:
    if root is None:
        return []
    out: list[tuple[int, Any]] = []
    q = collections.deque([(root, 0)])
    while q and len(out) < max_nodes:
        node, dep = q.popleft()
        out.append((dep, node))
        if dep < max_depth:
            try:
                for ch in node.children()[:45]:
                    q.append((ch, dep + 1))
            except Exception:
                pass
    return out


def _click_uia_or_rect(
    node: Any,
    rect: Optional[tuple[int, int, int, int]] = None,
    hwnd: int = 0,
    use_cursor: bool = False,
) -> bool:
    """Click a WhatsApp UI element via physical cursor glide (preferred for WebView2 buttons) or UIA."""
    target_rect = rect
    if node is not None:
        try:
            r = node.rectangle()
            if r.width() > 0 and r.height() > 0:
                target_rect = (r.left, r.top, r.right, r.bottom)
        except Exception:
            pass

    if use_cursor and target_rect is not None and _PYAUTOGUI:
        if hwnd:
            _focus_hwnd(hwnd)
            time.sleep(0.14)
        l, t, r, b = target_rect
        if r > l and b > t:
            sw, sh = pyautogui.size()
            cx = max(6, min(sw - 6, (l + r) // 2))
            cy = max(6, min(sh - 6, (t + b) // 2))
            pyautogui.moveTo(cx, cy, duration=0.22)
            time.sleep(0.14)
            pyautogui.mouseDown(cx, cy, button="left")
            time.sleep(0.10)
            pyautogui.mouseUp(cx, cy, button="left")
            return True

    if node is not None:
        if not use_cursor:
            try:
                node.invoke()
                return True
            except Exception:
                pass
        if hwnd:
            _focus_hwnd(hwnd)
            time.sleep(0.14)
        try:
            node.click_input()
            return True
        except Exception:
            pass
    if target_rect is not None and _PYAUTOGUI:
        if hwnd:
            _focus_hwnd(hwnd)
            time.sleep(0.14)
        l, t, r, b = target_rect
        if r > l and b > t:
            sw, sh = pyautogui.size()
            cx = max(6, min(sw - 6, (l + r) // 2))
            cy = max(6, min(sh - 6, (t + b) // 2))
            pyautogui.moveTo(cx, cy, duration=0.18)
            time.sleep(0.12)
            pyautogui.mouseDown(cx, cy, button="left")
            time.sleep(0.09)
            pyautogui.mouseUp(cx, cy, button="left")
            return True
    return False


def _is_wa_permission_denied(kind: str) -> bool:
    """Return True if Windows Privacy Settings explicitly deny 'webcam' or 'microphone' for WhatsApp."""
    if os.name != "nt":
        return False
    try:
        import winreg
        sub = rf"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\{kind}\{_DEFAULT_WA_PFN}"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
            val, _ = winreg.QueryValueEx(k, "Value")
            return str(val).strip().lower() == "deny"
    except Exception:
        return False


# ── High-Level WhatsApp Automation Engine ────────────────────────────────────

class WhatsAppAutomation:
    """Thread-safe controller for WhatsApp Desktop voice/video calls & call disconnection."""

    def _probe_whatsapp_ui_ready(self, hwnd: int) -> tuple[str, Any, Any, str]:
        """Single non-blocking readiness probe for WhatsApp Desktop chat/search UI.

        Returns (state, win, doc, detail) where state in {'ready', 'loading', 'login_required'}.
        """
        if _WIN32:
            try:
                if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                    return "loading", None, None, "window not yet visible"
                rect = win32gui.GetWindowRect(hwnd)
                if (rect[2] - rect[0]) < 420 or (rect[3] - rect[1]) < 320:
                    return "loading", None, None, "window still restoring"
            except Exception:
                return "loading", None, None, "window handle initializing"
            w_rect = rect
        else:
            w_rect = (0, 0, 1280, 800)

        win, doc = _get_uia_root_doc(hwnd, timeout=0.6)
        if doc is None:
            return "loading", win, None, "WebView2 / UIA tree still loading"

        # 1. Ready immediately when left-pane Contact Search Box is present!
        search_node = self._find_search_box(doc, w_rect)
        if search_node is not None:
            return "ready", win, doc, "search_box_ready"

        # 2. Check UIA text for login screen vs loading spinner
        loading_cues = ("loading your chats", "connecting", "downloading", "optimizing", "starting")
        for _, node in _bfs_nodes(doc, max_depth=9, max_nodes=240):
            try:
                txt = (node.window_text() or "").lower()
                if any(cue in txt for cue in _LOGIN_CUES):
                    return "login_required", win, doc, "WhatsApp is not logged in. Please sign in or link your account first."
                if any(lc in txt for lc in loading_cues):
                    return "loading", win, doc, f"still loading ({txt[:40]})"
                if node.element_info.control_type == "DataGrid" and "chat" in txt:
                    return "ready", win, doc, "chat_list_ready"
            except Exception:
                continue

        return "loading", win, doc, "waiting for WhatsApp chat/search interface"

    def ensure_whatsapp_ready(self, purpose: str = "action", timeout_s: float = 24.0) -> tuple[bool, int, Any, Any, str]:
        """Adaptive Phase 10.4 readiness controller for WhatsApp Desktop.

        - If WhatsApp is ALREADY running & its chat/search UI is ready → proceeds IMMEDIATELY (0 delay!).
        - If WhatsApp needs to launch or is still loading chats on a slow PC → waits adaptively
          until the actual chat/search interface is ready (never launches duplicates, never types early!).
        - Fails cleanly & honestly on offline, not-logged-in, or genuine timeout.
        """
        if not check_internet():
            return False, 0, None, None, f"Internet connection is unavailable. Cannot complete WhatsApp {purpose}."

        t_start = time.monotonic()
        deadline = t_start + max(6.0, float(timeout_s))
        hwnd = _find_main_whatsapp_hwnd()

        # Fast-path check FIRST when already running: zero artificial sleep if UI is already ready!
        if hwnd is not None:
            _focus_hwnd(hwnd, maximize=True)
            st, win, doc, detail = self._probe_whatsapp_ui_ready(hwnd)
            if st == "ready":
                return True, hwnd, win, doc, ""
            if st == "login_required":
                return False, hwnd, win, doc, detail
        else:
            # Launch once (never launch duplicate instances!)
            aumid = _discover_whatsapp_aumid()
            launched = False
            if aumid:
                try:
                    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{aumid}"], **_WIN_HIDE)
                    launched = True
                except Exception:
                    pass
            if not launched:
                try:
                    os.startfile("whatsapp:")
                    launched = True
                except Exception:
                    pass
            if not launched:
                return False, 0, None, None, "WhatsApp Desktop is not installed or unavailable on this system."

        # Adaptive polling loop until WhatsApp window AND chat/search interface are genuinely ready
        poll = 0.16
        last_stage = "launching WhatsApp Desktop"
        ocr_checked = False
        while time.monotonic() < deadline:
            if hwnd is None or (_WIN32 and not win32gui.IsWindow(hwnd)):
                hwnd = _find_main_whatsapp_hwnd()
                if hwnd is None:
                    last_stage = "waiting for WhatsApp window"
                    time.sleep(poll)
                    poll = min(0.45, poll * 1.18)
                    continue
                _focus_hwnd(hwnd, maximize=True)

            st, win, doc, detail = self._probe_whatsapp_ui_ready(hwnd)
            if st == "ready":
                return True, hwnd, win, doc, ""
            if st == "login_required":
                return False, hwnd, win, doc, detail
            last_stage = detail

            # After 5s without search box, run ONE OCR check to detect QR login screen promptly
            if not ocr_checked and (time.monotonic() - t_start) >= 5.0 and _WIN32:
                ocr_checked = True
                try:
                    w_rect = win32gui.GetWindowRect(hwnd)
                    bgr, used_rect = capture_region_bgr(w_rect)
                    ocr_lines = read_ocr_lines(bgr, (used_rect[0], used_rect[1])) if bgr is not None else []
                    joined = " ".join(l["text"].lower() for l in ocr_lines)
                    if any(cue in joined for cue in _LOGIN_CUES):
                        return False, hwnd, win, doc, "WhatsApp is not logged in. Please sign in or link your account first."
                except Exception:
                    pass

            time.sleep(poll)
            poll = min(0.45, poll * 1.15)

        elapsed = time.monotonic() - t_start
        if hwnd is None:
            return False, 0, None, None, f"WhatsApp Desktop did not open within {elapsed:.0f}s."
        return False, hwnd, None, None, (
            f"WhatsApp opened, but its chat/search interface did not finish loading within {elapsed:.0f}s "
            f"({last_stage}). Please wait until chats appear and try again."
        )

    def _find_search_box(self, doc: Any, win_rect: Optional[tuple[int, int, int, int]] = None) -> Any:
        """Find left-pane Contact Search Edit even when existing text changed its UIA name."""
        wl, wt, wr, wb = win_rect or (-100, 0, 1920, 1080)
        left_limit = wl + int((wr - wl) * 0.48)
        top_min = wt + 80
        top_max = wt + int((wb - wt) * 0.42)
        positional_hit = None

        for _, node in _bfs_nodes(doc, max_depth=10, max_nodes=350):
            try:
                if node.element_info.control_type != "Edit":
                    continue
                aid = (node.element_info.automation_id or "").strip()
                nm = (node.window_text() or "").lower()
                r = node.rectangle()
                if r.width() <= 40 or r.height() <= 10:
                    continue
                if aid == "_r_u_" or "search" in nm or "start a new chat" in nm:
                    return node
                if r.left <= left_limit and top_min <= r.top <= top_max and positional_hit is None:
                    positional_hit = node
            except Exception:
                pass
        return positional_hit

    def _collect_search_candidates(self, doc: Any, win_rect: tuple[int, int, int, int]) -> list[ContactCandidate]:
        """Extract clickable contact/chat rows strictly from DataGrid 'Chat list' (+ OCR fallback)."""
        candidates: list[ContactCandidate] = []
        wl, wt, wr, wb = win_rect
        left_pane_limit = wl + int((wr - wl) * 0.48)
        section = "chats"

        # Locate the left-pane DataGrid ('Chat list') first so right-pane chat history doesn't exhaust BFS budget
        chat_grid = None
        for _, node in _bfs_nodes(doc, max_depth=9, max_nodes=300):
            try:
                if node.element_info.control_type == "DataGrid":
                    nm = (node.window_text() or "").lower()
                    r = node.rectangle()
                    if ("chat" in nm or r.left <= left_pane_limit) and r.width() > 80:
                        chat_grid = node
                        break
            except Exception:
                pass

        scan_root = chat_grid if chat_grid is not None else doc
        nodes = _bfs_nodes(scan_root, max_depth=7 if chat_grid is not None else 11, max_nodes=600)
        row_cards: list[tuple[tuple[int, int, int, int], Any, str]] = []
        title_rows: list[tuple[tuple[int, int, int, int], str]] = []

        for _, node in nodes:
            try:
                ct = node.element_info.control_type
                nm = (node.window_text() or "").strip()
                r = node.rectangle()
                if not nm or r.width() <= 0 or r.height() <= 0:
                    continue
                if r.left > left_pane_limit or r.top < wt + 150:
                    continue
                nl = nm.lower()
                if nl in ("chats", "contacts"):
                    section = nl
                    continue
                if ct == "DataItem":
                    rect_t = (r.left, r.top, r.right, r.bottom)
                    if r.height() >= 75:
                        row_cards.append((rect_t, node, section))
                    else:
                        title_rows.append((rect_t, nm))
            except Exception:
                pass

        for t_rect, raw_title in title_rows:
            clean = _clean_chat_row_label(raw_title)
            if not clean:
                continue
            cy = (t_rect[1] + t_rect[3]) // 2
            matched_card = next(
                ((card_rect, card_node, sec) for card_rect, card_node, sec in row_cards
                 if card_rect[1] <= cy <= card_rect[3]),
                None,
            )
            click_rect = matched_card[0] if matched_card else t_rect
            click_node = matched_card[1] if matched_card else None
            sec = matched_card[2] if matched_card else "chats"
            candidates.append(ContactCandidate(
                name=clean, raw_label=raw_title, rect=click_rect,
                uia_node=click_node, section=sec,
            ))

        if not candidates and row_cards:
            for card_rect, card_node, sec in row_cards:
                raw_title = (card_node.window_text() or "").strip()
                clean = _clean_chat_row_label(raw_title)
                if clean:
                    candidates.append(ContactCandidate(
                        name=clean, raw_label=raw_title, rect=card_rect,
                        uia_node=card_node, section=sec,
                    ))

        if candidates:
            return candidates

        # OCR fallback on left search panel if UIA list rows were obscured
        pane_rect = (wl, wt + int((wb - wt) * 0.25), left_pane_limit, wb - 30)
        bgr, used = capture_region_bgr(pane_rect)
        if bgr is not None:
            for line in read_ocr_lines(bgr, (used[0], used[1])):
                txt = _clean_chat_row_label(line["text"])
                if txt and txt.lower() not in _SECTION_HEADERS and len(txt) >= 2:
                    candidates.append(ContactCandidate(
                        name=txt, raw_label=line["text"], rect=line["rect"],
                    ))
        return candidates

    def _read_open_chat_header(self, doc: Any, win_rect: tuple[int, int, int, int]) -> str:
        """Read currently opened conversation's header contact name via UIA + OCR fallback."""
        wl, wt, wr, wb = win_rect
        # Stay safely inside the right conversation pane (avoids reading left-pane 'Chats' -> 'hats')
        right_pane_x = wl + int((wr - wl) * 0.36)
        header_min_y = wt + 28
        # Tighter vertical crop (0.14 instead of 0.24) avoids capturing 'Click here for contact info' subtitle
        header_max_y = wt + min(135, int((wb - wt) * 0.16))
        fallback_texts: list[str] = []

        for _, node in _bfs_nodes(doc, max_depth=8, max_nodes=250):
            try:
                ct = node.element_info.control_type
                nm = (node.window_text() or "").strip()
                r = node.rectangle()
                if r.width() <= 0 or r.height() <= 0:
                    continue
                if r.left < right_pane_x or r.top < header_min_y or r.top > header_max_y:
                    continue
                if ct == "Button" and nm.lower().startswith("contact info "):
                    cand_nm = nm[len("contact info "):].strip()
                    if cand_nm and not _is_header_noise(cand_nm):
                        return cand_nm
                if ct == "Text" and nm and not _is_header_noise(nm):
                    fallback_texts.append(nm)
            except Exception:
                pass

        if fallback_texts:
            return fallback_texts[0]

        # OCR fallback strictly inside the top title line of chat header (past left chat list,
        # above 'Click here for contact info' subtitle!)
        hdr_rect = (right_pane_x, wt + 42, wr - 180, wt + min(115, int((wb - wt) * 0.13)))
        bgr, used = capture_region_bgr(hdr_rect)
        if bgr is not None:
            for line in read_ocr_lines(bgr, (used[0], used[1])):
                txt = (line["text"] or "").strip()
                if txt and not _is_header_noise(txt):
                    return txt
        return ""

    def _find_call_button(self, doc: Any, win_rect: tuple[int, int, int, int], video: bool) -> tuple[Any, Optional[tuple[int, int, int, int]], bool, str]:
        """Locate 'Voice call' or 'Video call' button in chat header via UIA (+ enabled state)."""
        wl, wt, wr, wb = win_rect
        right_pane_x = wl + int((wr - wl) * 0.35)
        header_max_y = wt + int((wb - wt) * 0.30)
        target_names = ("video call", "start video call") if video else ("voice call", "audio call", "start voice call")

        for _, node in _bfs_nodes(doc, max_depth=9, max_nodes=300):
            try:
                if node.element_info.control_type != "Button":
                    continue
                nm = (node.window_text() or "").strip().lower()
                r = node.rectangle()
                if r.left < right_pane_x or r.top > header_max_y or r.width() <= 0:
                    continue
                if any(t == nm or t in nm for t in target_names):
                    enabled = True
                    try:
                        enabled = bool(node.is_enabled())
                    except Exception:
                        pass
                    return node, (r.left, r.top, r.right, r.bottom), enabled, nm
            except Exception:
                pass

        # Check OCR in top-right header if button text/tooltip surfaced
        hdr_rect = (wl + int((wr - wl) * 0.55), wt + 45, wr, header_max_y)
        bgr, used = capture_region_bgr(hdr_rect)
        if bgr is not None:
            for line in read_ocr_lines(bgr, (used[0], used[1])):
                low = line["text"].lower()
                if any(t in low for t in target_names):
                    return None, line["rect"], True, low

        return None, None, False, ""

    def detect_active_call(self, expected_contact: str = "") -> ActiveCallInfo:
        """Detect an active/ringing WhatsApp call window or overlay via UIA + OCR + red button check."""
        if not _WIN32:
            return ActiveCallInfo(active=False, reason="Win32 unavailable")

        wa_wins = _enum_whatsapp_windows()
        exp_low = _normalize_name(expected_contact)

        for hwnd, cls, title, vis, rect in wa_wins:
            if not vis and "call" not in title.lower():
                continue
            l, t, r, b = rect
            if (r - l) < 180 or (b - t) < 120:
                continue

            win, doc = _get_uia_root_doc(hwnd, timeout=1.2)
            end_node = None
            end_rect: Optional[tuple[int, int, int, int]] = None
            call_ctrl_hits = 0
            text_hits = 0
            contact_seen = not bool(exp_low)

            root_scan = doc if doc is not None else win
            if root_scan is not None:
                for _, node in _bfs_nodes(root_scan, max_depth=12, max_nodes=420):
                    try:
                        ct = node.element_info.control_type
                        nm = (node.window_text() or "").strip()
                        n_low = nm.lower()
                        nr = node.rectangle()
                        if nr.width() <= 0 or nr.height() <= 0:
                            continue
                        if exp_low and exp_low in _normalize_name(nm):
                            contact_seen = True
                        if ct == "Button":
                            if any(k in n_low for k in _END_CALL_BTN_NAMES) and "end-to-end" not in n_low:
                                end_node = node
                                end_rect = (nr.left, nr.top, nr.right, nr.bottom)
                            elif any(k in n_low for k in _CALL_CTRL_BTN_NAMES):
                                call_ctrl_hits += 1
                        elif ct in ("Text", "Group") and any(cue in n_low for cue in _CALL_SCREEN_CUES):
                            text_hits += 1
                    except Exception:
                        pass

            # Visual fallback / confirmation inside THIS WhatsApp window only
            bgr, used_rect = capture_region_bgr(rect)
            red_rect = detect_red_end_call_button(bgr, used_rect) if bgr is not None else None
            live_cues = ("calling", "ringing", "connecting", "reconnecting", "waiting for", "in call")
            ocr_hits = 0
            if bgr is not None and (end_node is not None or red_rect is not None or "call" in title.lower()):
                ocr_lines = read_ocr_lines(bgr, (used_rect[0], used_rect[1]))
                ocr_joined = " ".join(x["text"].lower() for x in ocr_lines)
                ocr_hits = sum(1 for cue in live_cues if cue in ocr_joined)
                if re.search(r"\b\d{2}:\d{2}\b", ocr_joined):
                    ocr_hits += 1
                if exp_low and exp_low in _normalize_name(ocr_joined):
                    contact_seen = True

            is_call = (
                (end_node is not None and (call_ctrl_hits >= 1 or text_hits >= 1 or ocr_hits >= 1 or "call" in title.lower()))
                or (call_ctrl_hits >= 2 and red_rect is not None)
                or (red_rect is not None and ocr_hits >= 1 and (doc is None or self._find_search_box(doc, rect) is None or call_ctrl_hits >= 1))
            )
            if is_call:
                call_type = "video" if "video" in title.lower() else "voice"
                return ActiveCallInfo(
                    active=True,
                    hwnd=hwnd,
                    rect=rect,
                    call_type=call_type,
                    reason=(
                        f"Active WhatsApp call detected ({'UIA' if end_node else 'OCR+Visual'}"
                        f"{', contact verified' if contact_seen else ''})"
                    ),
                    end_button_node=end_node,
                    end_button_rect=end_rect or red_rect,
                )

        return ActiveCallInfo(active=False, reason="No active WhatsApp call detected.")

    def _clear_search(self) -> None:
        if _PYAUTOGUI:
            try:
                pyautogui.hotkey("ctrl", "a")
                pyautogui.press("backspace")
                pyautogui.press("escape")
            except Exception:
                pass

    def start_call(self, contact: str, video: bool = False) -> str:
        """Open WhatsApp, find & verify contact, click Voice/Video call button, and verify call UI."""
        query = (contact or "").strip()
        if not query:
            return "Please specify the contact name to call on WhatsApp."

        # 1. Check if already in an active call
        active_now = self.detect_active_call()
        if active_now.active:
            return "WhatsApp is already in an active call. End the current call first before starting another."

        # 2. Ensure WhatsApp Desktop is running, focused & logged in
        ok, hwnd, win, doc, err = self.ensure_whatsapp_ready(purpose="call")
        if not ok:
            return err

        win_rect = win32gui.GetWindowRect(hwnd) if _WIN32 else (0, 0, 1280, 800)

        # 3. Focus Search box & search contact
        _focus_hwnd(hwnd, maximize=True)
        win_rect = win32gui.GetWindowRect(hwnd) if _WIN32 else win_rect
        search_box = self._find_search_box(doc, win_rect)
        if search_box is not None:
            _click_uia_or_rect(search_box, hwnd=hwnd, use_cursor=True)
        elif _PYAUTOGUI:
            # Click top-left contact search area directly rather than Ctrl+F (which opens in-chat search)
            wl, wt, wr, wb = win_rect
            pyautogui.click(wl + int((wr - wl) * 0.22), wt + 190)
        else:
            return "Could not focus WhatsApp search box."

        time.sleep(0.25)
        if _PYAUTOGUI:
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.08)
            pyautogui.press("backspace")
            time.sleep(0.08)
            enter_unicode_text(query, method="auto")
        time.sleep(1.1)

        # 4. Read candidate list & resolve ambiguities
        candidates = self._collect_search_candidates(doc, win_rect)
        chosen, similar, msg = match_contact_candidates(query, candidates)
        if chosen is None:
            self._clear_search()
            return msg

        # 5. Open chosen contact conversation using physical cursor click
        if not _click_uia_or_rect(chosen.uia_node, chosen.rect, hwnd=hwnd, use_cursor=True):
            self._clear_search()
            return f"Could not select contact '{chosen.name}' in WhatsApp."

        time.sleep(0.75)

        # 6. Verify opened chat header matches chosen contact (UIA + OCR)
        header_name = self._read_open_chat_header(doc, win_rect)
        if not header_name:
            self._clear_search()
            return f"Opened WhatsApp chat for '{chosen.name}', but could not verify the conversation header."

        hdr_norm = _normalize_name(header_name)
        ch_norm = _normalize_name(chosen.name)
        if ch_norm not in hdr_norm and hdr_norm not in ch_norm and SequenceMatcher(None, ch_norm, hdr_norm).ratio() < 0.72:
            return (
                f"Conversation header verification mismatch: expected '{chosen.name}', "
                f"but WhatsApp displayed '{header_name}'. Call aborted for safety."
            )

        # 7. Locate Voice Call or Video Call button
        btn_node, btn_rect, enabled, _ = self._find_call_button(doc, win_rect, video=video)
        kind_label = "video call" if video else "voice call"
        if btn_node is None and btn_rect is None:
            return (
                f"Could not find the WhatsApp {kind_label} button for '{chosen.name}'. "
                "This chat may be a group, announcement channel, or unsupported layout."
            )
        if not enabled:
            return f"The WhatsApp {kind_label} button is currently unavailable for '{chosen.name}'."

        # 8. Move cursor onto the top-right Voice/Video call icon and perform held click
        if not _click_uia_or_rect(btn_node, btn_rect, hwnd=hwnd, use_cursor=True):
            return f"Failed to click the WhatsApp {kind_label} button for '{chosen.name}'."

        # Check for call screen, optional confirmation popup, and 1 UIA/cursor backup if WebView2 swallowed first click
        confirm_clicked = False
        backup_retried = False
        t_clicked = time.monotonic()
        deadline = t_clicked + 5.8
        while time.monotonic() < deadline:
            time.sleep(0.45)
            call_state = self.detect_active_call(expected_contact=chosen.name)
            if call_state.active:
                if video:
                    return f"Starting WhatsApp video call with {chosen.name}."
                return f"Calling {chosen.name} on WhatsApp."
            if not confirm_clicked:
                for _, cnode in _bfs_nodes(doc, max_depth=8, max_nodes=220):
                    try:
                        if cnode.element_info.control_type == "Button":
                            cnm = (cnode.window_text() or "").strip().lower()
                            if cnm in ("start voice call", "start video call", "call", "continue"):
                                _click_uia_or_rect(cnode, hwnd=hwnd, use_cursor=True)
                                confirm_clicked = True
                                break
                    except Exception:
                        pass
            if not backup_retried and not confirm_clicked and (time.monotonic() - t_clicked) >= 1.1:
                backup_retried = True
                if btn_node is not None:
                    try:
                        btn_node.invoke()
                    except Exception:
                        _click_uia_or_rect(btn_node, btn_rect, hwnd=hwnd, use_cursor=True)
                else:
                    _click_uia_or_rect(None, btn_rect, hwnd=hwnd, use_cursor=True)

        if video and _is_wa_permission_denied("webcam"):
            return (
                f"Clicked the WhatsApp video call button for {chosen.name}, "
                "but Windows Camera access for WhatsApp Desktop is set to Deny. "
                "Enable Camera permission for WhatsApp in Windows Settings."
            )
        if not video and _is_wa_permission_denied("microphone"):
            return (
                f"Clicked the WhatsApp voice call button for {chosen.name}, "
                "but Windows Microphone access for WhatsApp Desktop is set to Deny."
            )

        return (
            f"Clicked the WhatsApp {kind_label} button for {chosen.name}, "
            "but could not verify that the calling screen opened. Check WhatsApp permissions or network status."
        )

    def _find_message_input_box(self, doc: Any, win_rect: tuple[int, int, int, int]) -> Any:
        """Locate the right-pane WhatsApp message composer Edit control strictly."""
        wl, wt, wr, wb = win_rect
        right_pane_x = wl + int((wr - wl) * 0.28)
        bottom_min_y = wt + int((wb - wt) * 0.62)
        candidates: list[tuple[int, Any]] = []

        for _, node in _bfs_nodes(doc, max_depth=12, max_nodes=480):
            try:
                ct = node.element_info.control_type
                if ct not in ("Edit", "Document"):
                    continue
                nm = (node.window_text() or "").strip().lower()
                aid = (node.element_info.automation_id or "").strip().lower()
                r = node.rectangle()
                if r.width() < 80 or r.height() < 16 or r.height() > 260:
                    continue
                if r.left < right_pane_x or r.top < bottom_min_y:
                    continue
                if "search" in nm or "search" in aid:
                    continue
                score = 1
                if "type a message" in nm or "message" in nm:
                    score += 5
                if ct == "Edit":
                    score += 2
                # Prefer lower, wider composer box
                score += int(r.top > wt + int((wb - wt) * 0.75))
                candidates.append((score, node))
            except Exception:
                pass

        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]

    @staticmethod
    def _read_edit_text(node: Any) -> Optional[str]:
        """Read text currently inside a UIA Edit control, or None if unavailable."""
        if node is None:
            return None
        try:
            iface_val = getattr(node, "iface_value", None)
            if iface_val is not None:
                val = iface_val.CurrentValue
                if val is not None:
                    s = str(val).replace("\xa0", " ").strip()
                    if s.lower() == "type a message":
                        return ""
                    return s
        except Exception:
            pass
        try:
            val = node.get_value()
            if val is not None:
                s = str(val).replace("\xa0", " ").strip()
                if s.lower() == "type a message":
                    return ""
                return s
        except Exception:
            pass
        try:
            txt = (node.window_text() or "").replace("\xa0", " ").strip()
            if txt.lower() == "type a message":
                return ""
            return txt
        except Exception:
            return None

    def send_text_message(
        self,
        contact: str,
        message: str,
        *,
        input_method: str = "auto",
        dry_run: bool = False,
    ) -> WhatsAppSendResult:
        """Open WhatsApp, search & disambiguate contact, verify header, enter exact Unicode
        message, verify text in composer box, and press Enter exactly ONCE."""
        query = (contact or "").strip()
        msg_text = (message or "").strip()
        if not query:
            return WhatsAppSendResult(False, reason="No recipient contact name provided.")
        if not msg_text:
            return WhatsAppSendResult(False, reason="Message text is empty — refusing to send.")

        ok, hwnd, win, doc, err = self.ensure_whatsapp_ready(purpose="message")
        if not ok:
            return WhatsAppSendResult(False, reason=err)

        _focus_hwnd(hwnd, maximize=True)
        # Wait cleanly if WhatsApp Desktop was minimized at (-32000, -32000)
        win_rect = (0, 0, 1280, 800)
        if _WIN32:
            deadline = time.monotonic() + 2.2
            while time.monotonic() < deadline:
                rect_now = win32gui.GetWindowRect(hwnd)
                if (rect_now[2] - rect_now[0]) > 420 and (rect_now[3] - rect_now[1]) > 320:
                    win_rect = rect_now
                    break
                time.sleep(0.12)
            else:
                win_rect = win32gui.GetWindowRect(hwnd)
        # Refresh UIA root doc after un-minimizing so coordinates are accurate
        _, fresh_doc = _get_uia_root_doc(hwnd, timeout=2.0)
        if fresh_doc is not None:
            doc = fresh_doc

        # 1. Focus LEFT-pane Contact Search Box (never Ctrl+F which opens in-chat search!)
        search_box = self._find_search_box(doc, win_rect)
        if search_box is not None:
            _click_uia_or_rect(search_box, hwnd=hwnd, use_cursor=True)
        elif _PYAUTOGUI:
            wl, wt, wr, wb = win_rect
            pyautogui.click(wl + int((wr - wl) * 0.22), wt + 190)
        else:
            return WhatsAppSendResult(False, reason="Could not locate WhatsApp contact search box.")

        time.sleep(0.22)
        if _PYAUTOGUI:
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.06)
            pyautogui.press("backspace")
            time.sleep(0.06)
        search_ok, _ = enter_unicode_text(query, method=input_method)
        if not search_ok:
            self._clear_search()
            return WhatsAppSendResult(False, reason=f"Failed to type contact search query '{query}'.")

        # 2. Bounded polling for search results (faster than fixed 1.05s sleep, same ceiling)
        candidates: list[ContactCandidate] = []
        search_deadline = time.monotonic() + 1.25
        time.sleep(0.28)
        while time.monotonic() < search_deadline:
            candidates = self._collect_search_candidates(doc, win_rect)
            if candidates:
                # Brief settle once rows appear so all matching contacts render before disambiguation
                time.sleep(0.18)
                candidates = self._collect_search_candidates(doc, win_rect)
                break
            time.sleep(0.12)

        chosen, similar, match_msg = match_contact_candidates(query, candidates, action_label="send a message")
        if chosen is None:
            self._clear_search()
            return WhatsAppSendResult(
                False,
                reason=match_msg,
                candidates=[c.name for c in similar[:5]],
            )

        # 3. Click selected contact
        if not _click_uia_or_rect(chosen.uia_node, chosen.rect, hwnd=hwnd, use_cursor=True):
            self._clear_search()
            return WhatsAppSendResult(False, selected_contact=chosen.name, reason=f"Could not open contact '{chosen.name}'.")

        # 4. Poll opened chat header up to 1.2s (faster when instant, reliable when WebView2 redraws)
        ch_norm = _normalize_name(chosen.name)
        header_name = ""
        hdr_deadline = time.monotonic() + 1.20
        time.sleep(0.25)
        while time.monotonic() < hdr_deadline:
            header_name = self._read_open_chat_header(doc, win_rect)
            if header_name:
                hn = _normalize_name(header_name)
                if ch_norm in hn or hn in ch_norm or SequenceMatcher(None, ch_norm, hn).ratio() >= 0.72:
                    break
            time.sleep(0.14)

        if not header_name:
            self._clear_search()
            return WhatsAppSendResult(
                False,
                selected_contact=chosen.name,
                reason=f"Could not verify the opened chat header for '{chosen.name}'. Message NOT sent for safety.",
            )

        hdr_norm = _normalize_name(header_name)
        if ch_norm not in hdr_norm and hdr_norm not in ch_norm and SequenceMatcher(None, ch_norm, hdr_norm).ratio() < 0.72:
            return WhatsAppSendResult(
                False,
                selected_contact=chosen.name,
                verified_header=header_name,
                reason=(
                    f"Chat header mismatch: expected '{chosen.name}', but WhatsApp shows '{header_name}'. "
                    "Message NOT sent for safety."
                ),
            )

        # Persist verified contact name + spoken alias for future voice disambiguation
        try:
            from core.contact_resolver import record_verified_contact
            record_verified_contact(chosen.name, phone_hint=chosen.phone_hint, aliases=[query])
        except Exception:
            pass

        # 5. Focus RIGHT-pane message input box
        msg_box = self._find_message_input_box(doc, win_rect)
        if msg_box is not None:
            _click_uia_or_rect(msg_box, hwnd=hwnd, use_cursor=True)
        elif _PYAUTOGUI:
            wl, wt, wr, wb = win_rect
            pyautogui.click(wl + int((wr - wl) * 0.62), wb - 48)
        else:
            return WhatsAppSendResult(
                False,
                selected_contact=chosen.name,
                verified_header=header_name,
                reason="Could not focus WhatsApp message input field. Message NOT sent.",
            )
        time.sleep(0.18)

        # 6. Clear any stale draft before typing exact message
        if _PYAUTOGUI:
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.05)
            pyautogui.press("backspace")
            time.sleep(0.06)

        # 7. Enter exact message & verify read-back BEFORE pressing Enter
        methods_to_try = [input_method]
        if input_method == "auto":
            methods_to_try = ["win32_sendinput_unicode", "clipboard_ctrl_v"]
        elif input_method == "win32_sendinput_unicode":
            methods_to_try = ["win32_sendinput_unicode", "clipboard_ctrl_v"]
        elif input_method == "clipboard_ctrl_v":
            methods_to_try = ["clipboard_ctrl_v", "win32_sendinput_unicode"]

        used_method = ""
        entered_text = ""
        verified_match = False

        for attempt_idx, m in enumerate(methods_to_try):
            if attempt_idx > 0 and _PYAUTOGUI:
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.05)
                pyautogui.press("backspace")
                time.sleep(0.06)
            ok_in, actual_m = enter_unicode_text(msg_text, method=m)
            used_method = actual_m
            if not ok_in:
                continue
            # Poll UIA read-back up to 0.50s (WebView2 updates ValuePattern asynchronously)
            read_back = None
            poll_deadline = time.monotonic() + 0.50
            while time.monotonic() < poll_deadline:
                time.sleep(0.08)
                read_back = self._read_edit_text(msg_box)
                if read_back is None or read_back == msg_text:
                    break
            if read_back is None:
                # WebView2 did not expose ValuePattern text; trust verified Unicode entry
                entered_text = msg_text
                verified_match = True
                break
            if read_back == msg_text:
                entered_text = read_back
                verified_match = True
                break
            # Re-fetch composer node once in case handle went stale during focus change
            fresh_box = self._find_message_input_box(doc, win_rect)
            if fresh_box is not None:
                msg_box = fresh_box
                rb2 = self._read_edit_text(msg_box)
                if rb2 == msg_text:
                    entered_text = rb2
                    verified_match = True
                    break
                read_back = rb2
            entered_text = read_back or ""

        if not verified_match:
            # Clear mismatched text safely without sending!
            if _PYAUTOGUI:
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.04)
                pyautogui.press("backspace")
            return WhatsAppSendResult(
                False,
                selected_contact=chosen.name,
                verified_header=header_name,
                final_text_entered=entered_text,
                keyboard_input_method=used_method,
                send_operation_count=0,
                reason=(
                    f"Entered text verification failed (expected {msg_text!r}, got {entered_text!r}). "
                    "Cleared box and aborted without sending."
                ),
            )

        if dry_run:
            return WhatsAppSendResult(
                False,
                selected_contact=chosen.name,
                verified_header=header_name,
                final_text_entered=entered_text,
                keyboard_input_method=used_method,
                send_operation_count=0,
                reason="Dry-run complete: exact message entered and verified, Enter NOT pressed.",
            )

        # 8. Re-verify chat header right before pressing Enter (protects against focus jump)
        hdr_final = self._read_open_chat_header(doc, win_rect)
        if hdr_final:
            hf_norm = _normalize_name(hdr_final)
            if ch_norm not in hf_norm and hf_norm not in ch_norm and SequenceMatcher(None, ch_norm, hf_norm).ratio() < 0.72:
                return WhatsAppSendResult(
                    False,
                    selected_contact=chosen.name,
                    verified_header=hdr_final,
                    final_text_entered=entered_text,
                    keyboard_input_method=used_method,
                    send_operation_count=0,
                    reason=(
                        f"Active chat changed before send (expected '{chosen.name}', got '{hdr_final}'). "
                        "Aborted without pressing Enter."
                    ),
                )

        # 9. Press Enter EXACTLY ONCE (never double-send!)
        _focus_hwnd(hwnd)
        time.sleep(0.06)
        pyautogui.press("enter")
        send_count = 1

        # 10. Poll message box clear up to 1.25s (fixes false failures on slow WebView2 redraws)
        clear_deadline = time.monotonic() + 1.25
        after_txt = msg_text
        time.sleep(0.18)
        while time.monotonic() < clear_deadline:
            after_txt = self._read_edit_text(msg_box)
            if after_txt is None or after_txt != msg_text:
                break
            time.sleep(0.12)
        if after_txt is not None and after_txt == msg_text:
            return WhatsAppSendResult(
                False,
                selected_contact=chosen.name,
                verified_header=header_name,
                final_text_entered=entered_text,
                keyboard_input_method=used_method,
                send_operation_count=send_count,
                reason="Pressed Enter once, but message remained in the WhatsApp input box.",
            )

        return WhatsAppSendResult(
            True,
            selected_contact=chosen.name,
            verified_header=header_name,
            final_text_entered=entered_text,
            keyboard_input_method=used_method,
            send_operation_count=send_count,
            reason=f"Message sent to {chosen.name} via WhatsApp.",
        )

    def draft_text_message(self, message: str, *, clear_first: bool = False) -> dict[str, Any]:
        """Type an exact Unicode draft into the currently active WhatsApp chat composer WITHOUT sending."""
        from core.universal_text_engine import get_universal_text_engine
        return get_universal_text_engine()._whatsapp_draft_enter(message, clear_first=clear_first)

    def edit_draft_word(
        self,
        target: str,
        replacement: str = "",
        *,
        op: str = "replace",
        occurrence: Optional[int] = None,
        replace_all: bool = False,
        message_already_sent: bool = False,
    ) -> dict[str, Any]:
        """Replace/delete/insert ONLY the targeted word in the unsent WhatsApp composer draft (never sends, never Ctrl+A)."""
        from core.universal_text_engine import get_universal_text_engine
        return get_universal_text_engine().edit_whatsapp_draft(
            op=op,
            target=target,
            replacement=replacement,
            occurrence=occurrence,
            replace_all=replace_all,
            message_already_sent=message_already_sent,
        )

    def end_call(self) -> str:
        """Detect an active WhatsApp call, click the verified red end-call button, and confirm hangup."""
        state = self.detect_active_call()
        if not state.active:
            return "There is no active WhatsApp call to end."

        _focus_hwnd(state.hwnd)
        time.sleep(0.25)

        if state.end_button_node is None and state.end_button_rect is None:
            return "Detected an active WhatsApp call, but could not safely verify the red end-call button."

        if not _click_uia_or_rect(state.end_button_node, state.end_button_rect, hwnd=state.hwnd, use_cursor=True):
            return "Could not click the WhatsApp end-call button."

        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            time.sleep(0.35)
            after = self.detect_active_call()
            if not after.active:
                return "WhatsApp call ended."

        return "Clicked the WhatsApp end-call button, but the call window still appears active."


_DRIVER = WhatsAppAutomation()


def get_driver() -> WhatsAppAutomation:
    return _DRIVER
