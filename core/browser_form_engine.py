# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/browser_form_engine.py — Phase 2 Universal Google Forms & Multi-Section Form Engine.

Website-independent form intelligence supporting:
  - Google Forms (short answers, paragraphs, email/phone/number/date/file,
    radio buttons, checkboxes, native & ARIA dropdowns, linear scales & ratings,
    multiple-choice grids, checkbox grids, conditional questions, multi-section
    Next/Back navigation, Clear form) AND standard HTML/ARIA web forms.
  - Parent-container required detection (handles Google Forms `[role="radiogroup"]`
    `aria-required="true"` and `[role="listitem"]` required markers).
  - Below-the-fold scroll sweep via Phase 1 `BrowserInteractionEngine`.
  - Never skips rating/linear-scale questions (required OR optional).
  - Preserves exact user-provided spelling (verified via exact readback).
  - Never overwrites already completed answers unnecessarily unless explicitly edited.
  - Supports editing a single field without reloading the page, clearing & refilling,
    and going back to previous sections.
  - Distinguishes Next from Submit cleanly across multi-section forms.
  - Shows a complete answer summary across all sections before final submission
    and submits ONLY after explicit user approval.
  - Verifies actual submission confirmation vs. inline validation errors — NEVER
    claims success based solely on a button click.
  - Integrates with `LoginCheckpointManager` so login interruptions pause cleanly,
    verify authentication, and resume without restarting the task.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Optional

from core.agent_browser_client import AgentBrowserClient, log_browser_event
from core.autonomous_browser_engine import (
    AutonomousBrowserEngine,
    BrowserTaskState,
    BrowserTaskStatus,
    PageObservation,
    TaskCheckpoint,
    get_autonomous_browser_engine,
)
from core.browser_interaction_engine import _extract_eval_result

# Fields ULTRON will NEVER autofill from memory or log in plaintext
_SENSITIVE_FIELD_RE = re.compile(
    r"(?i)\b(password|passwd|passcode|otp|one[- ]time|captcha|security\s*code|verification\s*code|"
    r"cvv|cvc|card\s*number|credit\s*card|debit\s*card|aadhaar|aadhar|pan\s*number|passport|"
    r"ssn|social\s*security|bank\s*account|pin\b)\b"
)

_SKIP_TOKENS = frozenset({"skip", "none", "n/a", "na", "no rating", "leave blank", "skip it"})

# Strict pattern matching ONLY Google Forms' verified-account email recording checkbox
# e.g. "Record user@gmail.com as the email to be included with my response"
# NEVER matches general survey checkboxes, marketing opt-ins, or terms/consent boxes.
_GOOGLE_RECORD_EMAIL_CB_RE = re.compile(
    r"(?i)(?:"
    r"\brecord\b.*\bas\s+the\s+email\s+to\s+be\s+included\s+with\s+my\s+response\b"
    r"|\brecord\s+[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}\b.*\b(?:email|response)\b"
    r"|\binclude\s+(?:my\s+)?email\b.*\bwith\s+my\s+response\b"
    r")"
)

# ── Question-Centric DOM + ARIA Form Inspector (0 LLM Tokens, No 60-Element Cap) ──

