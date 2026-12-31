"""
Screen & webcam capture for ULTRON vision.

Provides the two capture entry points main.py uses — `_capture_screen()` and
`_capture_camera()` — plus their helpers (compression, camera auto-detection,
config access). main.py grabs a frame here on demand, then injects it into the
main Gemini Live session; there is no separate vision session here.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import numpy as np

try:
    import cv2
    _CV2 = True
except ImportError:
    _CV2 = False

try:
    import mss
    import mss.tools
    _MSS = True
except ImportError:
    _MSS = False

try:
    import PIL.Image
    _PIL = True
except ImportError:
    _PIL = False


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE        = _base_dir()
_CONFIG_PATH = _BASE / "config" / "api_keys.json"


def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_config_key(key: str, value) -> None:
    try:
        cfg = _load_config()
        cfg[key] = value
        _CONFIG_PATH.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
    except Exception as e:
        print(f"[Vision] ⚠️  Could not save config key '{key}': {e}")


def _get_os() -> str:
    return _load_config().get("os_system", "windows").lower()


_IMG_MAX_W = 1280
_IMG_MAX_H = 720
_JPEG_Q    = 82


def _compress(img_bytes: bytes, source_format: str = "PNG") -> tuple[bytes, str]:
    if not _PIL:
        return img_bytes, f"image/{source_format.lower()}"

    try:
        img = PIL.Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img.thumbnail((_IMG_MAX_W, _IMG_MAX_H), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_Q, optimize=False)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:
        print(f"[Vision] ⚠️  Image compress failed: {e}")
        return img_bytes, f"image/{source_format.lower()}"


def _capture_screen() -> tuple[bytes, str]:

    if not _MSS:
        raise RuntimeError("mss is not installed. Run: pip install mss")

    with mss.mss() as sct:
        monitors = sct.monitors          # [0] = all combined, [1..n] = real screens
        target   = monitors[1] if len(monitors) > 1 else monitors[0]
        shot     = sct.grab(target)
        png      = mss.tools.to_png(shot.rgb, shot.size)

    return _compress(png, "PNG")


def _cv2_backend() -> int:
    """Return the best OpenCV camera backend for the current OS."""
    if not _CV2:
        return 0
    os_name = _get_os()
    if os_name == "windows":
        return cv2.CAP_DSHOW
    if os_name == "mac":
        return cv2.CAP_AVFOUNDATION
    return cv2.CAP_ANY


def _probe_camera(index: int, backend: int, warmup: int = 5) -> bool:

    if not _CV2:
        return False
    cap = cv2.VideoCapture(index, backend)
    if not cap.isOpened():
        cap.release()
        return False
    for _ in range(warmup):
        cap.read()
    ret, frame = cap.read()
    cap.release()
    if not ret or frame is None:
        return False
    return bool(np.mean(frame) > 8)


def _detect_camera_index() -> int:

    backend = _cv2_backend()
    print("[Vision] 🔍 Auto-detecting camera...")
    for idx in range(6):
        if _probe_camera(idx, backend):
            print(f"[Vision] ✅ Camera found at index {idx}")
            _save_config_key("camera_index", idx)
            return idx
        print(f"[Vision] ⚠️  Camera index {idx}: no usable frame")

    print("[Vision] ⚠️  No camera found — defaulting to index 0")
    _save_config_key("camera_index", 0)
    return 0


def _get_camera_index() -> int:
    cfg = _load_config()
    if "camera_index" in cfg:
        return int(cfg["camera_index"])
    return _detect_camera_index()


def _capture_camera() -> tuple[bytes, str]:
    if not _CV2:
        raise RuntimeError("OpenCV (cv2) is not installed. Run: pip install opencv-python")

    frame = None
    try:
        from actions.gesture_control import get_latest_frame, is_gesture_running
        if is_gesture_running():
            import time as _t
            for _ in range(130):
                frame = get_latest_frame(max_age_s=1.0)
                if frame is not None or not is_gesture_running():
                    break
                _t.sleep(0.1)
    except Exception:
        frame = None

    if frame is None:
        index   = _get_camera_index()
        backend = _cv2_backend()
        cap     = cv2.VideoCapture(index, backend)

        if not cap.isOpened():
            raise RuntimeError(f"Camera index {index} could not be opened.")

        for _ in range(10):
            cap.read()

        ret, frame = cap.read()
        cap.release()

        if not ret or frame is None:
            raise RuntimeError("Camera returned no frame.")

    if _PIL:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = PIL.Image.fromarray(rgb)
        img.thumbnail((_IMG_MAX_W, _IMG_MAX_H), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_Q)
        return buf.getvalue(), "image/jpeg"

    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, _JPEG_Q])
    return buf.tobytes(), "image/jpeg"


def _extract_fresh_screen_ocr(ocr_timeout_s: float = 1.4) -> tuple[bytes, str, str, str]:
    """Capture a BRAND-NEW screenshot right now (never stale) with fast non-blocking OCR + window metadata.

    Strictly read-only: ZERO clicks, ZERO typing, ZERO app launches, ZERO window changes.
    """
    import time as _t
    import threading as _th
    capture_ts = _t.strftime("%H:%M:%S")
    fg_title = ""
    vis_apps: list[str] = []
    dpi_meta = ""
    try:
        if _get_os() == "windows":
            from core.screen_intelligence_agent import get_screen_intelligence_agent, enumerate_visible_windows
            _sa = get_screen_intelligence_agent()
            _aw = _sa.get_active_window()
            if _aw:
                fg_title = _aw.title
                dpi_meta = f"{_aw.scale_percent}% DPI"
            for _w in enumerate_visible_windows(limit=10)[:6]:
                if _w.title and not _w.minimized:
                    vis_apps.append(_w.title[:55])
    except Exception:
        try:
            if _get_os() == "windows":
                import win32gui
                hwnd = win32gui.GetForegroundWindow()
                if hwnd:
                    fg_title = (win32gui.GetWindowText(hwnd) or "").strip()
        except Exception:
            pass

    if not _MSS:
        raise RuntimeError("mss is not installed. Run: pip install mss")

    with mss.mss() as sct:
        monitors = sct.monitors
        target = monitors[1] if len(monitors) > 1 else monitors[0]
        shot = sct.grab(target)
        png = mss.tools.to_png(shot.rgb, shot.size)
        bgr = np.array(shot, dtype=np.uint8)[:, :, :3]

    # Run local OCR with a tight timeout so Screen Reading stays instant (<1.5s)!
    ocr_lines: list[str] = []
    if ocr_timeout_s > 0.0:
        def _do_ocr():
            try:
                from actions._whatsapp_driver import read_ocr_lines
                hits = read_ocr_lines(bgr, (0, 0))
                for item in hits[:80]:
                    txt = str(item.get("text") or "").strip() if isinstance(item, dict) else str(item).strip()
                    if txt:
                        ocr_lines.append(txt)
            except Exception:
                pass
        t_ocr = _th.Thread(target=_do_ocr, daemon=True)
        t_ocr.start()
        t_ocr.join(timeout=ocr_timeout_s)

    img_bytes, mime = _compress(png, "PNG")
    ocr_text = "\n".join(ocr_lines[:60])
    parts_h = [f"Captured fresh at {capture_ts}"]
    if dpi_meta:
        parts_h.append(dpi_meta)
    if fg_title:
        parts_h.append(f"Active window: {fg_title}")
    if vis_apps:
        parts_h.append("Visible windows: " + "; ".join(vis_apps[:4]))
    header = " | ".join(parts_h)
    return img_bytes, mime, header, ocr_text


# ── Dedicated Read-Only Screen Reader (Phase 7) ──────────────────────────────

def screen_mind_read(
    parameters: dict | str = "",
    region: str = "all",
    player=None,
    speak=None,
    **kwargs,
) -> str:
    """Dedicated READ-ONLY screen reading workflow for ULTRON.

    Captures a fresh screenshot of the current screen, extracts visible text via OCR +
    multimodal Vision, understands the visible layout, and explains clearly what is displayed.
    STRICTLY READ-ONLY: never clicks, types, opens apps, searches, or reuses stale screenshots.
    """
    if isinstance(parameters, dict):
        prompt = str(parameters.get("prompt") or parameters.get("question") or "").strip()
        region = str(parameters.get("region") or region or "all")
    else:
        prompt = str(parameters or kwargs.get("prompt") or kwargs.get("question") or "").strip()

    if player and hasattr(player, "set_active_task"):
        try:
            player.set_active_task(
                "screen_processor",
                label="READING SCREEN",
                details=prompt[:45] or "Inspecting visible display",
            )
        except Exception:
            pass

    try:
        img_bytes, mime, capture_meta, ocr_text = _extract_fresh_screen_ocr()
    except Exception as e:
        return f"Could not capture the current screen: {e}"

    try:
        from memory.config_manager import get_response_language_info
        lang_info = get_response_language_info()
        lang_directive = f"Respond clearly and naturally in {lang_info['name']} ({lang_info['code']})."
    except Exception:
        lang_directive = "Respond clearly and naturally in the user's language."

    user_q = prompt or "Read and clearly explain what is currently displayed on my screen."
    ocr_block = f"\n\nEXTRACTED VISIBLE OCR TEXT (from this exact fresh screenshot):\n{ocr_text[:2400]}" if ocr_text else ""

    system_reader_prompt = (
        "You are ULTRON reading the user's current screen aloud (STRICTLY READ-ONLY). "
        f"{lang_directive} "
        "Do NOT introduce yourself as a screen reader or say greetings like 'Vanakkam'. "
        "Jump straight into clearly and naturally describing what is actually displayed in 2-4 concise spoken sentences:\n"
        "1. State the active application / website / window.\n"
        "2. Read the important visible headings, messages, code, search results, or errors accurately.\n"
        "3. Never invent unseen content and never claim you clicked, typed, or opened anything."
    )

    analysis = ""
    try:
        from core import gemini
        from google.genai import types as gtypes

        part = gtypes.Part.from_bytes(data=img_bytes, mime_type=mime)
        analysis = gemini.text(
            [
                system_reader_prompt,
                f"SCREEN METADATA: {capture_meta}{ocr_block}\n\nUSER REQUEST: {user_q}",
                part,
            ],
            tier=gemini.VISION,
        )
    except Exception as e:
        if ocr_text:
            analysis = f"{capture_meta}.\nVisible text detected on screen:\n{ocr_text[:1200]}"
        else:
            analysis = f"Captured the screen ({capture_meta}), but vision analysis failed: {e}"

    analysis = (analysis or "").strip() or f"Screen captured ({capture_meta}), but no readable content was found."

    if player and hasattr(player, "show_content"):
        try:
            player.show_content("SCREEN READING", analysis)
        except Exception:
            pass

    if speak and callable(speak):
        try:
            spoken_summary = analysis[:380].replace("*", "").replace("#", "")
            speak(spoken_summary)
        except Exception:
            pass

    return analysis


TOOL = {
    "name": "screen_mind_read",
    "description": (
        "Dedicated READ-ONLY Screen Reader. Captures a fresh live screenshot of the current screen, "
        "extracts visible text and layout via OCR and Vision, and explains clearly what is displayed. "
        "STRICTLY READ-ONLY: never clicks, types, opens apps, or runs searches. "
        "Use whenever the user says 'Read my screen', 'Tell me what is displayed', 'Explain what is visible', "
        "'Read this page', or 'What is on my screen?'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "prompt": {
                "type": "STRING",
                "description": "What the user wants read or explained from the current screen."
            },
            "region": {
                "type": "STRING",
                "description": "'all' (full screen) or 'active' (active window)."
            }
        },
        "required": []
    },
    "handler": screen_mind_read,
}
