# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
actions/autonomous_browser.py — Single Auto-Discovered Live Tool for ULTRON's
Autonomous Browser Intelligence & Vercel Agent Browser Integration.

Routes goal-driven web automation through:
  - Primary execution engine: Vercel Agent Browser (`core/agent_browser_client.py`)
  - Universal observe-understand-act-verify loop + coordinated Chrome visual fallback (`core/autonomous_browser_engine.py`)
  - Universal Form Intelligence (`core/browser_form_engine.py`)
  - Specialized Workflows (`core/browser_workflows.py`: shopping, train, flight, food, research)

Leaves Gmail (`gmail_browser_control`), YouTube (`youtube_control`), WhatsApp Web,
and simple Chrome tab/ChatGPT commands (`browser_control`) 100% untouched.
"""
from __future__ import annotations

import json
import time
from typing import Any

from core.agent_browser_client import AgentBrowserClient
from core.autonomous_browser_engine import BrowserTaskStatus, get_autonomous_browser_engine
from core.browser_workflows import (
    _clean_shopping_query_text,
    _has_explicit_cart_intent,
    get_browser_workflow_manager,
    parse_budget_inr,
)


_ECOM_STORE_TOKENS = ("flipkart", "amazon", "meesho", "shopsy", "shopsee")
_FOOD_PLATFORM_TOKENS = ("swiggy", "zomato", "blinkit", "grofers", "zepto", "zeptonow")


def _detect_explicit_ecommerce_store(params: dict[str, Any]) -> str:
    """Return canonical e-commerce store ('flipkart'|'amazon'|'meesho'|'shopsy') ONLY when
    explicitly targeted in site/url/goal/query — prevents research/run_task from wandering to
    external review blogs (e.g. 91mobiles/gadgets360) when Boss specifically named Flipkart."""
    for key in ("site", "url", "goal", "query"):
        val = str(params.get(key) or "").strip().lower()
        if not val:
            continue
        for tok in _ECOM_STORE_TOKENS:
            if tok in val:
                return "shopsy" if tok == "shopsee" else tok
    return ""


def _detect_explicit_food_platform(params: dict[str, Any]) -> str:
    """Return canonical food/grocery platform ('swiggy'|'zomato'|'blinkit'|'zepto') ONLY when
    explicitly targeted in site/url/goal/query — guarantees food/grocery requests NEVER hijack to Flipkart."""
    for key in ("site", "url", "goal", "query"):
        val = str(params.get(key) or "").strip().lower()
        if not val:
            continue
        if "blinkit" in val or "grofers" in val:
            return "blinkit"
        if "zepto" in val:
            return "zepto"
        if "zomato" in val:
            return "zomato"
        if "swiggy" in val:
            return "swiggy"
    return ""


def _detect_active_food_platform(eng: Any) -> str:
    """Return the currently active food/grocery platform if ULTRON's active browser task/checkpoint is on one."""
    sources = []
    t = getattr(eng, "_active_task", None)
    if t is not None:
        sources.extend([getattr(t, "website", ""), getattr(t, "current_url", ""), getattr(t, "workflow", "")])
    cp = getattr(getattr(eng, "login_checkpoints", None), "active_checkpoint", None)
    if cp is not None:
        sources.extend([getattr(cp, "website", ""), getattr(cp, "target_url", "")])
    joined = " ".join(str(s or "").lower() for s in sources)
    if "blinkit" in joined:
        return "blinkit"
    if "zepto" in joined:
        return "zepto"
    if "zomato" in joined:
        return "zomato"
    if "swiggy" in joined:
        return "swiggy"
    return ""


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    s = str(raw or "").strip()
    if not s:
        return {}
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    # Tolerate simple key=value; key2=value2 strings
    out: dict[str, Any] = {}
    for part in s.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k, v = k.strip(), v.strip()
            if k:
                out[k] = v
    return out


