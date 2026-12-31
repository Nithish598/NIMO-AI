# ULTRON — Engineering Roadmap

This roadmap tracks realistic, engineering-focused next steps grounded in ULTRON's current architecture and verified limitations.

---

## Near-Term Validation & Reliability

- [ ] **Live TEST 6 — Travel & Ticket Portals:** Validate Train, Flight, and Movie workflows on accessible live websites (honestly reporting WAF/CAPTCHA gates on portals such as IRCTC and BookMyShow without bypassing security controls).
- [ ] **Live TEST 7 — Universal Third-Party Web Forms:** Expand live testing beyond Google Forms to public HTML, React, multi-step, modal, and dynamic JavaScript forms.
- [ ] **Live TEST 8 — Cross-Workflow Interruption & Recovery:** Stress-test `"ULTRON STOP"`, `Esc×2` emergency stop, browser disconnect recovery, and 8 GB RAM cleanup across chained workflows.
- [ ] **Blinkit Live Cart & Location Handoff Polish:** Smooth out post-location-selection cart verification on live Blinkit sessions.

## Repository Hygiene, Licensing & Packaging

- [ ] **Finalize Repository License:** Review `LICENSE_REVIEW.md` (specifically PyQt6 GPLv3 compatibility and upstream attribution) and commit an explicit root `LICENSE` file.
- [x] **Replace Inherited MCU Artwork & Legacy Icons:** Replaced `ultron_avatar.png`, `dashboard/static/ultron_avatar.png`, and `config/jarvis.ico` → `config/ultron.ico` with ULTRON's original Kawaii character and removed unused `ultron.jpeg`.
- [ ] **Verify Third-Party Asset Metadata:** Confirm and document licensing metadata for `assets/kawaii/White_Emoji_Expressive_Character_Colored.blend` and `memory/drawing_references/sheets/`.
- [ ] **Automated CI Test Suite:** Add GitHub Actions workflow running `py_compile`, static lint checks, and headless Phase 1–5 mock-fixture regression suites on every PR.

## Architecture & AI Engineering Research

- [ ] **Lightweight Local Model Routing:** Benchmark faster local/hybrid intent classification and deterministic tool-parameter validation to reduce voice-to-action latency on 8 GB RAM laptops.
- [ ] **Structured Evaluation Benchmarks:** Track real latency, verification accuracy, and RAM/CPU profiles across releases.
- [ ] **Cross-Platform Parity Audit:** Document and test Linux/macOS graceful fallbacks for Windows-specific Win32/UIA features.
