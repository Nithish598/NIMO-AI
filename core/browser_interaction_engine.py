# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/browser_interaction_engine.py — Phase 1 Universal Browser Interaction,
Verified Scrolling, Mouse/Keyboard Primitives, Page-Load Readiness,
Safe Modal Dismissal, and Iframe Inspection Engine for ULTRON.

Architecture guarantees:
  - Runs 100% deterministically (0 LLM tokens per operation) atop `AgentBrowserClient`.
  - Enforces a structured 5-stage contract on every action:
        Precondition -> Execution -> Postcondition -> Verification -> Recovery
  - Scrolling NEVER guesses or repeatedly scrolls the wrong container:
      * Discovers real scrollable containers (window + nested vertical/horizontal
        overflow containers) with exact before/after scrollTop/scrollLeft/scrollHeight
        and visible-content verification.
      * Supports mouse-wheel scroll, page scroll, nested-container scroll,
        horizontal scroll, and bounded infinite/dynamic-content scroll.
  - Mouse & Keyboard primitives cover move, hover, click, double-click, right-click,
    drag-and-drop, keyboard typing, Select All, Copy, Paste, Delete, Tab, and Enter,
    all verified via post-action DOM/accessibility readback.
  - Safe modal inspection strictly separates informational overlays (cookie/promo/notice)
    from security/login/CAPTCHA/payment dialogs and NEVER bypasses or dismisses
    security/auth/payment gates.
  - Safe iframe inspection lists both same-origin and cross-origin iframes and always
    restores the top `main` frame inside `finally`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import threading
import time
from typing import Any, Optional

from core.agent_browser_client import (
    AgentBrowserClient,
    AgentBrowserResult,
    get_agent_browser_client,
    log_browser_event,
)


# ── Structured 5-Stage Action Contract ───────────────────────────────────────

@dataclass
class ActionContractResult:
    """Explicit Precondition -> Execution -> Postcondition -> Verification -> Recovery envelope."""
    ok: bool
    action: str
    verified: bool
    message: str = ""
    precondition: dict[str, Any] = field(default_factory=dict)
    execution: dict[str, Any] = field(default_factory=dict)
    postcondition: dict[str, Any] = field(default_factory=dict)
    recovery: dict[str, Any] = field(default_factory=lambda: {"attempted": False, "succeeded": False, "strategy": "", "detail": ""})
    cancelled: bool = False
    elapsed_ms: float = 0.0
    cli_commands: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "verified": self.verified,
            "message": self.message,
            "precondition": self.precondition,
            "execution": self.execution,
            "postcondition": self.postcondition,
            "recovery": self.recovery,
            "cancelled": self.cancelled,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "cli_commands": self.cli_commands,
            "extra": self.extra,
        }


# ── Compact Read-Only JS Probes (0 LLM Tokens) ───────────────────────────────

_PAGE_READINESS_JS = r"""(() => {
  const docEl = document.scrollingElement || document.documentElement || document.body;
  const bodyTxt = (document.body && document.body.innerText) ? document.body.innerText.trim() : '';
  const interactive = document.querySelectorAll('a[href], button, input, select, textarea, [role="button"], [role="link"], [role="textbox"], [role="radio"], [role="checkbox"]').length;
  const spinners = Array.from(document.querySelectorAll('[aria-busy="true"], [role="progressbar"], .loading, .spinner, .skeleton')).filter(el => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 12 && r.height > 12 && st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0.05;
  }).length;
  return {
    readyState: document.readyState || 'loading',
    url: location.href,
    title: (document.title || '').trim(),
    bodyTextLen: bodyTxt.length,
    interactiveCount: interactive,
    spinnerCount: spinners,
    scrollHeight: docEl ? Math.round(docEl.scrollHeight || 0) : 0,
    scrollWidth: docEl ? Math.round(docEl.scrollWidth || 0) : 0,
    scrollY: Math.round(window.scrollY || (docEl ? docEl.scrollTop : 0) || 0),
    scrollX: Math.round(window.scrollX || (docEl ? docEl.scrollLeft : 0) || 0),
    innerHeight: Math.round(window.innerHeight || 0),
    innerWidth: Math.round(window.innerWidth || 0),
  };
})()"""