def _run_direct_cli(params: dict[str, Any]) -> dict[str, Any]:
    """Execute deterministic zero-token Agent Browser CLI commands directly (0 LLM tokens)."""
    eng = get_autonomous_browser_engine()
    cli = eng.client
    cmd = str(params.get("cmd") or "").strip().lower()
    headed = bool(params.get("headed", True))
    sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
    target = str(params.get("target") or "").strip()
    text = str(params.get("text") or params.get("query") or "")
    url = str(params.get("url") or "").strip()
    direction = str(params.get("direction") or "down").strip().lower()

    if cmd == "open":
        res = cli.open(url or target, session=sess, headed=headed, cancel_event=eng._cancel_event)
    elif cmd == "back":
        res = cli.back(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "forward":
        res = cli.forward(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "reload":
        res = cli.reload(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "snapshot":
        res = cli.snapshot(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "read":
        res = cli.read(url or None, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "click":
        res = cli.click(target, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "dblclick":
        res = cli.dblclick(target, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "fill":
        res = cli.fill(target, text, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "type":
        res = cli.type_text(target, text, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "press":
        res = cli.press(text or target or "Enter", session=sess, cancel_event=eng._cancel_event)
    elif cmd == "select":
        res = cli.select(target, text, by="label", session=sess, cancel_event=eng._cancel_event)
    elif cmd == "check":
        res = cli.check(target, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "uncheck":
        res = cli.uncheck(target, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "scroll":
        res = cli.scroll(direction, 600, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "tabs":
        res = cli.tabs_list(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "tab_new":
        res = cli.tab_new(url or None, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "tab_switch":
        res = cli.tab_switch(target or text or 0, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "tab_close":
        res = cli.tab_close(target or None, session=sess, cancel_event=eng._cancel_event)
    elif cmd == "get_text":
        res = cli.get_text(target or "body", session=sess, cancel_event=eng._cancel_event)
    elif cmd == "get_url":
        res = cli.get_url(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "get_title":
        res = cli.get_title(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "screenshot":
        res = cli.screenshot(session=sess, cancel_event=eng._cancel_event)
    elif cmd == "close":
        res = cli.close(session=sess)
    else:
        return {"ok": False, "verification_status": "FAILED", "error": f"Unsupported direct browser_cmd '{cmd}'."}

    return {
        "ok": res.ok,
        "verification_status": "COMPLETED_AND_VERIFIED" if res.ok else ("CANCELLED" if res.cancelled else "FAILED"),
        "command": res.command,
        "data": res.data,
        "error": res.error,
        "elapsed_ms": round(res.elapsed_ms, 1),
        "token_telemetry": {"cli_commands_zero_tokens": 1, "llm_calls": 0},
    }


_ACTION_ALIASES: dict[str, str] = {
    "open_task": "run_task",
    "start_task": "run_task",
    "resume": "continue_task",
    "resume_task": "continue_task",
    "shopping": "shop",
    "ecommerce": "shop",
    "order_food": "food",
    "order_grocery": "grocery",
    "groceries": "grocery",
    "trains": "train",
    "flights": "flight",
    "movies": "movie",
    "book_movie": "movie",
    "movie_tickets": "movie",
    "seat_map": "movie",
    "edit_field": "edit_form_field",
    "correct_field": "edit_form_field",
    "update_field": "edit_form_field",
    "clear_and_refill": "clear_form",
    "reset_form": "clear_form",
    "refill_form": "clear_form",
    "back_section": "form_back",
    "previous_section": "form_back",
    "cleanup_browser": "cleanup",
    "free_ram": "cleanup",
    "change_address": "checkout_address",
    "switch_address": "checkout_address",
    "new_address": "checkout_address",
    "add_address": "checkout_address",
    "supercoins": "checkout_supercoins",
    "use_supercoins": "checkout_supercoins",
    "remove_cart_item": "cart_remove",
    "remove_from_cart": "cart_remove",
    "clear_cart": "cart_remove",
    "empty_cart": "cart_remove",
    "update_quantity": "cart_quantity",
    "change_quantity": "cart_quantity",
}


def _normalize_action_and_params(params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Tolerate malformed Gemini Live action strings like 'food, prepare_checkout:true' and safe aliases."""
    raw_act = str(params.get("action") or "status").strip()
    if "," in raw_act or ";" in raw_act or ":" in raw_act or "=" in raw_act:
        parts = [p.strip() for p in raw_act.replace(";", ",").split(",") if p.strip()]
        act = parts[0].lower().split()[0] if parts else "status"
        for extra in parts[1:]:
            sep = ":" if ":" in extra else ("=" if "=" in extra else "")
            if sep:
                k, v = extra.split(sep, 1)
                k = k.strip().lower()
                vs = v.strip().lower()
                if vs in ("true", "1", "yes"):
                    params.setdefault(k, True)
                elif vs in ("false", "0", "no"):
                    params.setdefault(k, False)
                else:
                    params.setdefault(k, v.strip())
        act = _ACTION_ALIASES.get(act, act)
        return act, params
    low = raw_act.lower()
    return _ACTION_ALIASES.get(low, low), params


def autonomous_browser(parameters: dict[str, Any], player=None, **kwargs) -> str:
    params = dict(parameters or {})
    action, params = _normalize_action_and_params(params)
    mgr = get_browser_workflow_manager()
    eng = mgr.engine
    if player is not None:
        eng.attach_ui_sink(player)

    # If an explicit authorization review is ALREADY pending and Gemini Live calls the workflow
    # action with approved=True (instead of action='authorize'), execute the pending approval cleanly.
    # NEVER bypasses authorization when no pending review exists!
    if (
        params.get("approved") is True
        and action in ("shop", "food", "grocery", "train", "flight", "movie", "fill_form")
        and eng._pending_auth_callback is not None
        and eng._active_task is not None
        and eng._active_task.verification_status == BrowserTaskStatus.WAITING_FOR_USER_AUTHORIZATION
    ):
        res = eng.authorize_pending_action(approved=True)
        return json.dumps(res, ensure_ascii=False)

    # Active LoginCheckpoint Protection & Auto-Resume Router:
    # 1. If Boss says "login done" / "logged in" / "continue" / "add to cart" while a LoginCheckpoint is active,
    #    route cleanly to continue_task even if Gemini Live called action='shop' or 'run_task'!
    # 2. If Gemini Live fires a duplicate tool call on the SAME store within 12s of opening the login window
    #    (before Boss has even had time to enter OTP!), do NOT overwrite/destroy the login page — preserve it!
    _active_cp = eng.login_checkpoints.active_checkpoint
    if _active_cp is not None and action in ("shop", "run_task", "food", "grocery", "train", "flight", "movie", "fill_form"):
        _raw_gq = f"{params.get('goal') or ''} {params.get('query') or ''} {params.get('text') or ''}".lower()
        _is_resume_phrase = any(
            k in _raw_gq
            for k in (
                "login done", "logged in", "signed in", "finished login", "login complete",
                "login panniten", "login mudichiten", "continue", "resume", "proceed",
                "add to cart", "add into cart", "place order",
            )
        )
        _req_store = _detect_explicit_ecommerce_store(params) or _detect_explicit_food_platform(params)
        _cp_site = str(getattr(_active_cp, "website", "") or "").lower()
        _same_store = (not _req_store) or (_req_store in _cp_site)
        _age_s = time.time() - float(getattr(_active_cp, "created_at", 0.0) or 0.0)
        if _is_resume_phrase:
            action = "continue_task"
        elif _same_store and _age_s < 12.0 and eng._active_task is not None:
            _hold_snap = eng._active_task.to_dict()
            _hold_snap["message"] = (
                (eng._active_task.pending_user_input or {}).get("prompt")
                or f"Still waiting for you to complete login on {_active_cp.website} in Chrome. Once logged in, say 'login done'."
            )
            return json.dumps(_hold_snap, ensure_ascii=False)

    # Strict Food/Grocery vs E-Commerce Platform Lock:
    # 0. If Boss explicitly named Swiggy/Zomato/Blinkit/Zepto (and NOT an e-commerce store),
    #    NEVER let action='shop', 'research', 'run_task', or stale 'continue_task' hijack to Flipkart!
    _explicit_store = _detect_explicit_ecommerce_store(params)
    _explicit_food = _detect_explicit_food_platform(params)
    _active_food = _detect_active_food_platform(eng)
    _food_plat_resolved = _explicit_food or ("" if _explicit_store else _active_food)

    if _explicit_food and not _explicit_store:
        if action in ("shop", "research", "run_task"):
            _gl_f = f"{params.get('goal') or ''} {params.get('query') or ''}".lower()
            action = "grocery" if _explicit_food in ("blinkit", "zepto") else "food"
            params["site"] = _explicit_food
            if _has_explicit_cart_intent(_gl_f) or any(k in _gl_f for k in ("place order", "payment", "order potru", "order pannu")):
                params["prepare_checkout"] = True
        elif (
            action == "continue_task"
            and eng._pending_resume_callback is None
            and eng.login_checkpoints.active_checkpoint is None
        ):
            action = "grocery" if _explicit_food in ("blinkit", "zepto") else "food"
            params["site"] = _explicit_food

    # 1. If Gemini Live calls action='research' when Boss explicitly named Flipkart/Amazon/Meesho/Shopsy
    #    (and no external non-store URLs were supplied), route straight to ShoppingWorkflow on THAT store
    #    so ULTRON NEVER wanders to 91mobiles.com / gadgets360.com!
    _urls_arg = params.get("urls") if isinstance(params.get("urls"), list) else []
    _has_external_urls = bool(
        _urls_arg and any(not any(st in str(u).lower() for st in _ECOM_STORE_TOKENS) for u in _urls_arg)
    )
    if action == "research" and _explicit_store and not _has_external_urls:
        action = "shop"
        params["site"] = _explicit_store
        params["prepare_checkout"] = False
    # 2. If Gemini Live calls action='run_task' for an e-commerce store or cart preparation,
    #    route straight to deterministic ShoppingWorkflow (0-LLM product extraction + icon ATC + safety gate)!
    elif action == "run_task" and not _explicit_food and (
        _explicit_store
        or bool(params.get("prepare_checkout"))
        or _has_explicit_cart_intent(f"{params.get('goal') or ''} {params.get('query') or ''}")
    ):
        if not _explicit_store and _active_food:
            action = "grocery" if _active_food in ("blinkit", "zepto") else "food"
            params["site"] = _active_food
        else:
            action = "shop"
            if _explicit_store and not params.get("site"):
                params["site"] = _explicit_store
        if _has_explicit_cart_intent(f"{params.get('goal') or ''} {params.get('query') or ''}"):
            params["prepare_checkout"] = True
    # 3. If Gemini Live calls action='continue_task' with NO paused task waiting, but with an explicit
    #    e-commerce cart/shopping request (e.g. Tamil 'Realme 16x 5G mobile-ஐ கார்ட்டில் சேர்க்கவும்'),
    #    route straight to ShoppingWorkflow (or FoodGroceryWorkflow if active task is food/grocery)!
    elif (
        action == "continue_task"
        and eng._pending_resume_callback is None
        and eng.login_checkpoints.active_checkpoint is None
        and not _explicit_food
        and (
            _explicit_store
            or _has_explicit_cart_intent(f"{params.get('goal') or ''} {params.get('query') or ''}")
            or any(
                k in f"{params.get('goal') or ''} {params.get('query') or ''}".lower()
                for k in ("remove all", "clear cart", "empty cart", "remove other", "keep only", "place order", "supercoin")
            )
        )
    ):
        if not _explicit_store and _active_food:
            action = "grocery" if _active_food in ("blinkit", "zepto") else "food"
            params["site"] = _active_food
        else:
            action = "shop"
            if _explicit_store and not params.get("site"):
                params["site"] = _explicit_store
        if _has_explicit_cart_intent(f"{params.get('goal') or ''} {params.get('query') or ''}"):
            params["prepare_checkout"] = True

    # Phase 5 rapid duplicate-dispatch guard (prevents double clicks & repeated identical searches)
    _dedup_fp = ""
    _cmd_low = str(params.get("cmd") or "").strip().lower()
    _allow_dup = bool(params.get("allow_duplicate", False))
    _dedup_eligible = (
        action in ("shop", "food", "grocery", "train", "flight", "movie", "research", "run_task")
        or (action == "browser_cmd" and _cmd_low in ("click", "dblclick", "open"))
    )
    if _dedup_eligible and not _allow_dup:
        _dedup_fp = json.dumps(
            {
                "a": action,
                "s": str(params.get("site") or "").lower(),
                "q": str(params.get("query") or params.get("goal") or "").strip().lower(),
                "u": str(params.get("url") or "").strip(),
                "t": str(params.get("target") or "").strip(),
                "c": _cmd_low,
                "p": str(params.get("select_product") or "").strip().lower(),
                "pc": bool(params.get("prepare_checkout", False)),
                "pb": bool(params.get("prepare_booking", False)),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        _is_dup, _cached = eng.check_duplicate_dispatch(_dedup_fp, window_s=2.0)
        if _is_dup and _cached is not None:
            _cached["duplicate_dispatch_blocked"] = True
            return json.dumps(_cached, ensure_ascii=False)

    def _finish_json(res_dict: dict[str, Any]) -> str:
        if _dedup_fp and isinstance(res_dict, dict):
            eng.record_dispatch_result(_dedup_fp, res_dict)
        return json.dumps(res_dict, ensure_ascii=False)

    try:
        if action in ("stop", "cancel"):
            res = eng.stop_current_task(reason="User browser stop/cancel command")
            return json.dumps(res, ensure_ascii=False)

        if action == "pause":
            res = eng.pause_current_task()
            return json.dumps(res, ensure_ascii=False)

        if action == "cleanup":
            res = eng.client.cleanup_resources()
            res["ok"] = True
            res["verification_status"] = "COMPLETED_AND_VERIFIED"
            return json.dumps(res, ensure_ascii=False)

        if action == "continue_task":
            extra = _parse_json_dict(params.get("field_values_json"))
            if params.get("select_product") and "selected_product" not in extra:
                extra["selected_product"] = str(params["select_product"])
            elif (
                "selected_product" not in extra
                and eng.login_checkpoints.active_checkpoint is None
                and eng._active_task is not None
                and (eng._active_task.extracted_data or {}).get("ambiguous_options")
                and (params.get("goal") or params.get("query"))
            ):
                # Support 1-based numeric picks ('1', 'option 2', 'first') AND product names during selection resume
                _raw_pick = str(params.get("query") or params.get("goal") or "").strip()
                _amb_list = (eng._active_task.extracted_data or {}).get("ambiguous_options") or []
                _ord_map = {"first": 1, "1st": 1, "one": 1, "second": 2, "2nd": 2, "two": 2, "third": 3, "3rd": 3, "three": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
                _idx_pick = _ord_map.get(_raw_pick.lower())
                if _idx_pick is None:
                    import re as _re_pick
                    _m_idx = _re_pick.match(r"^(?:option\s+|number\s+|#)?(\d{1,2})$", _raw_pick, _re_pick.I)
                    if _m_idx:
                        _idx_pick = int(_m_idx.group(1))
                if _idx_pick is not None and 1 <= _idx_pick <= len(_amb_list):
                    extra["selected_product"] = str(_amb_list[_idx_pick - 1])
                else:
                    cleaned_pick = _clean_shopping_query_text(_raw_pick)
                    if cleaned_pick and len(cleaned_pick) >= 2 and cleaned_pick.lower() not in ("continue", "resume", "login done", "done"):
                        extra["selected_product"] = cleaned_pick
            if params.get("variant") and "variant" not in extra:
                extra["variant"] = str(params["variant"])
            if params.get("quantity") and "quantity" not in extra:
                extra["quantity"] = max(1, int(params["quantity"]))
            if params.get("cinema") and "cinema" not in extra:
                extra["cinema"] = str(params["cinema"])
            if params.get("showtime") and "showtime" not in extra:
                extra["showtime"] = str(params["showtime"])
            if params.get("seats") and "seats" not in extra:
                extra["seats"] = params["seats"]
            if "use_supercoins" in params and "use_supercoins" not in extra:
                extra["use_supercoins"] = bool(params["use_supercoins"])
            if "keep_address" in params and "keep_address" not in extra:
                extra["keep_address"] = bool(params["keep_address"])
            if params.get("address_choice") and "address_choice" not in extra:
                extra["address_choice"] = str(params["address_choice"])
            if params.get("text") and "text" not in extra:
                extra["text"] = str(params["text"])
            if params.get("goal") and "goal" not in extra:
                extra["goal"] = str(params["goal"])

            # If a mid-flow action (e.g. cart_quantity or cart_remove) cleared _pending_resume_callback
            # and the user now says "continue / proceed to payment", route directly to the live checkout/Continue handler!
            _has_pending_resume = bool(
                eng.login_checkpoints.active_checkpoint is not None
                or getattr(eng, "_pending_resume_callback", None) is not None
            )
            if not _has_pending_resume:
                gl_cont = str(params.get("goal") or params.get("query") or params.get("text") or "").lower()
                wants_pay_cont = bool(
                    params.get("prepare_checkout")
                    or params.get("proceed_to_payment")
                    or params.get("keep_address") is not None
                    or params.get("address_choice")
                    or any(k in gl_cont for k in ("continue", "proceed", "payment", "click to pay", "click pay", "checkout", "place order", "deliver", "address", "same address", "keep address", "address is correct"))
                )
                if _food_plat_resolved and wants_pay_cont:
                    wants_change_addr = bool(params.get("address_choice")) or any(
                        k in gl_cont for k in ("change address", "new address", "different address", "switch address")
                    )
                    keep_addr_flag = bool(params.get("keep_address", not wants_change_addr))
                    res = mgr.food.handle_food_checkout_address(
                        platform=_food_plat_resolved,
                        keep_address=keep_addr_flag,
                        address_choice=str(params.get("address_choice") or ""),
                        proceed_to_payment=True,
                        headed=bool(params.get("headed", True)),
                        user_request=str(params.get("goal") or "Continue to checkout and payment"),
                    )
                    return json.dumps(res, ensure_ascii=False)
                if not _food_plat_resolved and wants_pay_cont:
                    _cur_u_cont = ""
                    try:
                        _ru_c = eng.client.get_url(session=AgentBrowserClient.SESSION_INTERACTIVE)
                        if _ru_c.ok and isinstance(_ru_c.data, dict):
                            _cur_u_cont = str(_ru_c.data.get("url") or "").lower()
                    except Exception:
                        _cur_u_cont = ""
                    if any(d in _cur_u_cont for d in ("flipkart.com", "amazon.in", "shopsy.in", "meesho.com")):
                        res = mgr.shopping.open_payment_window_from_cart(
                            site=str(params.get("site") or ""),
                            headed=bool(params.get("headed", True)),
                            user_request=str(params.get("goal") or "Proceed to payment"),
                        )
                        return json.dumps(res, ensure_ascii=False)

            res = eng.continue_task(user_values=extra or None)
            return json.dumps(res, ensure_ascii=False)

        if action == "checkout_address":
            fv = _parse_json_dict(params.get("field_values_json"))
            goal_s = str(params.get("goal") or params.get("text") or "")
            create_new = bool(params.get("create_new", False)) or bool(fv) or bool(
                any(k in goal_s.lower() for k in ("new address", "add address", "create address", "create new"))
            )
            if _food_plat_resolved:
                res = mgr.food.handle_food_checkout_address(
                    platform=_food_plat_resolved,
                    keep_address=bool(params.get("keep_address", False)),
                    address_choice=str(params.get("address_choice") or params.get("target") or params.get("text") or ""),
                    proceed_to_payment=bool(params.get("proceed_to_payment", True)),
                    headed=bool(params.get("headed", True)),
                    user_request=goal_s,
                )
            else:
                res = mgr.shopping.handle_checkout_address(
                    site=str(params.get("site") or "flipkart"),
                    keep_address=bool(params.get("keep_address", False)),
                    address_choice=str(params.get("address_choice") or params.get("target") or params.get("text") or ""),
                    create_new=create_new,
                    new_address_fields=fv or None,
                    headed=bool(params.get("headed", True)),
                    user_request=goal_s,
                )
            return json.dumps(res, ensure_ascii=False)

        if action == "checkout_supercoins":
            raw_sc = params.get("use_supercoins")
            use_sc = bool(raw_sc) if isinstance(raw_sc, bool) else None
            if use_sc is None:
                gl = str(params.get("goal") or params.get("text") or "").lower()
                if any(k in gl for k in ("don't use", "dont use", "skip", "without", "no supercoin", "vendam")):
                    use_sc = False
                elif any(k in gl for k in ("use supercoin", "apply supercoin", "yes", "tick")):
                    use_sc = True
            res = mgr.shopping.handle_checkout_supercoins(
                use_supercoins=use_sc,
                site=str(params.get("site") or "flipkart"),
                headed=bool(params.get("headed", True)),
                user_request=str(params.get("goal") or ""),
            )
            return json.dumps(res, ensure_ascii=False)

        if action == "cart_remove":
            gl = str(params.get("goal") or params.get("query") or "").lower()
            remove_all = bool(params.get("remove_all", False)) or any(
                k in gl for k in ("remove all", "clear cart", "clear my cart", "empty cart", "empty my cart", "delete all", "ella item", "ellam remove")
            )
            keep_only = (not remove_all) and (
                bool(params.get("keep_only", False))
                or any(k in gl for k in ("remove other", "keep only", "delete other", "clear other", "remove them"))
            )
            p2c_raw = params.get("prepare_checkout")
            p2c = bool(p2c_raw) if isinstance(p2c_raw, bool) else None
            if _food_plat_resolved:
                res = mgr.food.manage_food_cart(
                    platform=_food_plat_resolved,
                    keep_item=str(params.get("select_product") or ""),
                    remove_item=str(params.get("target") or ("" if (keep_only or remove_all) else (params.get("query") or ""))),
                    keep_only=keep_only,
                    remove_all=remove_all,
                    proceed_to_checkout=bool(p2c) if p2c is not None else False,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or ""),
                )
            else:
                res = mgr.shopping.manage_cart_items(
                    site=str(params.get("site") or "flipkart"),
                    keep_item=str(params.get("select_product") or ""),
                    remove_item=str(params.get("target") or ("" if (keep_only or remove_all) else (params.get("query") or ""))),
                    keep_only=keep_only,
                    remove_all=remove_all,
                    proceed_to_checkout=p2c,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or ""),
                )
            return json.dumps(res, ensure_ascii=False)

        if action == "cart_quantity":
            gl = str(params.get("goal") or params.get("query") or "").lower()
            qty_val = int(params.get("quantity") or 0)
            delta_val = 0
            if qty_val <= 0:
                if any(k in gl for k in ("increase", "add one more", "plus", "athigam", "kootu")):
                    delta_val = 1
                elif any(k in gl for k in ("decrease", "reduce", "minus", "kammi")):
                    delta_val = -1
                else:
                    qty_val = 1
            # If Gemini Live called cart_quantity with select_product + "add ... to cart" (NOT qty inc/dec),
            # route straight to FoodGroceryWorkflow/ShoppingWorkflow so adding a new item to an empty cart works!
            _sel_p = str(params.get("select_product") or "").strip()
            _is_new_add_misroute = bool(
                _sel_p
                and not delta_val
                and any(k in gl for k in ("add ", "order ", "to cart", "into cart"))
                and not any(k in gl for k in ("increase", "decrease", "reduce", "change quantity", "update quantity", "change qty", "update qty", "maathu"))
            )
            if _is_new_add_misroute and _food_plat_resolved:
                res = mgr.food.run(
                    query=str(params.get("query") or _sel_p),
                    platform=_food_plat_resolved,
                    item=_sel_p,
                    quantity=max(1, qty_val),
                    prepare_order=True,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or _sel_p),
                )
                return json.dumps(res, ensure_ascii=False)
            if _food_plat_resolved:
                res = mgr.food.update_food_cart_quantity(
                    platform=_food_plat_resolved,
                    item_name=str(params.get("select_product") or params.get("target") or ""),
                    quantity=max(1, qty_val) if not delta_val else 0,
                    delta=delta_val,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or ""),
                )
            else:
                res = mgr.shopping.update_cart_quantity(
                    quantity=max(1, qty_val) if not delta_val else 1,
                    delta=delta_val,
                    site=str(params.get("site") or "flipkart"),
                    item_name=str(params.get("select_product") or params.get("target") or ""),
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or ""),
                )
            return json.dumps(res, ensure_ascii=False)

        if action == "authorize":
            approved = bool(params.get("approved", False))
            res = eng.authorize_pending_action(approved=approved)
            return json.dumps(res, ensure_ascii=False)

        if action == "close_browser":
            sess = str(params.get("session") or "all").strip().lower()
            if sess == "all":
                eng.client.close_all_sessions()
                return json.dumps({"ok": True, "verification_status": "COMPLETED_AND_VERIFIED", "message": "Closed all Agent Browser sessions."}, ensure_ascii=False)
            r = eng.client.close(session=sess)
            return json.dumps({"ok": r.ok, "verification_status": "COMPLETED_AND_VERIFIED" if r.ok else "FAILED", "error": r.error}, ensure_ascii=False)

        if action == "status":
            return json.dumps(eng.get_status(), ensure_ascii=False)

        if action == "browser_cmd":
            return _finish_json(_run_direct_cli(params))

        if action == "shop":
            query = str(params.get("query") or params.get("goal") or "").strip()
            goal_low = str(params.get("goal") or query).lower()
            # Catch natural-language cart removal (including remove-all), quantity updates, delivery address, or SuperCoins inside action='shop'
            if any(k in goal_low for k in ("remove all", "clear cart", "clear my cart", "empty cart", "empty my cart", "remove other item", "keep only", "remove from cart", "delete from cart", "remove them")):
                remove_all = any(k in goal_low for k in ("remove all", "clear cart", "clear my cart", "empty cart", "empty my cart", "delete all", "ella item"))
                keep_only = (not remove_all) and any(k in goal_low for k in ("remove other", "keep only", "delete other", "remove them"))
                p2c_raw = params.get("prepare_checkout")
                p2c = bool(p2c_raw) if isinstance(p2c_raw, bool) else None
                res = mgr.shopping.manage_cart_items(
                    site=str(params.get("site") or "flipkart"),
                    keep_item=str(params.get("select_product") or ""),
                    remove_item=str(params.get("target") or ("" if (keep_only or remove_all) else query)),
                    keep_only=keep_only,
                    remove_all=remove_all,
                    proceed_to_checkout=p2c,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            if (
                not params.get("url")
                and any(k in goal_low for k in ("increase quantity", "decrease quantity", "change quantity", "update quantity", "increase product quantity", "increase product quality"))
            ):
                qv = int(params.get("quantity") or 0)
                dv = 1 if (qv <= 0 and "increase" in goal_low) else (-1 if (qv <= 0 and "decrease" in goal_low) else 0)
                res = mgr.shopping.update_cart_quantity(
                    quantity=max(1, qv) if not dv else 1,
                    delta=dv,
                    site=str(params.get("site") or "flipkart"),
                    item_name=str(params.get("select_product") or ""),
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            if any(k in goal_low for k in ("change delivery address", "switch delivery address", "new delivery address", "add new address")):
                fv = _parse_json_dict(params.get("field_values_json"))
                res = mgr.shopping.handle_checkout_address(
                    site=str(params.get("site") or "flipkart"),
                    keep_address=bool(params.get("keep_address", False)),
                    address_choice=str(params.get("address_choice") or ""),
                    create_new=bool(fv) or ("new" in goal_low),
                    new_address_fields=fv or None,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            if "supercoin" in goal_low:
                use_sc = False if any(k in goal_low for k in ("don't", "dont", "skip", "no ", "without", "vendam")) else True
                res = mgr.shopping.handle_checkout_supercoins(
                    use_supercoins=use_sc,
                    site=str(params.get("site") or "flipkart"),
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            # Direct cart -> Place Order -> Order Summary / Payment handoff when user asks to continue from an open cart
            if (
                not params.get("select_product")
                and not params.get("url")
                and any(k in goal_low for k in ("click place order", "place order button", "open payment window", "proceed to payment", "continue to payment", "go to payment"))
            ):
                res = mgr.shopping.open_payment_window_from_cart(
                    site=str(params.get("site") or ""),
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            budget_raw = params.get("max_budget")
            budget = float(budget_raw) if isinstance(budget_raw, (int, float)) and budget_raw > 0 else parse_budget_inr(str(budget_raw or query))
            min_r_raw = params.get("min_rating")
            min_r = float(min_r_raw) if isinstance(min_r_raw, (int, float)) and 1.0 <= float(min_r_raw) <= 5.0 else None
            p2p_raw = params.get("proceed_to_payment")
            p2p = bool(p2p_raw) if isinstance(p2p_raw, bool) else None
            res = mgr.shopping.run(
                query=query,
                site=str(params.get("site") or ""),
                url=str(params.get("url") or ""),
                max_budget=budget,
                min_rating=min_r,
                select_product=str(params.get("select_product") or ""),
                variant=str(params.get("variant") or ""),
                quantity=max(1, int(params.get("quantity") or 1)),
                prepare_checkout=bool(params.get("prepare_checkout", False)),
                proceed_to_payment=p2p,
                check_order_status=bool(params.get("check_order_status", False)),
                headed=bool(params.get("headed", True)),
                user_request=str(params.get("goal") or query),
            )
            return _finish_json(res)

        if action == "train":
            res = mgr.train.run(
                source=str(params.get("source") or ""),
                destination=str(params.get("destination") or ""),
                journey_date=str(params.get("journey_date") or ""),
                travel_class=str(params.get("travel_class") or ""),
                selected_train=str(params.get("select_product") or ""),
                passengers=_parse_json_dict(params.get("field_values_json")) or None,
                prepare_booking=bool(params.get("prepare_booking", False)),
                url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
                user_request=str(params.get("goal") or ""),
            )
            return _finish_json(res)

        if action == "flight":
            budget_raw = params.get("max_budget")
            budget = float(budget_raw) if isinstance(budget_raw, (int, float)) and budget_raw > 0 else None
            res = mgr.flight.run(
                origin=str(params.get("source") or ""),
                destination=str(params.get("destination") or ""),
                departure_date=str(params.get("journey_date") or ""),
                return_date=str(params.get("return_date") or ""),
                cabin=str(params.get("cabin") or "Economy"),
                max_budget=budget,
                selected_flight=str(params.get("select_product") or ""),
                passengers=_parse_json_dict(params.get("field_values_json")) or None,
                prepare_booking=bool(params.get("prepare_booking", False)),
                url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
                user_request=str(params.get("goal") or ""),
            )
            return _finish_json(res)

        if action == "movie":
            seats_raw = params.get("seats")
            seats_list = (
                [str(s) for s in seats_raw]
                if isinstance(seats_raw, list)
                else ([str(seats_raw)] if seats_raw else None)
            )
            res = mgr.movie.run(
                movie=str(params.get("query") or params.get("goal") or ""),
                city=str(params.get("location") or "chennai"),
                cinema=str(params.get("cinema") or ""),
                show_date=str(params.get("journey_date") or ""),
                showtime=str(params.get("showtime") or ""),
                seats=seats_list,
                seat_count=max(1, int(params.get("quantity") or 2)),
                seat_preference=str(params.get("seat_preference") or ""),
                platform=str(params.get("site") or "bookmyshow"),
                prepare_booking=bool(params.get("prepare_booking", False)),
                url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
                user_request=str(params.get("goal") or ""),
            )
            return _finish_json(res)

        if action in ("food", "grocery"):
            query = str(params.get("query") or params.get("goal") or "")
            goal_low = str(params.get("goal") or query).lower()
            default_site = "blinkit" if action == "grocery" else ""
            food_site = str(params.get("site") or _explicit_food or default_site)
            # Intercept natural-language food/grocery cart removal, quantity updates, delivery address, or payment-window handoff
            if any(k in goal_low for k in ("remove all", "clear cart", "clear my cart", "empty cart", "empty my cart", "remove other item", "keep only", "remove from cart", "delete from cart", "remove them")):
                remove_all = any(k in goal_low for k in ("remove all", "clear cart", "clear my cart", "empty cart", "empty my cart", "delete all", "ella item"))
                keep_only = (not remove_all) and any(k in goal_low for k in ("remove other", "keep only", "delete other", "remove them"))
                res = mgr.food.manage_food_cart(
                    platform=food_site or _active_food or "swiggy",
                    keep_item=str(params.get("select_product") or ""),
                    remove_item=str(params.get("target") or ("" if (keep_only or remove_all) else query)),
                    keep_only=keep_only,
                    remove_all=remove_all,
                    proceed_to_checkout=bool(params.get("prepare_checkout", False)),
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            if (
                not params.get("url")
                and not any(w in goal_low for w in ("add to cart", "into cart", "to cart", "order "))
                and any(k in goal_low for k in ("increase quantity", "decrease quantity", "reduce quantity", "change quantity", "update quantity", "increase qty", "decrease qty", "increase product quantity"))
            ):
                qv = int(params.get("quantity") or 0)
                dv = 1 if (qv <= 0 and any(w in goal_low for w in ("increase", "plus", "more"))) else (-1 if (qv <= 0 and any(w in goal_low for w in ("decrease", "reduce", "minus"))) else 0)
                res = mgr.food.update_food_cart_quantity(
                    platform=food_site or _active_food or "swiggy",
                    item_name=str(params.get("select_product") or params.get("target") or ""),
                    quantity=max(1, qv) if not dv else 0,
                    delta=dv,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            import re as _re_fg
            _is_food_pay_or_cart = bool(
                not params.get("select_product")
                and not params.get("url")
                and (
                    _re_fg.search(r"/(?:cart|checkout)\b", str(params.get("query") or ""), _re_fg.I)
                    or _re_fg.search(
                        r"\b(?:change\s+delivery\s+address|confirm\s+delivery\s+address|keep\s+address|address\s+is\s+correct|"
                        r"check\s+delivery\s+address|proceed\s+to\s+[\w\s]{0,24}?pay(?:ment)?|continue\s+to\s+[\w\s]{0,20}?pay(?:ment)?|"
                        r"open\s+[\w\s]{0,20}?pay(?:ment)?\s+window|go\s+to\s+[\w\s]{0,20}?pay(?:ment)?|click\s+(?:to\s+)?pay|press\s+click\s+(?:to\s+)?pay)\b",
                        goal_low,
                        _re_fg.I,
                    )
                )
            )
            if _is_food_pay_or_cart:
                keep_addr = bool(
                    _re_fg.search(
                        r"\b(?:keep\s+address|same\s+address|address\s+is\s+correct|confirm|no\s+need\s+to\s+change|"
                        r"proceed\s+to|continue\s+to|open\s+[\w\s]{0,20}?pay|go\s+to\s+[\w\s]{0,20}?pay|click\s+(?:to\s+)?pay|cart)\b",
                        goal_low,
                        _re_fg.I,
                    )
                )
                res = mgr.food.handle_food_checkout_address(
                    platform=food_site or _active_food or "swiggy",
                    keep_address=bool(params.get("keep_address", keep_addr)),
                    address_choice=str(params.get("address_choice") or ""),
                    proceed_to_payment=True,
                    headed=bool(params.get("headed", True)),
                    user_request=str(params.get("goal") or query),
                )
                return _finish_json(res)
            budget_raw = params.get("max_budget")
            budget = float(budget_raw) if isinstance(budget_raw, (int, float)) and budget_raw > 0 else parse_budget_inr(str(budget_raw or query))
            min_r_raw = params.get("min_rating")
            min_r = float(min_r_raw) if isinstance(min_r_raw, (int, float)) and 1.0 <= float(min_r_raw) <= 5.0 else None
            p2p_raw = params.get("proceed_to_payment")
            p2p = bool(p2p_raw) if isinstance(p2p_raw, bool) else None
            _is_random_order = bool(
                _re_fg.search(r"\b(?:random(?:a|-a|\s+ma)?|any\s+one|pick\s+any|choose\s+any|whichever|edhavadhu\s+onnu)\b", goal_low, _re_fg.I)
                and _re_fg.search(r"\b(?:order|add|cart|podu|potru|podunga|pannu)\b", goal_low, _re_fg.I)
            )
            res = mgr.food.run(
                query=query,
                platform=food_site,
                item=str(params.get("select_product") or ""),
                quantity=max(1, int(params.get("quantity") or 1)),
                max_budget=budget,
                min_rating=min_r,
                dietary=str(params.get("dietary") or ""),
                location=str(params.get("location") or ""),
                sort_by=str(params.get("sort_by") or ""),
                prepare_order=(
                    bool(params.get("prepare_checkout", False))
                    or (bool(params.get("select_product")) and _has_explicit_cart_intent(goal_low))
                    or _is_random_order
                ),
                proceed_to_payment=p2p,
                url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
                user_request=str(params.get("goal") or query),
            )
            return _finish_json(res)

        if action == "fill_form":
            res = mgr.forms.fill_form(
                url=str(params.get("url") or ""),
                field_values=_parse_json_dict(params.get("field_values_json")),
                user_request=str(params.get("goal") or "Fill web form"),
                headed=bool(params.get("headed", True)),
                require_submit_authorization=bool(params.get("require_submit_authorization", True)),
            )
            return json.dumps(res, ensure_ascii=False)

        if action == "edit_form_field":
            fv = _parse_json_dict(params.get("field_values_json"))
            fname = str(params.get("target") or "").strip()
            fval = params.get("text")
            if not fname and fv:
                fname, fval = next(iter(fv.items()))
            if not fname or fval is None:
                return json.dumps({"ok": False, "verification_status": "FAILED", "error": "edit_form_field requires target + text (or field_values_json with one field:value pair)."}, ensure_ascii=False)
            res = mgr.forms.edit_field(
                field_name=fname,
                new_value=fval,
                url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
            )
            return json.dumps(res, ensure_ascii=False)

        if action == "clear_form":
            refill = _parse_json_dict(params.get("field_values_json")) or None
            res = mgr.forms.clear_form(
                refill_values=refill,
                url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
                require_submit_authorization=bool(params.get("require_submit_authorization", True)),
            )
            return json.dumps(res, ensure_ascii=False)

        if action == "form_back":
            res = mgr.forms.go_back_section(headed=bool(params.get("headed", True)))
            return json.dumps(res, ensure_ascii=False)

        if action == "research":
            urls = params.get("urls") if isinstance(params.get("urls"), list) else None
            if not urls and params.get("url"):
                urls = [str(params["url"])]
            goal_str = str(params.get("goal") or params.get("query") or "")
            # Default visible Chrome so user sees all multi-tab research & scrolling live on screen;
            # use background headless ONLY if explicitly requested ("background"/"headless"/"silently" or headed=false).
            if "headed" in params:
                want_headed = bool(params.get("headed"))
            else:
                want_headed = not any(k in goal_str.lower() for k in ("background", "headless", "silently", "invisibly"))
            res = mgr.research.run(
                topic=str(params.get("query") or params.get("goal") or ""),
                urls=urls,
                max_pages=int(params.get("max_pages") or 3),
                headed=want_headed,
                user_request=goal_str,
            )
            return _finish_json(res)

        if action == "run_task":
            goal = str(params.get("goal") or params.get("query") or "").strip()
            if not goal:
                return json.dumps({"ok": False, "verification_status": "FAILED", "error": "Please specify the browser goal."}, ensure_ascii=False)
            res = eng.run_autonomous_goal(
                goal,
                start_url=str(params.get("url") or ""),
                headed=bool(params.get("headed", True)),
                max_steps=int(params.get("max_steps") or 6),
            )
            return _finish_json(res)

        return json.dumps({"ok": False, "verification_status": "FAILED", "error": f"Unknown autonomous_browser action '{action}'."}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "verification_status": "FAILED", "error": f"Autonomous browser error: {exc}"}, ensure_ascii=False)


TOOL = {
    "name": "autonomous_browser",
    "description": (
        "ULTRON's Universal Autonomous Browser Intelligence powered by Vercel Agent Browser (DOM/accessibility primary engine) "
        "with automatic Chrome Agent visual fallback under a single browser lock. "
        "Use for goal-driven web workflows in Tamil, Tanglish, or English: "
        "online shopping & price/spec comparison (ALWAYS use action='shop' — NEVER action='research' or action='run_task' — "
        "whenever Boss mentions Flipkart, Amazon, Meesho, or Shopsy! Pass ONLY clean English product/spec keywords in `query` "
        "like '5G mobile 8GB RAM 256GB' — NEVER Tanglish phrases like 'nalla mobile thedu'. Set prepare_checkout=false for searching/comparing, "
        "and prepare_checkout=true + select_product='<exact model name>' ONLY when Boss asks to add a specific product to cart!), "
        "interactive Flipkart checkout controls (action='checkout_address' to keep, switch saved, or create & save a new delivery address with Boss's exact personal details; "
        "action='checkout_supercoins' to apply or skip SuperCoins and click Continue to the Payment screen; "
        "action='cart_remove' to remove other/unwanted items from cart keeping only the requested item; "
        "action='cart_quantity' to increase/decrease/set product quantity directly on cart or checkout), "
        "train search, class availability inspection & booking review (action='train', e.g. IRCTC Chennai to Bangalore), "
        "flight comparison, baggage/missing-info inspection & booking review (action='flight'), "
        "movie showtime discovery & visual seat-map inspection/selection (action='movie', BookMyShow/PVR/District — stops before payment/reservation), "
        "food & grocery comparison, filtering, login handoff, cart quantity/removal, delivery address check & payment-window handoff "
        "(ALWAYS use action='food' for Swiggy/Zomato and action='grocery' for Blinkit/Zepto — NEVER use action='shop' for food or grocery apps! "
        "Supports action='cart_quantity' to increase/decrease item quantity, action='cart_remove' to remove specific/other/all items, "
        "and action='checkout_address' (with keep_address=true to press Continue / Click to Pay and open the Payment Options screen while stopping strictly before payment — "
        "NEVER call close_browser or action='research' when proceeding to payment!), "
        "universal form inspection & filling (action='fill_form': Google Forms, linear scales/ratings, grids, multi-section Next/Back, college/job/contact/survey forms), "
        "single-field exact spelling correction without reload (action='edit_form_field'), "
        "clearing and optionally refilling a form (action='clear_form'), "
        "navigating back a form section (action='form_back'), "
        "multi-page web research & table extraction (action='research'), "
        "arbitrary multi-step web goals (action='run_task'), "
        "zero-token direct browser commands (action='browser_cmd'), "
        "resuming after login/CAPTCHA/missing fields (action='continue_task'), "
        "explicit user authorization before checkout/submit/order/booking (action='authorize', approved=true/false), "
        "and pause/stop/cancel/status/close_browser. "
        "NEVER use this tool for Gmail (use gmail_browser_control), YouTube (use youtube_control), WhatsApp, or simple Chrome tab/ChatGPT commands (use browser_control). "
        "NEVER claim a purchase, booking, order, or form submission succeeded unless verification_status is COMPLETED_AND_VERIFIED; "
        "always relay WAITING_FOR_USER_INPUT or WAITING_FOR_USER_AUTHORIZATION honestly to the Boss."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "run_task", "shop", "checkout_address", "checkout_supercoins", "cart_remove", "cart_quantity",
                    "train", "flight", "movie", "food", "grocery", "fill_form",
                    "edit_form_field", "clear_form", "form_back", "research",
                    "browser_cmd", "continue_task", "authorize", "pause", "stop", "cancel", "status", "cleanup", "close_browser",
                ],
                "description": "Autonomous browser operation or workflow to execute.",
            },
            "goal": {
                "type": "STRING",
                "description": "Overall user objective in Tamil, Tanglish, or English.",
            },
            "query": {
                "type": "STRING",
                "description": "Search query, product name, food/restaurant query, or research topic.",
            },
            "url": {
                "type": "STRING",
                "description": "Optional starting URL (e.g., a Google Form URL or specific website).",
            },
            "urls": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Optional list of URLs for multi-page web research.",
            },
            "site": {
                "type": "STRING",
                "description": "Target site or platform (e.g. 'amazon', 'flipkart', 'meesho', 'shopsy', 'swiggy', 'zomato', 'blinkit', 'zepto', 'irctc').",
            },
            "max_budget": {
                "type": "NUMBER",
                "description": "Optional maximum budget amount (e.g. 30000 for ₹30,000).",
            },
            "min_rating": {
                "type": "NUMBER",
                "description": "Optional minimum star rating filter (e.g. 4.0 or 4.2).",
            },
            "dietary": {
                "type": "STRING",
                "description": "Optional food preference filter ('veg' or 'non-veg').",
            },
            "location": {
                "type": "STRING",
                "description": "Optional delivery location/area/pincode for food or grocery.",
            },
            "sort_by": {
                "type": "STRING",
                "description": "Optional sort preference ('price_low', 'rating', 'delivery_time').",
            },
            "select_product": {
                "type": "STRING",
                "description": "Selected product or menu item name when preparing cart/checkout.",
            },
            "variant": {
                "type": "STRING",
                "description": "Optional product variant (color/RAM/size).",
            },
            "quantity": {
                "type": "INTEGER",
                "description": "Item quantity (default 1).",
            },
            "prepare_checkout": {
                "type": "BOOLEAN",
                "description": "For shop/food: add item to cart, verify cart, and on multi-step stores (Flipkart/Amazon) click Place Order to open the Payment Options screen while stopping strictly before payment.",
            },
            "proceed_to_payment": {
                "type": "BOOLEAN",
                "description": "Optional explicit toggle: true to click Place Order after cart verification and open Order Summary / Payment; false to stop inside the open cart.",
            },
            "keep_address": {
                "type": "BOOLEAN",
                "description": "For checkout_address / continue_task: true if Boss wants to keep the current delivery address without changing.",
            },
            "address_choice": {
                "type": "STRING",
                "description": "For checkout_address / continue_task: saved delivery address number or name/street to switch to (e.g. '2', 'Dass', 'Deffani').",
            },
            "create_new": {
                "type": "BOOLEAN",
                "description": "For checkout_address: true to create and save a new delivery address using field_values_json.",
            },
            "use_supercoins": {
                "type": "BOOLEAN",
                "description": "For checkout_supercoins / continue_task: true to apply available SuperCoins before clicking Continue to Payment; false to skip SuperCoins.",
            },
            "keep_only": {
                "type": "BOOLEAN",
                "description": "For cart_remove: true to remove all OTHER cart items and keep ONLY select_product (then automatically click Place Order -> Address -> SuperCoins).",
            },
            "remove_all": {
                "type": "BOOLEAN",
                "description": "For cart_remove: true to remove ALL items from the cart and verify the cart is empty.",
            },
            "check_order_status": {
                "type": "BOOLEAN",
                "description": "For shop: inspect existing order status page.",
            },
            "source": {
                "type": "STRING",
                "description": "Origin city/station/airport for train or flight workflows.",
            },
            "destination": {
                "type": "STRING",
                "description": "Destination city/station/airport for train or flight workflows.",
            },
            "journey_date": {
                "type": "STRING",
                "description": "Journey or departure date (e.g. '2026-12-31' or '31/12/2026').",
            },
            "return_date": {
                "type": "STRING",
                "description": "Optional return date for round-trip flights.",
            },
            "travel_class": {
                "type": "STRING",
                "description": "Train coach class (e.g. '3A', '2A', 'SL', 'CC').",
            },
            "cabin": {
                "type": "STRING",
                "description": "Flight cabin class (Economy, Premium Economy, Business).",
            },
            "cinema": {
                "type": "STRING",
                "description": "Cinema/theatre name for movie booking workflow.",
            },
            "showtime": {
                "type": "STRING",
                "description": "Requested movie showtime (e.g. '7:30 PM').",
            },
            "seats": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Explicitly user-selected seat IDs for movie workflow (e.g. ['F4', 'F5']).",
            },
            "seat_preference": {
                "type": "STRING",
                "description": "Optional seat preference for movie seat map (e.g. 'middle rows', 'Prime', 'back row').",
            },
            "prepare_booking": {
                "type": "BOOLEAN",
                "description": "For train/flight: prepare booking review & stop before final submission/payment.",
            },
            "field_values_json": {
                "type": "STRING",
                "description": "JSON object string of user-supplied field values for fill_form/continue_task/passenger details (NEVER include passwords, OTPs, CVV, or card numbers).",
            },
            "require_submit_authorization": {
                "type": "BOOLEAN",
                "description": "Pause for review & explicit authorization before submitting a form (default true).",
            },
            "approved": {
                "type": "BOOLEAN",
                "description": "For action='authorize': true ONLY if Boss explicitly approved the reviewed action; false to cancel.",
            },
            "cmd": {
                "type": "STRING",
                "description": "For action='browser_cmd': open, back, forward, reload, snapshot, read, click, dblclick, fill, type, press, select, check, uncheck, scroll, tabs, tab_new, tab_switch, tab_close, get_text, get_url, get_title, screenshot, close.",
            },
            "target": {
                "type": "STRING",
                "description": "Element ref (e.g. '@e2'), CSS selector, or tab ID for browser_cmd.",
            },
            "text": {
                "type": "STRING",
                "description": "Text/value/key for browser_cmd fill, type, select, or press.",
            },
            "direction": {
                "type": "STRING",
                "description": "Scroll direction ('up' or 'down') for browser_cmd scroll.",
            },
            "headed": {
                "type": "BOOLEAN",
                "description": "Show visible Chrome window (default true for interactive and research tasks; set false only for explicit background read-only research).",
            },
            "max_steps": {
                "type": "INTEGER",
                "description": "Step cap for run_task (default 6, max 12).",
            },
            "max_pages": {
                "type": "INTEGER",
                "description": "Max pages to read in research workflow (default 2, max 3).",
            },
        },
        "required": ["action"],
    },
    "handler": autonomous_browser,
}
