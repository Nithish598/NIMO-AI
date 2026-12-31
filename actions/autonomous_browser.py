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
from typing import Any

from core.agent_browser_client import AgentBrowserClient
from core.autonomous_browser_engine import BrowserTaskStatus, get_autonomous_browser_engine
from core.browser_workflows import get_browser_workflow_manager, parse_budget_inr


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
            res = eng.continue_task(user_values=extra or None)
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
            budget_raw = params.get("max_budget")
            budget = float(budget_raw) if isinstance(budget_raw, (int, float)) and budget_raw > 0 else parse_budget_inr(str(budget_raw or query))
            min_r_raw = params.get("min_rating")
            min_r = float(min_r_raw) if isinstance(min_r_raw, (int, float)) and 1.0 <= float(min_r_raw) <= 5.0 else None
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
            budget_raw = params.get("max_budget")
            budget = float(budget_raw) if isinstance(budget_raw, (int, float)) and budget_raw > 0 else parse_budget_inr(str(budget_raw or query))
            min_r_raw = params.get("min_rating")
            min_r = float(min_r_raw) if isinstance(min_r_raw, (int, float)) and 1.0 <= float(min_r_raw) <= 5.0 else None
            default_site = "blinkit" if action == "grocery" else ""
            res = mgr.food.run(
                query=query,
                platform=str(params.get("site") or default_site),
                item=str(params.get("select_product") or ""),
                quantity=max(1, int(params.get("quantity") or 1)),
                max_budget=budget,
                min_rating=min_r,
                dietary=str(params.get("dietary") or ""),
                location=str(params.get("location") or ""),
                sort_by=str(params.get("sort_by") or ""),
                prepare_order=bool(params.get("prepare_checkout", False)),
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
        "online shopping & price/spec comparison (action='shop', Amazon/Flipkart/Meesho/Shopsy with variants, quantities & verified cart prep), "
        "train search, class availability inspection & booking review (action='train', e.g. IRCTC Chennai to Bangalore), "
        "flight comparison, baggage/missing-info inspection & booking review (action='flight'), "
        "movie showtime discovery & visual seat-map inspection/selection (action='movie', BookMyShow/PVR/District — stops before payment/reservation), "
        "food & grocery comparison, filtering & verified cart prep (action='food' or 'grocery', Swiggy/Zomato/Blinkit/Zepto), "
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
                    "run_task", "shop", "train", "flight", "movie", "food", "grocery", "fill_form",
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
                "description": "For shop/food: prepare cart & stop before payment/order authorization.",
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