def _build_discover_scroll_containers_js() -> str:
    return r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim().slice(0, 100);
  const out = [];
  const docEl = document.scrollingElement || document.documentElement;
  if (docEl) {
    const maxY = Math.max(0, Math.round((docEl.scrollHeight || 0) - (window.innerHeight || docEl.clientHeight || 0)));
    const maxX = Math.max(0, Math.round((docEl.scrollWidth || 0) - (window.innerWidth || docEl.clientWidth || 0)));
    out.push({
      selector: '__WINDOW__',
      isWindow: true,
      tag: docEl.tagName.toLowerCase(),
      id: docEl.id || '',
      role: 'document',
      label: clean(document.title || 'window'),
      hintText: clean(document.title || 'page window main'),
      scrollTop: Math.round(window.scrollY || docEl.scrollTop || 0),
      maxScrollTop: maxY,
      scrollLeft: Math.round(window.scrollX || docEl.scrollLeft || 0),
      maxScrollLeft: maxX,
      scrollHeight: Math.round(docEl.scrollHeight || 0),
      clientHeight: Math.round(window.innerHeight || docEl.clientHeight || 0),
      scrollWidth: Math.round(docEl.scrollWidth || 0),
      clientWidth: Math.round(window.innerWidth || docEl.clientWidth || 0),
      inModal: false,
      rect: {
        x: 0, y: 0,
        width: Math.round(window.innerWidth || 0),
        height: Math.round(window.innerHeight || 0),
        cx: Math.round((window.innerWidth || 800) / 2),
        cy: Math.round((window.innerHeight || 600) / 2),
      },
      area: Math.round((window.innerWidth || 0) * (window.innerHeight || 0)),
    });
  }
  window.__ultronScrollSeq = (window.__ultronScrollSeq || 0);
  const all = document.querySelectorAll('*');
  for (const el of all) {
    if (el === document.documentElement || el === document.body || el === docEl) continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    const ovY = st.overflowY || st.overflow || '';
    const ovX = st.overflowX || st.overflow || '';
    const canY = /(auto|scroll|overlay)/.test(ovY) && (el.scrollHeight - el.clientHeight > 8);
    const canX = /(auto|scroll|overlay)/.test(ovX) && (el.scrollWidth - el.clientWidth > 8);
    if (!canY && !canX) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 30) continue;
    let sel = '';
    if (el.id && /^[A-Za-z_][A-Za-z0-9_\-:.]*$/.test(el.id)) {
      sel = '#' + CSS.escape(el.id);
    } else {
      let uid = el.getAttribute('data-ultron-scroll-id');
      if (!uid) {
        uid = 'u_sc_' + (++window.__ultronScrollSeq);
        el.setAttribute('data-ultron-scroll-id', uid);
      }
      sel = `[data-ultron-scroll-id="${uid}"]`;
    }
    const inModal = !!el.closest('[role="dialog"], [role="alertdialog"], dialog[open], .modal, [aria-modal="true"]');
    const heading = el.querySelector('h1, h2, h3, h4, legend');
    const lbl = clean(el.getAttribute('aria-label') || (heading ? heading.innerText : '') || el.id || el.getAttribute('data-testid') || '');
    const hint = clean(`${lbl} ${el.id || ''} ${typeof el.className === 'string' ? el.className : ''} ${el.getAttribute('role') || ''}`);
    out.push({
      selector: sel,
      isWindow: false,
      tag: el.tagName.toLowerCase(),
      id: el.id || '',
      role: el.getAttribute('role') || '',
      label: lbl,
      hintText: hint,
      scrollTop: Math.round(el.scrollTop || 0),
      maxScrollTop: Math.max(0, Math.round((el.scrollHeight || 0) - (el.clientHeight || 0))),
      scrollLeft: Math.round(el.scrollLeft || 0),
      maxScrollLeft: Math.max(0, Math.round((el.scrollWidth || 0) - (el.clientWidth || 0))),
      scrollHeight: Math.round(el.scrollHeight || 0),
      clientHeight: Math.round(el.clientHeight || 0),
      scrollWidth: Math.round(el.scrollWidth || 0),
      clientWidth: Math.round(el.clientWidth || 0),
      inModal,
      rect: {
        x: Math.round(r.left),
        y: Math.round(r.top),
        width: Math.round(r.width),
        height: Math.round(r.height),
        cx: Math.round(r.left + r.width / 2),
        cy: Math.round(r.top + r.height / 2),
      },
      area: Math.round(r.width * r.height),
    });
    if (out.length >= 25) break;
  }
  return out;
})()"""


def _build_container_metrics_js(selector: str) -> str:
    sel_lit = json.dumps(selector)
    return f"""(() => {{
  const sel = {sel_lit};
  let el = null;
  const isWin = (sel === '__WINDOW__' || !sel);
  if (isWin) {{
    el = document.scrollingElement || document.documentElement || document.body;
  }} else {{
    try {{ el = document.querySelector(sel); }} catch (e) {{ return {{ found: false, error: String(e) }}; }}
  }}
  if (!el) return {{ found: false }};
  const txt = (isWin ? (document.body ? document.body.innerText : '') : (el.innerText || '')).replace(/\\s+/g, ' ').trim();
  const r = isWin
    ? {{ left: 0, top: 0, width: window.innerWidth || 800, height: window.innerHeight || 600 }}
    : el.getBoundingClientRect();
  // Lightweight visible-viewport text fingerprint to detect virtualized-list updates
  let visSample = '';
  try {{
    const cx = Math.max(2, Math.min((window.innerWidth || 800) - 2, Math.round(r.left + r.width / 2)));
    const cy = Math.max(2, Math.min((window.innerHeight || 600) - 2, Math.round(r.top + r.height / 2)));
    const mid = document.elementFromPoint(cx, cy);
    if (mid) visSample = (mid.innerText || mid.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 140);
  }} catch {{}}
  const scrollTop = Math.round(isWin ? (window.scrollY || el.scrollTop || 0) : (el.scrollTop || 0));
  const scrollLeft = Math.round(isWin ? (window.scrollX || el.scrollLeft || 0) : (el.scrollLeft || 0));
  const clientH = Math.round(isWin ? (window.innerHeight || el.clientHeight || 0) : (el.clientHeight || 0));
  const clientW = Math.round(isWin ? (window.innerWidth || el.clientWidth || 0) : (el.clientWidth || 0));
  const scrollH = Math.round(el.scrollHeight || 0);
  const scrollW = Math.round(el.scrollWidth || 0);
  return {{
    found: true,
    isWindow: isWin,
    scrollTop,
    scrollLeft,
    maxScrollTop: Math.max(0, scrollH - clientH),
    maxScrollLeft: Math.max(0, scrollW - clientW),
    scrollHeight: scrollH,
    scrollWidth: scrollW,
    clientHeight: clientH,
    clientWidth: clientW,
    childCount: el.querySelectorAll('li, article, tr, [role="listitem"], [data-id], [data-asin], .item, .card').length,
    textLen: txt.length,
    visSample,
    rect: {{
      x: Math.round(r.left),
      y: Math.round(r.top),
      width: Math.round(r.width),
      height: Math.round(r.height),
      cx: Math.round(r.left + r.width / 2),
      cy: Math.round(r.top + r.height / 2),
    }},
  }};
}})()"""


def _build_dom_scroll_by_js(selector: str, dx: int, dy: int) -> str:
    sel_lit = json.dumps(selector)
    return f"""(() => {{
  const sel = {sel_lit};
  if (sel === '__WINDOW__' || !sel) {{
    window.scrollBy({{ left: {int(dx)}, top: {int(dy)}, behavior: 'instant' }});
    return {{ ok: true }};
  }}
  const el = document.querySelector(sel);
  if (!el) return {{ ok: false, error: 'Container not found' }};
  el.scrollBy({{ left: {int(dx)}, top: {int(dy)}, behavior: 'instant' }});
  return {{ ok: true }};
}})()"""


_ACTIVE_ELEMENT_STATE_JS = r"""(() => {
  const el = document.activeElement;
  if (!el) return { exists: false };
  const tag = (el.tagName || '').toLowerCase();
  const isEditable = tag === 'input' || tag === 'textarea' || el.isContentEditable;
  let val = '';
  let selStart = null;
  let selEnd = null;
  if (tag === 'input' || tag === 'textarea') {
    const typ = (el.getAttribute('type') || 'text').toLowerCase();
    val = typ === 'password' ? '[REDACTED]' : String(el.value || '');
    try { selStart = el.selectionStart; selEnd = el.selectionEnd; } catch {}
  } else if (el.isContentEditable) {
    val = String(el.innerText || el.textContent || '');
  }
  const winSel = (window.getSelection && window.getSelection()) ? String(window.getSelection().toString() || '') : '';
  return {
    exists: true,
    tag,
    id: el.id || '',
    name: el.getAttribute('name') || '',
    role: el.getAttribute('role') || '',
    ariaLabel: el.getAttribute('aria-label') || '',
    isEditable,
    value: val.slice(0, 1000),
    valueLen: val.length,
    selStart,
    selEnd,
    selectedTextLen: winSel.length,
    url: location.href,
    title: document.title || '',
  };
})()"""


_INSPECT_MODALS_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 720;
  const securityRe = /\b(sign\s*in|log\s*in|login|password|otp|one[- ]time|captcha|recaptcha|hcaptcha|verify\s+you\s+are\s+human|payment|pay\s*now|cvv|card\s+number|authenticate|two[- ]factor|2fa)\b/i;
  const safeInfoRe = /\b(cookie|cookies|privacy\s+preference|consent|newsletter|subscribe|get\s+the\s+app|download\s+app|special\s+offer|promo|notification|language|welcome|announcement|notice|alert|got\s+it|accept\s+all|reject\s+all|dismiss)\b/i;
  const closeBtnRe = /^(?:accept(?:\s+all(?:\s+cookies)?)?|allow\s+all|reject\s+(?:all|non-essential)|got\s+it|ok|okay|close|dismiss|not\s+now|no\s+thanks|skip|maybe\s+later|continue\s+without|×|✕|x)$/i;

  const modals = [];
  const seen = new Set();
  const candidates = Array.from(document.querySelectorAll(
    '[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"], [id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i], [class*="modal" i], [class*="popup" i], [class*="banner" i]'
  ));

  let seq = 1;
  for (const el of candidates) {
    if (seen.has(el)) continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.05) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 120 || r.height < 40) continue;
    const isOverlay = (st.position === 'fixed' || st.position === 'sticky' || st.position === 'absolute')
      || el.matches('[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]');
    if (!isOverlay) continue;
    // Skip full-page app root wrappers
    if (r.width >= vw * 0.98 && r.height >= vh * 0.98 && !el.matches('[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]')) continue;
    seen.add(el);

    const txt = clean(el.innerText || el.getAttribute('aria-label') || '').slice(0, 400);
    if (!txt) continue;
    const hasPassInput = !!el.querySelector('input[type="password"], input[autocomplete*="one-time" i]');
    const isSec = hasPassInput || securityRe.test(txt);
    const isSafe = !isSec && (safeInfoRe.test(txt) || /cookie|consent|banner|promo|notice/i.test(`${el.id} ${typeof el.className === 'string' ? el.className : ''}`));

    let dismissSel = '';
    let dismissLabel = '';
    if (isSafe) {
      const btns = Array.from(el.querySelectorAll('button, [role="button"], a')).filter(b => {
        const br = b.getBoundingClientRect();
        const bs = getComputedStyle(b);
        return br.width > 8 && br.height > 8 && bs.display !== 'none' && bs.visibility !== 'hidden';
      });
      for (const b of btns) {
        const bl = clean(b.innerText || b.getAttribute('aria-label') || b.getAttribute('title') || '');
        if (closeBtnRe.test(bl)) {
          dismissLabel = bl;
          if (b.id && /^[A-Za-z_][A-Za-z0-9_\-:.]*$/.test(b.id)) {
            dismissSel = '#' + CSS.escape(b.id);
          } else {
            const bid = 'u_md_btn_' + (seq++);
            b.setAttribute('data-ultron-modal-btn', bid);
            dismissSel = `[data-ultron-modal-btn="${bid}"]`;
          }
          break;
        }
      }
    }

    modals.push({
      classification: isSec ? 'security_gate' : (isSafe ? 'safe_informational' : 'unknown_modal'),
      protected: isSec,
      safeToDismiss: isSafe && !!dismissSel,
      dismissSelector: dismissSel,
      dismissLabel,
      role: el.getAttribute('role') || el.tagName.toLowerCase(),
      id: el.id || '',
      textPreview: txt.slice(0, 180),
      rect: { x: Math.round(r.left), y: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) },
    });
    if (modals.length >= 10) break;
  }
  return modals;
})()"""


