"""
core/gmail_agent.py — Official Google Gmail API v1 (Incremental OAuth 2.0) Agent for NIMO.

Security & Architecture:
  1. Official Google OAuth 2.0 Installed-Application Flow (`InstalledAppFlow.run_local_server`):
     - Verified Desktop app client JSON at `NIMO/config/gmail_credentials.json` (outside frontend assets, gitignored).
     - Secure token storage at `NIMO/config/gmail_token.json` (atomic writes, gitignored; NEVER logged!).
     - NEVER asks for or stores the user's Gmail password.
     - NEVER prints or logs credentials, client_secret, access tokens, refresh tokens, or email bodies.
  2. Least-Privilege Incremental Scopes (NEVER silently expands permissions):
     - Default Connect (`scope_tier="readonly"`): `https://www.googleapis.com/auth/gmail.readonly`
     - Draft & Send (`scope_tier="compose"`):     `gmail.readonly` + `https://www.googleapis.com/auth/gmail.compose`
       (requested ONLY when the user explicitly approves Draft & Send permissions!)
     - Mailbox Modify (`scope_tier="modify"`):    `https://www.googleapis.com/auth/gmail.modify`
       (requested ONLY when the user explicitly approves Spam/Trash/Label write operations!)
  3. Reliability & Safety:
     - Strict 15-second HTTP socket timeouts via `google_auth_httplib2.AuthorizedHttp`.
     - Automatic transparent token refresh when expired + explicit `gmail_refresh_token()`.
     - Safe Disconnect & Google OAuth token revocation (`gmail_disconnect(revoke=True)`).
     - Preserves exact language & script (Tamil, Tanglish, English, Unicode) on drafts & sends.
     - Explicit confirmation gate before sending showing recipient, subject, and complete message.
     - Duplicate-send idempotency protection (120s fingerprint guard + `in:sent` timeout recovery).
     - API-verified send evidence (`messages().get` checking `"SENT"` label + headers).
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import html
import json
import os
import re
import secrets
import socket
import threading
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional

_NIMO_ROOT = Path(__file__).resolve().parent.parent
_CREDS_PATH = _NIMO_ROOT / "config" / "gmail_credentials.json"
_LEGACY_CREDS_CANDIDATES = (
    _NIMO_ROOT / "config" / "gmail_credentials.json",
    _NIMO_ROOT / "config" / "oauth_client.json",
    _NIMO_ROOT / "config" / "credentials.json",
    _NIMO_ROOT / "credentials.json",
    _NIMO_ROOT / "credentials.json.json",
)
_TOKEN_PATH = _NIMO_ROOT / "config" / "gmail_token.json"
_GMAIL_ACCOUNTS_DIR = _NIMO_ROOT / "config" / "gmail_accounts"
_GMAIL_TOKENS_DIR = _GMAIL_ACCOUNTS_DIR / "tokens"
_GMAIL_INDEX_PATH = _GMAIL_ACCOUNTS_DIR / "accounts_index.json"
_ATTACHMENTS_DIR = _NIMO_ROOT / "downloads" / "gmail_attachments"

# Official Google Gmail API OAuth 2.0 Scopes (Least-Privilege Incremental Tiers)
GMAIL_SCOPE_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_SCOPE_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
GMAIL_SCOPE_SEND = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SCOPE_MODIFY = "https://www.googleapis.com/auth/gmail.modify"

# Default initial connection scope is strictly READ-ONLY!
GMAIL_SCOPES = [GMAIL_SCOPE_READONLY]

SCOPE_TIERS: dict[str, list[str]] = {
    "readonly": [GMAIL_SCOPE_READONLY],
    "compose": [GMAIL_SCOPE_READONLY, GMAIL_SCOPE_COMPOSE],
    "modify": [GMAIL_SCOPE_MODIFY],
}

_API_TIMEOUT_SECONDS = 15
_OAUTH_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()

# Ephemeral session context (message IDs only — never persisted to logs!)
_LAST_LISTED_IDS: list[str] = []
_LAST_READ_ID: str = ""
_CACHED_ACCOUNT_EMAIL: str = ""
_RECENT_SENDS: dict[str, dict[str, Any]] = {}  # fingerprint -> {ts, message_id, to, subject}


def _redact_secrets(text: str) -> str:
    """Strip any accidental OAuth secret/token substrings before returning error messages."""
    try:
        from core.subprocess_utils import redact_secrets
        return redact_secrets(text)
    except Exception:
        if not text:
            return ""
        s = str(text)
        s = re.sub(r"GOCSPX-[A-Za-z0-9_\-]+", "[REDACTED_SECRET]", s)
        s = re.sub(r"ya29\.[A-Za-z0-9_\-\.]+", "[REDACTED_TOKEN]", s)
        s = re.sub(r"1//[A-Za-z0-9_\-\.]+", "[REDACTED_REFRESH_TOKEN]", s)
        return s


def _resolve_credentials_path() -> Optional[Path]:
    """Return the verified credentials file path, preferring config/gmail_credentials.json."""
    env_p = str(os.environ.get("NIMO_GOOGLE_OAUTH_CLIENT_JSON") or "").strip()
    if env_p:
        ep = Path(env_p).expanduser()
        if ep.is_file():
            return ep
    if _CREDS_PATH.is_file():
        return _CREDS_PATH
    for cand in _LEGACY_CREDS_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def _resolve_oauth_client_config() -> tuple[Optional[dict[str, Any]], str]:
    """Return `(client_config_dict, source_label)` from env or JSON file if configured."""
    path = _resolve_credentials_path()
    if path is not None and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data, str(path)
        except Exception:
            pass
    env_cid = str(os.environ.get("NIMO_GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    if env_cid:
        cfg = {
            "installed": {
                "client_id": env_cid,
                "client_secret": str(os.environ.get("NIMO_GOOGLE_OAUTH_CLIENT_SECRET") or "").strip(),
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": ["http://localhost"],
            }
        }
        return cfg, "env:NIMO_GOOGLE_OAUTH_CLIENT_ID"
    return None, ""


def validate_oauth_credentials(creds_path: Optional[Path] = None) -> dict[str, Any]:
    """Verify the Google OAuth credentials JSON is a valid Desktop ('installed') client.
    NEVER returns or logs client_secret."""
    env_cid = str(os.environ.get("NIMO_GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    path = creds_path or _resolve_credentials_path()
    if (path is None or not path.is_file()) and not (creds_path is None and env_cid):
        return {
            "ok": False,
            "auth_state": "missing_oauth_credentials",
            "credentials_found": False,
            "developer_setup_required": True,
            "credentials_expected_at": str(_CREDS_PATH),
            "error": (
                "Developer Google OAuth Desktop Client ID is not configured yet for this build. "
                "Add a Desktop OAuth client configuration (`config/gmail_credentials.json` or "
                "`NIMO_GOOGLE_OAUTH_CLIENT_ID`) before signing in with Google."
            ),
        }
    if path is not None and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {
                "ok": False,
                "auth_state": "invalid_credentials_json",
                "credentials_found": True,
                "error": f"OAuth credentials file is not valid JSON: {_redact_secrets(str(exc))}",
            }
        src_path = str(path)
    else:
        data, src_path = _resolve_oauth_client_config()

    if not isinstance(data, dict):
        return {"ok": False, "auth_state": "invalid_credentials_json", "credentials_found": True, "error": "Credentials JSON must be an object."}

    if "installed" not in data:
        client_kind = "web" if "web" in data else (next(iter(data.keys()), "unknown"))
        return {
            "ok": False,
            "auth_state": "invalid_client_type",
            "credentials_found": True,
            "client_type": client_kind,
            "error": (
                f"OAuth credentials use client type '{client_kind}', not 'installed'. "
                "Please use a 'Desktop app' OAuth 2.0 Client ID from Google Cloud Console."
            ),
        }

    inst = data.get("installed") or {}
    req_fields = ("client_id", "auth_uri", "token_uri") if src_path.startswith("env:") else ("client_id", "client_secret", "auth_uri", "token_uri")
    missing = [k for k in req_fields if not inst.get(k)]
    if missing:
        return {
            "ok": False,
            "auth_state": "incomplete_credentials",
            "credentials_found": True,
            "client_type": "installed",
            "error": f"Desktop OAuth credentials missing required field(s): {', '.join(missing)}.",
        }

    redirects = [str(u) for u in (inst.get("redirect_uris") or [])]
    has_localhost = any("localhost" in u or "127.0.0.1" in u for u in redirects)
    cid = str(inst.get("client_id") or "")
    masked_cid = f"...{cid[-28:]}" if len(cid) > 32 else "[configured]"
    return {
        "ok": True,
        "credentials_found": True,
        "developer_setup_required": False,
        "credentials_path": src_path,
        "client_config": data,
        "client_type": "installed",
        "project_id": str(inst.get("project_id") or ""),
        "client_id_masked": masked_cid,
        "has_localhost_redirect": has_localhost,
        "redirect_uris": redirects,
    }


def _normalize_email_key(email: str) -> str:
    return (email or "").strip().lower()


def _safe_token_filename(email: str) -> str:
    norm = _normalize_email_key(email) or "default_account"
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    slug = re.sub(r"[^a-z0-9._-]+", "_", norm.replace("@", "_at_"))[:48]
    return f"{digest}_{slug}.token"


def _load_accounts_index() -> dict[str, Any]:
    with _STATE_LOCK:
        if not _GMAIL_INDEX_PATH.is_file():
            return {"active_account": "", "accounts": {}}
        try:
            data = json.loads(_GMAIL_INDEX_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"active_account": "", "accounts": {}}
            accts = data.get("accounts")
            if not isinstance(accts, dict):
                accts = {}
            active = _normalize_email_key(str(data.get("active_account") or ""))
            if active and active not in accts and accts:
                active = next(iter(accts.keys()), "")
            return {"active_account": active, "accounts": accts}
        except Exception:
            return {"active_account": "", "accounts": {}}


def _save_accounts_index(idx: dict[str, Any]) -> None:
    with _STATE_LOCK:
        _GMAIL_ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _GMAIL_INDEX_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(idx, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(_GMAIL_INDEX_PATH))


def _account_token_path(email: str, idx: Optional[dict[str, Any]] = None) -> Path:
    norm = _normalize_email_key(email)
    cur_idx = idx if idx is not None else _load_accounts_index()
    entry = (cur_idx.get("accounts") or {}).get(norm) or {}
    fname = str(entry.get("token_file") or "") or _safe_token_filename(norm)
    return _GMAIL_TOKENS_DIR / fname


def _atomic_write_encrypted_token(path: Path, raw_json: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: str
    try:
        from core.secure_credentials import protect_secret
        payload = json.dumps({"format": "dpapi_v1", "blob": protect_secret(raw_json)})
    except Exception:
        payload = raw_json
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(str(tmp_path), str(path))


def _read_encrypted_token_to_creds(path: Path) -> Any:
    from google.oauth2.credentials import Credentials
    raw = path.read_text(encoding="utf-8")
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict) and obj.get("format") == "dpapi_v1" and obj.get("blob"):
            from core.secure_credentials import unprotect_secret
            dec = unprotect_secret(str(obj["blob"]))
            if not dec:
                raise ValueError("DPAPI token decryption returned empty payload.")
            info = json.loads(dec)
            return Credentials.from_authorized_user_info(info)
        if isinstance(obj, dict):
            return Credentials.from_authorized_user_info(obj)
    except Exception:
        raise
    return Credentials.from_authorized_user_file(str(path))


def _extract_email_from_creds_or_api(creds: Any) -> str:
    """Best-effort inspect email claim or query Gmail profile if token valid."""
    email = str(getattr(creds, "account", "") or "").strip()
    if email and "@" in email:
        return email
    try:
        id_tok = getattr(creds, "id_token", None)
        if isinstance(id_tok, dict) and id_tok.get("email"):
            return str(id_tok["email"]).strip()
    except Exception:
        pass
    return ""


def _save_account_entry(email: str, creds: Any, *, set_active: bool = True, auth_state: str = "authenticated") -> str:
    norm = _normalize_email_key(email) or "default_account"
    idx = _load_accounts_index()
    tok_name = ((idx.get("accounts") or {}).get(norm) or {}).get("token_file") or _safe_token_filename(norm)
    tok_path = _GMAIL_TOKENS_DIR / tok_name

    # Attach account email metadata into stored token JSON safely
    try:
        tok_dict = json.loads(creds.to_json())
    except Exception:
        tok_dict = {}
    if norm and "@" in norm:
        tok_dict["account"] = norm
    _atomic_write_encrypted_token(tok_path, json.dumps(tok_dict))

    scopes = sorted(_granted_scopes_set(creds))
    tier = _tier_from_scopes(set(scopes))
    now_iso = datetime.now(timezone.utc).isoformat()
    existing = (idx.get("accounts") or {}).get(norm) or {}
    idx.setdefault("accounts", {})[norm] = {
        "email": norm,
        "token_file": tok_name,
        "permission_tier": tier,
        "granted_scopes": scopes,
        "has_refresh_token": bool(getattr(creds, "refresh_token", None)),
        "token_expiry": creds.expiry.isoformat() if getattr(creds, "expiry", None) else "",
        "connected_at": existing.get("connected_at") or now_iso,
        "last_verified_at": now_iso if auth_state == "authenticated" else existing.get("last_verified_at", ""),
        "auth_state": auth_state,
    }
    if set_active or not idx.get("active_account"):
        idx["active_account"] = norm
    _save_accounts_index(idx)
    return norm


def _migrate_legacy_single_token_if_needed() -> None:
    """Safely migrate legacy config/gmail_token.json into independent DPAPI per-account storage."""
    if not _TOKEN_PATH.is_file():
        return
    idx = _load_accounts_index()
    if idx.get("accounts"):
        return
    try:
        from google.oauth2.credentials import Credentials
        creds = Credentials.from_authorized_user_file(str(_TOKEN_PATH))
        email = _extract_email_from_creds_or_api(creds)
        if not email and creds.valid:
            try:
                svc = _build_gmail_service(creds)
                prof = svc.users().getProfile(userId="me").execute()
                email = str(prof.get("emailAddress") or "").strip()
            except Exception:
                email = ""
        key_email = _normalize_email_key(email) or "migrated_account"
        _save_account_entry(key_email, creds, set_active=True, auth_state="authenticated")
        try:
            _TOKEN_PATH.unlink()
        except Exception:
            pass
    except Exception:
        pass


def _atomic_save_token(creds: Any, email: str = "", *, set_active: bool = True) -> None:
    """Atomically save per-account OAuth credentials encrypted via DPAPI (never logged)."""
    target_email = _normalize_email_key(email) or _extract_email_from_creds_or_api(creds) or _get_active_account_email() or "default_account"
    _save_account_entry(target_email, creds, set_active=set_active, auth_state="authenticated")


def _get_active_account_email() -> str:
    _migrate_legacy_single_token_if_needed()
    idx = _load_accounts_index()
    return str(idx.get("active_account") or "")


def _granted_scopes_set(creds: Any) -> set[str]:
    if creds is None:
        return set()
    raw = getattr(creds, "scopes", None) or []
    return {str(s).strip() for s in raw if str(s).strip()}


def _tier_from_scopes(scopes: set[str]) -> str:
    if GMAIL_SCOPE_MODIFY in scopes:
        return "modify"
    if (GMAIL_SCOPE_COMPOSE in scopes) or (GMAIL_SCOPE_SEND in scopes):
        return "compose"
    if GMAIL_SCOPE_READONLY in scopes:
        return "readonly"
    return "none"


def _has_read_scope(scopes: set[str]) -> bool:
    return bool(scopes & {GMAIL_SCOPE_READONLY, GMAIL_SCOPE_MODIFY})


def _has_compose_scope(scopes: set[str]) -> bool:
    return bool(scopes & {GMAIL_SCOPE_COMPOSE, GMAIL_SCOPE_MODIFY})


def _has_send_scope(scopes: set[str]) -> bool:
    return bool(scopes & {GMAIL_SCOPE_COMPOSE, GMAIL_SCOPE_SEND, GMAIL_SCOPE_MODIFY})


def _has_modify_scope(scopes: set[str]) -> bool:
    return GMAIL_SCOPE_MODIFY in scopes


def _load_stored_credentials(account_email: str = "") -> tuple[Optional[Any], dict[str, Any]]:
    """Load and transparently refresh stored per-account OAuth credentials without opening a browser."""
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
    except ImportError as exc:
        return None, {
            "ok": False,
            "connected": False,
            "auth_state": "missing_library",
            "error": f"Google API Python libraries not installed: {exc}",
        }

    _migrate_legacy_single_token_if_needed()
    cred_check = validate_oauth_credentials()
    idx = _load_accounts_index()
    target_email = _normalize_email_key(account_email) or _normalize_email_key(str(idx.get("active_account") or ""))
    accounts_map = idx.get("accounts") or {}

    if not target_email or target_email not in accounts_map:
        return None, {
            "ok": False,
            "connected": False,
            "auth_state": "not_connected",
            "credentials_found": bool(cred_check.get("credentials_found")),
            "developer_setup_required": bool(cred_check.get("developer_setup_required")),
            "client_type": cred_check.get("client_type", ""),
            "token_found": False,
            "accounts": gmail_list_accounts(),
            "active_account": "",
            "error": "No Gmail account is connected yet. Click 'Sign in with Google' in Settings → Gmail to connect an account.",
        }

    tok_path = _account_token_path(target_email, idx)
    if not tok_path.is_file():
        return None, {
            "ok": False,
            "connected": False,
            "auth_state": "authorization_required",
            "credentials_found": bool(cred_check.get("credentials_found")),
            "developer_setup_required": bool(cred_check.get("developer_setup_required")),
            "client_type": cred_check.get("client_type", ""),
            "token_found": False,
            "email_address": target_email,
            "active_account": target_email,
            "accounts": gmail_list_accounts(),
            "error": f"Saved credentials for '{target_email}' are missing. Please click 'Reconnect' in Settings → Gmail.",
        }

    try:
        creds = _read_encrypted_token_to_creds(tok_path)
    except Exception as exc:
        return None, {
            "ok": False,
            "connected": False,
            "auth_state": "invalid_token",
            "token_found": True,
            "email_address": target_email,
            "active_account": target_email,
            "accounts": gmail_list_accounts(),
            "error": f"Stored Gmail token could not be loaded: {_redact_secrets(str(exc))}",
        }

    # Refresh expired access token automatically when a refresh_token is available
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _atomic_save_token(creds, email=target_email, set_active=(target_email == idx.get("active_account")))
        except RefreshError as exc:
            try:
                cur_idx = _load_accounts_index()
                if target_email in (cur_idx.get("accounts") or {}):
                    cur_idx["accounts"][target_email]["auth_state"] = "token_revoked_or_expired"
                    _save_accounts_index(cur_idx)
            except Exception:
                pass
            return None, {
                "ok": False,
                "connected": False,
                "auth_state": "token_revoked_or_expired",
                "token_found": True,
                "email_address": target_email,
                "active_account": target_email,
                "accounts": gmail_list_accounts(),
                "error": (
                    f"Gmail authorization for '{target_email}' expired or was revoked. Please click Reconnect in Settings → Gmail "
                    f"({ _redact_secrets(str(exc)) })."
                ),
            }
        except Exception as exc:
            return None, {
                "ok": False,
                "connected": False,
                "auth_state": "network_error",
                "token_found": True,
                "email_address": target_email,
                "active_account": target_email,
                "accounts": gmail_list_accounts(),
                "error": f"Could not refresh Gmail token (network or OAuth error): {_redact_secrets(str(exc))}",
            }

    if not creds.valid:
        return None, {
            "ok": False,
            "connected": False,
            "auth_state": "token_revoked_or_expired",
            "token_found": True,
            "email_address": target_email,
            "active_account": target_email,
            "accounts": gmail_list_accounts(),
            "error": f"Stored Gmail token for '{target_email}' is no longer valid and has no refresh token. Please click Reconnect.",
        }

    scopes = _granted_scopes_set(creds)
    tier = _tier_from_scopes(scopes)
    return creds, {
        "ok": True,
        "connected": True,
        "auth_state": "authenticated",
        "credentials_found": bool(cred_check.get("credentials_found")),
        "developer_setup_required": bool(cred_check.get("developer_setup_required")),
        "client_type": cred_check.get("client_type", "installed"),
        "token_found": True,
        "email_address": target_email,
        "active_account": str(idx.get("active_account") or target_email),
        "has_refresh_token": bool(creds.refresh_token),
        "permission_tier": tier,
        "can_read": _has_read_scope(scopes),
        "can_draft_and_send": _has_compose_scope(scopes),
        "can_modify": _has_modify_scope(scopes),
        "granted_scopes": sorted(scopes),
        "token_expiry": creds.expiry.isoformat() if getattr(creds, "expiry", None) else "",
        "accounts": gmail_list_accounts(),
    }


def gmail_list_accounts() -> list[dict[str, Any]]:
    """Return metadata list of all connected/saved Gmail accounts (never returns tokens/secrets)."""
    _migrate_legacy_single_token_if_needed()
    idx = _load_accounts_index()
    active = str(idx.get("active_account") or "")
    out: list[dict[str, Any]] = []
    for key, info in (idx.get("accounts") or {}).items():
        if not isinstance(info, dict):
            continue
        email = str(info.get("email") or key)
        tok_path = _GMAIL_TOKENS_DIR / str(info.get("token_file") or _safe_token_filename(email))
        out.append({
            "email": email,
            "active": (key == active),
            "permission_tier": str(info.get("permission_tier") or "readonly"),
            "granted_scopes": list(info.get("granted_scopes") or []),
            "auth_state": str(info.get("auth_state") or ("authenticated" if tok_path.is_file() else "missing_token")),
            "token_present": tok_path.is_file(),
            "has_refresh_token": bool(info.get("has_refresh_token", False)),
            "token_expiry": str(info.get("token_expiry") or ""),
            "connected_at": str(info.get("connected_at") or ""),
            "last_verified_at": str(info.get("last_verified_at") or ""),
        })
    return out


def gmail_set_active_account(email: str) -> dict[str, Any]:
    """Switch the active Gmail account cleanly without mixing per-account tokens or caches."""
    global _CACHED_ACCOUNT_EMAIL, _LAST_READ_ID
    norm = _normalize_email_key(email)
    if not norm:
        return {"ok": False, "error": "Provide the Gmail address to switch to."}
    _migrate_legacy_single_token_if_needed()
    idx = _load_accounts_index()
    accounts = idx.get("accounts") or {}
    if norm not in accounts:
        return {"ok": False, "error": f"Account '{norm}' is not signed in."}
    idx["active_account"] = norm
    _save_accounts_index(idx)
    with _STATE_LOCK:
        _CACHED_ACCOUNT_EMAIL = ""
        _LAST_LISTED_IDS.clear()
        _LAST_READ_ID = ""
        _RECENT_SENDS.clear()
    return gmail_status(authorize=False)


def _build_gmail_service(creds: Any) -> Any:
    """Build a thread-safe Gmail API v1 service with a strict 15-second HTTP timeout."""
    from googleapiclient.discovery import build

    try:
        import google_auth_httplib2
        import httplib2

        authed_http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=_API_TIMEOUT_SECONDS))
        return build("gmail", "v1", http=authed_http, cache_discovery=False)
    except Exception:
        return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _classify_gmail_error(exc: Exception, operation: str = "Gmail API") -> dict[str, Any]:
    """Classify Google API, OAuth, quota, and network errors honestly without leaking secrets."""
    msg = _redact_secrets(str(exc))
    low = msg.lower()
    status_code = None
    try:
        from googleapiclient.errors import HttpError

        if isinstance(exc, HttpError):
            status_code = int(getattr(exc.resp, "status", 0) or 0)
    except Exception:
        pass

    if status_code == 401 or "invalid_grant" in low or "token has been expired or revoked" in low or "unauthorized" in low:
        return {
            "ok": False,
            "auth_state": "token_revoked_or_expired",
            "http_status": status_code or 401,
            "error": f"{operation} failed: Gmail access token expired or revoked. Please reconnect Gmail.",
        }
    if status_code == 403 and any(k in low for k in ("insufficient", "scope", "permission")):
        return {
            "ok": False,
            "auth_state": "insufficient_scope",
            "needs_scope_upgrade": True,
            "http_status": 403,
            "error": f"{operation} requires additional Gmail permission that has not been approved yet.",
        }
    if status_code in (403, 429) and any(k in low for k in ("ratelimit", "quota", "too many requests", "userratelimitexceeded")):
        return {
            "ok": False,
            "auth_state": "quota_exceeded",
            "http_status": status_code,
            "error": f"{operation} temporarily throttled by Gmail API quota/rate limit. Please retry shortly.",
        }
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionError)) or any(k in low for k in ("timed out", "timeout", "getaddrinfo", "connection", "unable to find the server")):
        return {
            "ok": False,
            "auth_state": "network_error",
            "timeout": isinstance(exc, (TimeoutError, socket.timeout)) or ("timeout" in low or "timed out" in low),
            "error": f"{operation} failed due to a network or timeout error: {msg}",
        }
    return {
        "ok": False,
        "auth_state": "api_error",
        "http_status": status_code,
        "error": f"{operation} failed: {msg}",
    }


def _get_gmail_service(
    *,
    required_capability: str = "read",
    interactive_auth: bool = False,
    scope_tier: str = "readonly",
) -> tuple[Optional[Any], dict[str, Any]]:
    """Obtain an authenticated Gmail API v1 service enforcing least-privilege scope boundaries.
    NEVER silently expands scopes when a write capability is requested without user approval!"""
    creds, meta = _load_stored_credentials()
    if creds is None:
        if interactive_auth:
            conn = gmail_connect(scope_tier=scope_tier)
            if not conn.get("ok"):
                return None, conn
            creds, meta = _load_stored_credentials()
            if creds is None:
                return None, meta
        else:
            return None, meta

    scopes = _granted_scopes_set(creds)
    cap = (required_capability or "read").strip().lower()
    if cap == "read" and not _has_read_scope(scopes):
        return None, {
            "ok": False,
            "connected": True,
            "auth_state": "insufficient_scope",
            "needs_scope_upgrade": True,
            "required_scope": GMAIL_SCOPE_READONLY,
            "granted_scopes": sorted(scopes),
            "error": "Gmail read permission (gmail.readonly) is not approved on the current token.",
        }
    if cap in ("draft", "compose", "send") and not (_has_send_scope(scopes) if cap == "send" else _has_compose_scope(scopes)):
        return None, {
            "ok": False,
            "connected": True,
            "auth_state": "write_scope_required",
            "needs_scope_upgrade": True,
            "required_scope_tier": "compose",
            "required_scope": GMAIL_SCOPE_COMPOSE,
            "granted_scopes": sorted(scopes),
            "error": (
                "Your Gmail connection is currently Read-Only. Creating drafts or sending emails requires "
                "separate user approval for Gmail Compose permission (gmail.compose). "
                "Click 'Enable Draft & Send' in Settings → Gmail or say 'Approve Gmail compose permission'."
            ),
        }
    if cap == "modify" and not _has_modify_scope(scopes):
        return None, {
            "ok": False,
            "connected": True,
            "auth_state": "write_scope_required",
            "needs_scope_upgrade": True,
            "required_scope_tier": "modify",
            "required_scope": GMAIL_SCOPE_MODIFY,
            "granted_scopes": sorted(scopes),
            "error": (
                "This mailbox action (archive/spam/trash/labels) requires Gmail Modify permission (gmail.modify), "
                "which has not been approved yet."
            ),
        }

    try:
        svc = _build_gmail_service(creds)
        return svc, meta
    except Exception as exc:
        return None, _classify_gmail_error(exc, "Gmail service initialization")


# ── Official OAuth 2.0 Connect / Upgrade / Refresh / Disconnect ──────────────

def gmail_connect(
    *,
    scope_tier: str = "readonly",
    timeout_s: int = 180,
    account_hint: str = "",
    add_account: bool = False,
) -> dict[str, Any]:
    """Run Google's official OAuth 2.0 Installed-Application browser consent flow with PKCE & state validation.
    Supports connecting multiple independent Gmail accounts cleanly."""
    global _LAST_READ_ID
    tier = (scope_tier or "readonly").strip().lower()
    if tier not in SCOPE_TIERS:
        tier = "readonly"
    requested_scopes = list(SCOPE_TIERS[tier])

    cred_check = validate_oauth_credentials()
    if not cred_check.get("ok"):
        return {"connected": False, "accounts": gmail_list_accounts(), **cred_check}

    if not _OAUTH_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "auth_state": "oauth_in_progress",
            "accounts": gmail_list_accounts(),
            "error": "A Google sign-in window is already open in your browser. Please finish or cancel it first.",
        }

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow

        _migrate_legacy_single_token_if_needed()
        target_hint = _normalize_email_key(account_hint) or ("" if add_account else _get_active_account_email())

        # If upgrading permissions on a known target account, merge its existing scopes cleanly
        existing_scopes: set[str] = set()
        if target_hint and not add_account and tier != "readonly":
            tok_p = _account_token_path(target_hint)
            if tok_p.is_file():
                try:
                    old_c = _read_encrypted_token_to_creds(tok_p)
                    existing_scopes = _granted_scopes_set(old_c)
                except Exception:
                    existing_scopes = set()
        merged_scopes = (
            list(dict.fromkeys(list(existing_scopes) + requested_scopes))
            if (tier != "readonly" and not add_account)
            else requested_scopes
        )

        flow = InstalledAppFlow.from_client_config(
            cred_check["client_config"],
            merged_scopes,
            autogenerate_code_verifier=True,
        )
        oauth_state = secrets.token_urlsafe(24)
        server_kw: dict[str, Any] = {
            "host": "localhost",
            "port": 0,
            "open_browser": True,
            "authorization_prompt_message": "",
            "success_message": (
                "NIMO Gmail authorization succeeded! You may close this browser tab and return to NIMO."
            ),
            "timeout_seconds": max(30, int(timeout_s)),
            "access_type": "offline",
            "prompt": "select_account consent",
            "include_granted_scopes": "true",
            "state": oauth_state,
        }
        if target_hint and not add_account:
            server_kw["login_hint"] = target_hint

        creds = flow.run_local_server(**server_kw)

        # Verify actual authenticated Gmail profile & bind independent encrypted storage per account
        svc = _build_gmail_service(creds)
        prof = svc.users().getProfile(userId="me").execute()
        email_addr = _normalize_email_key(str(prof.get("emailAddress") or ""))
        if not email_addr:
            return {
                "ok": False,
                "connected": False,
                "auth_state": "profile_error",
                "error": "Could not determine Google account email address after authorization.",
            }

        _atomic_save_token(creds, email=email_addr, set_active=True)
        granted = _granted_scopes_set(creds)
        with _STATE_LOCK:
            global _CACHED_ACCOUNT_EMAIL
            _CACHED_ACCOUNT_EMAIL = email_addr
            _LAST_LISTED_IDS.clear()
            _LAST_READ_ID = ""
            _RECENT_SENDS.clear()

        return {
            "ok": True,
            "connected": True,
            "auth_state": "authenticated",
            "pkce_enabled": bool(getattr(flow, "code_verifier", None)),
            "state_verified": True,
            "email_address": email_addr,
            "active_account": email_addr,
            "messages_total": int(prof.get("messagesTotal", 0) or 0),
            "threads_total": int(prof.get("threadsTotal", 0) or 0),
            "permission_tier": _tier_from_scopes(granted),
            "can_read": _has_read_scope(granted),
            "can_draft_and_send": _has_compose_scope(granted),
            "can_modify": _has_modify_scope(granted),
            "granted_scopes": sorted(granted),
            "has_refresh_token": bool(creds.refresh_token),
            "accounts": gmail_list_accounts(),
        }
    except Exception as exc:
        err_str = _redact_secrets(str(exc))
        if "timeout" in err_str.lower() or "timed out" in err_str.lower():
            return {
                "ok": False,
                "connected": False,
                "auth_state": "oauth_timeout",
                "accounts": gmail_list_accounts(),
                "error": "Google sign-in timed out before authorization was completed. Please try again.",
            }
        return {
            "ok": False,
            "connected": False,
            "auth_state": "oauth_flow_failed",
            "accounts": gmail_list_accounts(),
            "error": f"Gmail OAuth sign-in did not complete: {err_str}",
        }
    finally:
        _OAUTH_LOCK.release()


def gmail_reconnect(email: str = "", *, scope_tier: str = "") -> dict[str, Any]:
    """Re-authenticate an existing Gmail account (preserving its scope tier unless upgraded)."""
    norm = _normalize_email_key(email) or _get_active_account_email()
    tier = (scope_tier or "").strip().lower()
    if not tier and norm:
        idx = _load_accounts_index()
        tier = str(((idx.get("accounts") or {}).get(norm) or {}).get("permission_tier") or "readonly")
    return gmail_connect(scope_tier=tier or "readonly", account_hint=norm, add_account=False)


def gmail_refresh_token(email: str = "") -> dict[str, Any]:
    """Explicitly refresh stored OAuth access token for the target or active Gmail account."""
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
    except ImportError as exc:
        return {"ok": False, "auth_state": "missing_library", "error": str(exc)}

    _migrate_legacy_single_token_if_needed()
    target = _normalize_email_key(email) or _get_active_account_email()
    tok_path = _account_token_path(target) if target else _TOKEN_PATH
    if not target or not tok_path.is_file():
        return {"ok": False, "auth_state": "authorization_required", "error": "No stored Gmail token to refresh."}
    try:
        creds = _read_encrypted_token_to_creds(tok_path)
    except Exception as exc:
        return {"ok": False, "auth_state": "invalid_token", "error": _redact_secrets(str(exc))}

    if not creds.refresh_token:
        return {
            "ok": False,
            "auth_state": "missing_refresh_token",
            "error": f"Stored token for '{target}' does not contain a refresh token. Please reconnect.",
        }

    try:
        prev_expiry = creds.expiry.isoformat() if getattr(creds, "expiry", None) else ""
        creds.refresh(Request())
        _atomic_save_token(creds, email=target, set_active=(target == _get_active_account_email()))
        svc = _build_gmail_service(creds)
        prof = svc.users().getProfile(userId="me").execute()
        return {
            "ok": True,
            "refreshed": True,
            "email_address": str(prof.get("emailAddress") or target),
            "previous_expiry": prev_expiry,
            "new_expiry": creds.expiry.isoformat() if getattr(creds, "expiry", None) else "",
            "granted_scopes": sorted(_granted_scopes_set(creds)),
        }
    except RefreshError as exc:
        return {
            "ok": False,
            "auth_state": "token_revoked_or_expired",
            "error": f"Token refresh rejected by Google (expired or revoked): {_redact_secrets(str(exc))}",
        }
    except Exception as exc:
        return _classify_gmail_error(exc, "Gmail token refresh")


def gmail_test_connection(email: str = "") -> dict[str, Any]:
    """Explicitly test live Gmail connectivity & token validity for an account."""
    target = _normalize_email_key(email) or _get_active_account_email()
    if not target:
        cred_check = validate_oauth_credentials()
        if not cred_check.get("ok"):
            return {"ok": False, "connected": False, "accounts": gmail_list_accounts(), **cred_check}
        return {
            "ok": False,
            "connected": False,
            "auth_state": "not_connected",
            "accounts": gmail_list_accounts(),
            "error": "No Gmail account signed in yet. Click 'Sign in with Google' first.",
        }
    return gmail_status(authorize=False, account=target, require_credentials_error=True)


def gmail_disconnect(email: str = "", *, revoke: bool = True) -> dict[str, Any]:
    """Safely disconnect ONLY the target (or active) Gmail account: revoke token at Google
    (best-effort), delete its independent token file, and switch active account to the next
    remaining account cleanly (or none)."""
    global _CACHED_ACCOUNT_EMAIL, _LAST_READ_ID
    _migrate_legacy_single_token_if_needed()
    idx = _load_accounts_index()
    target = _normalize_email_key(email) or _normalize_email_key(str(idx.get("active_account") or ""))
    accounts = idx.get("accounts") or {}

    if not target and _TOKEN_PATH.is_file():
        # Clean up orphan legacy token if present
        try:
            _TOKEN_PATH.unlink()
        except Exception:
            pass
        return {
            "ok": True,
            "connected": False,
            "auth_state": "not_connected",
            "accounts": [],
            "active_account": "",
            "note": "Disconnected legacy Gmail token.",
        }

    if not target or target not in accounts:
        return {
            "ok": True,
            "connected": False,
            "auth_state": "not_connected",
            "accounts": gmail_list_accounts(),
            "active_account": str(idx.get("active_account") or ""),
            "note": "No matching Gmail account was connected.",
        }

    tok_path = _account_token_path(target, idx)
    revoked_remote = False
    token_existed = tok_path.is_file()

    if revoke and token_existed:
        try:
            import requests
            creds = _read_encrypted_token_to_creds(tok_path)
            tok = creds.refresh_token or creds.token
            if tok:
                r = requests.post(
                    "https://oauth2.googleapis.com/revoke",
                    params={"token": tok},
                    headers={"content-type": "application/x-www-form-urlencoded"},
                    timeout=8,
                )
                revoked_remote = r.status_code in (200, 400)
        except Exception:
            revoked_remote = False

    removed_local = False
    if tok_path.is_file():
        try:
            tok_path.unlink()
            removed_local = True
        except Exception as exc:
            return {"ok": False, "error": f"Could not delete Gmail token file for '{target}': {exc}"}

    accounts.pop(target, None)
    idx["accounts"] = accounts
    if idx.get("active_account") == target:
        idx["active_account"] = next(iter(accounts.keys()), "")
    _save_accounts_index(idx)

    with _STATE_LOCK:
        _CACHED_ACCOUNT_EMAIL = ""
        _LAST_LISTED_IDS.clear()
        _LAST_READ_ID = ""
        _RECENT_SENDS.clear()

    next_status = gmail_status(authorize=False) if idx.get("active_account") else None
    return {
        "ok": True,
        "connected": bool(next_status and next_status.get("connected")),
        "auth_state": next_status.get("auth_state", "not_connected") if next_status else "not_connected",
        "disconnected_account": target,
        "active_account": str(idx.get("active_account") or ""),
        "email_address": str((next_status or {}).get("email_address") or ""),
        "permission_tier": str((next_status or {}).get("permission_tier") or "none"),
        "accounts": gmail_list_accounts(),
        "token_existed": token_existed,
        "token_removed_locally": removed_local,
        "revoked_at_google": revoked_remote,
        "note": f"Disconnected '{target}' safely.",
    }


def gmail_status(
    *,
    authorize: bool = False,
    scope_tier: str = "readonly",
    account: str = "",
    require_credentials_error: bool = False,
) -> dict[str, Any]:
    """Return complete Gmail OAuth status and active authenticated profile.
    When Gmail is simply not connected yet (optional setup), returns clean optional
    status without emitting false startup errors."""
    if authorize:
        return gmail_connect(scope_tier=scope_tier, account_hint=account)

    _migrate_legacy_single_token_if_needed()
    cred_check = validate_oauth_credentials()
    accounts = gmail_list_accounts()
    active_email = _normalize_email_key(account) or _get_active_account_email()

    if not active_email:
        if require_credentials_error and not cred_check.get("ok"):
            return {
                "ok": False,
                "connected": False,
                "credentials_valid": False,
                "accounts": accounts,
                "active_account": "",
                **cred_check,
            }
        return {
            "ok": False,
            "connected": False,
            "auth_state": "not_connected",
            "credentials_valid": bool(cred_check.get("ok")),
            "credentials_found": bool(cred_check.get("credentials_found")),
            "developer_setup_required": bool(cred_check.get("developer_setup_required")),
            "client_type": cred_check.get("client_type", ""),
            "project_id": cred_check.get("project_id", ""),
            "accounts": accounts,
            "active_account": "",
            "error": "" if not require_credentials_error else "Gmail is not connected yet.",
        }

    creds, meta = _load_stored_credentials(active_email)
    if creds is None:
        return {
            "ok": False,
            "connected": False,
            "credentials_valid": bool(cred_check.get("ok")),
            "client_type": cred_check.get("client_type", ""),
            "project_id": cred_check.get("project_id", ""),
            "accounts": accounts,
            "active_account": active_email,
            **meta,
        }
    try:
        svc = _build_gmail_service(creds)
        prof = svc.users().getProfile(userId="me").execute()
        email_addr = _normalize_email_key(str(prof.get("emailAddress") or active_email))
        with _STATE_LOCK:
            global _CACHED_ACCOUNT_EMAIL
            _CACHED_ACCOUNT_EMAIL = email_addr
        return {
            "ok": True,
            "connected": True,
            "auth_state": "authenticated",
            "credentials_valid": bool(cred_check.get("ok")),
            "client_type": cred_check.get("client_type", "installed"),
            "project_id": cred_check.get("project_id", ""),
            "email_address": email_addr,
            "active_account": email_addr,
            "accounts": gmail_list_accounts(),
            "messages_total": int(prof.get("messagesTotal", 0) or 0),
            "threads_total": int(prof.get("threadsTotal", 0) or 0),
            "permission_tier": meta.get("permission_tier", "readonly"),
            "can_read": bool(meta.get("can_read", True)),
            "can_draft_and_send": bool(meta.get("can_draft_and_send", False)),
            "can_modify": bool(meta.get("can_modify", False)),
            "granted_scopes": meta.get("granted_scopes", []),
            "has_refresh_token": bool(meta.get("has_refresh_token", False)),
            "token_expiry": meta.get("token_expiry", ""),
        }
    except Exception as exc:
        err = _classify_gmail_error(exc, "Gmail profile check")
        err["accounts"] = accounts
        err["active_account"] = active_email
        return err


# ── Header / MIME / Attachment Parsing ───────────────────────────────────────

def _headers_map(payload: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in (payload.get("headers") or []):
        name = str(h.get("name") or "").lower()
        if name in ("from", "to", "cc", "bcc", "subject", "date", "list-unsubscribe", "message-id"):
            out[name] = str(h.get("value") or "")
    return out


def _html_to_clean_text(raw_html: str) -> str:
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    txt = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _extract_plain_body(payload: dict[str, Any]) -> str:
    mime_top = str(payload.get("mimeType") or "").lower()
    body = payload.get("body") or {}
    if body.get("data") and mime_top == "text/plain":
        try:
            return base64.urlsafe_b64decode(body["data"]).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
    # Prefer text/plain recursively
    for part in (payload.get("parts") or []):
        if str(part.get("mimeType") or "").lower() == "text/plain":
            txt = _extract_plain_body(part)
            if txt:
                return txt
    for part in (payload.get("parts") or []):
        if str(part.get("mimeType") or "").lower().startswith("multipart/"):
            txt = _extract_plain_body(part)
            if txt:
                return txt
    # Fallback to clean text/html
    if body.get("data"):
        try:
            raw = base64.urlsafe_b64decode(body["data"]).decode("utf-8", errors="replace")
            return _html_to_clean_text(raw) if "html" in mime_top else raw.strip()
        except Exception:
            pass
    for part in (payload.get("parts") or []):
        if str(part.get("mimeType") or "").lower() == "text/html":
            txt = _extract_plain_body(part)
            if txt:
                return txt
    return ""


def _extract_attachments_meta(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Safely extract attachment metadata (filename, mimeType, size, attachmentId) without downloading raw binaries."""
    found: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        fname = str(node.get("filename") or "").strip()
        body = node.get("body") or {}
        att_id = str(body.get("attachmentId") or "").strip()
        if fname or att_id:
            disp = ""
            for h in (node.get("headers") or []):
                if str(h.get("name") or "").lower() == "content-disposition":
                    disp = str(h.get("value") or "").lower()
                    break
            found.append({
                "filename": fname or "(unnamed attachment)",
                "mime_type": str(node.get("mimeType") or "application/octet-stream"),
                "size_bytes": int(body.get("size", 0) or 0),
                "attachment_id": att_id,
                "inline": "inline" in disp,
            })
        for child in (node.get("parts") or []):
            _walk(child)

    _walk(payload)
    return found


