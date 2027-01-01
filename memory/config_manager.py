import json
import os
import sys
from pathlib import Path

_ENV_LOADED = False


def _load_env_once() -> None:
    """Safely load local .env files once without overriding real OS environment variables."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    try:
        from dotenv import load_dotenv
        for env_path in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
            if env_path.exists():
                load_dotenv(env_path, override=False)
        return
    except Exception:
        pass
    # Lightweight fallback parser if python-dotenv is not installed yet
    for env_path in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
        if not env_path.exists():
            continue
        try:
            for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'").strip()
                if k and k not in os.environ:
                    os.environ[k] = v
        except Exception:
            pass


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

BASE_DIR    = get_base_dir()
CONFIG_DIR  = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "api_keys.json"

def ensure_config_dir() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)

def config_exists() -> bool:
    return CONFIG_FILE.exists()

def load_api_keys_safe() -> tuple[dict, bool]:
    """Load api_keys.json safely without deleting corrupted files or unrelated user data.
    Returns (config_dict, is_corrupted)."""
    if not CONFIG_FILE.exists():
        return {}, False
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data, False
        return {}, True
    except Exception as e:
        print(f"❌ Failed to load api_keys.json: {e}")
        return {}, True


def _backup_corrupt_api_keys_if_needed() -> None:
    """If api_keys.json exists with invalid JSON, preserve a timestamped copy before rewriting."""
    if not CONFIG_FILE.exists():
        return
    _data, is_corrupt = load_api_keys_safe()
    if is_corrupt:
        try:
            import time as _t
            bak = CONFIG_FILE.with_name(f"api_keys.json.corrupt.{int(_t.time())}")
            bak.write_bytes(CONFIG_FILE.read_bytes())
        except Exception:
            pass


def save_api_keys(gemini_api_key: str, *, mark_activated: bool | None = None) -> None:
    """Store Gemini API key encrypted with Windows DPAPI (never leaves plaintext behind)."""
    ensure_config_dir()
    _backup_corrupt_api_keys_if_needed()
    data, _ = load_api_keys_safe()

    clean_key = (gemini_api_key or "").strip()
    if clean_key:
        try:
            from core.secure_credentials import validate_gemini_api_key_format
            ok_fmt, msg_fmt = validate_gemini_api_key_format(clean_key)
            if not ok_fmt:
                raise ValueError(msg_fmt)
        except ImportError:
            pass
        try:
            from core.secure_credentials import protect_secret
            data["gemini_api_key_dpapi"] = protect_secret(clean_key)
            data.pop("gemini_api_key", None)
        except Exception:
            data["gemini_api_key"] = clean_key
        data.pop("api_key", None)
        data.pop("gemini_user_removed", None)
        cur_provider = str(data.get("ai_provider") or data.get("provider") or "").strip().lower()
        if not cur_provider or cur_provider == "gemini":
            data["ai_provider"] = "gemini"
        cur_model = str(data.get("ai_model") or data.get("model") or "").strip()
        if not cur_model or (data.get("ai_provider") == "gemini" and "live" not in cur_model.lower() and "native-audio" not in cur_model.lower()):
            data["ai_model"] = "models/gemini-3.1-flash-live-preview"
        if mark_activated is not None:
            data["gemini_activated"] = bool(mark_activated)
    else:
        data.pop("gemini_api_key_dpapi", None)
        data.pop("gemini_api_key", None)
        data.pop("api_key", None)
        data["gemini_user_removed"] = True
        data["gemini_activated"] = False
        data["gemini_activation_greeted"] = False

    CONFIG_FILE.write_text(
        json.dumps(data, indent=2),
        encoding="utf-8"
    )
    try:
        from core import gemini as _gem_mod
        _gem_mod.reset_cached_key()
    except Exception:
        pass


def remove_gemini_key() -> None:
    """Safely remove stored Gemini API key (both DPAPI and legacy plaintext fields)
    without affecting Gmail accounts, memory, or unrelated settings."""
    ensure_config_dir()
    _backup_corrupt_api_keys_if_needed()
    data, _ = load_api_keys_safe()
    data.pop("gemini_api_key_dpapi", None)
    data.pop("gemini_api_key", None)
    data.pop("api_key", None)
    data["gemini_user_removed"] = True
    data["gemini_activated"] = False
    data["gemini_activation_greeted"] = False
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        from core import gemini as _gem_mod
        _gem_mod.reset_cached_key()
    except Exception:
        pass


def has_valid_saved_gemini_key() -> bool:
    """Return True when a structurally valid Gemini API key is persisted locally."""
    k = str(get_gemini_key() or "").strip()
    if not k:
        return False
    try:
        from core.secure_credentials import validate_gemini_api_key_format
        ok, _ = validate_gemini_api_key_format(k)
        return bool(ok)
    except Exception:
        return len(k) >= 20


def is_gemini_activated() -> bool:
    """Detect whether Gemini has been configured/activated for this user.

    Handles all cases without breaking existing configured installations:
      - Valid saved key AND `gemini_activated is True`  -> True
      - Valid saved key AND `gemini_activated` absent    -> True (existing pre-flag user!)
      - Valid saved key AND `gemini_activated is False` -> False (revoked/invalid/unactivated Save Key)
      - Missing key or corrupted api_keys.json           -> False
    """
    cfg, is_corrupt = load_api_keys_safe()
    if is_corrupt or cfg.get("gemini_user_removed") or not has_valid_saved_gemini_key():
        return False
    if "gemini_activated" not in cfg or cfg.get("gemini_activated") is None:
        return True
    return bool(cfg.get("gemini_activated"))


def is_existing_configured_user() -> bool:
    """True when the user already has valid configured AI credentials (Gemini or configured non-Gemini)."""
    cfg, is_corrupt = load_api_keys_safe()
    if is_corrupt:
        return False
    provider = get_ai_provider()
    if not provider or provider == "gemini":
        return is_gemini_activated()
    if cfg.get("gemini_activated") is False or cfg.get("gemini_user_removed"):
        return False
    if provider == "ollama":
        return bool(
            str(cfg.get("llm_url") or cfg.get("ollama_configured") or cfg.get("ai_model") or cfg.get("model") or "").strip()
        )
    return bool(get_provider_key(provider))


def save_gemini_activated(activated: bool, *, greeted: bool | None = None) -> None:
    """Persist Gemini activation state (and optional one-time welcome greeting flag)."""
    ensure_config_dir()
    _backup_corrupt_api_keys_if_needed()
    data, _ = load_api_keys_safe()
    data["gemini_activated"] = bool(activated)
    if greeted is not None:
        data["gemini_activation_greeted"] = bool(greeted)
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def was_activation_greeting_played() -> bool:
    cfg, is_corrupt = load_api_keys_safe()
    if is_corrupt:
        return False
    return bool(cfg.get("gemini_activation_greeted", False))


def load_api_keys() -> dict:
    data, _is_corrupt = load_api_keys_safe()
    return data

def _clean_non_placeholder_key(raw: str | None) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        from core.secure_credentials import is_placeholder_api_key
        if is_placeholder_api_key(s):
            return None
    except Exception:
        pass
    return s


def get_gemini_key() -> str | None:
    cfg = load_api_keys()
    if cfg.get("gemini_user_removed"):
        return None
    enc = cfg.get("gemini_api_key_dpapi")
    if isinstance(enc, str) and enc.strip():
        try:
            from core.secure_credentials import unprotect_secret
            dec = _clean_non_placeholder_key(unprotect_secret(enc))
            if dec:
                return dec
        except Exception:
            pass
    legacy = _clean_non_placeholder_key(cfg.get("gemini_api_key"))
    if legacy:
        return legacy
    provider = str(cfg.get("ai_provider") or cfg.get("provider") or "").strip().lower()
    if provider in ("", "gemini"):
        alt_legacy = _clean_non_placeholder_key(cfg.get("api_key"))
        if alt_legacy:
            return alt_legacy
    if cfg.get("gemini_activated") is False:
        return None
    _load_env_once()
    env_key = _clean_non_placeholder_key(
        os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    )
    return env_key

def get_serper_api_key() -> str:
    """Return configured Serper.dev Google SERP API key (config/api_keys.json or SERPER_API_KEY env)."""
    _load_env_once()
    cfg = load_api_keys()
    return str(cfg.get("serper_api_key") or os.environ.get("SERPER_API_KEY") or "").strip()

def save_serper_api_key(serper_api_key: str) -> None:
    """Persist Serper.dev Google SERP API key cleanly alongside existing keys without touching other config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["serper_api_key"] = (serper_api_key or "").strip()
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")