_INSPECT_IFRAMES_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = [];
  let seq = 1;
  for (const ifr of Array.from(document.querySelectorAll('iframe')).slice(0, 12)) {
    const st = getComputedStyle(ifr);
    const r = ifr.getBoundingClientRect();
    const visible = st.display !== 'none' && st.visibility !== 'hidden' && r.width > 10 && r.height > 10;
    let sel = '';
    if (ifr.id && /^[A-Za-z_][A-Za-z0-9_\-:.]*$/.test(ifr.id)) {
      sel = '#' + CSS.escape(ifr.id);
    } else if (ifr.name && /^[A-Za-z_][A-Za-z0-9_\-:.]*$/.test(ifr.name)) {
      sel = `iframe[name="${ifr.name}"]`;
    } else {
      let uid = ifr.getAttribute('data-ultron-iframe-id');
      if (!uid) {
        uid = 'u_ifr_' + (seq++);
        ifr.setAttribute('data-ultron-iframe-id', uid);
      }
      sel = `[data-ultron-iframe-id="${uid}"]`;
    }
    let sameOrigin = false;
    let title = clean(ifr.title || ifr.getAttribute('aria-label') || ifr.name || ifr.id || '');
    let textPreview = '';
    let interactiveControls = [];
    try {
      const doc = ifr.contentDocument;
      if (doc && doc.body) {
        sameOrigin = true;
        if (!title) title = clean(doc.title || '');
        textPreview = clean(doc.body.innerText || '').slice(0, 240);
        const ctrls = doc.querySelectorAll('input, textarea, select, button, a[href], [role="button"], [role="textbox"], [role="radio"], [role="checkbox"]');
        for (const c of Array.from(ctrls).slice(0, 25)) {
          const cr = c.getBoundingClientRect();
          if (cr.width <= 0 || cr.height <= 0) continue;
          interactiveControls.push({
            tag: c.tagName.toLowerCase(),
            type: (c.getAttribute('type') || c.getAttribute('role') || c.tagName).toLowerCase(),
            label: clean(c.getAttribute('aria-label') || c.innerText || c.placeholder || c.name || c.id || '').slice(0, 80),
            id: c.id || '',
            name: c.getAttribute('name') || '',
          });
        }
      }
    } catch {
      sameOrigin = false;
    }
    out.push({
      selector: sel,
      src: (ifr.getAttribute('src') || '').slice(0, 240),
      title,
      visible,
      sameOrigin,
      textPreview,
      interactiveCount: interactiveControls.length,
      interactiveControls,
      rect: { x: Math.round(r.left), y: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) },
    });
  }
  return out;
})()"""


def _extract_eval_result(res: AgentBrowserResult) -> Any:
    if not res.ok or not isinstance(res.data, dict):
        return None
    if "result" in res.data:
        val = res.data["result"]
    elif "value" in res.data:
        val = res.data["value"]
    else:
        return None
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                return json.loads(s)
            except Exception:
                return val
    return val


class BrowserInteractionEngine:
    """Universal verified scroll, mouse, keyboard, page-readiness, modal & iframe engine."""

    def __init__(self, client: Optional[AgentBrowserClient] = None) -> None:
        self.client: AgentBrowserClient = client or get_agent_browser_client()

    # ── 1. Page-Load Readiness Detection ─────────────────────────────────────

    def wait_for_page_ready(
        self,
        *,
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        timeout_s: float = 8.0,
        require_interactive: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionContractResult:
        """Poll `document.readyState`, DOM count stability, and spinner clearance cleanly."""
        t0 = time.perf_counter()
        deadline = time.monotonic() + max(0.8, float(timeout_s))
        cli_cmds = 0
        last_state: dict[str, Any] = {}
        prev_sig: Optional[tuple[str, int, int]] = None
        stable_ticks = 0

        while time.monotonic() <= deadline:
            if cancel_event is not None and cancel_event.is_set():
                return ActionContractResult(
                    ok=False,
                    action="wait_for_page_ready",
                    verified=False,
                    cancelled=True,
                    message="Cancelled while waiting for page load.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    cli_commands=cli_cmds,
                )
            r = self.client.eval_js(_PAGE_READINESS_JS, session=session, cancel_event=cancel_event)
            cli_cmds += 1
            if r.cancelled:
                return ActionContractResult(
                    ok=False, action="wait_for_page_ready", verified=False, cancelled=True,
                    message="Cancelled during readiness probe.", elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                )
            st = _extract_eval_result(r)
            if isinstance(st, dict):
                last_state = st
                rstate = str(st.get("readyState") or "loading")
                txt_len = int(st.get("bodyTextLen") or 0)
                inter = int(st.get("interactiveCount") or 0)
                spin = int(st.get("spinnerCount") or 0)
                cur_sig = (rstate, txt_len, inter)
                if cur_sig == prev_sig:
                    stable_ticks += 1
                else:
                    stable_ticks = 0
                prev_sig = cur_sig

                ready_dom = (rstate == "complete") or (rstate == "interactive" and stable_ticks >= 2)
                ready_content = (not require_interactive) or (inter >= 1 or txt_len >= 40)
                if ready_dom and ready_content and (spin == 0 or stable_ticks >= 2):
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    log_browser_event("page_ready", session=session, readyState=rstate, interactive=inter, elapsed_ms=round(elapsed, 1))
                    return ActionContractResult(
                        ok=True,
                        action="wait_for_page_ready",
                        verified=True,
                        message=f"Page ready (readyState={rstate}, interactive={inter}, textLen={txt_len}).",
                        precondition={"ok": True, "timeout_s": timeout_s},
                        execution={"method": "dom_readiness_poll", "ok": True, "elapsed_ms": round(elapsed, 1)},
                        postcondition=last_state,
                        elapsed_ms=elapsed,
                        cli_commands=cli_cmds,
                    )
            time.sleep(0.18)

        elapsed = (time.perf_counter() - t0) * 1000.0
        # If readyState reached interactive/complete even with active spinners, report honestly
        partial_ready = str(last_state.get("readyState") or "") in ("interactive", "complete")
        return ActionContractResult(
            ok=partial_ready,
            action="wait_for_page_ready",
            verified=partial_ready,
            message=(
                f"Page settled with readyState={last_state.get('readyState')} after {timeout_s:.1f}s timeout."
                if partial_ready
                else f"Page did not finish loading within {timeout_s:.1f}s (readyState={last_state.get('readyState', 'unknown')})."
            ),
            precondition={"ok": True, "timeout_s": timeout_s},
            execution={"method": "dom_readiness_poll", "ok": partial_ready, "elapsed_ms": round(elapsed, 1)},
            postcondition=last_state,
            elapsed_ms=elapsed,
            cli_commands=cli_cmds,
        )

    # ── 2. Container Discovery & Verified Scrolling ────────────────────────────

    def discover_scroll_containers(
        self,
        *,
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[list[dict[str, Any]], int]:
        r = self.client.eval_js(_build_discover_scroll_containers_js(), session=session, cancel_event=cancel_event)
        val = _extract_eval_result(r)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)], 1
        return [], 1

    def _select_scroll_container(
        self,
        containers: list[dict[str, Any]],
        *,
        direction: str,
        selector: str = "",
        container_hint: str = "",
    ) -> Optional[dict[str, Any]]:
        """Choose the exact intended scroll container — NEVER blindly scroll an unscrollable container."""
        horiz = direction in ("left", "right")
        max_key = "maxScrollLeft" if horiz else "maxScrollTop"
        pos_key = "scrollLeft" if horiz else "scrollTop"

        def _can_move(c: dict[str, Any]) -> bool:
            mx = int(c.get(max_key) or 0)
            pos = int(c.get(pos_key) or 0)
            if mx <= 4:
                return False
            if direction in ("down", "right"):
                return pos < (mx - 2)
            return pos > 2

        if selector:
            for c in containers:
                if c.get("selector") == selector or (selector.startswith("#") and c.get("id") == selector[1:]):
                    return c
            return {"selector": selector, "isWindow": selector == "__WINDOW__", "label": selector}

        # Filter to containers that actually scroll along the requested axis
        axis_capable = [c for c in containers if int(c.get(max_key) or 0) > 4]
        if not axis_capable:
            return containers[0] if containers else None

        hint = (container_hint or "").strip().lower()
        if hint:
            hint_toks = [t for t in re.split(r"[^a-z0-9]+", hint) if t]
            best_score = -1
            best_c: Optional[dict[str, Any]] = None
            for c in axis_capable:
                hay = f"{c.get('hintText', '')} {c.get('label', '')} {c.get('role', '')} {c.get('id', '')}".lower()
                score = 0
                if hint in hay:
                    score += 60
                for tok in hint_toks:
                    if tok in hay:
                        score += 20
                if hint in ("modal", "dialog", "popup") and c.get("inModal"):
                    score += 50
                if hint in ("page", "window", "main", "body") and c.get("isWindow"):
                    score += 40
                if _can_move(c):
                    score += 10
                if score > best_score:
                    best_score = score
                    best_c = c
            if best_c is not None and best_score > 0:
                return best_c

        # Prefer scrollable modal body when an active modal is open on screen
        modal_capable = [c for c in axis_capable if c.get("inModal") and _can_move(c)]
        if modal_capable:
            modal_capable.sort(key=lambda c: int(c.get("area") or 0), reverse=True)
            return modal_capable[0]

        # Prefer window when scrolling main page vertically (or horizontally if window scrolls horizontally)
        win_c = next((c for c in axis_capable if c.get("isWindow")), None)
        if win_c is not None and _can_move(win_c):
            return win_c

        # Otherwise pick the largest visible nested container that CAN move in the requested direction!
        movable_nested = [c for c in axis_capable if (not c.get("isWindow")) and _can_move(c)]
        if movable_nested:
            movable_nested.sort(key=lambda c: int(c.get("area") or 0), reverse=True)
            return movable_nested[0]

        # Fallback: return window if it exists on this axis (so boundary check reports at_boundary cleanly)
        if win_c is not None:
            return win_c
        axis_capable.sort(key=lambda c: int(c.get("area") or 0), reverse=True)
        return axis_capable[0]

    def scroll_verified(
        self,
        *,
        direction: str = "down",
        px: int = 600,
        selector: str = "",
        container_hint: str = "",
        mode: str = "auto",  # "auto" | "wheel" | "page" | "dom"
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionContractResult:
        """Execute container-aware scrolling with strict Precondition -> Execute -> Postcondition -> Verify -> Recover."""
        t0 = time.perf_counter()
        cli_cmds = 0
        d = (direction or "down").strip().lower()
        if d in ("top", "home", "start"):
            d = "up"
            px = max(px, 50000)
        elif d in ("bottom", "end"):
            d = "down"
            px = max(px, 50000)
        if d not in ("up", "down", "left", "right"):
            d = "down"
        horiz = d in ("left", "right")
        eff_px = max(40, min(60000, int(px or 600)))

        # 1. PRECONDITION: Discover scrollable container & capture exact before metrics
        containers, c_cmds = self.discover_scroll_containers(session=session, cancel_event=cancel_event)
        cli_cmds += c_cmds
        chosen = self._select_scroll_container(containers, direction=d, selector=selector, container_hint=container_hint)
        if chosen is None:
            return ActionContractResult(
                ok=False,
                action="scroll",
                verified=False,
                message="No scrollable container detected on this page.",
                precondition={"ok": False, "containers_found": 0},
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                cli_commands=cli_cmds,
            )

        target_sel = str(chosen.get("selector") or "__WINDOW__")
        is_win = bool(chosen.get("isWindow", target_sel == "__WINDOW__"))
        r_pre = self.client.eval_js(_build_container_metrics_js(target_sel), session=session, cancel_event=cancel_event)
        cli_cmds += 1
        pre_m = _extract_eval_result(r_pre)
        if not isinstance(pre_m, dict) or not pre_m.get("found"):
            return ActionContractResult(
                ok=False,
                action="scroll",
                verified=False,
                message=f"Target scroll container '{target_sel}' was not found in DOM.",
                precondition={"ok": False, "selector": target_sel},
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                cli_commands=cli_cmds,
            )

        pos_key = "scrollLeft" if horiz else "scrollTop"
        max_key = "maxScrollLeft" if horiz else "maxScrollTop"
        size_key = "scrollWidth" if horiz else "scrollHeight"
        before_pos = int(pre_m.get(pos_key) or 0)
        before_max = int(pre_m.get(max_key) or 0)
        before_size = int(pre_m.get(size_key) or 0)
        before_vis = str(pre_m.get("visSample") or "")

        at_boundary = (before_max <= 2) or (
            (d in ("down", "right") and before_pos >= before_max - 2)
            or (d in ("up", "left") and before_pos <= 2)
        )
        precond = {
            "ok": not at_boundary,
            "selector": target_sel,
            "is_window": is_win,
            "label": str(chosen.get("label") or target_sel),
            "direction": d,
            "before_pos": before_pos,
            "max_pos": before_max,
            "at_boundary": at_boundary,
            "containers_discovered": len(containers),
        }
        if at_boundary:
            return ActionContractResult(
                ok=False,
                action="scroll",
                verified=False,
                message=f"Container '{precond['label']}' is already at the {d} boundary ({pos_key}={before_pos}/{before_max}).",
                precondition=precond,
                execution={"method": "skipped_at_boundary", "ok": False},
                postcondition={"after_pos": before_pos, "delta": 0, "at_boundary": True},
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                cli_commands=cli_cmds,
                extra={"at_boundary": True},
            )

        def _measure_after() -> tuple[dict[str, Any], int, bool]:
            nonlocal cli_cmds
            time.sleep(0.18)
            r_post = self.client.eval_js(_build_container_metrics_js(target_sel), session=session, cancel_event=cancel_event)
            cli_cmds += 1
            pm = _extract_eval_result(r_post)
            if not isinstance(pm, dict) or not pm.get("found"):
                return {}, 0, False
            after_pos = int(pm[pos_key]) if pm.get(pos_key) is not None else before_pos
            after_size = int(pm[size_key]) if pm.get(size_key) is not None else before_size
            after_vis = str(pm.get("visSample") or "")
            delta = after_pos - before_pos
            expected_sign = 1 if d in ("down", "right") else -1
            moved = (delta * expected_sign >= 2) or (after_size != before_size) or (bool(after_vis) and after_vis != before_vis)
            return pm, delta, moved

        # 2. EXECUTION (Primary strategy)
        exec_method = ""
        exec_ok = False
        exec_err = ""
        signed_px = eff_px if d in ("down", "right") else -eff_px
        dx_val = signed_px if horiz else 0
        dy_val = 0 if horiz else signed_px
        rect = pre_m.get("rect") if isinstance(pre_m.get("rect"), dict) else {}
        cx = int(rect.get("cx") or 400)
        cy = int(rect.get("cy") or 300)

        if mode == "wheel":
            exec_method = "mouse_wheel"
            self.client.mouse_move(cx, cy, session=session, cancel_event=cancel_event)
            r_ex = self.client.mouse_wheel(dy=dy_val, dx=dx_val, session=session, cancel_event=cancel_event)
            cli_cmds += 2
            exec_ok, exec_err = r_ex.ok, r_ex.error
        elif mode == "dom":
            exec_method = "dom_scrollBy"
            r_ex = self.client.eval_js(_build_dom_scroll_by_js(target_sel, dx_val, dy_val), session=session, cancel_event=cancel_event)
            cli_cmds += 1
            exec_ok, exec_err = r_ex.ok, r_ex.error
        elif mode == "page":
            exec_method = "keyboard_page"
            key_name = {"down": "PageDown", "up": "PageUp", "right": "ArrowRight", "left": "ArrowLeft"}[d]
            if not is_win:
                self.client.mouse_move(cx, cy, session=session, cancel_event=cancel_event)
                cli_cmds += 1
            r_ex = self.client.press(key_name, session=session, cancel_event=cancel_event)
            cli_cmds += 1
            exec_ok, exec_err = r_ex.ok, r_ex.error
        else:
            exec_method = "agent_browser_scroll"
            r_ex = self.client.scroll(
                d,
                eff_px,
                selector=None if is_win else target_sel,
                session=session,
                cancel_event=cancel_event,
            )
            cli_cmds += 1
            exec_ok, exec_err = r_ex.ok, r_ex.error

        # 3. POSTCONDITION + VERIFICATION
        post_m, delta, verified = _measure_after()

        # 4. RECOVERY CHAIN if primary did NOT move the container!
        recovery = {"attempted": False, "succeeded": False, "strategy": "", "detail": ""}
        if not verified and not (cancel_event and cancel_event.is_set()):
            recovery["attempted"] = True
            strategies: list[tuple[str, Any]] = []
            if exec_method != "mouse_wheel":
                strategies.append(("mouse_wheel", lambda: (
                    self.client.mouse_move(cx, cy, session=session, cancel_event=cancel_event),
                    self.client.mouse_wheel(dy=dy_val, dx=dx_val, session=session, cancel_event=cancel_event),
                )))
            if exec_method != "dom_scrollBy":
                strategies.append(("dom_scrollBy", lambda: self.client.eval_js(
                    _build_dom_scroll_by_js(target_sel, dx_val, dy_val), session=session, cancel_event=cancel_event
                )))
            for strat_name, fn in strategies:
                if cancel_event and cancel_event.is_set():
                    break
                fn()
                cli_cmds += (2 if strat_name == "mouse_wheel" else 1)
                post_m, delta, verified = _measure_after()
                recovery["strategy"] = strat_name
                if verified:
                    recovery["succeeded"] = True
                    recovery["detail"] = f"Recovered via {strat_name} (delta={delta}px)."
                    break
            if not verified:
                recovery["detail"] = f"Container '{precond['label']}' did not change after primary + recovery attempts."

        after_pos = int(post_m[pos_key]) if (post_m and post_m.get(pos_key) is not None) else before_pos
        after_max = int(post_m[max_key]) if (post_m and post_m.get(max_key) is not None) else before_max
        elapsed = (time.perf_counter() - t0) * 1000.0
        postcond = {
            "after_pos": after_pos,
            "max_pos": after_max,
            "delta": delta,
            "axis": "horizontal" if horiz else "vertical",
            "scroll_height_before": before_size,
            "scroll_height_after": int(post_m[size_key]) if (post_m and post_m.get(size_key) is not None) else before_size,
            "child_count_before": int(pre_m.get("childCount") or 0),
            "child_count_after": int(post_m.get("childCount") or 0) if post_m else 0,
        }
        log_browser_event(
            "scroll_verified",
            session=session,
            selector=target_sel,
            direction=d,
            verified=verified,
            delta=delta,
            method=exec_method,
            recovery=recovery["strategy"] if recovery["attempted"] else "",
        )
        return ActionContractResult(
            ok=verified,
            action="scroll",
            verified=verified,
            message=(
                f"Verified scroll {d} in '{precond['label']}' ({pos_key}: {before_pos} → {after_pos}, delta={delta:+d}px)."
                if verified
                else f"Scroll {d} in '{precond['label']}' produced no measurable movement ({pos_key} stayed at {after_pos}/{after_max})."
            ),
            precondition=precond,
            execution={"method": exec_method, "ok": exec_ok, "error": exec_err, "elapsed_ms": round(elapsed, 1)},
            postcondition=postcond,
            recovery=recovery,
            elapsed_ms=elapsed,
            cli_commands=cli_cmds,
        )

    def infinite_scroll(
        self,
        *,
        selector: str = "",
        container_hint: str = "",
        max_steps: int = 5,
        step_px: int = 850,
        settle_s: float = 0.7,
        target_text: str = "",
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionContractResult:
        """Bounded dynamic/infinite scrolling verifying new DOM items or scrollHeight growth."""
        t0 = time.perf_counter()
        cap = max(1, min(10, int(max_steps)))
        cli_cmds = 0
        target_sel = selector or "__WINDOW__"

        if not selector:
            containers, c_cmds = self.discover_scroll_containers(session=session, cancel_event=cancel_event)
            cli_cmds += c_cmds
            chosen = self._select_scroll_container(containers, direction="down", container_hint=container_hint)
            if chosen:
                target_sel = str(chosen.get("selector") or "__WINDOW__")

        r0 = self.client.eval_js(_build_container_metrics_js(target_sel), session=session, cancel_event=cancel_event)
        cli_cmds += 1
        m0 = _extract_eval_result(r0)
        if not isinstance(m0, dict) or not m0.get("found"):
            return ActionContractResult(
                ok=False, action="infinite_scroll", verified=False,
                message=f"Scroll container '{target_sel}' not found.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
            )

        start_h = int(m0.get("scrollHeight") or 0)
        start_items = int(m0.get("childCount") or 0)
        start_text_len = int(m0.get("textLen") or 0)
        prev_h = start_h
        prev_items = start_items
        prev_y = int(m0.get("scrollTop") or 0)

        steps_done = 0
        stagnant = 0
        found_target = False
        history: list[dict[str, Any]] = []

        for step in range(1, cap + 1):
            if cancel_event and cancel_event.is_set():
                return ActionContractResult(
                    ok=False, action="infinite_scroll", verified=False, cancelled=True,
                    message=f"Cancelled infinite scroll after {steps_done} step(s).",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                )

            if target_text:
                r_chk = self.client.eval_js(
                    f"(document.body && document.body.innerText || '').toLowerCase().includes({json.dumps(target_text.lower())})",
                    session=session, cancel_event=cancel_event,
                )
                cli_cmds += 1
                if _extract_eval_result(r_chk) is True:
                    found_target = True
                    break

            sc_res = self.scroll_verified(
                direction="down",
                px=step_px,
                selector=target_sel,
                session=session,
                cancel_event=cancel_event,
            )
            cli_cmds += sc_res.cli_commands
            steps_done += 1
            time.sleep(max(0.2, float(settle_s)))

            rm = self.client.eval_js(_build_container_metrics_js(target_sel), session=session, cancel_event=cancel_event)
            cli_cmds += 1
            cur_m = _extract_eval_result(rm) if isinstance(_extract_eval_result(rm), dict) else {}
            cur_h = int(cur_m["scrollHeight"]) if cur_m.get("scrollHeight") is not None else prev_h
            cur_items = int(cur_m["childCount"]) if cur_m.get("childCount") is not None else prev_items
            cur_y = int(cur_m["scrollTop"]) if cur_m.get("scrollTop") is not None else prev_y
            grew = (cur_h > prev_h + 10) or (cur_items > prev_items) or (cur_y > prev_y + 10)
            history.append({"step": step, "scrollTop": cur_y, "scrollHeight": cur_h, "items": cur_items, "grew": grew})

            if not grew:
                stagnant += 1
                if stagnant >= 2:
                    break
            else:
                stagnant = 0
            prev_h, prev_items, prev_y = cur_h, cur_items, cur_y

        if target_text and not found_target:
            r_chk = self.client.eval_js(
                f"(document.body && document.body.innerText || '').toLowerCase().includes({json.dumps(target_text.lower())})",
                session=session, cancel_event=cancel_event,
            )
            cli_cmds += 1
            found_target = (_extract_eval_result(r_chk) is True)

        r_end = self.client.eval_js(_build_container_metrics_js(target_sel), session=session, cancel_event=cancel_event)
        cli_cmds += 1
        m_end = _extract_eval_result(r_end) if isinstance(_extract_eval_result(r_end), dict) else {}
        end_h = int(m_end.get("scrollHeight") or prev_h)
        end_items = int(m_end.get("childCount") or prev_items)
        end_text_len = int(m_end.get("textLen") or start_text_len)
        new_content = (end_h > start_h + 10) or (end_items > start_items) or (end_text_len > start_text_len + 20)
        verified = found_target or new_content or (prev_y > int(m0.get("scrollTop") or 0) + 10)
        elapsed = (time.perf_counter() - t0) * 1000.0

        return ActionContractResult(
            ok=verified,
            action="infinite_scroll",
            verified=verified,
            message=(
                f"Infinite scroll completed ({steps_done} step(s)): height {start_h}→{end_h}, items {start_items}→{end_items}"
                + (f", target_found={found_target}" if target_text else "")
                + "."
            ),
            precondition={"ok": True, "selector": target_sel, "start_height": start_h, "start_items": start_items},
            execution={"method": "bounded_infinite_scroll", "steps_executed": steps_done, "ok": verified},
            postcondition={
                "end_height": end_h,
                "height_grew_px": end_h - start_h,
                "end_items": end_items,
                "new_items_loaded": end_items - start_items,
                "target_found": found_target if target_text else None,
                "history": history,
            },
            elapsed_ms=elapsed,
            cli_commands=cli_cmds,
        )

    # ── 3. Verified Mouse Primitives ─────────────────────────────────────────

    def _probe_element_state(self, selector: str, *, session: str, cancel_event: Optional[threading.Event]) -> tuple[dict[str, Any], int]:
        if not selector or selector.startswith("@"):
            r_vis = self.client.is_visible(selector, session=session, cancel_event=cancel_event) if selector else None
            r_en = self.client.is_enabled(selector, session=session, cancel_event=cancel_event) if selector else None
            r_box = self.client.get_box(selector, session=session, cancel_event=cancel_event) if selector else None
            box = r_box.data if (r_box and r_box.ok and isinstance(r_box.data, dict)) else {}
            return {
                "found": bool(r_vis and r_vis.ok),
                "visible": bool(r_vis and r_vis.ok and r_vis.data.get("visible", True)),
                "enabled": bool(r_en and r_en.ok and r_en.data.get("enabled", True)),
                "box": box,
            }, (3 if selector else 0)
        sel_lit = json.dumps(selector)
        js = f"""(() => {{
          const el = document.querySelector({sel_lit});
          if (!el) return {{ found: false }};
          const r = el.getBoundingClientRect();
          const st = getComputedStyle(el);
          return {{
            found: true,
            visible: r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden',
            enabled: !(el.disabled || el.getAttribute('aria-disabled') === 'true'),
            hovered: el.matches(':hover'),
            text: (el.innerText || el.value || '').trim().slice(0, 120),
            checked: !!(el.checked || el.getAttribute('aria-checked') === 'true'),
            expanded: el.getAttribute('aria-expanded'),
            box: {{ x: Math.round(r.left), y: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height), cx: Math.round(r.left + r.width/2), cy: Math.round(r.top + r.height/2) }},
          }};
        }})()"""
        r = self.client.eval_js(js, session=session, cancel_event=cancel_event)
        val = _extract_eval_result(r)
        return (val if isinstance(val, dict) else {"found": False}), 1

    def mouse_action(
        self,
        *,
        action: str,  # "move" | "hover" | "click" | "dblclick" | "right_click" | "middle_click" | "drag"
        target: str = "",
        destination: str = "",
        x: Optional[float] = None,
        y: Optional[float] = None,
        x2: Optional[float] = None,
        y2: Optional[float] = None,
        modifiers: Optional[list[str]] = None,
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionContractResult:
        """Execute verified mouse movement, hover, click, dblclick, right_click, or drag-and-drop."""
        t0 = time.perf_counter()
        act = (action or "").strip().lower()
        cli_cmds = 0
        recovery = {"attempted": False, "succeeded": False, "strategy": "", "detail": ""}

        # 1. PRECONDITION
        pre_page_r = self.client.eval_js(_PAGE_READINESS_JS, session=session, cancel_event=cancel_event)
        cli_cmds += 1
        pre_page = _extract_eval_result(pre_page_r) if isinstance(_extract_eval_result(pre_page_r), dict) else {}

        pre_el: dict[str, Any] = {}
        if target:
            pre_el, p_c = self._probe_element_state(target, session=session, cancel_event=cancel_event)
            cli_cmds += p_c
            if not pre_el.get("found"):
                return ActionContractResult(
                    ok=False, action=f"mouse_{act}", verified=False,
                    message=f"Target '{target}' not found for mouse {act}.",
                    precondition={"ok": False, "target": target},
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                )
            if not pre_el.get("visible"):
                self.client.scroll_into_view(target, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                pre_el, p_c2 = self._probe_element_state(target, session=session, cancel_event=cancel_event)
                cli_cmds += p_c2
            if act in ("click", "dblclick", "right_click", "middle_click") and not pre_el.get("enabled", True):
                return ActionContractResult(
                    ok=False, action=f"mouse_{act}", verified=False,
                    message=f"Refused mouse {act}: target '{target}' is disabled.",
                    precondition={"ok": False, "target": target, "enabled": False},
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                )

        # 2. EXECUTION + RECOVERY
        res: Optional[AgentBrowserResult] = None
        if act == "move":
            if x is None or y is None:
                box = pre_el.get("box") or {}
                if "cx" in box and "cy" in box:
                    x, y = float(box["cx"]), float(box["cy"])
                elif "x" in box and "y" in box:
                    x = float(box["x"]) + float(box.get("width", 0)) / 2.0
                    y = float(box["y"]) + float(box.get("height", 0)) / 2.0
                else:
                    return ActionContractResult(
                        ok=False, action="mouse_move", verified=False,
                        message="mouse_move requires (x, y) or a visible target.",
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                    )
            res = self.client.mouse_move(float(x), float(y), duration_ms=120, steps=6, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "hover":
            res = self.client.hover(target, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "click":
            res = self.client.click(target, button="left", modifiers=modifiers, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "dblclick":
            res = self.client.dblclick(target, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "right_click":
            res = self.client.right_click(target, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "middle_click":
            res = self.client.middle_click(target, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "drag":
            if target and destination:
                res = self.client.drag(target, destination, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                if not res.ok:
                    # Pointer drag recovery using element centers with guaranteed mouse_up cleanup
                    recovery["attempted"] = True
                    recovery["strategy"] = "pointer_mouse_drag"
                    dst_el, d_c = self._probe_element_state(destination, session=session, cancel_event=cancel_event)
                    cli_cmds += d_c
                    sb = pre_el.get("box") or {}
                    db = dst_el.get("box") or {}
                    if "cx" in sb and "cx" in db:
                        res = self._pointer_drag_coords(sb["cx"], sb["cy"], db["cx"], db["cy"], session=session, cancel_event=cancel_event)
                        cli_cmds += 4
                        recovery["succeeded"] = res.ok
                        recovery["detail"] = "Recovered drag via pointer move/down/move/up." if res.ok else res.error
            elif x is not None and y is not None and x2 is not None and y2 is not None:
                res = self._pointer_drag_coords(x, y, x2, y2, session=session, cancel_event=cancel_event)
                cli_cmds += 4
            else:
                return ActionContractResult(
                    ok=False, action="mouse_drag", verified=False,
                    message="drag requires (target, destination) or (x, y, x2, y2).",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                )
        else:
            return ActionContractResult(
                ok=False, action=f"mouse_{act}", verified=False,
                message=f"Unsupported mouse action '{act}'.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
            )

        # Safe modal occlusion recovery if click/hover failed because an informational overlay covered the target
        if res is not None and not res.ok and target and act in ("click", "dblclick", "right_click", "hover"):
            err_low = (res.error or "").lower()
            if any(k in err_low for k in ("covered by", "intercept", "outside", "obscur")):
                recovery["attempted"] = True
                recovery["strategy"] = "dismiss_safe_modal_and_retry"
                dm = self.dismiss_safe_modals(session=session, cancel_event=cancel_event)
                cli_cmds += dm.cli_commands
                self.client.scroll_into_view(target, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                if act == "click":
                    res = self.client.click(target, button="left", modifiers=modifiers, session=session, cancel_event=cancel_event)
                elif act == "dblclick":
                    res = self.client.dblclick(target, session=session, cancel_event=cancel_event)
                elif act == "right_click":
                    res = self.client.right_click(target, session=session, cancel_event=cancel_event)
                elif act == "hover":
                    res = self.client.hover(target, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                recovery["succeeded"] = bool(res and res.ok)
                recovery["detail"] = f"Dismissed {dm.postcondition.get('dismissed_count', 0)} safe modal(s) & retried."

        # 3. POSTCONDITION & VERIFICATION
        post_page_r = self.client.eval_js(_PAGE_READINESS_JS, session=session, cancel_event=cancel_event)
        cli_cmds += 1
        post_page = _extract_eval_result(post_page_r) if isinstance(_extract_eval_result(post_page_r), dict) else {}
        post_el: dict[str, Any] = {}
        if target and not target.startswith("@"):
            post_el, p_c3 = self._probe_element_state(target, session=session, cancel_event=cancel_event)
            cli_cmds += p_c3

        cmd_ok = bool(res and res.ok)
        verified = cmd_ok
        if act == "hover" and post_el and "hovered" in post_el:
            verified = cmd_ok and bool(post_el.get("hovered") or post_page.get("bodyTextLen") != pre_page.get("bodyTextLen"))

        elapsed = (time.perf_counter() - t0) * 1000.0
        postcond = {
            "url_changed": post_page.get("url") != pre_page.get("url"),
            "dom_text_changed": post_page.get("bodyTextLen") != pre_page.get("bodyTextLen"),
            "element_after": post_el,
            "result_data": res.data if res else {},
        }
        log_browser_event("mouse_action", session=session, action=act, target=target[:80], verified=verified, elapsed_ms=round(elapsed, 1))
        return ActionContractResult(
            ok=verified,
            action=f"mouse_{act}",
            verified=verified,
            message=(
                f"Verified mouse {act} on '{target or f'({x},{y})'}'."
                if verified
                else f"Mouse {act} failed on '{target or f'({x},{y})'}': {res.error if res else 'unknown error'}"
            ),
            precondition={"ok": True, "target": target, "element_before": pre_el},
            execution={"method": f"agent_browser_{act}", "ok": cmd_ok, "error": res.error if res else "", "elapsed_ms": round(elapsed, 1)},
            postcondition=postcond,
            recovery=recovery,
            cancelled=bool(res and res.cancelled),
            elapsed_ms=elapsed,
            cli_commands=cli_cmds,
        )

    def _pointer_drag_coords(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        session: str,
        cancel_event: Optional[threading.Event],
    ) -> AgentBrowserResult:
        r1 = self.client.mouse_move(x1, y1, session=session, cancel_event=cancel_event)
        if not r1.ok:
            return r1
        r2 = self.client.mouse_down("left", session=session, cancel_event=cancel_event)
        try:
            if not r2.ok:
                return r2
            r3 = self.client.mouse_move(x2, y2, duration_ms=180, steps=10, session=session, cancel_event=cancel_event)
            return r3
        finally:
            # Guarantee mouse button release even on cancellation or exception!
            self.client.mouse_up("left", session=session)

    # ── 4. Verified Keyboard Primitives ──────────────────────────────────────

    def keyboard_action(
        self,
        *,
        action: str,  # "type" | "fill" | "select_all" | "copy" | "paste" | "delete" | "clear" | "tab" | "shift_tab" | "enter" | "press"
        target: str = "",
        text: str = "",
        key: str = "",
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionContractResult:
        """Execute verified keyboard typing, select-all, copy, paste, delete, Tab, and Enter navigation."""
        t0 = time.perf_counter()
        act = (action or "").strip().lower()
        cli_cmds = 0
        recovery = {"attempted": False, "succeeded": False, "strategy": "", "detail": ""}

        # 1. PRECONDITION: focus target if supplied & inspect activeElement before
        if target:
            r_foc = self.client.focus(target, session=session, cancel_event=cancel_event)
            cli_cmds += 1
            if not r_foc.ok:
                r_clk = self.client.click(target, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                if not r_clk.ok:
                    return ActionContractResult(
                        ok=False, action=f"keyboard_{act}", verified=False,
                        message=f"Could not focus target '{target}' before keyboard {act}: {r_clk.error}",
                        precondition={"ok": False, "target": target},
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
                    )

        r_pre = self.client.eval_js(_ACTIVE_ELEMENT_STATE_JS, session=session, cancel_event=cancel_event)
        cli_cmds += 1
        pre_ae = _extract_eval_result(r_pre) if isinstance(_extract_eval_result(r_pre), dict) else {}

        # 2. EXECUTION
        res: AgentBrowserResult
        if act == "fill":
            if target:
                res = self.client.fill(target, text, session=session, cancel_event=cancel_event)
                cli_cmds += 1
            else:
                self.client.press("Control+a", session=session, cancel_event=cancel_event)
                self.client.press("Backspace", session=session, cancel_event=cancel_event)
                res = self.client.keyboard_type(text, session=session, cancel_event=cancel_event)
                cli_cmds += 3
        elif act == "type":
            res = self.client.keyboard_type(text, session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "select_all":
            res = self.client.press("Control+a", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "copy":
            res = self.client.press("Control+c", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "paste":
            res = self.client.press("Control+v", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "delete":
            res = self.client.press("Backspace", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "clear":
            self.client.press("Control+a", session=session, cancel_event=cancel_event)
            res = self.client.press("Backspace", session=session, cancel_event=cancel_event)
            cli_cmds += 2
        elif act == "tab":
            res = self.client.press("Tab", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "shift_tab":
            res = self.client.press("Shift+Tab", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "enter":
            res = self.client.press("Enter", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        elif act == "press":
            res = self.client.press(key or text or "Enter", session=session, cancel_event=cancel_event)
            cli_cmds += 1
        else:
            return ActionContractResult(
                ok=False, action=f"keyboard_{act}", verified=False,
                message=f"Unsupported keyboard action '{act}'.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0, cli_commands=cli_cmds,
            )

        # 3. POSTCONDITION + STRICT VERIFICATION
        r_post = self.client.eval_js(_ACTIVE_ELEMENT_STATE_JS, session=session, cancel_event=cancel_event)
        cli_cmds += 1
        post_ae = _extract_eval_result(r_post) if isinstance(_extract_eval_result(r_post), dict) else {}

        before_val = str(pre_ae.get("value") or "")
        after_val = str(post_ae.get("value") or "")
        verified = res.ok

        if act in ("fill", "type") and text:
            verified = res.ok and (text in after_val)
            if not verified and res.ok and post_ae.get("isEditable"):
                # Recovery: keyboard inserttext handles Unicode/special chars reliably
                recovery["attempted"] = True
                recovery["strategy"] = "keyboard_inserttext_retry"
                if act == "fill":
                    self.client.press("Control+a", session=session, cancel_event=cancel_event)
                    self.client.press("Backspace", session=session, cancel_event=cancel_event)
                    cli_cmds += 2
                r_ins = self.client.keyboard_insert_text(text, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                r_post2 = self.client.eval_js(_ACTIVE_ELEMENT_STATE_JS, session=session, cancel_event=cancel_event)
                cli_cmds += 1
                post_ae = _extract_eval_result(r_post2) if isinstance(_extract_eval_result(r_post2), dict) else post_ae
                after_val = str(post_ae.get("value") or "")
                verified = r_ins.ok and (text in after_val)
                recovery["succeeded"] = verified
                recovery["detail"] = "Recovered text entry via inserttext." if verified else f"Readback mismatch: got '{after_val[:40]}'."
        elif act == "select_all":
            s0, s1 = post_ae.get("selStart"), post_ae.get("selEnd")
            vlen = int(post_ae.get("valueLen") or 0)
            wsel = int(post_ae.get("selectedTextLen") or 0)
            verified = res.ok and (
                (isinstance(s0, int) and isinstance(s1, int) and (s1 - s0) == vlen and vlen > 0)
                or wsel > 0
                or vlen == 0
            )
        elif act == "copy":
            s0, s1 = pre_ae.get("selStart"), pre_ae.get("selEnd")
            had_sel = (isinstance(s0, int) and isinstance(s1, int) and s1 > s0) or int(pre_ae.get("selectedTextLen") or 0) > 0
            verified = res.ok and had_sel
        elif act == "paste":
            verified = res.ok and (after_val != before_val or len(after_val) > len(before_val))
        elif act == "delete":
            verified = res.ok and (len(after_val) < len(before_val) or before_val == "")
        elif act == "clear":
            verified = res.ok and (after_val == "")
        elif act in ("tab", "shift_tab"):
            before_id = (pre_ae.get("tag"), pre_ae.get("id"), pre_ae.get("name"), pre_ae.get("ariaLabel"))
            after_id = (post_ae.get("tag"), post_ae.get("id"), post_ae.get("name"), post_ae.get("ariaLabel"))
            verified = res.ok and (after_id != before_id)

        elapsed = (time.perf_counter() - t0) * 1000.0
        log_browser_event("keyboard_action", session=session, action=act, target=target[:80], verified=verified, elapsed_ms=round(elapsed, 1))
        return ActionContractResult(
            ok=verified,
            action=f"keyboard_{act}",
            verified=verified,
            message=(
                f"Verified keyboard {act}" + (f" on '{target}'" if target else "") + "."
                if verified
                else f"Keyboard {act} verification failed (before_len={len(before_val)}, after_len={len(after_val)})."
            ),
            precondition={"ok": True, "active_element_before": pre_ae},
            execution={"method": f"agent_browser_keyboard_{act}", "ok": res.ok, "error": res.error, "elapsed_ms": round(elapsed, 1)},
            postcondition={"active_element_after": post_ae, "value_changed": after_val != before_val},
            recovery=recovery,
            cancelled=res.cancelled,
            elapsed_ms=elapsed,
            cli_commands=cli_cmds,
        )

    # ── 5. Safe Modal Inspection & Non-Destructive Dismissal ─────────────────

    def inspect_modals(
        self,
        *,
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """Inspect visible modals/overlays, strictly distinguishing security gates from informational banners."""
        r = self.client.eval_js(_INSPECT_MODALS_JS, session=session, cancel_event=cancel_event)
        raw = _extract_eval_result(r)
        modals = [m for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []
        protected = [m for m in modals if m.get("protected")]
        safe = [m for m in modals if m.get("safeToDismiss")]
        unknown = [m for m in modals if not m.get("protected") and not m.get("safeToDismiss")]
        return {
            "ok": r.ok,
            "total": len(modals),
            "modals": modals,
            "protected_modals": protected,
            "safe_dismissible_modals": safe,
            "unknown_modals": unknown,
            "cli_commands": 1,
        }

    def dismiss_safe_modals(
        self,
        *,
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionContractResult:
        """Dismiss ONLY safe informational banners (cookie/promo/notice). NEVER touches login/CAPTCHA/payment."""
        t0 = time.perf_counter()
        info = self.inspect_modals(session=session, cancel_event=cancel_event)
        cli_cmds = info["cli_commands"]
        safe_list = info["safe_dismissible_modals"]
        protected_list = info["protected_modals"]

        if not safe_list:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return ActionContractResult(
                ok=True,
                action="dismiss_safe_modals",
                verified=True,
                message=(
                    f"No safe informational modals to dismiss (protected security/login modals preserved: {len(protected_list)})."
                ),
                precondition={"ok": True, "safe_count": 0, "protected_count": len(protected_list)},
                execution={"method": "none_needed", "ok": True},
                postcondition={"dismissed_count": 0, "protected_preserved": len(protected_list)},
                elapsed_ms=elapsed,
                cli_commands=cli_cmds,
            )

        dismissed: list[str] = []
        for m in safe_list[:3]:
            if cancel_event and cancel_event.is_set():
                break
            sel = str(m.get("dismissSelector") or "")
            if not sel:
                continue
            rc = self.client.click(sel, session=session, cancel_event=cancel_event)
            cli_cmds += 1
            if rc.ok:
                dismissed.append(str(m.get("dismissLabel") or sel))
        time.sleep(0.25)
        after = self.inspect_modals(session=session, cancel_event=cancel_event)
        cli_cmds += after["cli_commands"]
        verified = len(after["safe_dismissible_modals"]) < len(safe_list)
        elapsed = (time.perf_counter() - t0) * 1000.0
        log_browser_event("modals_dismissed", session=session, dismissed=dismissed, verified=verified, protected_preserved=len(after["protected_modals"]))
        return ActionContractResult(
            ok=verified,
            action="dismiss_safe_modals",
            verified=verified,
            message=f"Dismissed {len(dismissed)} safe modal(s): {', '.join(dismissed)}; preserved {len(after['protected_modals'])} protected modal(s).",
            precondition={"ok": True, "safe_before": len(safe_list), "protected_before": len(protected_list)},
            execution={"method": "click_safe_modal_dismiss", "ok": bool(dismissed), "dismissed": dismissed},
            postcondition={
                "dismissed_count": len(safe_list) - len(after["safe_dismissible_modals"]),
                "safe_remaining": len(after["safe_dismissible_modals"]),
                "protected_preserved": len(after["protected_modals"]),
            },
            elapsed_ms=elapsed,
            cli_commands=cli_cmds,
        )

    # ── 6. Safe Iframe Inspection ────────────────────────────────────────────

    def inspect_iframes(
        self,
        *,
        include_cross_origin_snapshots: bool = False,
        session: str = AgentBrowserClient.SESSION_INTERACTIVE,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """Inspect visible iframes (same-origin inline DOM + optional cross-origin frame snapshot, always returning to main frame)."""
        r = self.client.eval_js(_INSPECT_IFRAMES_JS, session=session, cancel_event=cancel_event)
        cli_cmds = 1
        raw = _extract_eval_result(r)
        frames = [f for f in raw if isinstance(f, dict)] if isinstance(raw, list) else []

        if include_cross_origin_snapshots:
            for fr in frames[:3]:
                if fr.get("sameOrigin") or not fr.get("visible") or not fr.get("selector"):
                    continue
                if cancel_event and cancel_event.is_set():
                    break
                try:
                    rf = self.client.frame(str(fr["selector"]), session=session, cancel_event=cancel_event)
                    cli_cmds += 1
                    if rf.ok:
                        rs = self.client.snapshot(session=session, interactive=True, compact=True, max_output=3500, cancel_event=cancel_event)
                        cli_cmds += 1
                        if rs.ok and isinstance(rs.data, dict):
                            refs = rs.data.get("refs") if isinstance(rs.data.get("refs"), dict) else {}
                            fr["crossOriginRefCount"] = len(refs)
                            fr["crossOriginSnapshotPreview"] = str(rs.data.get("snapshot") or "")[:600]
                finally:
                    # Guarantee return to main top document!
                    self.client.frame("main", session=session)
                    cli_cmds += 1

        return {
            "ok": r.ok,
            "count": len(frames),
            "visible_count": sum(1 for f in frames if f.get("visible")),
            "iframes": frames,
            "cli_commands": cli_cmds,
        }


_INTERACTION_SINGLETON: Optional[BrowserInteractionEngine] = None
_INTERACTION_LOCK = threading.Lock()


def get_browser_interaction_engine() -> BrowserInteractionEngine:
    global _INTERACTION_SINGLETON
    if _INTERACTION_SINGLETON is None:
        with _INTERACTION_LOCK:
            if _INTERACTION_SINGLETON is None:
                _INTERACTION_SINGLETON = BrowserInteractionEngine()
    return _INTERACTION_SINGLETON