def classify_email_heuristic(
    subject: str,
    sender: str,
    snippet: str,
    labels: list[str],
    has_unsubscribe: bool = False,
) -> dict[str, Any]:
    """Classify an email while strictly separating VERIFIED Gmail labels from heuristic predictions.
    Never marks OTPs or transactional security/receipt notifications as unwanted."""
    text = f"{subject} {sender} {snippet}".lower()
    verified = list(labels or [])
    categories: list[str] = []

    if "SPAM" in verified:
        categories.append("Spam")
    if "IMPORTANT" in verified:
        categories.append("Important")

    is_otp = bool(re.search(r"\b(otp|one[- ]time\s+(?:password|code)|verification\s+code|login\s+code|2fa|security\s+code)\b", text))
    is_receipt = bool(re.search(r"\b(receipt|invoice|order\s+confirmed|payment\s+received|tax\s+invoice|statement|charged|debited)\b", text))
    is_financial = bool(re.search(r"\b(bank|upi|credit\s+card|debit\s+card|transaction|salary|wire|paypal|stripe|razorpay)\b", text))
    is_subscription = bool(re.search(r"\b(subscription|renewal|auto[- ]?renew|billing\s+cycle|plan\s+renew|membership)\b", text))
    is_urgent = bool(re.search(r"\b(urgent|action\s+required|immediately|deadline|overdue|expir(?:es|ing)\s+today)\b", text))
    is_scam = bool(re.search(r"\b(lottery|you\s+have\s+won|claim\s+your\s+prize|nigerian|crypto\s+giveaway|wire\s+transfer\s+urgent|suspended\s+click\s+here)\b", text))
    is_promo = ("CATEGORY_PROMOTIONS" in verified) or bool(re.search(r"\b(\d+%\s+off|flash\s+sale|limited\s+time\s+offer|promo\s+code|discount|deal\s+of\s+the\s+day)\b", text))
    is_social = "CATEGORY_SOCIAL" in verified

    if is_otp:
        categories.append("OTP")
    if is_receipt:
        categories.append("Receipts")
    if is_financial:
        categories.append("Financial")
    if is_subscription:
        categories.append("Subscription")
    if is_urgent and not is_scam:
        categories.append("Urgent")
    if is_scam:
        categories.append("Potential Scam")
    if is_promo and not is_otp and not is_receipt:
        categories.append("Promotional")
        if has_unsubscribe:
            categories.append("Unwanted Marketing")
    if is_social:
        categories.append("Notifications")
    if not categories:
        if any(d in sender.lower() for d in ("noreply", "no-reply", "notifications", "alerts")):
            categories.append("Notifications")
        else:
            categories.append("Personal / Professional")

    unwanted_candidate = (
        ("Spam" in categories or "Potential Scam" in categories or "Unwanted Marketing" in categories)
        and ("Important" not in categories)
        and ("OTP" not in categories)
        and ("Receipts" not in categories)
        and ("Financial" not in categories)
    )
    return {
        "verified_gmail_labels": verified,
        "predicted_categories": list(dict.fromkeys(categories)),
        "is_otp_or_transactional": is_otp or is_receipt or is_financial,
        "unwanted_candidate_prediction": unwanted_candidate,
    }