_FORM_QUESTIONS_INSPECT_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity || '1') > 0.05;
  };
  window.__ultronFidSeq = (window.__ultronFidSeq || 0);
  if (!window.__ultronFormEpoch) {
    window.__ultronFormEpoch = 'ep_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
  }
  const isChecked = el => !!(el && (el.checked || el.getAttribute('aria-checked') === 'true' || (el.classList && el.classList.contains('N2RpBe'))));
  const tagSel = el => {
    if (!el) return '';
    if (el.id && /^[A-Za-z_][A-Za-z0-9_\-:.]*$/.test(el.id)) {
      const sameId = document.querySelectorAll('#' + CSS.escape(el.id));
      if (sameId.length === 1) return '#' + CSS.escape(el.id);
    }
    let fid = el.getAttribute('data-ultron-fid');
    if (!fid) {
      fid = 'u_f_' + (++window.__ultronFidSeq);
      el.setAttribute('data-ultron-fid', fid);
    }
    return `[data-ultron-fid="${fid}"]`;
  };
  const labelForControl = el => {
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const lblBy = el.getAttribute('aria-labelledby');
    if (lblBy) {
      const txt = lblBy.split(/\s+/).map(id => document.getElementById(id)?.innerText || '').join(' ');
      if (clean(txt)) return clean(txt);
    }
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && clean(l.innerText)) return clean(l.innerText);
    }
    const wrap = el.closest('label');
    if (wrap && clean(wrap.innerText)) return clean(wrap.innerText);
    return clean(el.getAttribute('data-value') || el.value || el.placeholder || el.name || el.id || '');
  };
  const headingForContainer = box => {
    if (!box) return '';
    const h = box.querySelector('[role="heading"], legend, .M7eMe, .HoXoMd, h2, h3, h4, label');
    if (h && clean(h.innerText)) return clean(h.innerText).slice(0, 180);
    if (box.getAttribute('aria-label')) return clean(box.getAttribute('aria-label')).slice(0, 180);
    return '';
  };
  const containerIsRequired = (box, el) => {
    if (el && (el.required || el.getAttribute('aria-required') === 'true')) return true;
    if (box) {
      if (box.getAttribute('aria-required') === 'true') return true;
      if (box.querySelector('[aria-required="true"], [aria-label*="Required" i], .vnumgf, .freebirdFormviewerComponentsQuestionBaseRequiredAsterisk')) return true;
      const h = box.querySelector('[role="heading"], legend, .M7eMe, .HoXoMd, .z12JJ, label');
      if (h && /\*/.test(h.innerText || '')) return true;
    }
    if (el) {
      const rg = el.closest('[role="radiogroup"], [role="group"], fieldset, [role="listitem"], .Qr7Oae, .geS5n');
      if (rg && (rg.getAttribute('aria-required') === 'true' || rg.querySelector('[aria-label*="Required" i], .vnumgf'))) return true;
      const rgH = rg ? rg.querySelector('[role="heading"], legend, .M7eMe, .HoXoMd, .z12JJ') : null;
      if (rgH && /\*/.test(rgH.innerText || '')) return true;
    }
    return false;
  };
  const isRecordEmailCheckbox = (box, cbEl, optLbl, qTitle) => {
    const lblWrapTxt = cbEl && cbEl.closest('label') ? clean(cbEl.closest('label').innerText) : '';
    const ariaTxt = cbEl ? clean(cbEl.getAttribute('aria-label') || '') : '';
    const boxTxt = box ? clean(box.innerText).slice(0, 260) : '';
    const combined = `${optLbl || ''} ${ariaTxt} ${lblWrapTxt} ${boxTxt}`;
    if (/\brecord\b.*\bas\s+the\s+email\s+to\s+be\s+included\s+with\s+my\s+response\b/i.test(combined)) return true;
    if (/\brecord\s+[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b.*\b(?:email|response)\b/i.test(combined)) return true;
    if (/\binclude\s+(?:my\s+)?email\b.*\bwith\s+my\s+response\b/i.test(combined)) return true;
    // Localized Google Forms verified-email card (.geS5n.QztlMc) containing the signed-in email address
    const isGFormEmailCard = !!(box && box.classList && box.classList.contains('QztlMc'));
    if (isGFormEmailCard && /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/.test(lblWrapTxt || ariaTxt || optLbl || '')) {
      return true;
    }
    return false;
  };
  const stripReqStar = s => clean(s).replace(/\s*\*\s*$/, '').trim();
  const isRatingOptions = (opts, qTitle) => {
    if (opts.length >= 3 && opts.length <= 11) {
      const nums = opts.map(o => clean(o.label)).filter(l => /^\d{1,2}$/.test(l));
      if (nums.length >= Math.max(3, opts.length - 1)) return true;
    }
    if (/\b(rate|rating|scale|satisfaction|likert|score|1\s*(?:to|-)\s*(?:5|10)|enrichment|effectiveness|quality|feedback\s+rating)\b/i.test(qTitle || '')) {
      return opts.length >= 3;
    }
    return false;
  };
  const detectScaleLabels = box => {
    if (!box) return [];
    const ends = Array.from(box.querySelectorAll('.g4s2gf, .scale-label, [data-scale-label]'))
      .map(e => clean(e.innerText)).filter(Boolean);
    return ends.slice(0, 2);
  };

  const questions = [];
  const handledEls = new Set();

  // 1. Inspect question containers first (Google Forms [role="listitem"] / .Qr7Oae / top verified-email card .geS5n / fieldset / .question / .form-group)
  const rawContainers = Array.from(document.querySelectorAll('[role="listitem"], .Qr7Oae, .geS5n, fieldset, .form-group, .question'));
  const containers = rawContainers.filter(c => {
    if (!isVis(c)) return false;
    // Skip nested containers whose parent is already a question listitem (e.g. fieldset/.geS5n inside Qr7Oae)
    const p = c.parentElement ? c.parentElement.closest('[role="listitem"], .Qr7Oae, .geS5n') : null;
    if (p && p !== c && rawContainers.includes(p)) return false;
    return true;
  });

  for (const box of containers) {
    if (questions.length >= 80) break;
    const qRawTitle = headingForContainer(box);
    const qTitle = stripReqStar(qRawTitle);
    const boxReq = containerIsRequired(box, null);

    // Check for Multiple-Choice Grid (>=2 distinct radiogroups inside one question container!)
    const radioGroups = Array.from(box.querySelectorAll('[role="radiogroup"]')).filter(isVis);
    if (radioGroups.length >= 2) {
      for (const rg of radioGroups) {
        const radios = Array.from(rg.querySelectorAll('[role="radio"], input[type="radio"]')).filter(isVis);
        if (!radios.length) continue;
        radios.forEach(r => handledEls.add(r));
        const rowLbl = stripReqStar(
          clean(rg.getAttribute('aria-label') || '')
          || clean((rg.closest('tr, .EzyPc, .grid-row')?.querySelector('th, .V4d7Ke, .row-label, td:first-child'))?.innerText || '')
        );
        const opts = radios.map(r => {
          let ol = labelForControl(r);
          // Google Forms MC Grid aria-label often reads "Row label, response for Column"
          const m = ol.match(/response\s+for\s+(.+)$/i);
          if (m) ol = clean(m[1]);
          else if (rowLbl && ol.toLowerCase().startsWith(rowLbl.toLowerCase())) {
            ol = clean(ol.slice(rowLbl.length).replace(/^[,:\-\s]+/, '')) || ol;
          }
          const chk = isChecked(r);
          return { label: ol || clean(r.value || ''), value: clean(r.getAttribute('data-value') || r.value || ol), selector: tagSel(r), checked: chk };
        });
        const curSel = opts.find(o => o.checked)?.label || '';
        const fullLbl = (qTitle && rowLbl && qTitle.toLowerCase() !== rowLbl.toLowerCase()) ? `${qTitle} — ${rowLbl}` : (rowLbl || qTitle || 'Grid Row');
        questions.push({
          kind: 'mc_grid_row',
          label: fullLbl,
          parent_question: qTitle,
          row_label: rowLbl,
          required: boxReq || containerIsRequired(rg, radios[0]),
          is_rating: isRatingOptions(opts, fullLbl),
          options: opts,
          current_value: curSel,
          is_answered: Boolean(curSel),
          selector: opts[0]?.selector || '',
          sensitive: false,
        });
      }
      continue;
    }

    // Check for Checkbox Grid (>=2 checkbox rows inside one question container!)
    const cbRowGroups = Array.from(box.querySelectorAll('[role="group"], tr.grid-row, .EzyPc')).filter(g => {
      if (!isVis(g)) return false;
      const cbs = Array.from(g.querySelectorAll('[role="checkbox"], input[type="checkbox"]')).filter(isVis);
      return cbs.length >= 2;
    });
    if (cbRowGroups.length >= 2) {
      for (const cg of cbRowGroups) {
        const cbs = Array.from(cg.querySelectorAll('[role="checkbox"], input[type="checkbox"]')).filter(isVis);
        cbs.forEach(c => handledEls.add(c));
        const rowLbl = stripReqStar(
          clean(cg.getAttribute('aria-label') || '')
          || clean((cg.querySelector('th, .V4d7Ke, .row-label, td:first-child'))?.innerText || '')
        );
        const opts = cbs.map(c => {
          let ol = labelForControl(c);
          const m = ol.match(/response\s+for\s+(.+)$/i);
          if (m) ol = clean(m[1]);
          const chk = isChecked(c);
          return { label: ol || clean(c.value || ''), value: clean(c.getAttribute('data-value') || c.value || ol), selector: tagSel(c), checked: chk };
        });
        const checkedLbls = opts.filter(o => o.checked).map(o => o.label);
        const fullLbl = (qTitle && rowLbl && qTitle.toLowerCase() !== rowLbl.toLowerCase()) ? `${qTitle} — ${rowLbl}` : (rowLbl || qTitle || 'Checkbox Grid Row');
        questions.push({
          kind: 'checkbox_grid_row',
          label: fullLbl,
          parent_question: qTitle,
          row_label: rowLbl,
          required: boxReq || containerIsRequired(cg, cbs[0]),
          is_rating: false,
          options: opts,
          current_value: checkedLbls.join(', '),
          checked_values: checkedLbls,
          is_answered: checkedLbls.length > 0,
          selector: opts[0]?.selector || '',
          sensitive: false,
        });
      }
      continue;
    }

    // Single radio group / linear scale inside this question box
    const radios = Array.from(box.querySelectorAll('[role="radio"], input[type="radio"]')).filter(el => isVis(el) && !handledEls.has(el));
    if (radios.length >= 2) {
      radios.forEach(r => handledEls.add(r));
      const opts = radios.map(r => {
        const ol = labelForControl(r);
        const chk = isChecked(r);
        return { label: ol || clean(r.value || ''), value: clean(r.getAttribute('data-value') || r.value || ol), selector: tagSel(r), checked: chk };
      });
      const curSel = opts.find(o => o.checked)?.label || '';
      const ratingFlag = isRatingOptions(opts, qTitle);
      const scaleEnds = ratingFlag ? detectScaleLabels(box) : [];
      questions.push({
        kind: ratingFlag ? 'linear_scale' : 'radio',
        label: qTitle || stripReqStar(radios[0].getAttribute('name') || 'Choice'),
        required: boxReq || containerIsRequired(box, radios[0]),
        is_rating: ratingFlag,
        scale_labels: scaleEnds,
        options: opts,
        current_value: curSel,
        is_answered: Boolean(curSel),
        selector: opts[0]?.selector || '',
        sensitive: false,
      });
      continue;
    }

    // Checkboxes inside this question box
    const cbs = Array.from(box.querySelectorAll('[role="checkbox"], input[type="checkbox"]')).filter(el => isVis(el) && !handledEls.has(el));
    if (cbs.length >= 1) {
      cbs.forEach(c => handledEls.add(c));
      const opts = cbs.map(c => {
        const ol = stripReqStar(labelForControl(c));
        const chk = isChecked(c);
        return { label: ol || qTitle || 'Checkbox', value: clean(c.getAttribute('data-value') || c.value || ol), selector: tagSel(c), checked: chk };
      });
      const checkedLbls = opts.filter(o => o.checked).map(o => o.label);
      const recEmailCb = (cbs.length === 1) && isRecordEmailCheckbox(box, cbs[0], opts[0].label, qTitle);
      questions.push({
        kind: cbs.length > 1 ? 'checkbox_group' : 'checkbox',
        label: qTitle || opts[0].label,
        required: boxReq || containerIsRequired(box, cbs[0]),
        is_rating: false,
        is_record_email_checkbox: recEmailCb,
        options: opts,
        current_value: checkedLbls.join(', '),
        checked_values: checkedLbls,
        is_answered: checkedLbls.length > 0,
        selector: opts[0]?.selector || '',
        sensitive: false,
      });
      // Do NOT continue if there is also a text input in the same fieldset (e.g. mixed HTML fieldset)
    }

    // Native <select> or custom ARIA dropdown ([role="listbox"] / [role="combobox"])
    const selects = Array.from(box.querySelectorAll('select, [role="listbox"], [role="combobox"]')).filter(el => isVis(el) && !handledEls.has(el));
    for (const selEl of selects) {
      handledEls.add(selEl);
      const tag = selEl.tagName.toLowerCase();
      let opts = [];
      let curVal = '';
      if (tag === 'select') {
        opts = Array.from(selEl.options)
          .map(o => ({ label: clean(o.textContent), value: o.value, selected: o.selected }))
          .filter(o => (o.label || o.value) && !/^(choose|select|--|\s*$)/i.test(o.label));
        const selOpt = selEl.options[selEl.selectedIndex];
        const rawCur = selOpt ? clean(selOpt.textContent) : '';
        if (rawCur && !/^(choose|select|--)/i.test(rawCur) && selEl.value !== '') curVal = rawCur;
      } else {
        // Google Forms / ARIA listbox: selected option often has aria-selected="true"
        const ariaOpts = Array.from(selEl.querySelectorAll('[role="option"]'));
        opts = ariaOpts
          .map(o => ({ label: clean(o.innerText || o.getAttribute('data-value') || ''), value: clean(o.getAttribute('data-value') || o.innerText || ''), selected: o.getAttribute('aria-selected') === 'true' }))
          .filter(o => o.label && !/^(choose|select)$/i.test(o.label));
        const picked = opts.find(o => o.selected);
        if (picked) curVal = picked.label;
      }
      const lbl = qTitle || stripReqStar(labelForControl(selEl)) || 'Dropdown';
      questions.push({
        kind: tag === 'select' ? 'select' : 'aria_dropdown',
        label: lbl,
        required: boxReq || containerIsRequired(box, selEl),
        is_rating: false,
        options: opts.slice(0, 40),
        current_value: curVal,
        is_answered: Boolean(curVal),
        selector: tagSel(selEl),
        disabled: !!(selEl.disabled || selEl.getAttribute('aria-disabled') === 'true'),
        sensitive: false,
      });
    }

    // Text / Email / Phone / Number / Date / File / Textarea inputs inside this question box
    const inputs = Array.from(box.querySelectorAll('input, textarea, [role="textbox"]')).filter(el => {
      if (!isVis(el) || handledEls.has(el)) return false;
      const t = (el.getAttribute('type') || '').toLowerCase();
      return !['hidden', 'submit', 'button', 'reset', 'radio', 'checkbox'].includes(t);
    });
    for (const inp of inputs) {
      handledEls.add(inp);
      const tag = inp.tagName.toLowerCase();
      const rawT = (inp.getAttribute('type') || (tag === 'textarea' ? 'paragraph' : 'text')).toLowerCase();
      const ownLbl = stripReqStar(labelForControl(inp));
      // Use own label if multiple text inputs share one fieldset; else prefer question heading
      const lbl = (inputs.length > 1 && ownLbl) ? ownLbl : (qTitle || ownLbl || clean(inp.placeholder || inp.name || 'Text Field'));
      const isPass = (rawT === 'password') || /\b(password|passwd|otp|captcha|cvv|cvc|pin)\b/i.test(lbl);
      let kind = 'short_text';
      if (tag === 'textarea') kind = 'paragraph';
      else if (rawT === 'password') kind = 'password';
      else if (rawT === 'email' || /\be-?mail\b/i.test(lbl)) kind = 'email';
      else if (rawT === 'tel' || /\b(phone|mobile|contact\s*no|whatsapp)\b/i.test(lbl)) kind = 'phone';
      else if (rawT === 'date') kind = 'date';
      else if (rawT === 'number') kind = 'number';
      else if (rawT === 'file') kind = 'file';
      const rawVal = isPass ? '' : (tag === 'input' || tag === 'textarea' ? String(inp.value || '') : String(inp.innerText || ''));
      questions.push({
        kind,
        label: lbl,
        required: (inputs.length === 1 ? boxReq : false) || containerIsRequired(inputs.length === 1 ? box : null, inp),
        is_rating: false,
        options: [],
        current_value: rawVal,
        is_answered: isPass ? Boolean(inp.value && String(inp.value).length > 0) : Boolean(rawVal.trim().length > 0),
        selector: tagSel(inp),
        disabled: !!(inp.disabled || inp.getAttribute('aria-disabled') === 'true'),
        sensitive: isPass,
      });
    }
  }

  // 2. Pick up any standalone form controls outside question containers
  const standalone = Array.from(document.querySelectorAll('input, textarea, select, [role="textbox"], [role="combobox"], [role="listbox"], [role="checkbox"], [role="radio"]'));
  const orphanRadios = {};
  for (const el of standalone) {
    if (questions.length >= 80) break;
    if (handledEls.has(el) || !isVis(el)) continue;
    const tag = el.tagName.toLowerCase();
    const rawT = (el.getAttribute('type') || el.getAttribute('role') || tag).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset'].includes(rawT)) continue;
    if (rawT === 'radio') {
      const gn = el.getAttribute('name') || 'radio_group';
      (orphanRadios[gn] = orphanRadios[gn] || []).push(el);
      handledEls.add(el);
      continue;
    }
    handledEls.add(el);
    const lbl = stripReqStar(labelForControl(el)) || clean(el.placeholder || el.name || el.id || rawT);
    const isPass = (rawT === 'password') || /\b(password|passwd|otp|captcha|cvv|cvc|pin)\b/i.test(lbl);
    if (rawT === 'checkbox') {
      const chk = isChecked(el);
      const nearBox = el.closest('.geS5n, .Qr7Oae, [role="listitem"], fieldset');
      const recEmailCb = isRecordEmailCheckbox(nearBox, el, lbl, '');
      questions.push({
        kind: 'checkbox', label: lbl, required: containerIsRequired(nearBox, el), is_rating: false,
        is_record_email_checkbox: recEmailCb,
        options: [{ label: lbl, value: clean(el.value || lbl), selector: tagSel(el), checked: chk }],
        current_value: chk ? lbl : '', checked_values: chk ? [lbl] : [], is_answered: chk,
        selector: tagSel(el), disabled: !!el.disabled, sensitive: false,
      });
    } else if (tag === 'select') {
      const opts = Array.from(el.options).map(o => ({ label: clean(o.textContent), value: o.value, selected: o.selected })).filter(o => (o.label || o.value) && !/^(choose|select|--)/i.test(o.label));
      const selOpt = el.options[el.selectedIndex];
      const curVal = (selOpt && el.value !== '' && !/^(choose|select|--)/i.test(clean(selOpt.textContent))) ? clean(selOpt.textContent) : '';
      questions.push({
        kind: 'select', label: lbl, required: containerIsRequired(null, el), is_rating: false,
        options: opts.slice(0, 40), current_value: curVal, is_answered: Boolean(curVal),
        selector: tagSel(el), disabled: !!el.disabled, sensitive: false,
      });
    } else {
      let kind = tag === 'textarea' ? 'paragraph' : (rawT === 'email' ? 'email' : (rawT === 'tel' ? 'phone' : (rawT === 'date' ? 'date' : (rawT === 'file' ? 'file' : (rawT === 'password' ? 'password' : 'short_text')))));
      const rawVal = isPass ? '' : String(el.value || el.innerText || '');
      questions.push({
        kind, label: lbl, required: containerIsRequired(null, el), is_rating: false, options: [],
        current_value: rawVal, is_answered: isPass ? Boolean(el.value) : Boolean(rawVal.trim()),
        selector: tagSel(el), disabled: !!el.disabled, sensitive: isPass,
      });
    }
  }
  for (const [gn, rlist] of Object.entries(orphanRadios)) {
    const opts = rlist.map(r => ({ label: stripReqStar(labelForControl(r)), value: clean(r.value || ''), selector: tagSel(r), checked: !!r.checked }));
    const curSel = opts.find(o => o.checked)?.label || '';
    const ratingFlag = isRatingOptions(opts, gn);
    questions.push({
      kind: ratingFlag ? 'linear_scale' : 'radio',
      label: stripReqStar(gn), required: rlist.some(r => r.required), is_rating: ratingFlag,
      options: opts, current_value: curSel, is_answered: Boolean(curSel), selector: opts[0]?.selector || '', sensitive: false,
    });
  }

  return {
    url: location.href,
    title: clean(document.title || ''),
    page_epoch: window.__ultronFormEpoch || '',
    section_heading: clean((document.querySelector('.F9yp7e, .o3Dpx h2, [role="heading"][aria-level="2"]')?.innerText) || ''),
    questions,
  };
})()"""


_FORM_NAV_BUTTONS_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  window.__ultronNavSeq = (window.__ultronNavSeq || 0);
  const tagNav = el => {
    if (el.id && /^[A-Za-z_][A-Za-z0-9_\-:.]*$/.test(el.id)) return '#' + CSS.escape(el.id);
    let nid = el.getAttribute('data-ultron-nav');
    if (!nid) { nid = 'u_nav_' + (++window.__ultronNavSeq); el.setAttribute('data-ultron-nav', nid); }
    return `[data-ultron-nav="${nid}"]`;
  };
  const btns = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="reset"], [role="button"]')).filter(isVis);
  const res = { next: null, back: null, submit: null, clear: null };
  for (const b of btns) {
    const lbl = clean(b.innerText || b.value || b.getAttribute('aria-label') || '');
    const low = lbl.toLowerCase();
    if (!low) continue;
    if (!res.clear && /\b(clear\s+form|reset\s+form|clear\s+all)\b/.test(low)) {
      res.clear = { label: lbl, selector: tagNav(b) };
    } else if (!res.back && /^(back|previous|prev)$/.test(low)) {
      res.back = { label: lbl, selector: tagNav(b) };
    } else if (!res.next && /^(next|continue|save\s*&\s*next|save\s+and\s+continue|proceed)$/.test(low)) {
      res.next = { label: lbl, selector: tagNav(b) };
    } else if (!res.submit && (b.type === 'submit' || /^(submit|send|register|apply|finish|complete|submit\s+form|submit\s+application)$/.test(low))) {
      res.submit = { label: lbl, selector: tagNav(b) };
    }
  }
  return res;
})()"""


