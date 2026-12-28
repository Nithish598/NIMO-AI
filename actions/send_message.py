import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

from core import confirm as confirm_gate
from core.message_extractor import (
    WhatsAppCommandRecord,
    get_duplicate_guard,
    is_valid_recipient_name,
    normalize_contact_query,
    sanitize_outgoing_message,
    write_whatsapp_audit_log,
    _detect_actual_script,
)
from memory.config_manager import (
    get_whatsapp_confirm_before_send,
    get_whatsapp_input_method,
)

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.06
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _get_os() -> str:
    try:
        cfg = json.loads(
            (_base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8")
        )
        return cfg.get("os_system", "windows").lower()
    except Exception:
        return "windows"


def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _paste_text(text: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    if os_name == "windows":
        try:
            from actions._whatsapp_driver import enter_unicode_text
            ok, _ = enter_unicode_text(text, method=get_whatsapp_input_method())
            if ok:
                return
        except Exception:
            pass

    paste_hotkey = ("command", "v") if os_name == "mac" else ("ctrl", "v")
    if _PYPERCLIP:
        prev = None
        try:
            prev = pyperclip.paste()
        except Exception:
            prev = None
        pyperclip.copy(text)
        time.sleep(0.12)
        pyautogui.hotkey(*paste_hotkey)
        time.sleep(0.12)
        if prev is not None:
            try:
                pyperclip.copy(prev)
            except Exception:
                pass
    elif text.isascii():
        pyautogui.write(text, interval=0.03)
    else:
        raise RuntimeError("Unicode text entry unavailable — refusing to drop non-ASCII characters.")


def _clear_and_paste(text: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    select_all = ("command", "a") if os_name == "mac" else ("ctrl", "a")
    pyautogui.hotkey(*select_all)
    time.sleep(0.1)
    pyautogui.press("delete")
    time.sleep(0.1)
    _paste_text(text)


def _open_app(app_name: str) -> bool:
    _require_pyautogui()
    os_name = _get_os()

    try:
        if os_name == "windows":
            pyautogui.press("win")
            time.sleep(0.5)
            _paste_text(app_name)
            time.sleep(0.6)
            pyautogui.press("enter")
            time.sleep(2.5)
            return True

        elif os_name == "mac":
            result = subprocess.run(
                ["open", "-a", app_name],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                result = subprocess.run(
                    ["open", "-a", f"{app_name}.app"],
                    capture_output=True, text=True, timeout=10,
                )
            time.sleep(2.5)
            return result.returncode == 0

        else:
            launched = False
            for launcher in [
                ["gtk-launch", app_name.lower()],
                [app_name.lower()],
            ]:
                try:
                    subprocess.Popen(
                        launcher,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    launched = True
                    break
                except FileNotFoundError:
                    continue
            time.sleep(2.5)
            return launched

    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open {app_name}: {e}")
        return False


def _open_browser_url(url: str) -> bool:
    import webbrowser
    try:
        webbrowser.open(url)
        time.sleep(4.0)
        return True
    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open browser: {e}")
        return False


def _search_in_app(query: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    search_hotkey = ("command", "f") if os_name == "mac" else ("ctrl", "f")

    pyautogui.hotkey(*search_hotkey)
    time.sleep(0.5)
    _clear_and_paste(query)
    time.sleep(1.0)


def _desktop_send(app_name: str, receiver: str, message: str) -> str:
    if not _open_app(app_name):
        return f"Could not open {app_name}."

    time.sleep(1.0)
    _search_in_app(receiver)
    pyautogui.press("enter")
    time.sleep(0.8)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)
    return f"Message sent to {receiver} via {app_name}."


def _execute_whatsapp_verified(record: WhatsAppCommandRecord) -> str:
    """Send a WhatsApp message strictly via actions/_whatsapp_driver.py.

    NEVER falls back to blind _desktop_send('WhatsApp', ...) typing — if the
    verified driver cannot locate the contact, encounters ambiguity, detects a
    chat header mismatch, or fails Unicode verification, the message is NOT sent.
    """
    guard = get_duplicate_guard()
    allowed, block_reason = guard.check_and_reserve(
        record.command_id, "whatsapp", record.recipient, record.extracted_message
    )
    if not allowed:
        record.execution_result = block_reason
        record.success = False
        record.send_operation_count = 0
        write_whatsapp_audit_log(record)
        return f"The message to {record.recipient} was NOT sent on WhatsApp: {block_reason}"

    try:
        from actions._whatsapp_driver import get_driver
        driver = get_driver()
    except Exception as e:
        guard.release_on_failure("whatsapp", record.recipient, record.extracted_message, command_id=record.command_id, keep_command_id=True)
        record.execution_result = f"WhatsApp verified driver unavailable: {e}"
        record.success = False
        record.send_operation_count = 0
        write_whatsapp_audit_log(record)
        return (
            f"The message to {record.recipient} was NOT sent on WhatsApp: "
            f"verified WhatsApp driver is unavailable ({e}). Blind typing is disabled for safety."
        )

    # Phase 4: Event-driven Application Readiness check — ensure WhatsApp Desktop
    # is genuinely loaded & responsive BEFORE searching contacts (fixes slow-load misses!)
    try:
        from core.app_readiness import wait_for_window_ready
        _wa_ready = wait_for_window_ready(
            "WhatsApp",
            process_names=("whatsapp.root.exe", "whatsapp.exe"),
            title_patterns=("whatsapp",),
            timeout_s=0.6,
            focus=True,
        )
        if not _wa_ready.ready:
            try:
                subprocess.Popen(["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"], shell=False)
            except Exception:
                pass
            _wa_ready = wait_for_window_ready(
                "WhatsApp",
                process_names=("whatsapp.root.exe", "whatsapp.exe"),
                title_patterns=("whatsapp",),
                timeout_s=15.0,
                focus=True,
                verify_uia=True,
            )
            if not _wa_ready.ready:
                guard.release_on_failure("whatsapp", record.recipient, record.extracted_message, command_id=record.command_id, keep_command_id=True)
                record.execution_result = _wa_ready.error
                record.success = False
                write_whatsapp_audit_log(record)
                return f"The message to {record.recipient} was NOT sent because WhatsApp did not finish loading: {_wa_ready.error}"
    except Exception:
        pass

    input_method = get_whatsapp_input_method()
    try:
        res = driver.send_text_message(
            record.recipient,
            record.extracted_message,
            input_method=input_method,
            dry_run=False,
        )
    except Exception as e:
        guard.release_on_failure("whatsapp", record.recipient, record.extracted_message, command_id=record.command_id, keep_command_id=True)
        record.execution_result = f"WhatsApp driver exception: {e}"
        record.success = False
        record.send_operation_count = 0
        write_whatsapp_audit_log(record)
        return (
            f"The message to {record.recipient} was NOT sent on WhatsApp: {e}. "
            "Tell the user plainly that it was not sent."
        )

    record.selected_contact = res.selected_contact
    record.final_text_entered = res.final_text_entered
    record.keyboard_input_method = res.keyboard_input_method
    record.send_operation_count = res.send_operation_count
    record.success = bool(res.sent)
    record.execution_result = res.reason

    if not res.sent:
        guard.release_on_failure("whatsapp", record.recipient, record.extracted_message, command_id=record.command_id, keep_command_id=True)
        write_whatsapp_audit_log(record)
        return (
            f"The message to {record.recipient} was NOT sent on WhatsApp: {res.reason} "
            "Tell the user plainly that it was not sent, and why — do not say it was sent."
        )

    write_whatsapp_audit_log(record)
    return f"Message sent to {res.selected_contact or record.recipient} via WhatsApp."


def _send_whatsapp(receiver: str, message: str, record: Optional[WhatsAppCommandRecord] = None) -> str:
    rec_obj = record or WhatsAppCommandRecord(
        source="direct",
        parsed_intent="send_whatsapp_message",
        platform="WhatsApp",
        recipient=receiver,
        extracted_message=message,
        detected_message_script=_detect_actual_script(message),
    )
    # Enforce exact immutable fields on record
    rec_obj.recipient = receiver
    rec_obj.extracted_message = message
    rec_obj.platform = "WhatsApp"
    if not rec_obj.detected_message_script:
        rec_obj.detected_message_script = _detect_actual_script(message)

    if get_whatsapp_confirm_before_send():
        rec_obj.confirmation_status = "pending"
        title = f"WhatsApp → {rec_obj.recipient}"
        lang_tag = rec_obj.requested_language if rec_obj.requested_language != "unspecified" else rec_obj.detected_message_script
        detail = (
            f"Recipient: {rec_obj.recipient}\n"
            f"Exact message: {rec_obj.extracted_message}\n"
            f"Language/Script: {lang_tag}\n"
            f"Command ID: {rec_obj.command_id}"
        )

        def _do_confirmed_send() -> str:
            rec_obj.confirmation_status = "confirmed"
            return _execute_whatsapp_verified(rec_obj)

        prompt_res = confirm_gate.request(
            key=f"wa-{rec_obj.command_id}",
            title=title,
            detail=detail,
            run=_do_confirmed_send,
        )
        rec_obj.execution_result = prompt_res
        write_whatsapp_audit_log(rec_obj)
        return (
            f"[CONFIRMATION_PENDING] Preview shown on HUD for WhatsApp message to "
            f"{rec_obj.recipient}: '{rec_obj.extracted_message}'. "
            "Do NOT claim it was sent — ask the user to confirm on screen."
        )

    rec_obj.confirmation_status = "not_required"
    return _execute_whatsapp_verified(rec_obj)


def _send_telegram(receiver: str, message: str) -> str:
    return _desktop_send("Telegram", receiver, message)


def _send_signal(receiver: str, message: str) -> str:
    return _desktop_send("Signal", receiver, message)


def _send_discord(receiver: str, message: str) -> str:
    return _desktop_send("Discord", receiver, message)


def _send_instagram(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.instagram.com/direct/new/"):
        return "Could not open Instagram in browser."

    _paste_text(receiver)
    time.sleep(1.5)

    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(0.4)

    for _ in range(4):
        pyautogui.press("tab")
        time.sleep(0.15)
    pyautogui.press("enter")
    time.sleep(2.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Instagram."


def _send_messenger(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.messenger.com/"):
        return "Could not open Messenger in browser."

    _search_in_app(receiver)
    time.sleep(0.5)
    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(1.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Messenger."


_PLATFORM_MAP = [
    ({"whatsapp", "wp", "wapp"},      _send_whatsapp),
    ({"telegram", "tg"},              _send_telegram),
    ({"instagram", "ig", "insta"},    _send_instagram),
    ({"signal"},                      _send_signal),
    ({"discord"},                     _send_discord),
    ({"messenger", "facebook", "fb"}, _send_messenger),
]


def _resolve_platform(platform_str: str):
    key = platform_str.lower().strip()
    for keywords, handler in _PLATFORM_MAP:
        if any(k in key for k in keywords):
            return handler
    return lambda r, m: _desktop_send(platform_str.strip().title(), r, m)


def send_message(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    # Fresh per-command record passed from main.py (never mutated by LLM responses)
    cmd_record: Optional[WhatsAppCommandRecord] = params.get("_command_record") if isinstance(params.get("_command_record"), WhatsAppCommandRecord) else None

    if cmd_record is not None:
        receiver = normalize_contact_query(cmd_record.recipient.strip())
        message_text = sanitize_outgoing_message(cmd_record.extracted_message.strip())
        cmd_record.recipient = receiver
        cmd_record.extracted_message = message_text
        platform = (cmd_record.platform or "WhatsApp").strip()
    else:
        receiver = normalize_contact_query(str(params.get("receiver", "")).strip())
        message_text = sanitize_outgoing_message(str(params.get("message_text", "")).strip())
        platform = str(params.get("platform", "whatsapp")).strip()

    if not receiver or not is_valid_recipient_name(receiver):
        return "Please specify a valid recipient contact name."
    if not message_text:
        return "Please specify the message content."
    if not _PYAUTOGUI:
        return "PyAutoGUI is not installed — cannot control the desktop."

    preview = message_text[:60] + ("…" if len(message_text) > 60 else "")
    print(f"[SendMessage] 📨 {platform} → {receiver}: {preview}")
    if player:
        player.write_log(f"[msg] {platform} → {receiver} | {preview}")

    try:
        handler = _resolve_platform(platform)
        if handler is _send_whatsapp:
            result = _send_whatsapp(receiver, message_text, record=cmd_record)
        else:
            result = handler(receiver, message_text)
    except Exception as e:
        result = f"Could not send message: {e}"

    lowered = result.lower()
    ok = (
        "sent" in lowered
        and "not sent" not in lowered
        and "confirmation_pending" not in lowered
    )
    print(f"[SendMessage] {'✅' if ok else 'ℹ️'} {result}")
    if player:
        player.write_log(f"[msg] {result}")

    return result


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "send_message",
    "description": (
        "Sends ONLY the EXACT text message explicitly requested by the user via "
        "WhatsApp, Telegram, or another messaging platform. "
        "SCRIPT RULES: "
        "(1) English message -> keep English verbatim. "
        "(2) Natural Tamil/Tanglish command WITHOUT explicit 'Tamil-la' -> use Tanglish (Latin letters, e.g. 'enna panra', 'nee epdi irukka', 'saaptiya'). "
        "(3) Pure Tamil script ONLY when user explicitly asks 'Tamil-la' / 'in Tamil' / 'தமிழ்ல'. "
        "(4) Mixed English+Tanglish -> preserve both as spoken. "
        "NEVER append translations, greetings, explanations, recipient names, or AI responses. "
        "If the result says NOT sent or CONFIRMATION_PENDING, state that plainly and NEVER claim it was sent."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "receiver": {
                "type": "STRING",
                "description": "Exact recipient contact name requested by the user"
            },
            "message_text": {
                "type": "STRING",
                "description": "EXACT verbatim message text requested — no translation, no added words"
            },
            "platform": {
                "type": "STRING",
                "description": "Platform: WhatsApp, Telegram, etc."
            }
        },
        "required": [
            "receiver",
            "message_text",
            "platform"
        ]
    },
    "handler": send_message,
}
