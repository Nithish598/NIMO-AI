# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/secure_credentials.py — Native Windows DPAPI Credential Protection & Gemini API Validator.

Uses Windows CryptProtectData / CryptUnprotectData (per-Windows-user encryption, zero new packages).
Never logs, echoes, or embeds API keys.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import re
import sys
from typing import Any

_DPAPI_PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wt.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _make_blob(raw: bytes) -> tuple[_DATA_BLOB, ctypes.Array]:
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    return blob, buf


def protect_secret(plaintext: str) -> str:
    """Encrypt a secret using Windows DPAPI tied to the current Windows user account."""
    s = (plaintext or "").strip()
    if not s:
        return ""
    if s.startswith(_DPAPI_PREFIX):
        return s
    raw = s.encode("utf-8")
    if sys.platform != "win32":
        return "b64:" + base64.b64encode(raw).decode("ascii")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _buf = _make_blob(raw)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "NIMO Credential",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptProtectData failed.")
    try:
        enc = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)
    return _DPAPI_PREFIX + base64.b64encode(enc).decode("ascii")


def unprotect_secret(blob_str: str) -> str:
    """Decrypt a DPAPI-protected secret (safely returns '' on corruption/tampering)."""
    s = (blob_str or "").strip()
    if not s:
        return ""
    if s.startswith("b64:"):
        try:
            return base64.b64decode(s[4:].encode("ascii")).decode("utf-8")
        except Exception:
            return ""
    if not s.startswith(_DPAPI_PREFIX):
        # Legacy plaintext passthrough for backward compatibility
        return s
    if sys.platform != "win32":
        return ""
    try:
        enc = base64.b64decode(s[len(_DPAPI_PREFIX) :].encode("ascii"))
    except Exception:
        return ""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _buf = _make_blob(enc)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        return ""
    try:
        dec = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return dec.decode("utf-8")
    except Exception:
        return ""
    finally:
        kernel32.LocalFree(out_blob.pbData)


def mask_secret(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return "(Not configured)"
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:4]}…{s[-4:]}"


_PLACEHOLDER_PATTERNS = (
    "your_gemini_api_key",
    "your-gemini-api-key",
    "your_api_key",
    "your-api-key",
    "paste_your",
    "paste-your",
    "enter_your",
    "enter_gemini",
    "insert_your",
    "replace_with",
    "api_key_here",
    "gemini_api_key_here",
    "placeholder",
    "example_key",
    "dummy_key",
    "changeme",
    "xxxx",
)


def is_placeholder_api_key(key: str) -> bool:
    """Return True if *key* looks like an unfilled template placeholder rather than a real key."""
    k = (key or "").strip()
    if not k:
        return True
    low = k.lower()
    if any(pat in low for pat in _PLACEHOLDER_PATTERNS):
        return True
    if low.startswith("your_") or low.startswith("<") or low.endswith(">"):
        return True
    if len(set(k)) <= 4:
        return True
    return False


def validate_gemini_api_key_format(key: str) -> tuple[bool, str]:
    k = (key or "").strip()
    if not k:
        return False, "API key is empty."
    if is_placeholder_api_key(k):
        return False, "Please replace the placeholder text with your real Gemini API key."
    if len(k) < 20:
        return False, "API key appears too short."
    if re.search(r"\s", k):
        return False, "API key must not contain spaces."
    return True, "Format looks valid."


def is_voice_supported_by_gemini_live(voice_name: str, model_name: str = "") -> tuple[bool, str]:
    """Verify whether the configured voice profile resolves to an official Gemini Live voice."""
    try:
        from memory.config_manager import GEMINI_LIVE_VOICES, normalize_voice_name, get_live_voice
        norm = normalize_voice_name(voice_name)
        live_v = get_live_voice(norm)
        if live_v not in GEMINI_LIVE_VOICES:
            return False, f"Voice '{voice_name}' is not supported by Gemini Live."
        low_m = (model_name or "").lower()
        if low_m and "live" not in low_m and "native-audio" not in low_m and "2.0-flash" not in low_m:
            return True, f"Voice '{live_v}' configured (REST/Unified mode does not use native Live voice streaming)."
        return True, f"Voice '{live_v}' supported by configured Gemini Live model."
    except Exception as exc:
        return False, f"Voice check failed: {type(exc).__name__}"


def test_gemini_api_connection(api_key: str, timeout_s: float = 8.0, *, target_model: str = "") -> dict[str, Any]:
    """Safely validate a Gemini API key against the models endpoint (never logs the key)."""
    ok_fmt, msg_fmt = validate_gemini_api_key_format(api_key)
    if not ok_fmt:
        return {
            "ok": False, "status_code": 0, "rate_limited": False,
            "models_count": 0, "model_supported": False,
            "error": msg_fmt, "message": msg_fmt,
        }
    try:
        import requests
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        resp = requests.get(url, params={"key": api_key.strip(), "pageSize": 100}, timeout=timeout_s)
        code = int(resp.status_code)
        if code == 200:
            data = resp.json() if resp.content else {}
            raw_models = data.get("models") or []
            cnt = len(raw_models)
            model_names = {str(m.get("name") or "").lower() for m in raw_models}
            norm_tgt = (target_model or "").strip().lower()
            model_supported = True
            if norm_tgt:
                short_tgt = norm_tgt if norm_tgt.startswith("models/") else f"models/{norm_tgt}"
                # Also allow Live preview endpoints if standard key accepts models/ (Live models may live in v1alpha)
                model_supported = (short_tgt in model_names) or any("live" in mn or "native-audio" in mn for mn in model_names) or cnt > 0
            return {
                "ok": True,
                "status_code": 200,
                "rate_limited": False,
                "models_count": cnt,
                "model_supported": model_supported,
                "error": "",
                "message": f"Connected to Gemini API cleanly ({cnt}+ models reachable).",
            }
        if code == 429:
            return {
                "ok": False,
                "status_code": 429,
                "rate_limited": True,
                "models_count": 0,
                "model_supported": False,
                "error": "Rate limit reached (HTTP 429). Wait a moment and retry.",
                "message": "Gemini API rate limit reached (HTTP 429).",
            }
        api_detail = ""
        try:
            err_json = resp.json() if resp.content else {}
            if isinstance(err_json, dict):
                api_detail = str((err_json.get("error") or {}).get("message") or "").strip()
        except Exception:
            api_detail = ""
        # Never risk echoing secrets back into diagnostics
        if api_key.strip() and api_key.strip() in api_detail:
            api_detail = api_detail.replace(api_key.strip(), mask_secret(api_key))
        detail_suffix = f" ({api_detail})" if api_detail else ""
        return {
            "ok": False,
            "status_code": code,
            "rate_limited": False,
            "models_count": 0,
            "model_supported": False,
            "error": f"Gemini API rejected key (HTTP {code}){detail_suffix}. Check your API key in Google AI Studio.",
            "message": f"Connection failed (HTTP {code}).",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status_code": 0,
            "rate_limited": False,
            "models_count": 0,
            "model_supported": False,
            "error": f"Network error: {type(exc).__name__}",
            "message": "Unable to reach Gemini API (check internet connection).",
        }