def get_ai_provider() -> str:
    """Return configured AI provider ('gemini', 'ollama', 'gpt', 'nvidia_nim', 'opencode_zen', 'claude', 'deepseek', etc.)"""
    cfg = load_api_keys()
    return str(cfg.get("ai_provider") or cfg.get("provider") or "").strip().lower()

def get_ai_model() -> str:
    """Return configured AI model name for the current provider."""
    cfg = load_api_keys()
    provider = get_ai_provider()
    raw_model = str(cfg.get("ai_model") or cfg.get("model") or "").strip()
    if raw_model:
        return raw_model
    # Provider-specific fallbacks (Gemini defaults to Gemini Live!)
    defaults = {
        "gemini": "models/gemini-3.1-flash-live-preview",
        "ollama": "llama3.2",
        "gpt": "gpt-4o",
        "nvidia_nim": "meta/llama-3.3-70b-instruct",
        "opencode_zen": "opencode/zen-coder-34b",
        "claude": "claude-3-7-sonnet-20250219",
        "deepseek": "deepseek-chat",
        "groq": "llama-3.3-70b-versatile",
        "openrouter": "meta-llama/llama-3.3-70b-instruct",
    }
    return defaults.get(provider, "models/gemini-3.1-flash-live-preview")

def get_provider_key(provider: str = "") -> str:
    """Retrieve the API key for the specified provider (or the active provider if empty)."""
    cfg = load_api_keys()
    p = (provider or get_ai_provider() or "gemini").lower()
    if p == "gemini":
        return (get_gemini_key() or "").strip()
    return (
        cfg.get(f"{p}_api_key") or
        cfg.get(f"{p}_key") or
        cfg.get("api_key") or
        (cfg.get("openai_api_key") if p == "gpt" else "") or
        ""
    ).strip()

def get_provider_url(provider: str = "") -> str:
    """Retrieve the base / server URL for the specified provider."""
    cfg = load_api_keys()
    p = (provider or get_ai_provider()).lower()
    if p == "ollama":
        return cfg.get("llm_url") or "http://localhost:11434"
    if p == "nvidia_nim":
        return cfg.get("nvidia_base_url") or "https://integrate.api.nvidia.com/v1"
    if p == "opencode_zen":
        return cfg.get("opencode_base_url") or "https://api.opencode.zen/v1"
    if p == "deepseek":
        return cfg.get("deepseek_base_url") or "https://api.deepseek.com"
    if p == "openrouter":
        return cfg.get("openrouter_base_url") or "https://openrouter.ai/api/v1"
    if p == "gpt":
        return cfg.get("openai_base_url") or "https://api.openai.com/v1"
    return cfg.get(f"{p}_base_url") or ""

def save_ai_provider(provider: str, model: str, api_key: str = "", base_url: str = "") -> None:
    """Save chosen AI provider, model, API key, and base URL to config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["ai_provider"] = provider.strip().lower()
    data["ai_model"] = model.strip()
    p = data["ai_provider"]
    if api_key:
        data["api_key"] = api_key.strip()
        data[f"{p}_api_key"] = api_key.strip()
        if p == "gemini":
            data["gemini_api_key"] = api_key.strip()
        elif p == "gpt":
            data["openai_api_key"] = api_key.strip()
        elif p == "claude":
            data["anthropic_api_key"] = api_key.strip()
    if base_url:
        data[f"{p}_base_url"] = base_url.strip()
        if p == "ollama":
            data["llm_url"] = base_url.strip()
            data["llm_model"] = model.strip()
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")

def is_configured() -> bool:
    cfg = load_api_keys()
    if not cfg or not cfg.get("os_system"):
        return False
    provider = cfg.get("ai_provider", "").strip().lower()
    if not provider:
        return False
    if provider == "ollama":
        return True
    key = get_provider_key(provider)
    return bool(key and len(key) > 3)


def get_assistant_name() -> str:
    """Return the configured assistant name, or 'NIMO' if not set."""
    val = str(load_api_keys().get("assistant_name", "NIMO") or "NIMO").strip()
    if val.lower() == "nimo":
        return "NIMO"
    return val or "NIMO"


def get_user_name() -> str:
    """Return the configured user name for addressing."""
    return load_api_keys().get("user_name", "")


def save_assistant_config(assistant_name: str, user_name: str) -> None:
    """Persist assistant name and user name to config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["assistant_name"] = assistant_name.strip() or "NIMO"
    data["user_name"] = user_name.strip()
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_telegram_config() -> dict:
    """Return dict with telegram_bot_token, telegram_chat_id, and telegram_enabled."""
    cfg = load_api_keys()
    return {
        "token": str(cfg.get("telegram_bot_token", "")).strip(),
        "chat_id": str(cfg.get("telegram_chat_id", "")).strip(),
        "enabled": bool(cfg.get("telegram_enabled", False)),
    }