_FORM_SUBMISSION_VERIFY_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const isVis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
  };
  const body = clean(document.body ? document.body.innerText : '').slice(0, 4000);
  const url = location.href;

  // 1. Collect any visible inline validation errors!
  const errors = [];
  const errSelectors = '[role="alert"], .RHiWt, .SL4Sz, .error-message, .validation-error, .field-error, [aria-invalid="true"]';
  for (const el of Array.from(document.querySelectorAll(errSelectors)).filter(isVis)) {
    const t = clean(el.innerText || el.getAttribute('aria-label') || '');
    if (t && t.length >= 3 && !errors.includes(t)) errors.push(t.slice(0, 140));
  }
  const invalidNative = Array.from(document.querySelectorAll('input:invalid, textarea:invalid, select:invalid')).filter(isVis);
  for (const inv of invalidNative) {
    const msg = clean(inv.validationMessage || 'Required/invalid field');
    const lbl = clean(inv.getAttribute('aria-label') || inv.name || inv.id || 'Field');
    const line = `${lbl}: ${msg}`;
    if (!errors.includes(line)) errors.push(line);
  }
  const errTextM = body.match(/(?:This is a required question|Must be a valid email|Please fill out this field|Please enter a valid [^\n.]{2,40}|Required field missing)/gi) || [];
  for (const et of errTextM) {
    const c = clean(et);
    if (c && !errors.includes(c)) errors.push(c);
  }

  // 2. Detect actual confirmation evidence
  const confirmUrl = /\/formResponse\b|submitted|confirmation|thank[-_]?you|success/i.test(url);
  const confirmTextM = body.match(/(?:Your response has been recorded|Thank you for (?:submitting|your response|applying)|Form submitted successfully|Response recorded|Submit another response|Application submitted|Successfully submitted|Submission confirmed)/i);
  const submitStillVisible = Array.from(document.querySelectorAll('button, input[type="submit"], [role="button"]'))
    .filter(isVis)
    .some(b => /^(submit|send|register|apply|submit\s+form)$/i.test(clean(b.innerText || b.value || b.getAttribute('aria-label') || '')));

  return {
    url,
    title: clean(document.title || ''),
    validation_errors: errors.slice(0, 10),
    has_validation_errors: errors.length > 0,
    confirm_url: confirmUrl,
    confirm_text: confirmTextM ? clean(confirmTextM[0]) : '',
    submit_still_visible: submitStillVisible,
    confirmed: (errors.length === 0) && (confirmUrl || Boolean(confirmTextM)),
    body_excerpt: body.slice(0, 350),
  };
})()"""


@dataclass
class FormFieldInfo:
    """Backward-compatible structured form question/field representation."""
    label: str
    field_type: str  # short_text | paragraph | email | phone | number | date | file | radio | linear_scale | checkbox | checkbox_group | select | aria_dropdown | mc_grid_row | checkbox_grid_row | password
    required: bool = False
    disabled: bool = False
    ref: str = ""
    css_fallback: str = ""
    group_label: str = ""
    current_value: str = ""
    has_value: bool = False
    checked: bool = False
    options: list[str] = field(default_factory=list)
    option_items: list[dict[str, Any]] = field(default_factory=list)
    sensitive: bool = False
    is_rating: bool = False
    scale_labels: list[str] = field(default_factory=list)
    parent_question: str = ""
    row_label: str = ""
    checked_values: list[str] = field(default_factory=list)
    is_record_email_checkbox: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "group_label": self.group_label,
            "type": self.field_type,
            "required": self.required,
            "is_rating": self.is_rating,
            "is_record_email_checkbox": self.is_record_email_checkbox,
            "scale_labels": self.scale_labels,
            "disabled": self.disabled,
            "selector": self.css_fallback or self.ref,
            "current_value": "[REDACTED]" if self.sensitive else self.current_value,
            "has_value": self.has_value,
            "checked": self.checked,
            "options": self.options[:15],
            "sensitive": self.sensitive,
        }


def _is_record_email_checkbox(fi: FormFieldInfo) -> bool:
    """Strictly identify ONLY Google Forms' verified-email recording checkbox
    ('Record <email> as the email to be included with my response')."""
    if fi.field_type != "checkbox" or len(fi.option_items) != 1:
        return False
    if fi.is_record_email_checkbox:
        return True
    combined = f"{fi.label} {' '.join(fi.options)} {fi.option_items[0].get('label', '')}"
    return bool(_GOOGLE_RECORD_EMAIL_CB_RE.search(combined))


def load_verified_safe_memory_facts() -> dict[str, str]:
    """Read ONLY verified non-sensitive profile facts (e.g., user name) from ULTRON's existing memory.
    NEVER reads passwords, cards, OTPs, or secrets."""
    facts: dict[str, str] = {}
    try:
        from memory.config_manager import get_user_name
        uname = (get_user_name() or "").strip()
        if uname and uname.lower() not in ("boss", "user", "unknown"):
            facts["name"] = uname
    except Exception:
        pass
    try:
        lt_path = Path(__file__).resolve().parent.parent / "memory" / "long_term.json"
        if lt_path.is_file():
            data = json.loads(lt_path.read_text(encoding="utf-8", errors="ignore"))
            ident = data.get("identity") if isinstance(data, dict) else None
            if isinstance(ident, dict):
                for k in ("name", "full_name", "city", "location", "college", "occupation", "role"):
                    v = ident.get(k)
                    if isinstance(v, dict):
                        v = v.get("value")
                    if isinstance(v, str) and v.strip() and not _SENSITIVE_FIELD_RE.search(k):
                        facts.setdefault(k, v.strip())
    except Exception:
        pass
    return facts


def _normalize_date_value(raw: str) -> str:
    """Convert common user date strings (DD/MM/YYYY, DD-MM-YYYY, YYYY-MM-DD) to HTML date input YYYY-MM-DD."""
    s = (raw or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return s


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9\s]", " ", (s or "").lower()).strip()


def _match_user_value(
    field_info: FormFieldInfo,
    provided: dict[str, Any],
    safe_memory: dict[str, str],
) -> Optional[tuple[Any, str, str]]:
    """Rank-match a form question to explicitly supplied user values first (exact spelling preserved!),
    then unambiguous safe memory facts. NEVER invents answers or ratings!"""
    lbl_low = _norm_key(field_info.label)
    row_low = _norm_key(field_info.row_label)
    grp_low = _norm_key(field_info.parent_question or field_info.group_label)
    lbl_toks = set(lbl_low.split())
    row_toks = set(row_low.split())
    grp_toks = set(grp_low.split())

    best_score = 0
    best_val: Any = None
    best_kind = "label"

    for k, v in (provided or {}).items():
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        kl = _norm_key(str(k))
        if not kl:
            continue
        ktoks = set(kl.split())

        # Wildcard rating key ONLY when explicitly provided (e.g., "all ratings": "4")
        if field_info.is_rating and kl in ("all ratings", "all rating", "all scales", "rate all", "rating all"):
            if 40 > best_score:
                best_score, best_val, best_kind = 40, v, "wildcard_rating"
            continue

        # Prevent "email address" matching plain "address" or vice-versa
        if ("email" in ktoks) != ("email" in lbl_toks) and lbl_low and ("email" in ktoks or "email" in lbl_toks):
            if field_info.field_type != "email" and "email" in ktoks:
                continue

        # Prevent a generic key from colliding across distinct grid rows
        if field_info.row_label and row_low:
            if kl == lbl_low:
                score, kind = 110, "label"
            elif kl == row_low:
                score, kind = 104, "row"
            elif row_toks and row_toks.issubset(ktoks):
                score, kind = 90 + len(row_toks) * 4, "row"
            elif ktoks and row_toks and ktoks.issubset(row_toks):
                score, kind = 70 + len(ktoks) * 4, "row"
            elif kl == grp_low and field_info.is_rating:
                score, kind = 45, "group"
            else:
                score, kind = 0, "label"
        else:
            score, kind = 0, "label"
            if kl == lbl_low:
                score, kind = 105, "label"
            elif grp_low and kl == grp_low:
                score, kind = 98, "group"
            elif ktoks and ktoks == lbl_toks:
                score, kind = 96, "label"
            elif lbl_low and kl in lbl_low and len(kl) >= 3:
                score, kind = 65 + len(kl), "label"
            elif ktoks and lbl_toks and ktoks.issubset(lbl_toks):
                score, kind = 58 + len(ktoks) * 5, "label"
            elif lbl_low and lbl_low in kl and len(lbl_low) >= 4:
                score, kind = 35, "label"
            elif field_info.field_type == "email" and kl in ("email", "email id", "mail", "mail id", "gmail"):
                score, kind = 88, "label"
            elif field_info.field_type == "phone" and kl in ("phone", "phone number", "phonenumber", "mobile", "mobile number", "contact"):
                score, kind = 88, "label"

        if score > best_score:
            best_score, best_val, best_kind = score, v, kind

    if best_score > 0:
        return best_val, "user_provided", best_kind

    # NEVER pull sensitive fields or ratings from memory!
    if field_info.sensitive or field_info.is_rating:
        return None

    # Only unambiguous non-sensitive identity keys from ULTRON memory
    if safe_memory.get("name") and (
        any(w in lbl_low for w in ("full name", "your name", "student name", "name of the student", "applicant name", "passenger name", "first name"))
        or lbl_low == "name"
    ):
        if not any(ex in lbl_low for ex in ("company", "college", "school", "father", "mother", "event", "course")):
            return safe_memory["name"], "verified_memory", "label"
    if safe_memory.get("city") and lbl_low in ("city", "current city", "location"):
        return safe_memory["city"], "verified_memory", "label"
    return None


def _same_form_url(cur_url: str, target_url: str) -> bool:
    if not cur_url or not target_url:
        return False
    a = cur_url.split("#")[0].rstrip("/").lower()
    b = target_url.split("#")[0].rstrip("/").lower()
    return a == b


class BrowserFormEngine:
    """Phase 2 Universal Website-Independent Google Forms & Web Form Engine."""

    def __init__(self, engine: Optional[AutonomousBrowserEngine] = None) -> None:
        self.engine: AutonomousBrowserEngine = engine or get_autonomous_browser_engine()
        self.client: AgentBrowserClient = self.engine.client
        # Persist active form session context across turns (edits, multi-section, clear/refill)
        self._active_form_ctx: dict[str, Any] = {}
        self._last_inspect_meta: dict[str, Any] = {}

    def rebuild_field_map(self, task: BrowserTaskState) -> None:
        """Purge stale data-ultron-fid/nav tags and reset sequence counters so the field map is rebuilt cleanly."""
        self.client.eval_js(
            "(() => { document.querySelectorAll('[data-ultron-fid]').forEach(e => e.removeAttribute('data-ultron-fid')); document.querySelectorAll('[data-ultron-nav]').forEach(e => e.removeAttribute('data-ultron-nav')); window.__ultronFidSeq = 0; window.__ultronNavSeq = 0; return true; })()",
            session=task.session_name,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1

    def _scroll_field_into_view_if_needed(self, task: BrowserTaskState, selector: str) -> bool:
        """Smoothly scroll a form question into comfortable view ONLY when it is NOT already visible.
        Guarantees zero unwanted viewport jumping while typing or interacting with visible fields."""
        if not selector:
            return False
        js = f"""(() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return {{ found: false, scrolled: false }};
          const r = el.getBoundingClientRect();
          const vh = window.innerHeight || 720;
          // Already comfortably visible inside viewport -> do NOT scroll!
          if (r.width > 0 && r.height > 0 && r.top >= 70 && r.bottom <= (vh - 90)) {{
            return {{ found: true, scrolled: false, inView: true }};
          }}
          const box = el.closest('[role="listitem"], .Qr7Oae, .geS5n, fieldset') || el;
          const br = box.getBoundingClientRect();
          const target = (br.height > 0 && br.height <= vh * 0.82) ? box : el;
          target.scrollIntoView({{ behavior: 'smooth', block: 'center', inline: 'nearest' }});
          return {{ found: true, scrolled: true, inView: false }};
        }})()"""
        r = self.client.eval_js(js, session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        res = _extract_eval_result(r)
        if isinstance(res, dict) and res.get("scrolled"):
            time.sleep(0.28)
            return True
        return False

    def _sweep_below_the_fold(self, task: BrowserTaskState) -> None:
        """Scroll down long forms smoothly to reveal below-the-fold/lazy questions, then return cleanly."""
        r_dim = self.client.eval_js(
            "(() => ({ sh: (document.scrollingElement||document.documentElement).scrollHeight||0, ih: window.innerHeight||720 }))()",
            session=task.session_name, cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        dim = _extract_eval_result(r_dim)
        if not isinstance(dim, dict):
            return
        sh = int(dim.get("sh") or 0)
        ih = int(dim.get("ih") or 720)
        if sh <= ih + 140:
            return
        # Bounded fast sweep (max 3 down steps) using Phase 1 verified scroll
        for _ in range(3):
            if self.engine.is_cancelled():
                return
            sc = self.engine.interactions.scroll_verified(
                direction="down",
                px=max(500, int(ih * 0.85)),
                selector="__WINDOW__",
                session=task.session_name,
                cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += sc.cli_commands
            if not sc.verified or sc.extra.get("at_boundary"):
                break
        # Return smoothly to top so top-to-bottom filling stays visible
        sc_top = self.engine.interactions.scroll_verified(
            direction="up",
            px=50000,
            selector="__WINDOW__",
            session=task.session_name,
            cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += sc_top.cli_commands

    def inspect_form(
        self,
        task: BrowserTaskState,
        obs: Optional[PageObservation] = None,
        *,
        sweep_below_fold: bool = False,
    ) -> list[FormFieldInfo]:
        """Inspect all form questions (short answers, paragraphs, radios, checkboxes, dropdowns,
        linear scales, ratings, MC grids, checkbox grids) with parent-container required detection."""
        if sweep_below_fold:
            self._sweep_below_the_fold(task)

        r_js = self.client.eval_js(_FORM_QUESTIONS_INSPECT_JS, session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        payload = _extract_eval_result(r_js)
        raw_qs = payload.get("questions") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])

        fields: list[FormFieldInfo] = []
        for q in raw_qs or []:
            if not isinstance(q, dict):
                continue
            lbl = str(q.get("label") or "").strip()
            kind = str(q.get("kind") or "short_text").strip().lower()
            opt_items = [o for o in (q.get("options") or []) if isinstance(o, dict)]
            opt_labels = [str(o.get("label") or o.get("value") or "") for o in opt_items if (o.get("label") or o.get("value"))]
            is_sens = bool(q.get("sensitive", False)) or kind == "password" or bool(_SENSITIVE_FIELD_RE.search(lbl))
            fields.append(
                FormFieldInfo(
                    label=lbl or kind,
                    field_type=kind,
                    required=bool(q.get("required", False)),
                    disabled=bool(q.get("disabled", False)),
                    ref="",
                    css_fallback=str(q.get("selector") or ""),
                    group_label=str(q.get("parent_question") or ""),
                    current_value=str(q.get("current_value") or ""),
                    has_value=bool(q.get("is_answered", False)),
                    checked=bool(q.get("is_answered", False)) if kind in ("checkbox", "checkbox_group", "radio", "linear_scale") else False,
                    options=opt_labels,
                    option_items=opt_items,
                    sensitive=is_sens,
                    is_rating=bool(q.get("is_rating", False)),
                    scale_labels=[str(s) for s in (q.get("scale_labels") or []) if s],
                    parent_question=str(q.get("parent_question") or ""),
                    row_label=str(q.get("row_label") or ""),
                    checked_values=[str(x) for x in (q.get("checked_values") or []) if x],
                    is_record_email_checkbox=bool(q.get("is_record_email_checkbox", False)),
                )
            )

        answered_labels = [f.label for f in fields if f.has_value]
        self._last_inspect_meta = {
            "url": str(payload.get("url") or "") if isinstance(payload, dict) else "",
            "title": str(payload.get("title") or "") if isinstance(payload, dict) else "",
            "page_epoch": str(payload.get("page_epoch") or "") if isinstance(payload, dict) else "",
            "answered_count": len(answered_labels),
            "answered_labels": answered_labels,
        }

        log_browser_event(
            "form_inspected",
            task_id=task.task_id,
            question_count=len(fields),
            required_count=sum(1 for f in fields if f.required),
            rating_count=sum(1 for f in fields if f.is_rating),
        )
        return fields

    def _inspect_nav_buttons(self, task: BrowserTaskState) -> dict[str, Any]:
        r = self.client.eval_js(_FORM_NAV_BUTTONS_JS, session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        val = _extract_eval_result(r)
        return val if isinstance(val, dict) else {"next": None, "back": None, "submit": None, "clear": None}

    def _verify_option_checked(self, task: BrowserTaskState, selector: str, want_checked: bool = True) -> bool:
        js = f"""(() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return null;
          return !!(el.checked || el.getAttribute('aria-checked') === 'true' || (el.classList && el.classList.contains('N2RpBe')));
        }})()"""
        r = self.client.eval_js(js, session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        got = _extract_eval_result(r)
        return (got is True) if want_checked else (got is False)

    def _set_checkbox_verified(self, task: BrowserTaskState, opt_sel: str, want_checked: bool = True) -> bool:
        """Scroll into view ONLY if needed, toggle native or Google Forms Material [role="checkbox"] / [role="radio"]
        with multi-strategy recovery (visible click -> DOM click -> wrapping <label> click -> Space key),
        and NEVER return True unless live DOM state actually verifies want_checked."""
        self._scroll_field_into_view_if_needed(task, opt_sel)
        if self._verify_option_checked(task, opt_sel, want_checked=want_checked):
            return True

        # Strategy 1: Visible Phase 1 mouse click
        m_res = self.engine.interactions.mouse_action(
            action="click", target=opt_sel, session=task.session_name, cancel_event=self.engine._cancel_event
        )
        task.cli_commands += m_res.cli_commands
        time.sleep(0.12)
        if self._verify_option_checked(task, opt_sel, want_checked=want_checked):
            return True

        # Strategy 2: Direct DOM click on checkbox element
        self.client.eval_js(
            f"(() => {{ const el = document.querySelector({json.dumps(opt_sel)}); if (el) {{ el.scrollIntoView({{block:'center'}}); el.click(); }} }})()",
            session=task.session_name, cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        time.sleep(0.15)
        if self._verify_option_checked(task, opt_sel, want_checked=want_checked):
            return True

        # Strategy 3: Wrapping <label> click (Google Forms Material toggle container)
        self.client.eval_js(
            f"(() => {{ const el = document.querySelector({json.dumps(opt_sel)}); const lbl = el ? el.closest('label') : null; if (lbl) {{ lbl.scrollIntoView({{block:'center'}}); lbl.click(); }} }})()",
            session=task.session_name, cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        time.sleep(0.15)
        if self._verify_option_checked(task, opt_sel, want_checked=want_checked):
            return True

        # Strategy 4: WAI-ARIA standard focus + Space key press
        self.client.eval_js(
            f"(() => {{ const el = document.querySelector({json.dumps(opt_sel)}); if (el) {{ el.scrollIntoView({{block:'center'}}); el.focus(); }} }})()",
            session=task.session_name, cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        self.client.press("Space", session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        time.sleep(0.15)
        return self._verify_option_checked(task, opt_sel, want_checked=want_checked)

    def _read_exact_text_value(self, task: BrowserTaskState, selector: str) -> Optional[str]:
        js = f"""(() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return null;
          const tag = el.tagName.toLowerCase();
          return (tag === 'input' || tag === 'textarea') ? String(el.value || '') : String(el.innerText || '');
        }})()"""
        r = self.client.eval_js(js, session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        got = _extract_eval_result(r)
        return None if got is None else str(got)

    def _find_best_option(self, fi: FormFieldInfo, raw_val: Any) -> Optional[dict[str, Any]]:
        want_s = str(raw_val).strip()
        want_low = want_s.lower()
        want_norm = _norm_key(want_s)
        # 1. Exact label/value match first (critical for ratings '1'..'5' so '4' never matches '14'!)
        for opt in fi.option_items:
            ol = str(opt.get("label") or "").strip().lower()
            ov = str(opt.get("value") or "").strip().lower()
            if want_low == ol or (ov and want_low == ov):
                return opt
        # 2. Normalized exact match
        for opt in fi.option_items:
            if want_norm and want_norm == _norm_key(str(opt.get("label") or "")):
                return opt
        # 3. Substring match ONLY for non-numeric choices
        if not want_low.isdigit():
            for opt in fi.option_items:
                ol = str(opt.get("label") or "").strip().lower()
                if ol and (want_low in ol or ol in want_low):
                    return opt
        return None

    def _fill_single_question(
        self,
        task: BrowserTaskState,
        fi: FormFieldInfo,
        raw_val: Any,
    ) -> tuple[bool, Any, str]:
        """Fill ONE question of ANY supported type, preserve exact spelling, and strictly verify post-entry state."""
        sel = fi.css_fallback or fi.ref
        if not sel:
            return False, None, f"No interactive selector for '{fi.label}'."

        # Radio / Linear Scale / Multiple-Choice Grid Row
        if fi.field_type in ("radio", "linear_scale", "mc_grid_row"):
            opt = self._find_best_option(fi, raw_val)
            if not opt or not opt.get("selector"):
                return False, None, f"Option '{raw_val}' not found among {fi.options[:10]}."
            opt_sel = str(opt["selector"])
            # Skip clicking if this exact option is ALREADY verified selected!
            if opt.get("checked") is True and self._verify_option_checked(task, opt_sel, want_checked=True):
                return True, str(opt.get("label") or raw_val), ""
            if self._set_checkbox_verified(task, opt_sel, want_checked=True):
                return True, str(opt.get("label") or raw_val), ""
            return False, None, f"Radio/rating option '{opt.get('label')}' did not stay checked after click."

        # Single Checkbox / Checkbox Group / Checkbox Grid Row
        if fi.field_type in ("checkbox", "checkbox_group", "checkbox_grid_row"):
            if fi.field_type == "checkbox" and len(fi.option_items) == 1:
                opt = fi.option_items[0]
                opt_sel = str(opt.get("selector") or sel)
                want = str(raw_val).strip().lower() not in ("false", "0", "no", "off", "uncheck")
                if bool(opt.get("checked")) == want and self._verify_option_checked(task, opt_sel, want_checked=want):
                    return True, (opt.get("label") if want else "unchecked"), ""
                if self._set_checkbox_verified(task, opt_sel, want_checked=want):
                    return True, (opt.get("label") if want else "unchecked"), ""
                return False, None, f"Checkbox '{fi.label}' did not reach state={want}."

            # Multi-option checkbox group or checkbox grid row:
            # ALWAYS uncheck unwanted options FIRST, THEN check requested options SECOND
            # (prevents hitting max-selection limits like 'Select at most 2' during edits/refills!)
            if isinstance(raw_val, (list, tuple, set)):
                choices = [str(x).strip() for x in raw_val if str(x).strip()]
            else:
                choices = [c.strip() for c in re.split(r"[,;/|]+", str(raw_val)) if c.strip()]

            planned: list[tuple[str, str, bool, bool]] = []
            for opt in fi.option_items:
                ol = str(opt.get("label") or "").strip()
                ol_low = ol.lower()
                opt_sel = str(opt.get("selector") or "")
                if not opt_sel:
                    continue
                should_check = any(
                    ch.lower() == ol_low or (not ch.isdigit() and (ch.lower() in ol_low or ol_low in ch.lower()))
                    for ch in choices
                )
                planned.append((ol, opt_sel, should_check, bool(opt.get("checked"))))

            # Pass 1: uncheck any currently-checked unwanted options first
            for ol, opt_sel, should_check, cur_chk in planned:
                if (not should_check) and cur_chk:
                    if not self._set_checkbox_verified(task, opt_sel, want_checked=False):
                        return False, None, f"Checkbox option '{ol}' failed verification while unchecking."

            # Pass 2: check requested options and verify each live
            selected_verified: list[str] = []
            for ol, opt_sel, should_check, _cur_chk in planned:
                if should_check:
                    if not self._set_checkbox_verified(task, opt_sel, want_checked=True):
                        return False, None, f"Checkbox option '{ol}' failed verification while checking."
                    selected_verified.append(ol)
            if not selected_verified and choices:
                return False, None, f"None of {choices} matched options {fi.options[:10]}."
            return True, ", ".join(selected_verified), ""

        # Native <select> Dropdown
        if fi.field_type == "select":
            val_s = str(raw_val).strip()
            self._scroll_field_into_view_if_needed(task, sel)
            res = self.client.select(sel, val_s, by="label", session=task.session_name, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not res.ok:
                res = self.client.select(sel, val_s, by="value", session=task.session_name, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
            if not res.ok:
                return False, None, f"Dropdown selection failed for '{val_s}': {res.error}"
            time.sleep(0.3)
            # Verify readback
            r_chk = self.client.eval_js(
                f"(() => {{ const s=document.querySelector({json.dumps(sel)}); return s && s.options[s.selectedIndex] ? s.options[s.selectedIndex].textContent.trim() : ''; }})()",
                session=task.session_name, cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            got = str(_extract_eval_result(r_chk) or "")
            ok_sel = bool(got) and (val_s.lower() in got.lower() or got.lower() in val_s.lower())
            return (ok_sel, got or val_s, "" if ok_sel else f"Dropdown readback mismatch (got '{got}').")

        # Custom ARIA Dropdown (Google Forms [role="listbox"] / [role="combobox"])
        if fi.field_type == "aria_dropdown":
            val_s = str(raw_val).strip()
            self._scroll_field_into_view_if_needed(task, sel)
            m_open = self.engine.interactions.mouse_action(
                action="click", target=sel, session=task.session_name, cancel_event=self.engine._cancel_event
            )
            task.cli_commands += m_open.cli_commands
            time.sleep(0.35)
            # Click matching visible [role="option"] preferring open popup menu (.OA0qNb / last matching visible item)
            r_pick = self.client.eval_js(
                f"""(() => {{
                  const want = {json.dumps(val_s.lower())};
                  const vis = el => {{
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
                  }};
                  const popupOpts = Array.from(document.querySelectorAll('.OA0qNb [role="option"], [role="listbox"] [role="option"], [role="option"], [role="menuitem"]')).filter(el => {{
                    if (!vis(el)) return false;
                    const t = (el.innerText || el.getAttribute('data-value') || '').trim().toLowerCase();
                    return t && t !== 'choose' && t !== 'select';
                  }});
                  let hit = popupOpts.find(o => (o.innerText || o.getAttribute('data-value') || '').trim().toLowerCase() === want);
                  if (!hit) hit = popupOpts.find(o => (o.innerText || o.getAttribute('data-value') || '').trim().toLowerCase().includes(want));
                  if (hit) {{ hit.scrollIntoView({{block:'nearest'}}); hit.click(); return (hit.innerText || hit.getAttribute('data-value') || '').trim(); }}
                  return '';
                }})()""",
                session=task.session_name, cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            picked_txt = str(_extract_eval_result(r_pick) or "")
            time.sleep(0.3)
            if not picked_txt:
                return False, None, f"ARIA dropdown option '{val_s}' not found."
            # Post-selection DOM readback verification (NEVER treat click alone as proof!)
            r_ver_dd = self.client.eval_js(
                f"""(() => {{
                  const box = document.querySelector({json.dumps(sel)});
                  if (!box) return '';
                  const picked = box.querySelector('[role="option"][aria-selected="true"]');
                  if (picked && (picked.innerText || picked.getAttribute('data-value'))) {{
                    return (picked.innerText || picked.getAttribute('data-value') || '').trim();
                  }}
                  return (box.innerText || '').trim();
                }})()""",
                session=task.session_name, cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            live_dd = str(_extract_eval_result(r_ver_dd) or "")
            if live_dd and (val_s.lower() in live_dd.lower() or picked_txt.lower() in live_dd.lower()):
                return True, picked_txt, ""
            return False, None, f"ARIA dropdown readback mismatch after clicking '{picked_txt}' (live='{live_dd[:80]}')."

        # File Upload
        if fi.field_type == "file":
            fpath = str(raw_val).strip()
            if not os.path.isfile(fpath):
                return False, None, f"Upload file not found: {fpath}"
            res = self.client.upload(sel, [fpath], session=task.session_name, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            return (res.ok, Path(fpath).name, res.error)

        # Text / Email / Phone / Number / Date / Paragraph — PRESERVE EXACT SPELLING!
        # Scroll cleanly ONCE before typing (ONLY if not already visible), so page stays rock-steady while typing!
        val_exact = _normalize_date_value(str(raw_val)) if fi.field_type == "date" else str(raw_val)
        self._scroll_field_into_view_if_needed(task, sel)
        res = self.client.fill(sel, val_exact, session=task.session_name, cancel_event=self.engine._cancel_event)
        task.cli_commands += 1
        got = self._read_exact_text_value(task, sel)
        if res.ok and got == val_exact:
            return True, got, ""

        # Recovery via Phase 1 keyboard clear + inserttext (guarantees exact Unicode & spelling!)
        k_res = self.engine.interactions.keyboard_action(
            action="fill", target=sel, text=val_exact, session=task.session_name, cancel_event=self.engine._cancel_event
        )
        task.cli_commands += k_res.cli_commands
        got2 = self._read_exact_text_value(task, sel)
        if got2 == val_exact:
            return True, got2, ""
        return False, got2, f"Exact spelling readback mismatch (expected '{val_exact}', got '{got2}')."

    def edit_field(
        self,
        *,
        field_name: str,
        new_value: Any,
        url: str = "",
        headed: bool = True,
    ) -> dict[str, Any]:
        """Edit ONE existing answer directly on the live form page WITHOUT reloading or overwriting other fields."""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        task = self.engine._active_task
        if task is None or task.cancelled or task.workflow != "form":
            task = self.engine.start_task(
                f"Edit form field '{field_name}'",
                workflow="form",
                website=url or "active_page",
                session_name=sess,
            )
        if url:
            r_cur = self.client.get_url(session=task.session_name, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not _same_form_url(str(r_cur.data.get("url") or ""), url):
                self.client.open(url, session=task.session_name, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1

        fields = self.inspect_form(task, sweep_below_fold=False)
        target_fi: Optional[FormFieldInfo] = None
        for fi in fields:
            m = _match_user_value(fi, {field_name: new_value}, {})
            if m is not None:
                target_fi = fi
                break
        if target_fi is None:
            return {
                "ok": False,
                "verification_status": BrowserTaskStatus.FAILED.value,
                "error": f"Could not find form field matching '{field_name}'. Visible fields: {[f.label for f in fields[:12]]}",
            }

        ok_f, verified_val, err_f = self._fill_single_question(task, target_fi, new_value)
        if not ok_f:
            return {
                "ok": False,
                "verification_status": BrowserTaskStatus.FAILED.value,
                "error": f"Failed to update '{target_fi.label}': {err_f}",
            }

        # Sync accumulated form context so final review summary reflects the exact edited spelling!
        all_ans = self._active_form_ctx.setdefault("all_section_answers", {})
        all_ans[target_fi.label] = verified_val
        prov = self._active_form_ctx.setdefault("provided", {})
        prov[target_fi.label] = new_value
        task.note_step(f"Edited '{target_fi.label}' -> '{verified_val}'")
        return {
            "ok": True,
            "task_id": task.task_id,
            "verification_status": BrowserTaskStatus.COMPLETED_AND_VERIFIED.value,
            "edited_field": target_fi.label,
            "verified_value": verified_val,
            "message": f"Updated '{target_fi.label}' to exact value '{verified_val}' and verified readback.",
        }

    def clear_form(
        self,
        *,
        refill_values: Optional[dict[str, Any]] = None,
        url: str = "",
        headed: bool = True,
        require_submit_authorization: bool = True,
    ) -> dict[str, Any]:
        """Clear all current answers (via Google Forms 'Clear form' button or deterministic DOM reset),
        verify cleared state, and optionally refill fresh answers."""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        task = self.engine.start_task(
            "Clear form" + (" and refill" if refill_values else ""),
            workflow="form",
            website=url or "active_page",
            session_name=sess,
        )
        if url:
            r_cur = self.client.get_url(session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            if not _same_form_url(str(r_cur.data.get("url") or ""), url):
                self.client.open(url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1

        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.0, cancel_event=self.engine._cancel_event)
        # Stamp/capture current page epoch before clicking Clear so we detect Google Forms' post-clear reload cleanly!
        r_ep0 = self.client.eval_js(
            "(() => { if (!window.__ultronFormEpoch) window.__ultronFormEpoch = 'ep_pre_' + Date.now(); return window.__ultronFormEpoch; })()",
            session=sess, cancel_event=self.engine._cancel_event,
        )
        task.cli_commands += 1
        before_epoch = str(_extract_eval_result(r_ep0) or "")

        nav = self._inspect_nav_buttons(task)
        used_clear_btn = False
        dialog_confirmed = False
        if nav.get("clear") and nav["clear"].get("selector"):
            clear_sel = str(nav["clear"]["selector"])
            self.client.scroll_into_view(clear_sel, session=sess, cancel_event=self.engine._cancel_event)
            task.cli_commands += 1
            c_res = self.engine.interactions.mouse_action(
                action="click", target=clear_sel, session=sess, cancel_event=self.engine._cancel_event
            )
            task.cli_commands += c_res.cli_commands
            if not c_res.verified:
                self.client.eval_js(
                    f"(() => {{ const b = document.querySelector({json.dumps(clear_sel)}); if (b) b.click(); }})()",
                    session=sess, cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1

            # Poll up to 2.5s for a VISIBLE confirmation dialog (Google Forms' 'Clear form?' modal)
            dlg_btn_sel = ""
            for _ in range(10):
                time.sleep(0.25)
                r_dlg = self.client.eval_js(
                    r"""(() => {
                      const isVis = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const st = getComputedStyle(el);
                        return r.width > 10 && r.height > 10 && st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0.05;
                      };
                      const dlgs = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"]')).filter(isVis);
                      for (const dlg of dlgs) {
                        const btns = Array.from(dlg.querySelectorAll('button, [role="button"]')).filter(isVis);
                        const hit = btns.find(x => {
                          const t = (x.innerText || x.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().toLowerCase();
                          return t && !/cancel|close|back|no/.test(t) && /^(clear\s+form|clear\s+all|reset(?:\s+form)?|confirm|yes|ok)$/.test(t);
                        });
                        if (hit) {
                          hit.setAttribute('data-ultron-clear-confirm', '1');
                          return '[data-ultron-clear-confirm="1"]';
                        }
                      }
                      return '';
                    })()""",
                    session=sess, cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                dlg_btn_sel = str(_extract_eval_result(r_dlg) or "")
                if dlg_btn_sel:
                    break

            if dlg_btn_sel:
                d_res = self.engine.interactions.mouse_action(
                    action="click", target=dlg_btn_sel, session=sess, cancel_event=self.engine._cancel_event
                )
                task.cli_commands += d_res.cli_commands
                time.sleep(0.25)
                # If visible dialog is still open, issue direct DOM click on the tagged confirm button
                r_still_open = self.client.eval_js(
                    f"(() => {{ const b = document.querySelector({json.dumps(dlg_btn_sel)}); if (!b) return false; const r = b.getBoundingClientRect(); if (r.width > 0 && r.height > 0 && getComputedStyle(b).visibility !== 'hidden') {{ b.click(); return true; }} return false; }})()",
                    session=sess, cancel_event=self.engine._cancel_event,
                )
                task.cli_commands += 1
                dialog_confirmed = True
                used_clear_btn = True
                # Wait up to 4.5s for Google Forms' post-clear reload OR in-place DOM reset to finish!
                for _ in range(12):
                    time.sleep(0.35)
                    r_wait = self.client.eval_js(
                        f"""(() => {{
                          const rs = document.readyState;
                          const ep = window.__ultronFormEpoch || '';
                          const dlgOpen = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"]')).some(d => {{
                            const r = d.getBoundingClientRect();
                            const st = getComputedStyle(d);
                            return r.width > 10 && r.height > 10 && st.display !== 'none' && st.visibility !== 'hidden';
                          }});
                          const anyChk = Array.from(document.querySelectorAll('[role="radio"], [role="checkbox"], input[type="radio"], input[type="checkbox"]')).some(el => !!(el.checked || el.getAttribute('aria-checked') === 'true' || (el.classList && el.classList.contains('N2RpBe'))));
                          const anyTxt = Array.from(document.querySelectorAll('input, textarea')).some(el => {{
                            const t = (el.type || '').toLowerCase();
                            if (['hidden','submit','button','reset','radio','checkbox'].includes(t)) return false;
                            const r = el.getBoundingClientRect();
                            return r.width > 0 && r.height > 0 && String(el.value || '').trim().length > 0;
                          }});
                          return {{ ready: rs === 'complete', reloaded: ep !== {json.dumps(before_epoch)}, dlgOpen, anyFilled: anyChk || anyTxt }};
                        }})()""",
                        session=sess, cancel_event=self.engine._cancel_event,
                    )
                    task.cli_commands += 1
                    st_w = _extract_eval_result(r_wait)
                    if isinstance(st_w, dict) and st_w.get("ready") and (not st_w.get("dlgOpen")):
                        if st_w.get("reloaded") and (not st_w.get("anyFilled")):
                            break
                        if not st_w.get("anyFilled"):
                            # Brief settle check in case Google Forms initiates navigation right after closing modal
                            time.sleep(0.45)
                            break
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)
            elif c_res.verified:
                used_clear_btn = True
                time.sleep(0.4)
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=3.5, cancel_event=self.engine._cancel_event)

        # Rebuild field map freshly before verifying cleared state (never rely on pre-clear selectors!)
        self.rebuild_field_map(task)
        fields_post = self.inspect_form(task, sweep_below_fold=False)
        still_filled = [f for f in fields_post if f.has_value and not f.disabled]

        # Honest fallback for sites without a working Clear button:
        # Reset ONLY native HTML controls + real clicks on custom checkboxes / 'Clear selection' buttons.
        # NEVER fake-mutate aria-checked='false' on Material radios/checkboxes (that hides real visual state!).
        if still_filled:
            self.client.eval_js(
                r"""(() => {
                  for (const el of document.querySelectorAll('input, textarea, select')) {
                    const t = (el.type || '').toLowerCase();
                    if (['hidden','submit','button','reset'].includes(t)) continue;
                    if (t === 'checkbox' || t === 'radio') { el.checked = false; el.dispatchEvent(new Event('change', {bubbles:true})); }
                    else if (el.tagName === 'SELECT') { el.selectedIndex = 0; el.dispatchEvent(new Event('change', {bubbles:true})); }
                    else { el.value = ''; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }
                  }
                  // Click any visible Google Forms 'Clear selection' buttons for optional radio groups
                  for (const b of document.querySelectorAll('button, [role="button"]')) {
                    const t = (b.innerText || b.getAttribute('aria-label') || '').trim().toLowerCase();
                    const r = b.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0 && t === 'clear selection') b.click();
                  }
                  return true;
                })()""",
                session=sess, cancel_event=self.engine._cancel_event,
            )
            task.cli_commands += 1
            # Real uncheck clicks for any remaining custom [role="checkbox"] items
            for f_rem in still_filled:
                if f_rem.field_type in ("checkbox", "checkbox_group", "checkbox_grid_row"):
                    for opt in f_rem.option_items:
                        if opt.get("checked") and opt.get("selector"):
                            self._set_checkbox_verified(task, str(opt["selector"]), want_checked=False)
            time.sleep(0.25)
            self.rebuild_field_map(task)
            fields_post = self.inspect_form(task, sweep_below_fold=False)
            still_filled = [f for f in fields_post if f.has_value and not f.disabled]

        # Completely purge ALL cached form context and stale engine callbacks after Clear Form!
        self._active_form_ctx = {}
        with self.engine._lock:
            self.engine._pending_resume_callback = None
            self.engine._pending_auth_callback = None
            task.pending_authorization = None
            task.pending_user_input = None

        cleared_ok = len(still_filled) == 0
        task.extracted_data["cleared_via_button"] = used_clear_btn
        task.extracted_data["clear_dialog_confirmed"] = dialog_confirmed
        task.extracted_data["remaining_filled_after_clear"] = len(still_filled)
        task.extracted_data["remaining_filled_labels"] = [f.label for f in still_filled]
        task.extracted_data["field_map_rebuilt"] = True
        task.note_step(f"Cleared form (dialog_confirmed={dialog_confirmed}, remaining filled={len(still_filled)})")

        if refill_values:
            return self.fill_form(
                url="",
                field_values=refill_values,
                user_request="Refill cleared form",
                headed=headed,
                require_submit_authorization=require_submit_authorization,
                overwrite_existing=True,
                task=task,
            )

        status = BrowserTaskStatus.COMPLETED_AND_VERIFIED if cleared_ok else BrowserTaskStatus.PARTIALLY_COMPLETED
        out = self.engine.finish_task(task, status, error="" if cleared_ok else f"{len(still_filled)} field(s) remained populated.")
        out["message"] = "Cleared all form fields and verified the form is empty." if cleared_ok else f"Cleared form, but {len(still_filled)} field(s) could not be cleared."
        return out

    def go_back_section(self, *, headed: bool = True) -> dict[str, Any]:
        """Navigate cleanly to the previous section on a multi-section Google Form."""
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH
        task = self.engine._active_task or self.engine.start_task("Go back to previous form section", workflow="form", session_name=sess)
        before_qs = [f.label for f in self.inspect_form(task, sweep_below_fold=False)]
        nav = self._inspect_nav_buttons(task)
        if not nav.get("back") or not nav["back"].get("selector"):
            return {"ok": False, "verification_status": BrowserTaskStatus.FAILED.value, "error": "No Back button is visible on this form section."}
        b_res = self.engine.interactions.mouse_action(
            action="click", target=str(nav["back"]["selector"]), session=sess, cancel_event=self.engine._cancel_event
        )
        task.cli_commands += b_res.cli_commands
        self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.0, cancel_event=self.engine._cancel_event)
        after_fields = self.inspect_form(task, sweep_below_fold=False)
        after_qs = [f.label for f in after_fields]
        changed = (after_qs != before_qs)
        if changed:
            cur_idx = int(self._active_form_ctx.get("section_index") or 2)
            self._active_form_ctx["section_index"] = max(1, cur_idx - 1)
            task.note_step(f"Navigated back to section {self._active_form_ctx['section_index']}")
        return {
            "ok": changed,
            "verification_status": BrowserTaskStatus.COMPLETED_AND_VERIFIED.value if changed else BrowserTaskStatus.FAILED.value,
            "section_index": self._active_form_ctx.get("section_index", 1),
            "visible_questions": after_qs,
            "message": f"Returned to previous section ({len(after_qs)} question(s))." if changed else "Clicked Back, but section questions did not change.",
        }

    def fill_form(
        self,
        *,
        url: str = "",
        field_values: Optional[dict[str, Any]] = None,
        user_request: str = "Fill web form",
        headed: bool = True,
        require_submit_authorization: bool = True,
        overwrite_existing: bool = False,
        new_values_only: Optional[dict[str, Any]] = None,
        section_index: int = 1,
        all_section_answers: Optional[dict[str, Any]] = None,
        skipped_optional_ratings: Optional[set[str]] = None,
        preserve_checkpoint_values: bool = False,
        task: Optional[BrowserTaskState] = None,
    ) -> dict[str, Any]:
        """Inspect all sections & below-the-fold questions, never skip ratings, fill & verify without
        overwriting completed answers, advance Next automatically, pause for review before Submit,
        and strictly verify actual confirmation vs. validation errors."""
        provided = dict(field_values or {})
        current_turn_values = dict(new_values_only if new_values_only is not None else provided)
        accumulated = dict(all_section_answers or {})
        skipped_ratings = set(skipped_optional_ratings or set())
        sess = AgentBrowserClient.SESSION_INTERACTIVE if headed else AgentBrowserClient.SESSION_RESEARCH

        if task is None:
            task = self.engine.start_task(
                user_request,
                workflow="form",
                website=url or "active_page",
                session_name=sess,
                remaining_steps=["Inspect form questions", "Fill & verify answers", "Validate required & rating fields", "Review & authorize submit"],
            )

        # Open target URL ONLY when not already on that exact form URL (prevents wiping existing answers!)
        target_open_url = ""
        if url:
            eff_url = url.strip()
            m_sq = re.search(r"(?:google\.[^/]+/search|duckduckgo\.com|bing\.com/search)[^#]*[?&]q=([^&]+)", eff_url, re.IGNORECASE)
            if m_sq:
                from urllib.parse import unquote_plus
                from core.browser_workflows import discover_urls_for_query
                q_text = unquote_plus(m_sq.group(1))
                found = discover_urls_for_query(q_text, max_results=3)
                if found:
                    eff_url = found[0]["url"]
                    task.note_step(f"Resolved search '{q_text}' -> {eff_url}")
            target_open_url = eff_url
            already_there = False
            if self.client._sessions.get(sess) and self.client._sessions[sess].active:
                r_cur = self.client.get_url(session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_cur.ok and _same_form_url(str(r_cur.data.get("url") or ""), eff_url):
                    already_there = True
            if not already_there:
                # Reset stale context from any previously opened form before loading a brand-new form URL
                if not _same_form_url(str(self._active_form_ctx.get("url") or ""), eff_url):
                    self._active_form_ctx = {}
                r_open = self.client.open(eff_url, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_open.cancelled:
                    return self.engine.stop_current_task("Cancelled during form open")
                if not r_open.ok:
                    return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Could not open form URL '{url}': {r_open.error}")
                task.note_step(f"Opened {eff_url}")

        # Dismiss safe informational cookie/notice banners without touching login/CAPTCHA gates
        self.engine.interactions.dismiss_safe_modals(session=sess, cancel_event=self.engine._cancel_event)

        obs = self.engine.observe_page(task, allow_registration_inline_fields=True)
        if not obs.ok:
            return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=obs.error)

        # Reusable LoginCheckpointManager integration!
        if obs.gate_type in ("captcha", "login", "otp", "payment"):
            if obs.gate_type == "payment":
                return self.engine.request_user_input(task, "payment", obs.gate_reason)
            return self.engine.login_checkpoints.save_and_pause(
                task,
                stage=f"form_section_{section_index}",
                target_url=target_open_url or obs.url,
                obs=obs,
                state_payload={
                    "provided": provided,
                    "section_index": section_index,
                    "all_section_answers": accumulated,
                },
                resume_cb=lambda cp, extra: self.fill_form(
                    url="",
                    field_values={**provided, **(extra or {})},
                    new_values_only=extra or provided,
                    user_request=user_request,
                    headed=headed,
                    require_submit_authorization=require_submit_authorization,
                    section_index=int(cp.state_payload.get("section_index") or section_index),
                    all_section_answers=dict(cp.state_payload.get("all_section_answers") or accumulated),
                    skipped_optional_ratings=skipped_ratings,
                    preserve_checkpoint_values=True,
                    task=task,
                ),
            )

        # Jump from search results page straight to top organic site if needed
        if re.search(r"(google\.[^/]+/search|duckduckgo\.com|bing\.com/search)", obs.url or "", re.IGNORECASE):
            from core.browser_workflows import _EXTRACT_SEARCH_LINKS_JS, _extract_js_list
            links = _extract_js_list(self.client, _EXTRACT_SEARCH_LINKS_JS, task=task, engine=self.engine)
            if links and isinstance(links[0], dict) and links[0].get("url"):
                target_site = str(links[0]["url"])
                r_nav = self.client.open(target_site, session=sess, headed=headed, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                if r_nav.ok:
                    task.note_step(f"Navigated from search to {links[0].get('title') or target_site}")
                    obs = self.engine.observe_page(task, allow_registration_inline_fields=True)
                    if obs.gate_type in ("captcha", "login", "otp"):
                        return self.engine.login_checkpoints.save_and_pause(
                            task,
                            stage=f"form_section_{section_index}",
                            target_url=target_site,
                            obs=obs,
                            state_payload={"provided": provided, "section_index": section_index},
                            resume_cb=lambda cp, extra: self.fill_form(
                                url="", field_values={**provided, **(extra or {})}, new_values_only=extra or provided,
                                user_request=user_request, headed=headed,
                                require_submit_authorization=require_submit_authorization,
                                section_index=section_index, all_section_answers=accumulated,
                                preserve_checkpoint_values=True, task=task,
                            ),
                        )

        # Multi-section loop (bounded max 8 sections so it can never loop infinitely!)
        safe_memory = load_verified_safe_memory_facts()
        filled_summary: list[dict[str, Any]] = []
        skipped_sensitive: list[str] = []
        fill_errors: list[str] = []
        cur_section = max(1, int(section_index))

        for _sec_hop in range(8):
            if self.engine.is_cancelled():
                return self.engine.stop_current_task("ULTRON STOP")

            # Inspect section WITHOUT jarring top-to-bottom-to-top scroll bounce!
            # Only perform a one-time below-the-fold sweep if the page looks lazily mounted (<=2 fields found).
            fields = self.inspect_form(task, obs, sweep_below_fold=False)
            cur_ep_pre = str(self._last_inspect_meta.get("page_epoch") or "")
            swept_keys = set(self._active_form_ctx.get("swept_sections") or [])
            sec_sweep_key = f"{cur_ep_pre}:{cur_section}"
            if len(fields) <= 2 and sec_sweep_key not in swept_keys:
                fields = self.inspect_form(task, obs, sweep_below_fold=True)
                swept_keys.add(sec_sweep_key)
            if not fields:
                return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error="No visible form fields detected on this page.")

            # Detect external page refresh or manual Clear Form on entry (_sec_hop == 0)!
            if _sec_hop == 0:
                prev_url = str(self._active_form_ctx.get("url") or "")
                prev_epoch = str(self._active_form_ctx.get("page_epoch") or "")
                prev_ans_cnt = int(self._active_form_ctx.get("live_answered_count") or 0)
                cur_epoch = str(self._last_inspect_meta.get("page_epoch") or "")
                cur_ans_labels = [f.label for f in fields if f.has_value]
                cur_ans_cnt = len(cur_ans_labels)

                refreshed_or_reset = False
                if (not preserve_checkpoint_values) and _same_form_url(prev_url, obs.url):
                    if prev_epoch and cur_epoch and (prev_epoch != cur_epoch):
                        refreshed_or_reset = True
                    elif prev_ans_cnt >= 2 and cur_ans_cnt == 0:
                        refreshed_or_reset = True

                if refreshed_or_reset:
                    # NEVER reuse pre-clear cached answers or stale selectors after a browser refresh/clear!
                    provided = dict(current_turn_values)
                    accumulated = {}
                    skipped_ratings = set()
                    cur_section = 1
                    self._active_form_ctx = {}
                    self.rebuild_field_map(task)
                    fields = self.inspect_form(task, obs, sweep_below_fold=False)
                    cur_epoch = str(self._last_inspect_meta.get("page_epoch") or "")
                    cur_ans_labels = [f.label for f in fields if f.has_value]
                    cur_ans_cnt = len(cur_ans_labels)
                    task.note_step("Detected browser refresh/form reset — purged cached answers and rebuilt field map")

                task.extracted_data["form_state"] = {
                    "already_filled": cur_ans_cnt > 0,
                    "already_filled_fields": cur_ans_labels,
                    "refreshed_or_reset_detected": refreshed_or_reset,
                    "field_map_rebuilt": refreshed_or_reset,
                    "page_epoch": cur_epoch,
                }

            # Sync accumulated summary against actual live DOM on this section so emptied fields never linger
            for _fi_sync in fields:
                if not _fi_sync.has_value:
                    accumulated.pop(_fi_sync.label, None)

            task.note_step(f"Section {cur_section}: inspected {len(fields)} question(s)")

            # Two passes on the same section so conditional questions revealed after radio/dropdown answers are caught!
            for _cond_pass in range(2):
                changed_conditional_trigger = False
                for fi in fields:
                    if self.engine.is_cancelled():
                        return self.engine.stop_current_task("ULTRON STOP")
                    if fi.disabled:
                        continue
                    if fi.sensitive:
                        if not fi.has_value and fi.label not in skipped_sensitive:
                            skipped_sensitive.append(fi.label)
                        continue

                    # Record already-answered questions into accumulated summary & NEVER overwrite unnecessarily!
                    explicit_turn_match = _match_user_value(fi, current_turn_values, {})
                    is_rec_email = _is_record_email_checkbox(fi)
                    if fi.has_value:
                        accumulated[fi.label] = fi.current_value
                        if not overwrite_existing and explicit_turn_match is None:
                            continue
                        # If user's value equals current live value, skip redundant re-typing!
                        if explicit_turn_match is not None and str(explicit_turn_match[0]) == fi.current_value:
                            continue

                    matched = explicit_turn_match or _match_user_value(fi, provided, safe_memory)
                    # Automatically tick Google Forms' verified-email recording checkbox on every new form
                    # unless the user explicitly opted out (false/0/no/off/uncheck).
                    if is_rec_email:
                        if matched is not None and str(matched[0]).strip().lower() in ("false", "0", "no", "off", "uncheck"):
                            pass  # respect explicit user opt-out
                        elif not fi.has_value:
                            matched = (True, "auto_google_form_record_email", "auto_record_email")
                        else:
                            continue
                    if matched is None:
                        continue

                    raw_val, source, _mk = matched
                    # Optional rating explicitly skipped by user
                    if fi.is_rating and (not fi.required) and str(raw_val).strip().lower() in _SKIP_TOKENS:
                        skipped_ratings.add(fi.label.lower())
                        accumulated[fi.label] = "(skipped optional rating)"
                        continue

                    ok_step, verified_val, err_step = self._fill_single_question(task, fi, raw_val)
                    if ok_step:
                        fi.has_value = bool(verified_val != "unchecked")
                        fi.checked = bool(fi.field_type in ("checkbox", "checkbox_group", "radio", "linear_scale") and verified_val != "unchecked")
                        fi.current_value = str(verified_val)
                        accumulated[fi.label] = verified_val
                        filled_summary.append({
                            "section": cur_section,
                            "label": fi.label,
                            "type": fi.field_type,
                            "value": verified_val,
                            "source": source,
                            "verified": True,
                        })
                        if source == "auto_google_form_record_email":
                            task.note_step(f"Auto-ticked Google Forms email checkbox ('{verified_val}')")
                        if fi.field_type in ("radio", "select", "aria_dropdown", "checkbox", "checkbox_group"):
                            changed_conditional_trigger = True
                    else:
                        fill_errors.append(f"'{fi.label}': {err_step}")

                if not changed_conditional_trigger:
                    break
                # Re-inspect to detect any newly revealed conditional questions!
                time.sleep(0.25)
                new_fields = self.inspect_form(task, sweep_below_fold=False)
                if len(new_fields) == len(fields) and [f.label for f in new_fields] == [f.label for f in fields]:
                    fields = new_fields
                    break
                task.note_step(f"Section {cur_section}: detected conditional question update ({len(fields)} → {len(new_fields)})")
                fields = new_fields

            # Fresh live DOM verification readback before checking missing/required fields
            # (catches any selection lost during scrolling or Google Forms dynamic reset!)
            fields = self.inspect_form(task, sweep_below_fold=False)
            for _fi_v in fields:
                if _fi_v.has_value:
                    accumulated[_fi_v.label] = _fi_v.current_value
                else:
                    accumulated.pop(_fi_v.label, None)

            # Validate ALL unanswered required questions AND ALL unanswered rating questions (required or optional!)
            missing_required: list[dict[str, Any]] = []
            missing_optional_ratings: list[dict[str, Any]] = []
            first_missing_selector: str = ""
            for fi in fields:
                if fi.disabled or fi.sensitive:
                    if fi.sensitive and not fi.has_value and not first_missing_selector:
                        first_missing_selector = fi.css_fallback or fi.ref
                    continue
                if fi.has_value:
                    accumulated[fi.label] = fi.current_value
                    continue
                if fi.required:
                    entry = {
                        "label": fi.label,
                        "type": fi.field_type,
                        "is_rating": fi.is_rating,
                        "options": fi.options[:12],
                    }
                    if fi.scale_labels:
                        entry["scale_labels"] = fi.scale_labels
                    missing_required.append(entry)
                    if not first_missing_selector:
                        first_missing_selector = fi.css_fallback or fi.ref
                elif fi.is_rating and fi.label.lower() not in skipped_ratings:
                    entry = {
                        "label": fi.label,
                        "type": fi.field_type,
                        "is_rating": True,
                        "optional": True,
                        "options": fi.options[:12],
                    }
                    if fi.scale_labels:
                        entry["scale_labels"] = fi.scale_labels
                    missing_optional_ratings.append(entry)
                    if not first_missing_selector:
                        first_missing_selector = fi.css_fallback or fi.ref

            self._active_form_ctx = {
                "url": obs.url,
                "section_index": cur_section,
                "page_epoch": str(self._last_inspect_meta.get("page_epoch") or ""),
                "live_answered_count": sum(1 for f in fields if f.has_value),
                "swept_sections": sorted(swept_keys),
                "provided": dict(provided),
                "all_section_answers": dict(accumulated),
            }
            task.extracted_data["section_index"] = cur_section
            task.extracted_data["form_fields_total"] = len(fields)
            task.extracted_data["filled_fields"] = filled_summary
            task.extracted_data["all_section_answers"] = dict(accumulated)
            task.extracted_data["missing_required_fields"] = missing_required
            task.extracted_data["missing_optional_ratings"] = missing_optional_ratings
            task.extracted_data["skipped_sensitive_fields"] = skipped_sensitive
            task.extracted_data["fill_errors"] = fill_errors

            if missing_required or missing_optional_ratings or skipped_sensitive:
                # Smoothly scroll to the NEXT unanswered question ULTRON is asking the user about!
                if first_missing_selector:
                    self._scroll_field_into_view_if_needed(task, first_missing_selector)
                parts: list[str] = []
                missing_names: list[str] = []
                for m in missing_required:
                    opt_hint = f" (options: {', '.join(m['options'][:8])})" if m.get("options") else ""
                    tag = " [REQUIRED RATING]" if m.get("is_rating") else " [REQUIRED]"
                    parts.append(f"- {m['label']}{tag}{opt_hint}")
                    missing_names.append(m["label"])
                for m in missing_optional_ratings:
                    opt_hint = f" (scale: {', '.join(m['options'][:8])})" if m.get("options") else ""
                    parts.append(f"- {m['label']} [OPTIONAL RATING — give a rating or say 'skip']{opt_hint}")
                    missing_names.append(m["label"])
                for s in skipped_sensitive:
                    parts.append(f"- {s} [SENSITIVE — enter directly in Chrome]")
                    missing_names.append(f"{s} (enter directly in Chrome)")

                task.remaining_steps = [f"Provide missing section {cur_section} answers ({len(missing_names)})", "Review & authorize submission"]
                return self.engine.request_user_input(
                    task,
                    "missing_form_fields",
                    f"Section {cur_section}: filled & verified {len(accumulated)} answer(s). Please provide the remaining field(s)/rating(s):\n"
                    + "\n".join(parts),
                    missing_fields=missing_names,
                    resume_cb=lambda extra: self.fill_form(
                        url="",
                        field_values={**provided, **(self._active_form_ctx.get("provided") or {}), **(extra or {})},
                        new_values_only=extra or {},
                        user_request=user_request,
                        headed=headed,
                        require_submit_authorization=require_submit_authorization,
                        section_index=int(self._active_form_ctx.get("section_index") or cur_section),
                        all_section_answers={**accumulated, **(self._active_form_ctx.get("all_section_answers") or {})},
                        skipped_optional_ratings=skipped_ratings,
                        task=task,
                    ),
                )

            # All required & rating questions on this section are satisfied -> distinguish NEXT vs SUBMIT!
            nav = self._inspect_nav_buttons(task)
            has_next = bool(nav.get("next") and nav["next"].get("selector"))
            has_submit = bool(nav.get("submit") and nav["submit"].get("selector"))

            if has_next and not has_submit:
                next_sel = str(nav["next"]["selector"])
                next_lbl = str(nav["next"].get("label") or "Next")
                before_q_sig = [f.label for f in fields]
                n_res = self.engine.interactions.mouse_action(
                    action="click", target=next_sel, session=sess, cancel_event=self.engine._cancel_event
                )
                task.cli_commands += n_res.cli_commands
                self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=4.5, cancel_event=self.engine._cancel_event)

                # Check whether inline section validation errors blocked advancing!
                r_chk = self.client.eval_js(_FORM_SUBMISSION_VERIFY_JS, session=sess, cancel_event=self.engine._cancel_event)
                task.cli_commands += 1
                chk = _extract_eval_result(r_chk)
                if isinstance(chk, dict) and chk.get("has_validation_errors"):
                    errs = chk.get("validation_errors") or []
                    return self.engine.request_user_input(
                        task,
                        "form_validation_error",
                        f"Could not advance past Section {cur_section} via '{next_lbl}' due to form validation error(s): {'; '.join(errs)}. Please provide corrected value(s).",
                        missing_fields=errs,
                        resume_cb=lambda extra: self.fill_form(
                            url="", field_values={**provided, **(extra or {})}, new_values_only=extra or {},
                            user_request=user_request, headed=headed,
                            require_submit_authorization=require_submit_authorization,
                            overwrite_existing=True,
                            section_index=cur_section, all_section_answers=dict(accumulated),
                            skipped_optional_ratings=skipped_ratings, task=task,
                        ),
                    )
                after_q_sig = [f.label for f in self.inspect_form(task, sweep_below_fold=False)]
                if after_q_sig == before_q_sig:
                    return self.engine.finish_task(
                        task,
                        BrowserTaskStatus.PARTIALLY_COMPLETED,
                        error=f"Clicked '{next_lbl}' on Section {cur_section}, but the form did not advance to a new section.",
                    )
                cur_section += 1
                task.note_step(f"Advanced via '{next_lbl}' to Section {cur_section}")
                self._active_form_ctx["section_index"] = cur_section
                # On the new section, apply any upfront user values not yet filled without overwriting Section 1 edits
                current_turn_values = {**provided, **(self._active_form_ctx.get("provided") or {})}
                obs = self.engine.observe_page(task, wait_for_hydration=False, allow_registration_inline_fields=True)
                continue

            # Final section reached — bring Submit button cleanly into view, prepare COMPLETE answer summary & stop BEFORE Submit!
            submit_sel = str(nav["submit"]["selector"]) if has_submit else ""
            submit_lbl = str(nav["submit"].get("label") or "Submit") if has_submit else "Submit"
            if submit_sel:
                self._scroll_field_into_view_if_needed(task, submit_sel)
            obs_after = self.engine.observe_page(task, wait_for_hydration=False)

            answer_lines = [f"{k}: {v}" for k, v in accumulated.items()]
            review_dict: dict[str, Any] = {
                "Form": obs_after.title or obs_after.url,
                "URL": obs_after.url,
                "Sections Completed": cur_section,
                "Total Verified Answers": len(accumulated),
                "Complete Answer Summary": " | ".join(answer_lines[:24]),
                "Action Button": submit_lbl,
            }
            if fill_errors:
                review_dict["Warnings"] = "; ".join(fill_errors[:3])
            task.extracted_data["complete_answer_summary"] = dict(accumulated)

            if require_submit_authorization:
                def _do_submit_verified() -> dict[str, Any]:
                    idem_key = f"form_submit:{task.task_id}:{obs_after.url}"
                    allowed, idem_msg = self.engine.check_consequential_idempotency(idem_key)
                    if not allowed:
                        return self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED, error=idem_msg)

                    nav_now = self._inspect_nav_buttons(task)
                    btn_sel = (nav_now.get("submit") or {}).get("selector") or submit_sel
                    btn_lbl = (nav_now.get("submit") or {}).get("label") or submit_lbl
                    if not btn_sel:
                        return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error="Could not locate the Submit button on fresh inspection.")

                    # Click Submit via Phase 1 verified mouse action (auto scrolls into view + safe modal recovery)
                    s_res = self.engine.interactions.mouse_action(
                        action="click", target=str(btn_sel), session=sess, cancel_event=self.engine._cancel_event
                    )
                    task.cli_commands += s_res.cli_commands
                    if not s_res.verified:
                        return self.engine.finish_task(task, BrowserTaskStatus.FAILED, error=f"Submit click failed: {s_res.message}")

                    # Wait for real post-submit page load/DOM update
                    self.engine.interactions.wait_for_page_ready(session=sess, timeout_s=5.0, cancel_event=self.engine._cancel_event)
                    time.sleep(0.35)

                    # STRICT SUBMISSION VERIFICATION — NEVER claim success on click alone!
                    r_ver = self.client.eval_js(_FORM_SUBMISSION_VERIFY_JS, session=sess, cancel_event=self.engine._cancel_event)
                    task.cli_commands += 1
                    ver = _extract_eval_result(r_ver)
                    if not isinstance(ver, dict):
                        return self.engine.finish_task(task, BrowserTaskStatus.UNVERIFIED, error="Could not inspect post-submit page state to confirm submission.")

                    task.extracted_data["submission_verification"] = ver
                    if ver.get("has_validation_errors"):
                        errs = ver.get("validation_errors") or []
                        out_err = self.engine.finish_task(
                            task,
                            BrowserTaskStatus.FAILED,
                            error=f"Form was NOT submitted — validation error(s) detected: {'; '.join(errs)}",
                        )
                        # Keep resume callback armed so a follow-up continue_task() can repair missing/invalid fields
                        with self.engine._lock:
                            self.engine._pending_resume_callback = lambda extra: self.fill_form(
                                url="",
                                field_values={**provided, **(self._active_form_ctx.get("provided") or {}), **(extra or {})},
                                new_values_only=extra or {},
                                user_request=user_request,
                                headed=headed,
                                require_submit_authorization=require_submit_authorization,
                                overwrite_existing=bool(extra),
                                section_index=int(self._active_form_ctx.get("section_index") or cur_section),
                                all_section_answers={**accumulated, **(self._active_form_ctx.get("all_section_answers") or {})},
                                skipped_optional_ratings=skipped_ratings,
                                task=task,
                            )
                        return out_err
                    if not ver.get("confirmed"):
                        return self.engine.finish_task(
                            task,
                            BrowserTaskStatus.UNVERIFIED,
                            error=(
                                "Clicked Submit, but no submission confirmation message or confirmation URL appeared "
                                f"(still at {ver.get('url')}, submit_still_visible={ver.get('submit_still_visible')}). "
                                "Please inspect Chrome before retrying."
                            ),
                        )

                    self.engine.mark_consequential_executed(idem_key)
                    self._active_form_ctx = {}
                    task.note_step(f"Verified form submission confirmation ({ver.get('confirm_text') or ver.get('url')})")
                    task.remaining_steps = []
                    task.extracted_data["post_submit_url"] = ver.get("url")
                    task.extracted_data["post_submit_title"] = ver.get("title")
                    out_sub = self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)
                    out_sub["message"] = f"Form submitted and confirmed: {ver.get('confirm_text') or ver.get('url')}."
                    return out_sub

                task.remaining_steps = [f"Submit form ('{submit_lbl}') ONLY after user reviews summary & approves"]
                return self.engine.request_user_authorization(
                    task,
                    category="form_submission",
                    title=f"Submit Form: {(obs_after.title or 'Web Form')[:55]}",
                    review_summary=review_dict,
                    on_approve=_do_submit_verified,
                )

            task.remaining_steps = []
            return self.engine.finish_task(task, BrowserTaskStatus.COMPLETED_AND_VERIFIED)

        return self.engine.finish_task(
            task,
            BrowserTaskStatus.PARTIALLY_COMPLETED,
            error="Reached maximum multi-section hop limit (8 sections). Say 'continue' if more sections remain.",
        )


_FORM_ENGINE_SINGLETON: Optional[BrowserFormEngine] = None


def get_browser_form_engine() -> BrowserFormEngine:
    global _FORM_ENGINE_SINGLETON
    if _FORM_ENGINE_SINGLETON is None:
        _FORM_ENGINE_SINGLETON = BrowserFormEngine()
    return _FORM_ENGINE_SINGLETON