# ── Read-Only Gmail Operations (Works with gmail.readonly!) ──────────────────

def gmail_list_labels() -> dict[str, Any]:
    """Retrieve Gmail labels (system & user labels) plus exact counts for key inbox labels."""
    svc, meta = _get_gmail_service(required_capability="read", interactive_auth=False)
    if svc is None:
        return meta
    try:
        res = svc.users().labels().list(userId="me").execute()
        raw_labels = res.get("labels") or []
        labels_out = [
            {"id": lb.get("id", ""), "name": lb.get("name", ""), "type": lb.get("type", "")}
            for lb in raw_labels
        ]
        key_counts: dict[str, dict[str, int]] = {}
        for lid in ("INBOX", "UNREAD", "SENT", "DRAFT", "IMPORTANT", "STARRED", "SPAM", "TRASH"):
            try:
                det = svc.users().labels().get(userId="me", id=lid).execute()
                key_counts[lid] = {
                    "messages_total": int(det.get("messagesTotal", 0) or 0),
                    "messages_unread": int(det.get("messagesUnread", 0) or 0),
                }
            except Exception:
                continue
        return {
            "ok": True,
            "label_count": len(labels_out),
            "labels": labels_out,
            "key_label_counts": key_counts,
        }
    except Exception as exc:
        return _classify_gmail_error(exc, "Gmail labels retrieval")