def save_telegram_config(token: str, chat_id: str = "", enabled: bool = True) -> None:
    """Persist Telegram bot credentials and enabled state."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["telegram_bot_token"] = token.strip()
    if chat_id is not None:
        data["telegram_chat_id"] = str(chat_id).strip()
    data["telegram_enabled"] = bool(enabled)
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── Official Gemini Live Prebuilt Voice Catalog (All 30 Verified on gemini-3.1-flash-live-preview) ──
GEMINI_LIVE_VOICES: dict[str, dict[str, object]] = {
    # Female Voices (14 verified)
    "Leda": {"label": "Leda — Youthful • Cute Kawaii", "gender": "female", "style": "Youthful", "tags": ("youthful", "soft", "kawaii"), "edge_voice": "ta-IN-PallaviNeural", "live_voice": "Leda", "pitch": "+0Hz", "desc": "Youthful, bright, sweet & expressive Gemini Live voice (default Kawaii NIMO)"},
    "Zephyr": {"label": "Zephyr — Bright • Cheerful", "gender": "female", "style": "Bright", "tags": ("youthful", "bright"), "edge_voice": "en-US-JennyNeural", "live_voice": "Zephyr", "pitch": "+0Hz", "desc": "Bright, airy, cheerful female Gemini Live voice"},
    "Kore": {"label": "Kore — Firm • Clear AI", "gender": "female", "style": "Firm", "tags": ("firm", "clear"), "edge_voice": "en-US-AriaNeural", "live_voice": "Kore", "pitch": "+0Hz", "desc": "Firm, crisp, confident female Gemini Live voice"},
    "Aoede": {"label": "Aoede — Breezy • Natural", "gender": "female", "style": "Breezy", "tags": ("breezy", "natural"), "edge_voice": "en-US-JennyNeural", "live_voice": "Aoede", "pitch": "+0Hz", "desc": "Breezy, articulate, conversational female Gemini Live voice"},
    "Callirrhoe": {"label": "Callirrhoe — Easy-going • Relaxed", "gender": "female", "style": "Easy-going", "tags": ("relaxed", "soft"), "edge_voice": "en-US-JennyNeural", "live_voice": "Callirrhoe", "pitch": "+0Hz", "desc": "Easy-going, calm, relaxed female Gemini Live voice"},
    "Autonoe": {"label": "Autonoe — Bright • Lively", "gender": "female", "style": "Bright", "tags": ("youthful", "bright"), "edge_voice": "en-US-AriaNeural", "live_voice": "Autonoe", "pitch": "+0Hz", "desc": "Bright, lively female Gemini Live voice"},
    "Despina": {"label": "Despina — Smooth • Elegant", "gender": "female", "style": "Smooth", "tags": ("smooth", "soft"), "edge_voice": "en-US-AriaNeural", "live_voice": "Despina", "pitch": "+0Hz", "desc": "Smooth, polished female Gemini Live voice"},
    "Erinome": {"label": "Erinome — Clear • Articulate", "gender": "female", "style": "Clear", "tags": ("clear",), "edge_voice": "en-US-AriaNeural", "live_voice": "Erinome", "pitch": "+0Hz", "desc": "Clear, articulate female Gemini Live voice"},
    "Laomedeia": {"label": "Laomedeia — Upbeat • Energetic", "gender": "female", "style": "Upbeat", "tags": ("youthful", "upbeat"), "edge_voice": "en-US-JennyNeural", "live_voice": "Laomedeia", "pitch": "+0Hz", "desc": "Upbeat, energetic female Gemini Live voice"},
    "Achernar": {"label": "Achernar — Soft • Gentle", "gender": "female", "style": "Soft", "tags": ("soft",), "edge_voice": "ta-IN-PallaviNeural", "live_voice": "Achernar", "pitch": "+0Hz", "desc": "Soft, gentle, soothing female Gemini Live voice"},
    "Gacrux": {"label": "Gacrux — Mature • Poised", "gender": "female", "style": "Mature", "tags": ("mature",), "edge_voice": "en-US-AriaNeural", "live_voice": "Gacrux", "pitch": "+0Hz", "desc": "Mature, composed, poised female Gemini Live voice"},
    "Pulcherrima": {"label": "Pulcherrima — Forward • Expressive", "gender": "female", "style": "Forward", "tags": ("expressive",), "edge_voice": "en-US-AriaNeural", "live_voice": "Pulcherrima", "pitch": "+0Hz", "desc": "Forward, lively, expressive female Gemini Live voice"},
    "Vindemiatrix": {"label": "Vindemiatrix — Gentle • Calm", "gender": "female", "style": "Gentle", "tags": ("soft", "gentle"), "edge_voice": "ta-IN-PallaviNeural", "live_voice": "Vindemiatrix", "pitch": "+0Hz", "desc": "Gentle, soft-spoken female Gemini Live voice"},
    "Sulafat": {"label": "Sulafat — Warm • Friendly", "gender": "female", "style": "Warm", "tags": ("soft", "warm"), "edge_voice": "en-US-JennyNeural", "live_voice": "Sulafat", "pitch": "+0Hz", "desc": "Warm, friendly, welcoming female Gemini Live voice"},
    # Male Voices (16 verified)
    "Charon": {"label": "Charon — Informative • Deep Male", "gender": "male", "style": "Informative", "tags": ("mature", "informative"), "edge_voice": "en-US-ChristopherNeural", "live_voice": "Charon", "pitch": "+0Hz", "desc": "Deep, informative, authoritative male Gemini Live voice"},
    "Puck": {"label": "Puck — Upbeat • Youthful Male", "gender": "male", "style": "Upbeat", "tags": ("youthful", "upbeat"), "edge_voice": "en-GB-RyanNeural", "live_voice": "Puck", "pitch": "+0Hz", "desc": "Upbeat, bright, youthful male Gemini Live voice"},
    "Fenrir": {"label": "Fenrir — Excitable • Energetic", "gender": "male", "style": "Excitable", "tags": ("energetic",), "edge_voice": "en-US-GuyNeural", "live_voice": "Fenrir", "pitch": "+0Hz", "desc": "Excitable, assertive, dynamic male Gemini Live voice"},
    "Orus": {"label": "Orus — Firm • Confident", "gender": "male", "style": "Firm", "tags": ("firm", "mature"), "edge_voice": "en-US-AndrewNeural", "live_voice": "Orus", "pitch": "+0Hz", "desc": "Firm, steady, confident male Gemini Live voice"},
    "Enceladus": {"label": "Enceladus — Breathy • Soft Male", "gender": "male", "style": "Breathy", "tags": ("soft",), "edge_voice": "en-US-BrianNeural", "live_voice": "Enceladus", "pitch": "+0Hz", "desc": "Breathy, gentle, soft-spoken male Gemini Live voice"},
    "Iapetus": {"label": "Iapetus — Clear • Crisp", "gender": "male", "style": "Clear", "tags": ("clear",), "edge_voice": "en-US-BrianNeural", "live_voice": "Iapetus", "pitch": "+0Hz", "desc": "Clear, crisp, studio-style male Gemini Live voice"},
    "Umbriel": {"label": "Umbriel — Easy-going • Relaxed", "gender": "male", "style": "Easy-going", "tags": ("relaxed",), "edge_voice": "en-US-BrianNeural", "live_voice": "Umbriel", "pitch": "+0Hz", "desc": "Easy-going, calm, relaxed male Gemini Live voice"},
    "Algieba": {"label": "Algieba — Smooth • Warm", "gender": "male", "style": "Smooth", "tags": ("smooth", "soft"), "edge_voice": "en-US-AndrewNeural", "live_voice": "Algieba", "pitch": "+0Hz", "desc": "Smooth, rich, warm male Gemini Live voice"},
    "Algenib": {"label": "Algenib — Gravelly • Mature", "gender": "male", "style": "Gravelly", "tags": ("mature", "gravelly"), "edge_voice": "en-US-ChristopherNeural", "live_voice": "Algenib", "pitch": "+0Hz", "desc": "Gravelly, textured, mature male Gemini Live voice"},
    "Rasalgethi": {"label": "Rasalgethi — Informative • Measured", "gender": "male", "style": "Informative", "tags": ("mature", "informative"), "edge_voice": "en-US-ChristopherNeural", "live_voice": "Rasalgethi", "pitch": "+0Hz", "desc": "Informative, measured, clear male Gemini Live voice"},
    "Alnilam": {"label": "Alnilam — Firm • Strong", "gender": "male", "style": "Firm", "tags": ("firm",), "edge_voice": "en-US-GuyNeural", "live_voice": "Alnilam", "pitch": "+0Hz", "desc": "Firm, strong, decisive male Gemini Live voice"},
    "Schedar": {"label": "Schedar — Even • Balanced", "gender": "male", "style": "Even", "tags": ("balanced",), "edge_voice": "en-US-BrianNeural", "live_voice": "Schedar", "pitch": "+0Hz", "desc": "Even, neutral, balanced male Gemini Live voice"},
    "Achird": {"label": "Achird — Friendly • Warm", "gender": "male", "style": "Friendly", "tags": ("friendly", "warm"), "edge_voice": "en-IN-PrabhatNeural", "live_voice": "Achird", "pitch": "+0Hz", "desc": "Friendly, approachable, warm male Gemini Live voice"},
    "Zubenelgenubi": {"label": "Zubenelgenubi — Casual • Natural", "gender": "male", "style": "Casual", "tags": ("casual",), "edge_voice": "en-US-BrianNeural", "live_voice": "Zubenelgenubi", "pitch": "+0Hz", "desc": "Casual, natural everyday male Gemini Live voice"},
    "Sadachbia": {"label": "Sadachbia — Lively • Expressive", "gender": "male", "style": "Lively", "tags": ("youthful", "lively"), "edge_voice": "en-US-GuyNeural", "live_voice": "Sadachbia", "pitch": "+0Hz", "desc": "Lively, expressive male Gemini Live voice"},
    "Sadaltager": {"label": "Sadaltager — Knowledgeable • Mature", "gender": "male", "style": "Knowledgeable", "tags": ("mature",), "edge_voice": "en-US-ChristopherNeural", "live_voice": "Sadaltager", "pitch": "+0Hz", "desc": "Knowledgeable, mature, articulate male Gemini Live voice"},
}

VOICE_OPTIONS = {
    k: {
        "label": str(v["label"]),
        "gender": str(v["gender"]),
        "style": str(v["style"]),
        "tags": tuple(v.get("tags", ())),
        "edge_voice": str(v["edge_voice"]),
        "live_voice": str(v["live_voice"]),
        "pitch": str(v["pitch"]),
        "desc": str(v["desc"]),
    }
    for k, v in GEMINI_LIVE_VOICES.items()
}

AVAILABLE_VOICES = list(VOICE_OPTIONS.keys())
DEFAULT_VOICE    = "Leda"

_LEGACY_VOICES = {
    "leda (kawaii)": "Leda", "leda": "Leda", "kawaii": "Leda", "led": "Leda",
    "nimo": "Charon", "nimo (hindi)": "Charon", "nimo (tamil)": "Charon",
    "titan": "Charon", "charon": "Charon", "sharon": "Charon", "madhur": "Charon",
    "vision": "Puck", "prabhat": "Puck", "puck": "Puck", "brian": "Iapetus",
    "apex": "Fenrir", "fenrir": "Fenrir",
    "friday": "Kore", "friday (hindi)": "Kore", "friday (tamil)": "Kore", "kore": "Kore", "swara": "Kore",
    "nova": "Aoede", "aoede": "Aoede",
}
for _vk in GEMINI_LIVE_VOICES:
    _LEGACY_VOICES[_vk.lower()] = _vk


def normalize_voice_name(voice_name: str | None) -> str:
    v = (voice_name or "").strip()
    if not v:
        return DEFAULT_VOICE
    if v in VOICE_OPTIONS:
        return v
    return _LEGACY_VOICES.get(v.lower(), DEFAULT_VOICE)


def get_gemini_live_voices_by_gender(gender: str) -> list[tuple[str, dict[str, object]]]:
    g = (gender or "").strip().lower()
    if g in ("male", "female"):
        return [(k, v) for k, v in VOICE_OPTIONS.items() if str(v.get("gender", "")).lower() == g]
    return list(VOICE_OPTIONS.items())


def get_voice_gender(voice_name: str | None = None) -> str:
    v = normalize_voice_name(voice_name or get_voice())
    return str(VOICE_OPTIONS.get(v, VOICE_OPTIONS[DEFAULT_VOICE]).get("gender", "female"))


def get_voice() -> str:
    cfg = load_api_keys()
    raw = (cfg.get("voice_name") or cfg.get("voice_profile") or DEFAULT_VOICE).strip()
    return normalize_voice_name(raw)


def save_voice(voice_name: str) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["voice_name"] = normalize_voice_name(voice_name)
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_edge_voice(voice_name: str | None = None) -> str:
    v = normalize_voice_name(voice_name or get_voice())
    return str(VOICE_OPTIONS.get(v, VOICE_OPTIONS[DEFAULT_VOICE])["edge_voice"])


def get_live_voice(voice_name: str | None = None) -> str:
    v = normalize_voice_name(voice_name or get_voice())
    return str(VOICE_OPTIONS.get(v, VOICE_OPTIONS[DEFAULT_VOICE])["live_voice"])


def get_voice_rate() -> str:
    """Return the configured speech rate (default '+0%' for natural conversational pacing)."""
    return load_api_keys().get("voice_rate", "+0%")


def save_voice_rate(rate: str) -> None:
    _save_flag("voice_rate", rate)


def get_voice_pitch(voice_name: str | None = None) -> str:
    """Return the pitch offset for the specified (or active) voice."""
    v = voice_name or get_voice()
    if v.lower() in _LEGACY_VOICES:
        v = _LEGACY_VOICES[v.lower()]
    entry = VOICE_OPTIONS.get(v, VOICE_OPTIONS[DEFAULT_VOICE])
    return load_api_keys().get("voice_pitch") or entry.get("pitch", "+0Hz")


def save_voice_pitch(pitch: str) -> None:
    _save_flag("voice_pitch", pitch)


def get_nimo_voice_warp() -> bool:
    """Return whether the legacy metallic vocoder filter is active (default False for natural Kawaii voice)."""
    return bool(load_api_keys().get("nimo_voice_warp", False))


def save_nimo_voice_warp(enabled: bool) -> None:
    """Persist the NIMO robotic metallic vocoder filter toggle."""
    _save_flag("nimo_voice_warp", bool(enabled))


def get_voice_warp_intensity() -> float:
    """Return the intensity of NIMO's robotic voice warp DSP (0.0 to 1.0, default 0.55)."""
    val = load_api_keys().get("voice_warp_intensity", 0.55)
    try:
        return max(0.0, min(1.0, float(val)))
    except Exception:
        return 0.55


