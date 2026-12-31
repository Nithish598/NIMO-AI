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


def validate_gemini_api_key_format(key: str) -> tuple[bool, str]:
    k = (key or "").strip()
    if not k:
        return False, "API key is empty."
    if len(k) < 20:
        return False, "API key appears too short."
    if re.search(r"\s", k):
        return False, "API key must not contain spaces."
    return True, "Format looks valid."


def test_gemini_api_connection(api_key: str, timeout_s: float = 8.0) -> dict[str, Any]:
    """Safely validate a Gemini API key against the models endpoint (never logs the key)."""
    ok_fmt, msg_fmt = validate_gemini_api_key_format(api_key)
    if not ok_fmt:
        return {"ok": False, "status_code": 0, "rate_limited": False, "models_count": 0, "error": msg_fmt, "message": msg_fmt}
    try:
        import requests
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        resp = requests.get(url, params={"key": api_key.strip(), "pageSize": 5}, timeout=timeout_s)
        code = int(resp.status_code)
        if code == 200:
            data = resp.json() if resp.content else {}
            cnt = len(data.get("models") or [])
            return {
                "ok": True,
                "status_code": 200,
                "rate_limited": False,
                "models_count": cnt,
                "error": "",
                "message": f"Connected to Gemini API cleanly ({cnt}+ models reachable).",
            }
        if code == 429:
            return {
                "ok": False,
                "status_code": 429,
                "rate_limited": True,
                "models_count": 0,
                "error": "Rate limit reached (HTTP 429). Wait a moment and retry.",
                "message": "Gemini API rate limit reached (HTTP 429).",
            }
        return {
            "ok": False,
            "status_code": code,
            "rate_limited": False,
            "models_count": 0,
            "error": f"Gemini API rejected key (HTTP {code}). Check your API key in Google AI Studio.",
            "message": f"Connection failed (HTTP {code}).",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status_code": 0,
            "rate_limited": False,
            "models_count": 0,
            "error": f"Network error: {type(exc).__name__}",
            "message": "Unable to reach Gemini API (check internet connection).",
        }