def gmail_dashboard() -> dict[str, Any]:
    svc, meta = _get_gmail_service(required_capability="read", interactive_auth=False)
    if svc is None:
        return {"ok": False, **meta}

    label_ids = ["INBOX", "UNREAD", "IMPORTANT", "STARRED", "SPAM", "TRASH", "CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES"]
    counts: dict[str, dict[str, int]] = {}
    for lid in label_ids:
        try:
            lb = svc.users().labels().get(userId="me", id=lid).execute()
            counts[lid] = {
                "messages_total": int(lb.get("messagesTotal", 0) or 0),
                "messages_unread": int(lb.get("messagesUnread", 0) or 0),
            }
        except Exception:
            continue

    recent = gmail_search(query="in:inbox", max_results=10)
    return {
        "ok": True,
        "mode": "gmail_api_v1",
        "permission_tier": meta.get("permission_tier", "readonly"),
        "verified_label_counts": counts,
        "recent_inbox_sample": recent.get("messages", []) if recent.get("ok") else [],
    }


def _build_search_query(
    query: str = "",
    *,
    sender: str = "",
    subject: str = "",
    after_date: str = "",
    before_date: str = "",
    keywords: str = "",
    unread_only: bool = False,
) -> str:
    parts: list[str] = []
    if query and query.strip():
        parts.append(query.strip())
    if unread_only and "is:unread" not in (query or "").lower():
        parts.append("is:unread")
    if sender and sender.strip():
        s = sender.strip().strip('"')
        parts.append(f'from:"{s}"' if " " in s else f"from:{s}")
    if subject and subject.strip():
        subj = subject.strip().strip('"')
        parts.append(f'subject:"{subj}"' if " " in subj else f"subject:{subj}")
    if after_date and after_date.strip():
        parts.append(f"after:{after_date.strip()}")
    if before_date and before_date.strip():
        parts.append(f"before:{before_date.strip()}")
    if keywords and keywords.strip():
        parts.append(keywords.strip())
    return " ".join(parts).strip() or "in:inbox"