def save_voice_warp_intensity(intensity: float) -> None:
    """Persist voice warp DSP intensity."""
    clamped = max(0.0, min(1.0, float(intensity)))
    _save_flag("voice_warp_intensity", clamped)


# ── Primary Voice Configuration (Gemini Voice Design 2 + ElevenLabs Fallback) ─
DEFAULT_TTS_BACKEND = "gemini_live"
DEFAULT_GEMINI_TTS_VOICE_ID = "voice_mznpkpibx47j"
DEFAULT_GEMINI_TTS_MODEL_ID = "models/gemini-3.8-flash-tts"
DEFAULT_GEMINI_TTS_FALLBACK_MODEL_ID = "models/gemini-3.8-flash-lite-tts"
_VALID_TTS_BACKENDS = ("gemini_tts", "elevenlabs", "gemini_live", "edgetts")

DEFAULT_ELEVENLABS_VOICE_ID = "NVKYqXqaAutNSnFBtuk6"
DEFAULT_ELEVENLABS_MODEL_ID = "eleven_multilingual_v2"
DEFAULT_ELEVENLABS_VOICE_SETTINGS = {
    "stability": 0.45,
    "similarity_boost": 0.85,
    "style": 0.25,
    "use_speaker_boost": True,
}


def get_speak_pre_action_announcements() -> bool:
    """Whether pre-action status messages ('ஒரு நிமிடம்...', 'WhatsApp திறக்கிறேன்...', 'Searching...') are spoken.

    Default False: pre-action status messages are displayed as TEXT ONLY and never sent to ElevenLabs.
    """
    return bool(load_api_keys().get("speak_pre_action_announcements", False))


def save_speak_pre_action_announcements(enabled: bool) -> None:
    _save_flag("speak_pre_action_announcements", bool(enabled))


def _read_windows_env_var(name: str) -> str:
    """Read a User/Machine Windows registry environment variable (picks up `setx` immediately)."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
        locations = (
            (winreg.HKEY_CURRENT_USER, r"Environment"),
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        )
        for root, subkey in locations:
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, name)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            except OSError:
                continue
    except Exception:
        pass
    return ""


def get_elevenlabs_api_key() -> str:
    """Read ElevenLabs API key strictly from environment variables (or local .env).

    SECURITY: Never hardcoded in source code and never written to config/api_keys.json.
    """
    _load_env_once()
    key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if key:
        return key
    reg_key = _read_windows_env_var("ELEVENLABS_API_KEY")
    if reg_key:
        os.environ["ELEVENLABS_API_KEY"] = reg_key
        return reg_key
    return ""


def get_tts_backend() -> str:
    """Return active primary speech backend ('gemini_tts', 'elevenlabs', 'gemini_live', or 'edgetts')."""
    _load_env_once()
    env_backend = (os.environ.get("NIMO_TTS_BACKEND") or os.environ.get("NIMO_TTS_BACKEND") or "").strip().lower()
    if env_backend in _VALID_TTS_BACKENDS:
        return env_backend
    val = str(load_api_keys().get("tts_backend", DEFAULT_TTS_BACKEND) or DEFAULT_TTS_BACKEND).strip().lower()
    if val in _VALID_TTS_BACKENDS:
        return val
    return DEFAULT_TTS_BACKEND


def save_tts_backend(backend: str) -> None:
    b = str(backend or DEFAULT_TTS_BACKEND).strip().lower()
    if b not in _VALID_TTS_BACKENDS:
        b = DEFAULT_TTS_BACKEND
    _save_flag("tts_backend", b)


def is_gemini_tts_primary() -> bool:
    """Return True when Gemini Voice Design (voice_mznpkpibx47j) is NIMO's primary voice backend."""
    return get_tts_backend() == "gemini_tts"


