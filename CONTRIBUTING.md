# Contributing to ULTRON

Thank you for your interest in contributing to **ULTRON – Intelligent AI Desktop Assistant**, developed and maintained by **Nithish**!

---

## Engineering Principles

1. **Verification Before Completion:** Never claim an action succeeded based solely on a click or function return. Verify postconditions in live DOM, OS UIA, or API state.
2. **Preserve Working Features:** ULTRON is an integrated multimodal desktop system. Avoid breaking Gemini Live voice interaction, Tamil-first language behavior, the 3D Kawaii OpenGL character, MCP servers, camera tracking, or existing desktop agents.
3. **Optimize for 8 GB RAM Hardware:** Reuse persistent browser sessions, bound concurrent tabs (`<= 3`), avoid unnecessary LLM calls for deterministic browser actions, and clean up idle processes.
4. **Zero Security Bypassing:** Never implement CAPTCHA solvers, OTP scrapers, credential harvesters, or WAF/anti-bot bypasses. Always hand login, OTP, CAPTCHA, and payment actions directly to the user in the visible browser.
5. **Strict Transaction Boundaries:** Never automate final payment submission, irreversible order placement, ticket booking confirmation, or unauthorized form submission.

---

## Development Setup

1. Fork and clone the repository.
2. Create a Python `3.11–3.14` virtual environment on Windows 11.
3. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   npm install -g agent-browser
   ```
4. Copy `config/api_keys.json.example` → `config/api_keys.json` (and `.env.example` → `.env` if needed). Never commit real API keys, tokens, or personal memory files.
5. Run syntax and regression checks before opening a pull request:
   ```powershell
   python -m py_compile main.py ui.py actions/autonomous_browser.py core/autonomous_browser_engine.py core/browser_workflows.py core/browser_form_engine.py core/browser_interaction_engine.py
   ```

---

## Pull Request Guidelines

- Keep changes focused and reversible; include a short summary of root cause, files touched, and tests executed.
- Distinguish clearly between **local mock tests** and **live real-website/hardware tests** in your PR description.
- Preserve all third-party license notices in `THIRD_PARTY_NOTICES.md` and `THIRD_PARTY_LICENSES.md`.
- Never include screenshots containing personal addresses, phone numbers, email addresses, passwords, OTPs, or API keys.