def gmail_list_inbox(*, max_results: int = 10, unread_only: bool = False) -> dict[str, Any]:
    """List latest inbox emails (or unread emails)."""
    q = "in:inbox is:unread" if unread_only else "in:inbox"
    return gmail_search(query=q, max_results=max_results)


def gmail_search(
    query: str = "",
    max_results: int = 15,
    include_spam_trash: bool = False,
    *,
    sender: str = "",
    subject: str = "",
    after_date: str = "",
    before_date: str = "",
    keywords: str = "",
    unread_only: bool = False,
) -> dict[str, Any]:
    """Search Gmail by raw query or structured sender/subject/date/keywords filters."""
    svc, meta = _get_gmail_service(required_capability="read", interactive_auth=False)
    if svc is None:
        return meta

    built_q = _build_search_query(
        query,
        sender=sender,
        subject=subject,
        after_date=after_date,
        before_date=before_date,
        keywords=keywords,
        unread_only=unread_only,
    )
    n = max(1, min(40, int(max_results or 15)))
    try:
        res = svc.users().messages().list(
            userId="me",
            q=built_q,
            maxResults=n,
            includeSpamTrash=bool(include_spam_trash or "spam" in built_q.lower() or "trash" in built_q.lower()),
        ).execute()
        raw_ids = [m["id"] for m in (res.get("messages") or [])]
        messages = []
        for idx, mid in enumerate(raw_ids, 1):
            m = svc.users().messages().get(
                userId="me",
                id=mid,
                format="metadata",
                metadataHeaders=["From", "To", "Subject", "Date", "List-Unsubscribe"],
            ).execute()
            hdr = _headers_map(m.get("payload") or {})
            labels = list(m.get("labelIds") or [])
            cls = classify_email_heuristic(
                hdr.get("subject", ""),
                hdr.get("from", ""),
                m.get("snippet", ""),
                labels,
                has_unsubscribe=bool(hdr.get("list-unsubscribe")),
            )
            messages.append({
                "index": idx,
                "id": mid,
                "thread_id": m.get("threadId", ""),
                "from": hdr.get("from", ""),
                "to": hdr.get("to", ""),
                "subject": hdr.get("subject", "(No subject)"),
                "date": hdr.get("date", ""),
                "unread": "UNREAD" in labels,
                "snippet": html.unescape(str(m.get("snippet") or ""))[:240],
                **cls,
            })

        with _STATE_LOCK:
            if raw_ids:
                _LAST_LISTED_IDS.clear()
                _LAST_LISTED_IDS.extend(raw_ids)

        return {
            "ok": True,
            "query": built_q,
            "result_size_estimate": int(res.get("resultSizeEstimate", len(messages)) or len(messages)),
            "returned": len(messages),
            "messages": messages,
        }
    except Exception as exc:
        return _classify_gmail_error(exc, "Gmail search")