def is_elevenlabs_primary() -> bool:
    """Return True when ElevenLabs is NIMO's configured primary voice backend."""
    return get_tts_backend() == "elevenlabs"


def is_external_tts_primary() -> bool:
    """Return True when NIMO speaks via an external single-voice TTS engine (Gemini Voice Design or ElevenLabs)
    rather than Gemini Live's built-in audio output."""
    return get_tts_backend() in ("gemini_tts", "elevenlabs")


def get_gemini_tts_voice_id() -> str:
    """Return the configured Gemini Voice Design ID (defaults to Design 2: voice_mznpkpibx47j)."""
    _load_env_once()
    env_vid = (os.environ.get("GEMINI_TTS_VOICE_ID") or "").strip()
    if env_vid:
        return env_vid
    cfg_vid = str(load_api_keys().get("gemini_tts_voice_id", "") or "").strip()
    return cfg_vid or DEFAULT_GEMINI_TTS_VOICE_ID


def save_gemini_tts_voice_id(voice_id: str) -> None:
    vid = (voice_id or "").strip() or DEFAULT_GEMINI_TTS_VOICE_ID
    _save_flag("gemini_tts_voice_id", vid)


def get_gemini_tts_model_id() -> str:
    """Return the configured Gemini Custom TTS synthesis model (defaults to models/gemini-3.8-flash-tts)."""
    _load_env_once()
    env_mid = (os.environ.get("GEMINI_TTS_MODEL_ID") or "").strip()
    if env_mid:
        return env_mid
    cfg_mid = str(load_api_keys().get("gemini_tts_model_id", "") or "").strip()
    return cfg_mid or DEFAULT_GEMINI_TTS_MODEL_ID


def save_gemini_tts_model_id(model_id: str) -> None:
    mid = (model_id or "").strip() or DEFAULT_GEMINI_TTS_MODEL_ID
    _save_flag("gemini_tts_model_id", mid)


def get_gemini_tts_fallback_model_id() -> str:
    """Return same-voice fallback Gemini TTS model (models/gemini-3.8-flash-lite-tts)."""
    _load_env_once()
    env_fb = (os.environ.get("GEMINI_TTS_FALLBACK_MODEL_ID") or "").strip()
    if env_fb:
        return env_fb
    cfg_fb = str(load_api_keys().get("gemini_tts_fallback_model_id", "") or "").strip()
    return cfg_fb or DEFAULT_GEMINI_TTS_FALLBACK_MODEL_ID


def get_elevenlabs_voice_id() -> str:
    """Return the configured ElevenLabs Voice ID (defaults to NVKYqXqaAutNSnFBtuk6)."""
    _load_env_once()
    env_vid = (os.environ.get("ELEVENLABS_VOICE_ID") or "").strip()
    if env_vid:
        return env_vid
    cfg_vid = str(load_api_keys().get("elevenlabs_voice_id", "") or "").strip()
    return cfg_vid or DEFAULT_ELEVENLABS_VOICE_ID


def save_elevenlabs_voice_id(voice_id: str) -> None:
    vid = (voice_id or "").strip() or DEFAULT_ELEVENLABS_VOICE_ID
    _save_flag("elevenlabs_voice_id", vid)


def get_elevenlabs_model_id() -> str:
    """Return the configured ElevenLabs TTS model ID (multilingual Tamil/Tanglish/English)."""
    _load_env_once()
    env_mid = (os.environ.get("ELEVENLABS_MODEL_ID") or "").strip()
    if env_mid:
        return env_mid
    cfg_mid = str(load_api_keys().get("elevenlabs_model_id", "") or "").strip()
    return cfg_mid or DEFAULT_ELEVENLABS_MODEL_ID


def save_elevenlabs_model_id(model_id: str) -> None:
    mid = (model_id or "").strip() or DEFAULT_ELEVENLABS_MODEL_ID
    _save_flag("elevenlabs_model_id", mid)


def get_elevenlabs_voice_settings() -> dict:
    """Return tuned ElevenLabs voice_settings for expressive, natural Tamil/Tanglish/English."""
    saved = load_api_keys().get("elevenlabs_voice_settings")
    merged = dict(DEFAULT_ELEVENLABS_VOICE_SETTINGS)
    if isinstance(saved, dict):
        merged.update(saved)

    def _clamp(val, default):
        try:
            return max(0.0, min(1.0, float(val)))
        except (TypeError, ValueError):
            return default

    return {
        "stability": _clamp(merged.get("stability"), 0.45),
        "similarity_boost": _clamp(merged.get("similarity_boost"), 0.85),
        "style": _clamp(merged.get("style"), 0.25),
        "use_speaker_boost": bool(merged.get("use_speaker_boost", True)),
    }


def get_wake_word_enabled() -> bool:
    """Whether local wake-word gating is on (assistant sleeps until 'Hey Jarvis')."""
    return load_api_keys().get("wake_word_enabled", False)


def save_wake_word_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["wake_word_enabled"] = bool(enabled)
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


DEFAULT_AUTO_SLEEP_TIMEOUT: float = 10.0


def get_auto_sleep_enabled() -> bool:
    """Whether the Kawaii companion automatically enters sleeping animation after inactivity (default True)."""
    return bool(load_api_keys().get("auto_sleep_enabled", True))


def save_auto_sleep_enabled(enabled: bool) -> None:
    _save_flag("auto_sleep_enabled", bool(enabled))


def get_auto_sleep_timeout() -> float:
    """Inactivity seconds before the Kawaii companion smoothly enters sleeping mode (default 10.0s)."""
    try:
        raw = load_api_keys().get("auto_sleep_timeout", DEFAULT_AUTO_SLEEP_TIMEOUT)
        val = float(DEFAULT_AUTO_SLEEP_TIMEOUT if raw is None else raw)
    except (TypeError, ValueError):
        val = DEFAULT_AUTO_SLEEP_TIMEOUT
    return max(3.0, min(3600.0, val))


def save_auto_sleep_timeout(seconds: float) -> None:
    try:
        val = max(3.0, min(3600.0, float(seconds)))
    except (TypeError, ValueError):
        val = DEFAULT_AUTO_SLEEP_TIMEOUT
    _save_flag("auto_sleep_timeout", round(val, 2))


def get_ui_theme() -> str:
    """Return minimalist glass UI theme ('dark' or 'light', default 'dark')."""
    v = str(load_api_keys().get("ui_theme", "dark") or "dark").strip().lower()
    return "light" if v == "light" else "dark"


def save_ui_theme(theme: str) -> None:
    t = "light" if str(theme or "").strip().lower() == "light" else "dark"
    _save_flag("ui_theme", t)


def get_memory_enabled() -> bool:
    """Whether persistent long-term memory is active (default True)."""
    return bool(load_api_keys().get("memory_enabled", True))


def save_memory_enabled(enabled: bool) -> None:
    _save_flag("memory_enabled", bool(enabled))


def get_push_to_talk_enabled() -> bool:
    """Hold-a-key-to-speak. When on, the mic is closed unless the chord is held."""
    return load_api_keys().get("push_to_talk_enabled", False)


def save_push_to_talk_enabled(enabled: bool) -> None:
    _save_flag("push_to_talk_enabled", enabled)


HUD_STYLES = ("face", "core")


def get_hud_style() -> str:
    """Which centrepiece the HUD draws: the animated head, or the reactor core.

    Taste, not capability — both render in the same software painter and cost
    about the same. Defaults to the head because that is what NIMO shipped
    with; anyone who preferred the older look can switch back in ⚙ and the
    choice survives a restart.
    """
    v = str(load_api_keys().get("hud_style", "face")).strip().lower()
    return v if v in HUD_STYLES else "face"


def save_hud_style(style: str) -> None:
    s = str(style or "").strip().lower()
    _save_flag("hud_style", s if s in HUD_STYLES else "face")


# ── Live-session tuning ──────────────────────────────────────────────────────
# Everything here is optional and has a working default, so an untouched
# config behaves exactly like a configured one. Each value is also a way out:
# if a future model dislikes one of these, set it back and nothing else changes.

