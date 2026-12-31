# Credits & Attribution

ULTRON is an evolving AI desktop assistant engineered and expanded by **Nithish**, built atop an existing open-source foundation and integrated with open-source libraries and reference utilities. This document clearly distinguishes original contributions by Nithish from upstream and third-party work.

---

## Primary Developer & Maintainer

**Nithish** — Third-Year B.Sc. Computer Science Student | Aspiring AI Engineer  
GitHub: [https://github.com/Nithish598/astra](https://github.com/Nithish598/astra)

### Original Modules & Engineering Contributions by Nithish (`337` New Files & `374` Enhanced Files)

- **Autonomous Browser Intelligence & Vercel Agent Browser Integration:**
  - `core/agent_browser_client.py` — Official Vercel Agent Browser CLI wrapper, hybrid CDP/persistent-profile lifecycle, timeout/cancellation, and RAM/screenshot resource management.
  - `core/autonomous_browser_engine.py` — Universal observe–understand–act–verify engine, `LoginCheckpointManager`, single-owner browser guard, duplicate-dispatch guard, consequential idempotency, prompt-injection isolation, and live activity feed.
  - `core/browser_interaction_engine.py` — Verified window/nested/horizontal/infinite scrolling, mouse/keyboard interaction contracts, page hydration readiness, and modal/iframe inspection.
  - `core/browser_form_engine.py` — Universal website-independent Google Forms & multi-section form engine (all field types, grids, linear scales, required-field validation, spelling edit, clear & rebuild, pre-submit review).
  - `core/browser_workflows.py` & `actions/autonomous_browser.py` — Specialized workflows for E-Commerce (Flipkart, Amazon, Shopsy, Meesho), Food & Grocery (Zomato, Swiggy, Blinkit, Zepto), Train/Flight/Movie seat-map inspection, and Multi-Website Deep Research, with bilingual Tamil/Tanglish/English query parsing and zero-reload search reuse.
- **Built-In Model Context Protocol (MCP) Architecture:**
  - `core/mcp_manager.py`, `core/mcp_client.py`, `config/mcp_servers.json`, and all 5 built-in servers in `core/mcp_servers/` (`ultron_workspace_mcp.py`, `ultron_desktop_mcp.py`, `ultron_windows_mcp.py`, `ultron_apps_mcp.py`, `ultron_comms_mcp.py` — 64 MCP tools).
- **Multimodal Vision, Hand/Face/Eye Tracking & 3D Kawaii Character Integration:**
  - `core/camera_tracking_manager.py`, `core/hand_tracking_mode.py`, `core/face_tracking_mode.py`, `core/eye_tracking_mode.py`, `core/precision_cursor_filter.py` (One Euro filter, ergonomic ROI calibration, 0.5 s dwell ring, bilateral blink detector).
  - `core/kawaii_gl_renderer.py`, `core/kawaii_expressions.py`, `core/blend_loader.py`, `core/kawaii_avatar.py`, `core/minimal_ui_widgets.py`, `actions/kawaii_expression.py` (3D OpenGL Kawaii character renderer, shape-key expressions, 3D tear physics, lip-sync, and glassmorphism UI).
- **Tamil-First Conversational Voice, Singing & Storytelling:**
  - `core/language_manager.py`, `core/voice_manager.py`, `core/hybrid_voice_engine.py`, `core/voice_turn_buffer.py`, `core/multilingual_stt.py`, `core/singing_engine.py`, `core/melody_engine.py`, `core/story_engine.py`, `actions/language_control.py`, `actions/singing_control.py`, `actions/story_control.py`.
- **Dedicated Desktop Application Agents & Independent Verification:**
  - `core/action_verification_engine.py`, `core/task_orchestrator.py`, `core/task_state_machine.py`, `core/task_understanding_agent.py`, `core/intelligent_router.py`.
  - `core/gmail_agent.py`, `core/gmail_browser_agent.py`, `core/gmail_compose_editor.py`.
  - `core/youtube_agent.py`, `core/youtube_video_clicker.py` (including live UIA + WinRT OCR `skip_ad` and 4K/480p control).
  - `core/whatsapp_inspector.py`, `core/whatsapp_intent_guard.py`, `actions/_whatsapp_driver.py`.
  - `core/paint_artist.py`, `core/paint_artwork_engine.py`, `core/image_to_vector_pipeline.py`, `core/drawing_reference_engine.py`.
  - `core/chess_engine.py`, `core/coding_agent.py`, `core/online_compiler.py`, `core/safe_clipboard.py`.
  - `core/file_explorer_agent.py`, `core/windows_system_control.py`, `core/universal_text_engine.py`, `core/universal_screen_grounder.py`, `core/screen_intelligence_agent.py`.

---

## Open-Source Upstream & Integrated Projects

| Project | Author / Organization | License | Role in ULTRON |
| :--- | :--- | :--- | :--- |
| **[AbuZar-Ansarii/Ultron](https://github.com/AbuZar-Ansarii/Ultron)** | Mohd Abuzar (`AbuZar-Ansarii`) | MIT claimed in upstream README *(no `LICENSE` file in git)* | Initial desktop assistant foundation (`101` baseline files at commit `1f16aa1`, including early PyQt6 UI shell, local FastAPI dashboard, Cerebro graph, and legacy workstation actions). |
| **[Vercel Agent Browser](https://github.com/vercel-labs/agent-browser)** | Vercel Labs | Apache-2.0 | External primary DOM/accessibility browser automation CLI invoked via `core/agent_browser_client.py`. |
| **[OpenSky](https://github.com/saadkamal/opensky)** | Saad Kamal & contributors | MIT | Out-of-process Windows UIA helper (`vendor/windows-helper.cs`, `vendor/opensky-controls.exe`) and Win32 input/DPI hardening patterns. |
| **[Freefall](https://github.com/walidboulanouar/freefall)** | Freefall contributors | MIT | 4-layer Windows Safety Gate, `Esc×2` low-level emergency stop hook, `ChangeGate` screen-diff patterns, and MCP desktop conventions. |
| **[CryptoJS](https://github.com/brix/crypto-js)** | Jeff Mott / Evan Vosberg | MIT | Client-side AES/SHA-256 encryption in `dashboard/static/crypto-js.min.js`. |
| **[Silero VAD](https://github.com/snakers4/silero-vad)** | Silero Team | MIT | Local ONNX voice activity detection model (`config/models/silero_vad.onnx`). |
| **[MediaPipe](https://github.com/google-ai-edge/mediapipe)** | Google | Apache-2.0 | Hand and face landmarker task models (`config/models/*.task`). |

Full copyright texts and license notices are preserved in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