def _resolve_message_id(svc: Any, message_id: str) -> Optional[str]:
    """Resolve 'latest', 'current', 1-based ordinal ('1', '2'), or exact Gmail message ID."""
    mid = (message_id or "").strip()
    low = mid.lower()
    if low in ("", "latest", "newest", "last", "recent", "first", "1"):
        if low == "1":
            with _STATE_LOCK:
                if _LAST_LISTED_IDS:
                    return _LAST_LISTED_IDS[0]
        res = svc.users().messages().list(userId="me", q="in:inbox", maxResults=1).execute()
        items = res.get("messages") or []
        return str(items[0]["id"]) if items else None
    if low in ("this", "current", "that"):
        with _STATE_LOCK:
            if _LAST_READ_ID:
                return _LAST_READ_ID
            if _LAST_LISTED_IDS:
                return _LAST_LISTED_IDS[0]
        res = svc.users().messages().list(userId="me", q="in:inbox", maxResults=1).execute()
        items = res.get("messages") or []
        return str(items[0]["id"]) if items else None
    if mid.isdigit():
        idx = int(mid) - 1
        with _STATE_LOCK:
            if 0 <= idx < len(_LAST_LISTED_IDS):
                return _LAST_LISTED_IDS[idx]
    return mid


def gmail_read(message_id: str = "latest") -> dict[str, Any]:
    """Read a selected email (or 'latest' / index #1..N) including headers, body, labels, and attachment metadata."""
    svc, meta = _get_gmail_service(required_capability="read", interactive_auth=False)
    if svc is None:
        return meta
    try:
        resolved_id = _resolve_message_id(svc, message_id)
        if not resolved_id:
            return {"ok": False, "error": "No matching email found to read."}

        m = svc.users().messages().get(userId="me", id=resolved_id, format="full").execute()
        payload = m.get("payload") or {}
        hdr = _headers_map(payload)
        body = _extract_plain_body(payload)
        attachments = _extract_attachments_meta(payload)
        labels = list(m.get("labelIds") or [])
        cls = classify_email_heuristic(
            hdr.get("subject", ""),
            hdr.get("from", ""),
            m.get("snippet", ""),
            labels,
            has_unsubscribe=bool(hdr.get("list-unsubscribe")),
        )
        with _STATE_LOCK:
            global _LAST_READ_ID
            _LAST_READ_ID = resolved_id
        return {
            "ok": True,
            "id": resolved_id,
            "thread_id": m.get("threadId", ""),
            "from": hdr.get("from", ""),
            "to": hdr.get("to", ""),
            "cc": hdr.get("cc", ""),
            "subject": hdr.get("subject", "(No subject)"),
            "date": hdr.get("date", ""),
            "unread": "UNREAD" in labels,
            "snippet": html.unescape(str(m.get("snippet") or "")),
            "body": body[:6000],
            "body_truncated": len(body) > 6000,
            "attachment_count": len(attachments),
            "attachments": attachments,
            **cls,
        }
    except Exception as exc:
        return _classify_gmail_error(exc, "Gmail read")