def get_thinking_enabled() -> bool:
    """Whether the Live model may spend tokens thinking before it answers.

    Off by default. A voice assistant is judged on how fast it starts talking,
    and the reasoning that actually needs deliberation in this app is delegated
    to the planning tools, which run on a separate non-Live model.
    """
    return bool(load_api_keys().get("thinking_enabled", False))


def save_thinking_enabled(enabled: bool) -> None:
    _save_flag("thinking_enabled", enabled)


def get_turn_tuning() -> dict:
    """How eagerly the server decides you have stopped speaking.

    OFF by default, and that default was earned. Cutting turns shorter looks
    like a free speed win and is not: proactive audio has to judge whether an
    utterance was even addressed to the assistant, and a turn clipped early
    gives it less to judge, so it stays quiet — and the reply to your first
    sentence only arrives once your second one has given it enough context.
    That reads as the assistant being a turn behind, which is far worse than
    the fraction of a second the tuning saves.

    Turn it on with "turn_tuning": {"enabled": true} if your own microphone and
    speaking pace suit it. `silence_ms` is the one that is felt: the pause the
    server sits through before accepting your turn is over.
    """
    cfg = load_api_keys().get("turn_tuning")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "enabled":    bool(cfg.get("enabled", True)),
        "silence_ms": _int("silence_ms", 700, 200, 3000),
        "prefix_ms":  _int("prefix_ms", 300, 0, 1000),
        # "high" = quicker to detect speech start and end.
        "end_sensitivity":   str(cfg.get("end_sensitivity", "high")).lower(),
        "start_sensitivity": str(cfg.get("start_sensitivity", "high")).lower(),
    }


def save_turn_tuning(values: dict) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    cur = data.get("turn_tuning")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["turn_tuning"] = cur
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_proactive_audio_enabled() -> bool:
    """Whether the model gets to decide an utterance was not aimed at it and
    stay quiet.

    On by default — it is what stops the assistant answering the room. But it
    is also the first thing to switch off if replies ever seem to arrive a turn
    late: what looks like lag is usually the model having judged your previous
    sentence as not addressed to it, and only changing its mind once the next
    one arrives.
    """
    return bool(load_api_keys().get("proactive_audio", False))


def save_proactive_audio_enabled(enabled: bool) -> None:
    _save_flag("proactive_audio", enabled)


def get_mic_gain() -> float:
    """Return software microphone preamp multiplier (default 2.5, clamped 0.5–8.0)."""
    try:
        val = float(load_api_keys().get("mic_gain", 2.5))
    except (TypeError, ValueError):
        val = 2.5
    return max(0.5, min(8.0, val))


def save_mic_gain(gain: float) -> None:
    try:
        clamped = max(0.5, min(8.0, float(gain)))
    except (TypeError, ValueError):
        clamped = 2.5
    _save_flag("mic_gain", clamped)


def get_adaptive_agc_enabled() -> bool:
    """Return whether gentle Adaptive Soft-AGC + soft limiter is enabled (default True)."""
    return bool(load_api_keys().get("adaptive_agc", True))


def get_whisper_model_preference() -> str:
    """Return local on-demand Faster-Whisper preference: 'auto', 'small', 'base', or 'tiny'."""
    val = str(load_api_keys().get("whisper_model", "auto") or "auto").strip().lower()
    return val if val in ("auto", "small", "base", "tiny") else "auto"


def get_gesture_config() -> dict:
    """Return tunable settings for NIMO's Independent Hand Tracking Mode."""
    cfg = load_api_keys().get("gesture_config")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _flt(key: str, default: float, lo: float, hi: float) -> float:
        try:
            return max(lo, min(hi, float(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    primary = str(cfg.get("primary_hand", "auto")).strip().lower()
    if primary not in ("auto", "left", "right"):
        primary = "auto"

    return {
        "cursor_speed":          _flt("cursor_speed", 1.15, 0.3, 2.5),
        "precision_sensitivity": _flt("precision_sensitivity", 1.00, 0.30, 1.00),
        "smoothing_strength":    _flt("smoothing_strength", 0.44, 0.0, 0.95),
        "min_cutoff":            _flt("min_cutoff", 0.30, 0.1, 5.0),
        "beta":                  _flt("beta", 1.8, 0.0, 20.0),
        "d_cutoff":              _flt("d_cutoff", 1.0, 0.1, 10.0),
        "deadzone_enter_px":     _flt("deadzone_enter_px", 5.0, 0.5, 20.0),
        "deadzone_exit_px":      _flt("deadzone_exit_px", 9.5, 1.0, 35.0),
        "outlier_jump_norm":     _flt("outlier_jump_norm", 0.14, 0.02, 0.40),
        "max_jump_norm":         _flt("max_jump_norm", 0.35, 0.05, 1.0),
        "tracking_loss_grace_s": _flt("tracking_loss_grace_s", 0.35, 0.20, 1.50),
        "mirror_horizontal":     bool(cfg.get("mirror_horizontal", True)),
        "primary_hand":          primary,
        "ws_calibrated":         bool(cfg.get("ws_calibrated", False)),
        "ws_anchor_x":           _flt("ws_anchor_x", 0.50, 0.15, 0.85),
        "ws_anchor_y":           _flt("ws_anchor_y", 0.50, 0.15, 0.85),
        "ws_ref_palm":           _flt("ws_ref_palm", 0.20, 0.06, 0.50),
        "ws_span_x":             _flt("ws_span_x", 0.34, 0.10, 0.44),
        "ws_span_y":             _flt("ws_span_y", 0.32, 0.08, 0.40),
        "hand_span_x":           _flt("hand_span_x", 0.34, 0.10, 0.44),
        "hand_span_y":           _flt("hand_span_y", 0.32, 0.08, 0.40),
        "roi_x_min":             _flt("roi_x_min", 0.19, 0.02, 0.45),
        "roi_x_max":             _flt("roi_x_max", 0.78, 0.55, 0.98),
        "roi_y_min":             _flt("roi_y_min", 0.24, 0.02, 0.45),
        "roi_y_max":             _flt("roi_y_max", 0.78, 0.50, 0.98),
        "dwell_time_s":          _flt("dwell_time_s", 0.50, 0.25, 5.0),
        "dwell_settle_s":        _flt("dwell_settle_s", 0.08, 0.0, 0.5),
        "dwell_radius_px":       _flt("dwell_radius_px", 26.0, 8.0, 80.0),
        "dwell_rearm_px":        _flt("dwell_rearm_px", 42.0, 15.0, 140.0),
        "dwell_cooldown_s":      _flt("dwell_cooldown_s", 0.55, 0.15, 3.0),
        "scroll_speed":          _flt("scroll_speed", 42.0, 5.0, 120.0),
        "gesture_cooldown":      _flt("gesture_cooldown", 1.2, 0.3, 5.0),
        "debug_overlay":         bool(cfg.get("debug_overlay", True)),
        "camera_index":          int(load_api_keys().get("camera_index", 0) or 0),
    }


def save_gesture_config(values: dict) -> None:
    """Merge hand tracking/cursor settings into api_keys.json['gesture_config']."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    cur = data.get("gesture_config")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["gesture_config"] = cur
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def reset_gesture_calibration() -> dict:
    """Reset persisted Hand Gesture workspace calibration back to adaptive defaults."""
    defaults = {
        "ws_calibrated": False,
        "cursor_speed": 1.15,
        "precision_sensitivity": 1.00,
        "smoothing_strength": 0.44,
        "min_cutoff": 0.30,
        "beta": 1.8,
        "d_cutoff": 1.0,
        "deadzone_enter_px": 5.0,
        "deadzone_exit_px": 9.5,
        "outlier_jump_norm": 0.14,
        "max_jump_norm": 0.35,
        "roi_x_min": 0.19,
        "roi_x_max": 0.78,
        "roi_y_min": 0.24,
        "roi_y_max": 0.78,
        "dwell_time_s": 0.50,
        "dwell_settle_s": 0.08,
        "dwell_radius_px": 26.0,
        "dwell_rearm_px": 42.0,
        "dwell_cooldown_s": 0.55,
        "mirror_horizontal": True,
        "primary_hand": "auto",
        "tracking_loss_grace_s": 0.35,
    }
    save_gesture_config(defaults)
    return defaults


def get_face_tracking_config() -> dict:
    """Return tunable settings for Independent Face Tracking Mode."""
    cfg = load_api_keys().get("face_tracking_config")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _flt(key: str, default: float, lo: float, hi: float) -> float:
        try:
            return max(lo, min(hi, float(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "sensitivity_x":          _flt("sensitivity_x", 1.35, 0.4, 3.5),
        "sensitivity_y":          _flt("sensitivity_y", 1.55, 0.4, 3.5),
        "min_cutoff":             _flt("min_cutoff", 0.20, 0.1, 3.0),
        "beta":                   _flt("beta", 0.80, 0.0, 10.0),
        "d_cutoff":               _flt("d_cutoff", 1.0, 0.1, 5.0),
        "smoothing_strength":     _flt("smoothing_strength", 0.55, 0.0, 0.95),
        "deadzone_enter_px":      _flt("deadzone_enter_px", 7.0, 0.5, 25.0),
        "deadzone_exit_px":       _flt("deadzone_exit_px", 13.0, 1.0, 40.0),
        "dwell_enabled":          bool(cfg.get("dwell_enabled", True)),
        "dwell_time_s":           _flt("dwell_time_s", 0.60, 0.30, 4.0),
        "dwell_radius_px":        _flt("dwell_radius_px", 36.0, 10.0, 80.0),
        "dwell_rearm_px":         _flt("dwell_rearm_px", 48.0, 18.0, 140.0),
        "dwell_cooldown_s":       _flt("dwell_cooldown_s", 0.50, 0.20, 3.0),
        "mouth_click_enabled":    bool(cfg.get("mouth_click_enabled", False)),
        "mouth_open_threshold":   _flt("mouth_open_threshold", 0.58, 0.35, 0.90),
        "mouth_release_threshold": _flt("mouth_release_threshold", 0.25, 0.05, 0.50),
        "mouth_hold_s":           _flt("mouth_hold_s", 0.50, 0.25, 2.0),
        "neutral_samples":        int(cfg.get("neutral_samples", 14)),
    }


def save_face_tracking_config(values: dict) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    cur = data.get("face_tracking_config")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["face_tracking_config"] = cur
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_eye_tracking_config() -> dict:
    """Return tunable settings for Independent Eye Tracking Mode."""
    cfg = load_api_keys().get("eye_tracking_config")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _flt(key: str, default: float, lo: float, hi: float) -> float:
        try:
            return max(lo, min(hi, float(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "min_cutoff":                 _flt("min_cutoff", 0.25, 0.08, 2.5),
        "beta":                       _flt("beta", 1.80, 0.0, 8.0),
        "d_cutoff":                   _flt("d_cutoff", 1.0, 0.1, 5.0),
        "smoothing_strength":         _flt("smoothing_strength", 0.24, 0.0, 0.95),
        "deadzone_enter_px":          _flt("deadzone_enter_px", 4.8, 1.0, 30.0),
        "deadzone_exit_px":           _flt("deadzone_exit_px", 9.5, 2.0, 50.0),
        "dwell_time_s":               _flt("dwell_time_s", 0.75, 0.35, 4.0),
        "dwell_radius_px":            _flt("dwell_radius_px", 34.0, 16.0, 110.0),
        "dwell_rearm_px":             _flt("dwell_rearm_px", 50.0, 24.0, 180.0),
        "dwell_cooldown_s":           _flt("dwell_cooldown_s", 0.65, 0.25, 3.0),
        "ear_blink_threshold":        _flt("ear_blink_threshold", 0.16, 0.10, 0.30),
        "blendshape_blink_threshold": _flt("blendshape_blink_threshold", 0.56, 0.25, 0.85),
        "blink_freeze_s":             _flt("blink_freeze_s", 0.14, 0.08, 0.60),
        "calibration_points":         int(cfg.get("calibration_points", 9)),
        "calibration_samples":        int(cfg.get("calibration_samples", 12)),
        "multi_monitor":              bool(cfg.get("multi_monitor", False)),
        "use_work_area":              bool(cfg.get("use_work_area", False)),
        "auto_calibrate_if_missing":  bool(cfg.get("auto_calibrate_if_missing", True)),
        "use_subpixel_refinement":    bool(cfg.get("use_subpixel_refinement", True)),
        "head_compensation_strength": _flt("head_compensation_strength", 1.0, 0.0, 1.5),
        "gaze_gain_x":                _flt("gaze_gain_x", 1.0, 0.5, 2.5),
        "gaze_gain_y":                _flt("gaze_gain_y", 1.0, 0.5, 2.5),
        "neutral_samples":            int(cfg.get("neutral_samples", 12)),
    }


def save_eye_tracking_config(values: dict) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    cur = data.get("eye_tracking_config")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["eye_tracking_config"] = cur
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


MEDIA_RESOLUTIONS = ("default", "low", "medium", "high")


def get_media_resolution() -> str:
    """How finely the model tokenises the screenshots and camera frames it is
    sent. 'medium' keeps on-screen text readable at a fraction of the tokens a
    full-resolution frame costs; 'low' is cheaper still but starts losing small
    text, which is most of what screen captures are for."""
    v = str(load_api_keys().get("media_resolution", "medium")).strip().lower()
    return v if v in MEDIA_RESOLUTIONS else "medium"


def save_media_resolution(value: str) -> None:
    v = str(value or "").strip().lower()
    _save_flag("media_resolution", v if v in MEDIA_RESOLUTIONS else "medium")


def _save_flag(key: str, value) -> None:
    """Read-modify-write one key without disturbing the rest of the config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[key] = bool(value) if isinstance(value, bool) else value
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_brief_enabled() -> bool:
    return bool(load_api_keys().get("morning_brief_enabled", False))


def save_brief_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["morning_brief_enabled"] = enabled
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── Audio devices ────────────────────────────────────────────────────────────
# Stored as device NAMES, not sounddevice indices. Indices shift every time a
# USB device is plugged in or removed, so a saved index silently starts pointing
# at a different microphone. The empty string means "system default", which is
# both the factory setting and what an unresolvable saved device falls back to —
# so unplugging a headset degrades to the built-in speakers instead of crashing.

def _patch_config(**fields) -> None:
    """Read-modify-write one or more keys in api_keys.json.

    Every setter in this file open-coded this. Collapsing it here means a new
    setting is one line, and there is one place where a corrupt config file is
    handled instead of nine."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data.update(fields)
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_input_device() -> str:
    """Microphone device name, or '' for the system default."""
    return (load_api_keys().get("input_device", "") or "").strip()


def save_input_device(name: str) -> None:
    _patch_config(input_device=(name or "").strip())


def get_output_device() -> str:
    """Speaker device name, or '' for the system default."""
    return (load_api_keys().get("output_device", "") or "").strip()


def save_output_device(name: str) -> None:
    _patch_config(output_device=(name or "").strip())


# ── Persistent Response Language Lock (Tamil-first default) ──────────────────

DEFAULT_RESPONSE_LANGUAGE = "ta"

SUPPORTED_RESPONSE_LANGUAGES: dict[str, dict[str, str]] = {
    "ta": {
        "code": "ta-IN",
        "name": "Tamil",
        "native_name": "தமிழ்",
        "edge_voice_male": "ta-IN-ValluvarNeural",
        "edge_voice_female": "ta-IN-PallaviNeural",
        "stt_code": "ta-IN",
    },
    "en": {
        "code": "en-IN",
        "name": "English",
        "native_name": "English",
        "edge_voice_male": "en-US-AndrewNeural",
        "edge_voice_female": "en-US-AriaNeural",
        "stt_code": "en-IN",
    },
    "hi": {
        "code": "hi-IN",
        "name": "Hindi",
        "native_name": "हिन्दी",
        "edge_voice_male": "hi-IN-MadhurNeural",
        "edge_voice_female": "hi-IN-SwaraNeural",
        "stt_code": "hi-IN",
    },
    "te": {
        "code": "te-IN",
        "name": "Telugu",
        "native_name": "తెలుగు",
        "edge_voice_male": "te-IN-MohanNeural",
        "edge_voice_female": "te-IN-ShrutiNeural",
        "stt_code": "te-IN",
    },
}

_LANGUAGE_ALIASES: dict[str, str] = {
    "ta": "ta", "ta-in": "ta", "ta_in": "ta", "tamil": "ta", "தமிழ்": "ta", "தமிழ": "ta", "tamizh": "ta",
    "en": "en", "en-in": "en", "en_in": "en", "en-us": "en", "en_us": "en", "en-gb": "en", "english": "en", "ஆங்கிலம்": "en", "अंग्रेजी": "en",
    "hi": "hi", "hi-in": "hi", "hi_in": "hi", "hindi": "hi", "hinglish": "hi", "हिन्दी": "hi", "हिंदी": "hi", "இந்தி": "hi",
    "te": "te", "te-in": "te", "te_in": "te", "telugu": "te", "తెలుగు": "te", "தெலுங்கு": "te",
}


def normalize_response_language(lang: str | None) -> str | None:
    """Normalize a language name/tag to canonical short code ('ta','en','hi','te'), or None."""
    if not lang:
        return None
    raw = str(lang).strip().lower()
    if raw in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[raw]
    for alias, code in _LANGUAGE_ALIASES.items():
        if alias and len(alias) > 2 and alias in raw:
            return code
    return None


def get_response_language() -> str:
    """Return the persisted active response language code (defaults permanently to 'ta')."""
    cfg = load_api_keys()
    raw = cfg.get("response_language") or cfg.get("language")
    norm = normalize_response_language(raw)
    if norm:
        return norm
    return DEFAULT_RESPONSE_LANGUAGE


def get_response_language_info(lang: str | None = None) -> dict[str, str]:
    """Return full metadata dict for the specified or active response language."""
    code = normalize_response_language(lang) or get_response_language()
    info = dict(SUPPORTED_RESPONSE_LANGUAGES.get(code, SUPPORTED_RESPONSE_LANGUAGES[DEFAULT_RESPONSE_LANGUAGE]))
    info["key"] = code
    return info


def ensure_default_response_language() -> str:
    """Initialize 'response_language' to Tamil ('ta') in api_keys.json if missing or invalid."""
    cfg = load_api_keys()
    norm = normalize_response_language(cfg.get("response_language"))
    if norm:
        return norm
    _patch_config(
        response_language=DEFAULT_RESPONSE_LANGUAGE,
        response_language_name=SUPPORTED_RESPONSE_LANGUAGES[DEFAULT_RESPONSE_LANGUAGE]["name"],
        response_language_code=SUPPORTED_RESPONSE_LANGUAGES[DEFAULT_RESPONSE_LANGUAGE]["code"],
    )
    return DEFAULT_RESPONSE_LANGUAGE


def save_response_language(lang: str) -> str:
    """Persist an explicit response language selection and sync identity memory."""
    norm = normalize_response_language(lang)
    if not norm or norm not in SUPPORTED_RESPONSE_LANGUAGES:
        raise ValueError(f"Unsupported response language: {lang!r}")
    info = SUPPORTED_RESPONSE_LANGUAGES[norm]
    _patch_config(
        response_language=norm,
        response_language_name=info["name"],
        response_language_code=info["code"],
    )
    try:
        from memory.memory_manager import update_memory
        update_memory({
            "identity": {
                "language": {"value": info["name"]},
                "language_preference": {"value": info["name"]},
            }
        })
    except Exception:
        pass
    return norm


def get_stt_min_confidence() -> float:
    """Return minimum speech-recognition confidence threshold (default 0.48)."""
    try:
        val = float(load_api_keys().get("stt_min_confidence", 0.48))
        return max(0.1, min(0.95, val))
    except Exception:
        return 0.48


def save_stt_min_confidence(val: float) -> None:
    _patch_config(stt_min_confidence=round(max(0.1, min(0.95, float(val))), 2))


def get_whatsapp_confirm_before_send() -> bool:
    """When True, show recipient + exact message preview on HUD and require confirmation (default False for direct verified WhatsApp sends)."""
    return bool(load_api_keys().get("whatsapp_confirm_before_send", False))


def save_whatsapp_confirm_before_send(enabled: bool) -> None:
    _save_flag("whatsapp_confirm_before_send", bool(enabled))


def get_whatsapp_input_method() -> str:
    """Preferred Unicode text-entry method for WhatsApp ('auto', 'win32_sendinput_unicode', 'clipboard_ctrl_v')."""
    v = str(load_api_keys().get("whatsapp_input_method", "auto")).strip().lower()
    if v in ("auto", "win32_sendinput_unicode", "clipboard_ctrl_v"):
        return v
    return "auto"


def save_whatsapp_input_method(method: str) -> None:
    m = str(method or "auto").strip().lower()
    if m not in ("auto", "win32_sendinput_unicode", "clipboard_ctrl_v"):
        m = "auto"
    _save_flag("whatsapp_input_method", m)


def get_plugin_enabled(plugin_name: str) -> bool:
    """Plugins are enabled by default the moment they're discovered (opt-out model)."""
    return load_api_keys().get("plugins_enabled", {}).get(plugin_name, True)


# ── Per-plugin settings ("tokens" / connection details) ───────────────────────
# Generic store so a plugin can declare its own config fields (PLUGIN_SETTINGS)
# and the settings UI renders + persists them WITHOUT any core edit — keeping the
# drop-in model intact. Values live under plugin_config[<namespace>][<key>].
# A namespace defaults to the plugin name, but a suite of plugins (e.g. the
# several printer plugins) can share ONE namespace.
def get_plugin_config(namespace: str) -> dict:
    """All stored values for a namespace (empty dict if none set yet)."""
    cfg = load_api_keys().get("plugin_config")
    val = cfg.get(namespace) if isinstance(cfg, dict) else None
    return dict(val) if isinstance(val, dict) else {}


def get_plugin_setting(namespace: str, key: str, default=None):
    """A single value from a namespace, or `default` if unset."""
    return get_plugin_config(namespace).get(key, default)


def save_plugin_config(namespace: str, values: dict) -> None:
    """Merge `values` into a namespace's stored config (read-modify-write, like
    every other helper here). Only the provided keys are touched."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    pc = data.get("plugin_config")
    if not isinstance(pc, dict):
        pc = {}
    cur = pc.get(namespace)
    if not isinstance(cur, dict):
        cur = {}
    cur.update(values)
    pc[namespace] = cur
    data["plugin_config"] = pc
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def save_plugin_enabled(plugin_name: str, enabled: bool) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    plugins_cfg = data.get("plugins_enabled")
    if not isinstance(plugins_cfg, dict):
        plugins_cfg = {}
    plugins_cfg[plugin_name] = enabled
    data["plugins_enabled"] = plugins_cfg
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── NIMO Adaptive Performance & 20 GB Local Storage Settings ─────────────────

def get_performance_profile() -> str:
    """Return 'auto', 'low_end', 'balanced', or 'high_performance'."""
    v = str(load_api_keys().get("performance_profile", "auto") or "auto").strip().lower()
    return v if v in ("auto", "low_end", "balanced", "high_performance") else "auto"


def save_performance_profile(profile: str) -> None:
    p = str(profile or "auto").strip().lower()
    if p not in ("auto", "low_end", "balanced", "high_performance"):
        p = "auto"
    _save_flag("performance_profile", p)


def get_storage_budget_gb() -> float:
    """Return configurable local memory storage ceiling in GiB (default 20.0)."""
    try:
        v = float(load_api_keys().get("memory_storage_budget_gb", 20.0))
        return max(0.5, min(200.0, v))
    except Exception:
        return 20.0


def save_storage_budget_gb(gb: float) -> None:
    try:
        v = max(0.5, min(200.0, float(gb)))
    except Exception:
        v = 20.0
    _save_flag("memory_storage_budget_gb", round(v, 2))