def gmail_get_attachment(message_id: str, attachment_id: str, *, filename: str = "") -> dict[str, Any]:
    """Safely download a single email attachment into NIMO/downloads/gmail_attachments/ (25 MB cap)."""
    svc, meta = _get_gmail_service(required_capability="read", interactive_auth=False)
    if svc is None:
        return meta
    if not message_id or not attachment_id:
        return {"ok": False, "error": "Provide both 'message_id' and 'attachment_id'."}
    try:
        att = svc.users().messages().attachments().get(userId="me", messageId=message_id, id=attachment_id).execute()
        raw_b64 = att.get("data") or ""
        if not raw_b64:
            return {"ok": False, "error": "Attachment payload was empty."}
        data = base64.urlsafe_b64decode(raw_b64)
        if len(data) > 25 * 1024 * 1024:
            return {"ok": False, "error": "Attachment exceeds 25 MB safety limit."}
        safe_name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", Path(filename or f"attachment_{attachment_id[:8]}.bin").name).strip(" .")
        if not safe_name:
            safe_name = f"attachment_{attachment_id[:8]}.bin"
        _ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = (_ATTACHMENTS_DIR / safe_name).resolve()
        if _ATTACHMENTS_DIR.resolve() not in out_path.parents:
            return {"ok": False, "error": "Unsafe attachment filename rejected."}
        out_path.write_bytes(data)
        return {"ok": True, "saved_path": str(out_path), "size_bytes": len(data), "filename": safe_name}
    except Exception as exc:
        return _classify_gmail_error(exc, "Gmail attachment download")


def gmail_summarize(message_id: str = "this") -> dict[str, Any]:
    """Read the selected (or currently open / latest) email and return a concise structured summary."""
    email_data = gmail_read(message_id or "this")
    if not email_data.get("ok"):
        return email_data

    body = str(email_data.get("body") or email_data.get("snippet") or "").strip()
    lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith(">")]
    # Extractive concise key sentences (fast, deterministic, never drops user language/script!)
    key_points: list[str] = []
    for ln in lines:
        if len(ln) < 4:
            continue
        if ln.lower().startswith(("unsubscribe", "view in browser", "this email was sent to")):
            continue
        key_points.append(ln[:240])
        if len(key_points) >= 5:
            break

    summary_text = " ".join(key_points)[:700] if key_points else str(email_data.get("snippet") or "")
    att_names = [a["filename"] for a in (email_data.get("attachments") or [])]
    return {
        "ok": True,
        "id": email_data["id"],
        "from": email_data["from"],
        "subject": email_data["subject"],
        "date": email_data["date"],
        "verified_gmail_labels": email_data.get("verified_gmail_labels", []),
        "predicted_categories": email_data.get("predicted_categories", []),
        "attachment_count": email_data.get("attachment_count", 0),
        "attachment_names": att_names,
        "summary": summary_text,
        "key_points": key_points,
    }


def gmail_subscriptions(max_results: int = 25) -> dict[str, Any]:
    """Identify subscription-related emails distinguishing VERIFIED billing notices from promotional mentions."""
    res = gmail_search(query="(subscription OR renewal OR billing OR invoice OR receipt OR auto-renew)", max_results=max_results)
    if not res.get("ok"):
        return res
    subs = []
    for m in res.get("messages") or []:
        blob = f"{m['subject']} {m['snippet']}".lower()
        verified_billing = bool(re.search(r"\b(invoice|receipt|charged|payment\s+successful|renewed|will\s+renew|billing\s+statement|next\s+billing)\b", blob))
        has_cancel = bool(re.search(r"\b(cancel|manage\s+subscription|unsubscribe)\b", blob))
        amount_m = re.search(r"(?:₹|\$|€|£|INR|USD)\s*\d[\d,]*(?:\.\d{1,2})?", f"{m['subject']} {m['snippet']}")
        subs.append({
            "id": m["id"],
            "provider": m["from"],
            "subject": m["subject"],
            "date": m["date"],
            "amount_mentioned": amount_m.group(0) if amount_m else "",
            "cancellation_info_present": has_cancel,
            "active_subscription_verified": verified_billing,
            "evidence_status": "verified_billing_or_renewal_notice" if verified_billing else "promotional_or_unverified_mention",
        })
    return {
        "ok": True,
        "count": len(subs),
        "verified_billing_count": sum(1 for s in subs if s["active_subscription_verified"]),
        "subscriptions": subs,
    }


# ── Write Operations (ONLY Permitted After Explicit User Scope Approval!) ───

def _send_fingerprint(to: str, cc: str, bcc: str, subject: str, body: str) -> str:
    norm = f"{to.strip().lower()}|{cc.strip().lower()}|{bcc.strip().lower()}|{subject.strip()}|{body}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def _maybe_upgrade_email_content(
    subject: str,
    body: str,
    *,
    purpose: str = "",
    recipient_name: str = "",
    tone: str = "auto",
    language: str = "English",
    signature_name: str = "",
    professional: bool = False,
    research: bool = False,
) -> tuple[str, str, str]:
    """Share the exact ChatGPT-grade generator from `gmail_compose_editor` with Mode A Gmail API!
    Preserves verbatim body when neither `purpose` nor `professional=True` is requested."""
    from core.gmail_compose_editor import _polish_full_body_ai, generate_professional_email, plain_text_to_gmail_html

    subj_out = (subject or "").strip()
    body_out = (body or "").strip()
    if purpose.strip():
        gen = generate_professional_email(
            purpose.strip(),
            recipient_name=recipient_name,
            tone=tone,
            language=language,
            signature_name=signature_name,
            include_subject=True,
            research=research,
        )
        if gen.get("ok"):
            subj_out = subj_out or str(gen.get("subject") or "").strip()
            body_out = str(gen.get("body") or body_out).strip()
            html_out = str(gen.get("body_html") or plain_text_to_gmail_html(body_out))
            return subj_out, body_out, html_out
    elif professional and body_out:
        style_m = "informal" if tone.lower() in ("informal", "warm", "friendly", "casual") else ("formal" if tone.lower() == "formal" else "professional")
        body_out = _polish_full_body_ai(body_out, style=style_m)
    return subj_out, body_out, (plain_text_to_gmail_html(body_out) if body_out else "")


def gmail_create_draft(
    to: str,
    subject: str,
    body: str,
    *,
    cc: str = "",
    bcc: str = "",
    purpose: str = "",
    recipient_name: str = "",
    tone: str = "auto",
    language: str = "English",
    signature_name: str = "",
    professional: bool = False,
    research: bool = False,
) -> dict[str, Any]:
    """Create a Gmail draft (requires user-approved `gmail.compose` or `gmail.modify` scope).
    Shares the exact ChatGPT-grade generator when `purpose`/`professional=True`; otherwise preserves verbatim UTF-8."""
    svc, meta = _get_gmail_service(required_capability="draft", interactive_auth=False)
    if svc is None:
        return meta
    subject, body, body_html = _maybe_upgrade_email_content(
        subject, body, purpose=purpose, recipient_name=recipient_name,
        tone=tone, language=language, signature_name=signature_name,
        professional=professional, research=research,
    )
    if not to or not subject:
        return {"ok": False, "error": "Provide 'to' and 'subject' (or 'purpose') to create a draft."}

    msg = EmailMessage()
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    msg["Subject"] = subject
    msg.set_content(body or "", charset="utf-8")
    if body_html:
        msg.add_alternative(f"<html><body>{body_html}</body></html>", subtype="html", charset="utf-8")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    try:
        draft = svc.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
        did = str(draft.get("id") or "")
        # Verify draft exists via Gmail API
        verified = False
        if did:
            chk = svc.users().drafts().get(userId="me", id=did, format="metadata").execute()
            verified = bool(chk.get("id") == did)
        return {
            "ok": verified,
            "sent": False,
            "verified_sent": False,
            "status": "DRAFT_ONLY_NOT_SENT",
            "draft_id": did,
            "to": to,
            "cc": cc,
            "bcc": bcc,
            "subject": subject,
            "verified": verified,
            "note": "Saved as a Gmail DRAFT only (NOT sent).",
        }
    except Exception as exc:
        return _classify_gmail_error(exc, "Gmail create draft")


def gmail_send(
    to: str,
    subject: str,
    body: str,
    *,
    cc: str = "",
    bcc: str = "",
    confirmed: bool = False,
    purpose: str = "",
    recipient_name: str = "",
    tone: str = "auto",
    language: str = "English",
    signature_name: str = "",
    professional: bool = False,
    research: bool = False,
) -> dict[str, Any]:
    """Send an email ONLY after:
      1. User has explicitly approved `gmail.compose` / `gmail.send` / `gmail.modify` scope.
      2. Explicit user confirmation displaying recipient, subject, and complete message.
      3. Duplicate-send idempotency check (blocks accidental duplicates after retries/timeouts).
      4. Post-send Gmail API verification (`messages().get` confirming `SENT` label)."""
    svc, meta = _get_gmail_service(required_capability="send", interactive_auth=False)
    if svc is None:
        return meta
    subject, body, body_html = _maybe_upgrade_email_content(
        subject, body, purpose=purpose, recipient_name=recipient_name,
        tone=tone, language=language, signature_name=signature_name,
        professional=professional, research=research,
    )
    if not to or not subject:
        return {"ok": False, "error": "Provide 'to' and 'subject' (or 'purpose')."}

    # Resolve real authenticated sender account for transparent confirmation preview
    from_account = _CACHED_ACCOUNT_EMAIL
    if not from_account:
        try:
            prof = svc.users().getProfile(userId="me").execute()
            from_account = str(prof.get("emailAddress") or "")
        except Exception:
            from_account = ""

    if not confirmed:
        return {
            "ok": False,
            "decision": "confirm",
            "operation": "gmail_send",
            "package_name": f"Send Email to {to}",
            "preview": {
                "from_account": from_account,
                "to": to,
                "cc": cc,
                "bcc": bcc,
                "subject": subject,
                "body": body,
            },
            "message": (
                f"Please confirm sending this email from {from_account or 'your Gmail account'}:\n"
                f"To: {to}\n"
                + (f"CC: {cc}\n" if cc else "")
                + f"Subject: {subject}\n"
                + f"Message:\n{body}"
            ),
        }

    # Duplicate-send prevention (120-second idempotency window)
    fp = _send_fingerprint(to, cc, bcc, subject, body)
    now = time.monotonic()
    with _STATE_LOCK:
        for old_k in [k for k, v in _RECENT_SENDS.items() if now - float(v.get("ts", 0)) > 120.0]:
            _RECENT_SENDS.pop(old_k, None)
        prior = _RECENT_SENDS.get(fp)
        if prior is not None:
            return {
                "ok": False,
                "duplicate_prevented": True,
                "existing_message_id": prior.get("message_id", ""),
                "error": (
                    f"Duplicate send prevented: an identical email to '{to}' with subject '{subject}' "
                    "was already sent within the last 2 minutes."
                ),
            }

    msg = EmailMessage()
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    msg["Subject"] = subject
    msg.set_content(body or "", charset="utf-8")
    if body_html:
        msg.add_alternative(f"<html><body>{body_html}</body></html>", subtype="html", charset="utf-8")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

    try:
        sent = svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        mid = str(sent.get("id") or "")
        if not mid:
            return {"ok": False, "verified_sent": False, "error": "Gmail API did not return a sent message ID."}

        # Post-send API verification: confirm message exists in Gmail with SENT label
        verify_msg = svc.users().messages().get(
            userId="me", id=mid, format="metadata", metadataHeaders=["To", "Subject", "Date"]
        ).execute()
        labels = list(verify_msg.get("labelIds") or [])
        verified = bool(verify_msg.get("id") == mid) and ("SENT" in labels)
        if verified:
            with _STATE_LOCK:
                _RECENT_SENDS[fp] = {"ts": now, "message_id": mid, "to": to, "subject": subject}
        return {
            "ok": verified,
            "verified_sent": verified,
            "from_account": from_account,
            "to": to,
            "subject": subject,
            "message_id": mid,
            "thread_id": str(verify_msg.get("threadId") or ""),
            "labels": labels,
        }
    except Exception as exc:
        err = _classify_gmail_error(exc, "Gmail send")
        # If an uncertain network timeout occurred, check Sent folder before allowing blind resend!
        if err.get("timeout"):
            try:
                chk_q = f'in:sent to:{to.strip()} subject:"{subject.strip()}" newer_than:1d'
                found = svc.users().messages().list(userId="me", q=chk_q, maxResults=1).execute().get("messages") or []
                if found:
                    found_id = str(found[0]["id"])
                    with _STATE_LOCK:
                        _RECENT_SENDS[fp] = {"ts": now, "message_id": found_id, "to": to, "subject": subject}
                    return {
                        "ok": True,
                        "verified_sent": True,
                        "recovered_after_timeout": True,
                        "message_id": found_id,
                        "note": "Send timed out, but Gmail API verified the email already exists in Sent (duplicate avoided).",
                    }
            except Exception:
                pass
        return err


def gmail_manage_messages(
    operation: str,
    message_ids: list[str],
    *,
    label_name: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    """Archive, mark_read, mark_unread, star, unstar, add_label, mark_spam (confirm), or move_to_trash (confirm).
    Requires user-approved `gmail.modify` scope."""
    svc, meta = _get_gmail_service(required_capability="modify", interactive_auth=False)
    if svc is None:
        return meta
    op = (operation or "").strip().lower()
    ids = [str(m).strip() for m in (message_ids or []) if str(m).strip()]
    if not ids:
        return {"ok": False, "error": "Provide at least one exact 'message_ids' entry."}

    if op in ("move_to_trash", "trash", "delete", "mark_spam", "spam") and not confirmed:
        samples = []
        important_hits = 0
        for mid in ids[:5]:
            try:
                m = svc.users().messages().get(userId="me", id=mid, format="metadata", metadataHeaders=["From", "Subject", "Date"]).execute()
                hdr = _headers_map(m.get("payload") or {})
                lbls = list(m.get("labelIds") or [])
                if "IMPORTANT" in lbls:
                    important_hits += 1
                samples.append({"id": mid, "subject": hdr.get("subject", ""), "from": hdr.get("from", ""), "date": hdr.get("date", ""), "important": "IMPORTANT" in lbls})
            except Exception:
                continue
        return {
            "ok": False,
            "decision": "confirm",
            "operation": f"gmail_{op}",
            "package_name": f"Gmail {op} ({len(ids)} email(s))",
            "target_count": len(ids),
            "important_warning_count": important_hits,
            "representative_samples": samples,
            "message": (
                f"Confirm {op} on {len(ids)} email(s)"
                + (f" [WARNING: {important_hits} marked IMPORTANT!]" if important_hits else "")
                + f". Sample: {[s['subject'] for s in samples[:3]]}"
            ),
        }

    results = []
    for mid in ids:
        try:
            if op in ("move_to_trash", "trash", "delete"):
                out = svc.users().messages().trash(userId="me", id=mid).execute()
                ok_m = "TRASH" in (out.get("labelIds") or [])
            elif op in ("mark_spam", "spam"):
                out = svc.users().messages().modify(userId="me", id=mid, body={"addLabelIds": ["SPAM"], "removeLabelIds": ["INBOX"]}).execute()
                ok_m = "SPAM" in (out.get("labelIds") or [])
            elif op == "archive":
                out = svc.users().messages().modify(userId="me", id=mid, body={"removeLabelIds": ["INBOX"]}).execute()
                ok_m = "INBOX" not in (out.get("labelIds") or [])
            elif op == "mark_read":
                out = svc.users().messages().modify(userId="me", id=mid, body={"removeLabelIds": ["UNREAD"]}).execute()
                ok_m = "UNREAD" not in (out.get("labelIds") or [])
            elif op == "mark_unread":
                out = svc.users().messages().modify(userId="me", id=mid, body={"addLabelIds": ["UNREAD"]}).execute()
                ok_m = "UNREAD" in (out.get("labelIds") or [])
            elif op == "star":
                out = svc.users().messages().modify(userId="me", id=mid, body={"addLabelIds": ["STARRED"]}).execute()
                ok_m = "STARRED" in (out.get("labelIds") or [])
            elif op == "unstar":
                out = svc.users().messages().modify(userId="me", id=mid, body={"removeLabelIds": ["STARRED"]}).execute()
                ok_m = "STARRED" not in (out.get("labelIds") or [])
            elif op == "add_label" and label_name:
                out = svc.users().messages().modify(userId="me", id=mid, body={"addLabelIds": [label_name]}).execute()
                ok_m = label_name in (out.get("labelIds") or [])
            else:
                return {"ok": False, "error": f"Unsupported Gmail message operation '{op}'."}
            results.append({"id": mid, "ok": ok_m, "labels": out.get("labelIds") or []})
        except Exception as exc:
            err = _classify_gmail_error(exc, f"Gmail {op}")
            results.append({"id": mid, "ok": False, "error": err.get("error", str(exc))})

    succeeded = sum(1 for r in results if r["ok"])
    return {
        "ok": succeeded == len(ids),
        "operation": op,
        "requested": len(ids),
        "verified_succeeded": succeeded,
        "results": results,
    }
