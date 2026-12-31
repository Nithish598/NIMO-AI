<div align="center">

<img src="docs/assets/ultron_kawaii_character.png" alt="ULTRON Original 3D Kawaii Character" width="220" />

# ULTRON – Intelligent AI Desktop Assistant

**Multimodal Conversational AI • Autonomous Browser Engine • Windows 11 Desktop & Vision Automation**

*Developed and maintained by **Nithish***

[![Python 3.11–3.14](https://img.shields.io/badge/Python-3.11%E2%80%933.14-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Platform Windows 11](https://img.shields.io/badge/Platform-Windows%2011-0078D4?style=for-the-badge&logo=windows11&logoColor=white)](https://www.microsoft.com/windows)
[![UI PyQt6 + OpenGL](https://img.shields.io/badge/UI-PyQt6%20%2B%20OpenGL-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://www.riverbankcomputing.com/software/pyqt/)
[![AI Gemini Live](https://img.shields.io/badge/AI-Gemini%20Live-4285F4?style=for-the-badge&logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![Browser Vercel Agent Browser](https://img.shields.io/badge/Browser-Vercel%20Agent%20Browser-000000?style=for-the-badge&logo=vercel&logoColor=white)](https://github.com/vercel-labs/agent-browser)
[![MCP 5 Servers · 64 Tools](https://img.shields.io/badge/MCP-5%20Servers%20%C2%B7%2064%20Tools-6D28D9?style=for-the-badge)](config/mcp_servers.json)

[Overview](#project-overview) •
[Architecture](#architecture-overview) •
[217-Feature Catalogue](FEATURE_CATALOGUE.md) •
[Screenshots](#screenshots--demonstrations) •
[Installation](#installation-guide-windows-11) •
[Changelog](CHANGELOG.md) •
[Roadmap](ROADMAP.md)

</div>

---

## Project Name & Description

**ULTRON — Intelligent AI Desktop Assistant** is a multimodal desktop AI system for Windows 11 that unifies real-time bilingual voice conversation (**Tamil** default + **English** and **Tanglish**), deterministic autonomous web browsing, native Windows desktop automation, real-time computer-vision gesture and gaze control, local memory, and a live 3D OpenGL Kawaii assistant interface inside a single resource-aware application tuned for everyday 8 GB RAM laptops.

---

## Developer Profile

**Nithish** is a **Third-Year B.Sc. Computer Science Student** and **Aspiring AI Engineer** focused on designing reliable, real-world agentic AI systems and multimodal human-computer interfaces.

| Field | Details |
| :--- | :--- |
| **Developer** | **Nithish** |
| **Education** | Third-Year B.Sc. Computer Science Student |
| **Career Goal** | Aspiring AI Engineer |
| **Core Interests** | Artificial Intelligence, Generative AI, Agentic AI & Autonomous Agents, Python Software Engineering, Browser & Desktop Automation, Computer Vision, Natural Language Processing, Machine Learning, Human-Computer Interaction |
| **Repository** | [github.com/Nithish598/astra](https://github.com/Nithish598/astra) |

ULTRON represents a hands-on personal AI engineering project built to explore how modern foundation models, deterministic browser/OS interfaces, computer vision pipelines, and strict safety boundaries work together in real production environments. Rather than stopping at simple prototypes, development emphasized **debugging complex real-website DOM failures, verifying every automated action, tuning memory and latency for an 8 GB RAM Windows 11 laptop, and integrating open-source tools into a cohesive modular architecture**.

---

## Project Overview

Most voice assistants stop at answering questions or opening a browser URL. ULTRON goes further by connecting a real-time conversational voice loop (`Gemini Live`) to deterministic execution engines across the browser, desktop operating system, and webcam:

- **Live Bilingual Voice & Expressive 3D Presence:** Streams low-latency audio over `models/gemini-3.1-flash-live-preview` with Silero ONNX VAD, acoustic echo suppression, real-time jaw/viseme lip-sync, and a 3D OpenGL Kawaii character rendered inside a translucent PyQt6 interface.
- **Verified Autonomous Browser Execution:** Integrates the official **Vercel Agent Browser CLI** (`v0.45.1`) with a structured **Precondition → Execute → Postcondition → Verify → Recover** contract, covering Google Forms, multi-store E-Commerce, 4-app Food & Grocery workflows, multi-tab research, and travel/movie inspection.
- **Modular MCP & Desktop Control:** Runs **5 built-in stdio MCP servers** exposing **64 live tools** alongside **73 auto-discovered action modules** covering Windows UI Automation (`OpenSky`), Gmail, YouTube, WhatsApp Desktop, Microsoft Paint vector artwork, File Explorer, Chess, and workspace utilities.
- **Human-in-the-Loop Safety:** Enforces strict pre-payment and pre-submission stops, user-controlled `LoginCheckpointManager` pauses for authentication/OTP/CAPTCHA, and a low-level `Esc×2` hardware emergency stop (`Freefall` safety gate).

---

## Why ULTRON?

| Practical Problem | How ULTRON Addresses It |
| :--- | :--- |
| **Fragile coordinate-based web bots** | Uses DOM/ARIA accessibility snapshots, semantic field matching, and verified before/after scroll and value checks instead of hardcoded screen coordinates. |
| **Assistants hallucinating success** | Enforces independent postcondition verification (`[VERIFICATION_STATUS]` tags, live cart/DOM readback, and OS UIA checks) so spoken responses reflect real execution state. |
| **Heavy memory footprint on student laptops** | Engineered and profiled on an **Intel Core i5-8350U / 8 GB RAM / Intel UHD 620** Windows 11 machine using persistent Chrome profile reuse, bounded research tabs (`<= 3`), zero-token CLI actions, and automatic session cleanup. |
| **Unsafe unsupervised transactions** | Stops automatically before real payments, final order placement, ticket bookings, or unauthorized form submissions; never captures passwords or OTPs and never bypasses CAPTCHA/WAF protections. |
| **English-only desktop voice tools** | Defaults natively to **Tamil (`ta-IN`)** while understanding Tamil, Tanglish, and English commands and switching cleanly to English when explicitly requested. |

---

## Key Capabilities

- **Multimodal Conversational AI:** Real-time Gemini Live voice streaming (`Leda`), multi-turn context, Tamil-first language controller, companion auto-sleep/wake, and REST LLM fallback.
- **Autonomous Browser Agent:** Vercel Agent Browser CLI engine with verified window/nested/horizontal/infinite scrolling, mouse/keyboard contracts, SPA hydration detection, and Chrome Agent visual fallback.
- **Universal Form Automation:** Website-independent Google Forms inspector supporting short/paragraph answers, radios, checkboxes, dropdowns, linear scales, rating grids, multi-section navigation, spelling edits, clear/refill, and pre-submit confirmation.
- **E-Commerce & Quick-Commerce Workflows:** Live-verified product comparison, variant/quantity selection, cart verification, interactive checkout preparation, and login handoff across Flipkart, Amazon, Shopsy, Zomato, Swiggy, Blinkit, and Zepto.
- **5 Built-In MCP Servers (64 Tools):** Unified tool interface spanning workspace Git/SQLite/shell, Windows UIA desktop controls, Windows 11 settings/Explorer, developer/creative apps, and email/communications.
- **Spatial Computer Vision & Gestures:** MediaPipe Hand, Face, and Eye tracking with One Euro filtering, ergonomic ROI mapping, pinch/scroll/volume gestures, and 0.5 s gaze dwell clicking.
- **Remote Mobile Companion Dashboard:** Local FastAPI + Uvicorn server with QR pairing and CryptoJS AES-encrypted mobile chat/file controls.

---

## Original ULTRON Character Showcase

<div align="center">
<img src="docs/assets/ultron_kawaii_character.png" alt="ULTRON Original 3D Kawaii Character Render" width="180" />
</div>

ULTRON's primary visual identity is its **original 3D Kawaii assistant character** rendered directly in real time from the project's unmodified mesh (`assets/kawaii/White_Emoji_Expressive_Character_Colored.blend`) via `core/kawaii_gl_renderer.py`.

### Visible Design & Runtime Role
- **Form & Palette:** A glossy, rounded 3D pillow-cube head featuring a smooth gradient from bright cyan-sky blue across the crown through soft periwinkle lavender to a pale pink-violet base.
- **Expressive Eyes & Brows:** Large glossy anime-style eyes framed by dark curved eyelids and expressive arched brows, with deep indigo-to-violet irises detailed with circular specular highlights, four-point star sparkles, and subtle heart reflections.
- **Facial Details:** Glowing pink cheek blushes accented with three diagonal white blush marks and outer sparkle highlights, a small soft-grey button nose, and a wide smiling mouth with a pink interior.
- **Interactive Role in ULTRON:** Displayed at the center of ULTRON's translucent desktop window (`ui.py`), the character responds live to assistant state through 3D shape-key animations (`core/kawaii_expressions.py`)—including idle breathing, eye blinking, listening/thinking states, expressive emotions (happy, surprised, sleepy, sad with 3D tear particle physics), singing motion, and audio-driven jaw lip-sync (`core/viseme.py`).

---

## Architecture Overview

The diagram below reflects ULTRON's actual implemented runtime modules and data flow:

```mermaid
flowchart TD
    UI["Desktop UI & 3D Kawaii Avatar (ui.py, core/minimal_ui_widgets.py, core/kawaii_gl_renderer.py)"]
    DASH["Remote Mobile Dashboard (dashboard/server.py, FastAPI + CryptoJS)"]
    VIN["Voice Input & Audio Prep (core/audio_devices.py, core/audio_preprocess.py, Silero VAD, core/echo.py)"]
    AI["Conversational AI & Language Core (core/gemini.py, core/language_manager.py, core/llm_client.py)"]
    INTENT["Task Interpretation & Routing (core/task_understanding_agent.py, core/intelligent_router.py)"]
    ORCH["Central Orchestrator & Tool Registry (core/task_orchestrator.py, core/action_loader.py, core/mcp_manager.py)"]

    BENG["Autonomous Browser Engine (core/autonomous_browser_engine.py, core/agent_browser_client.py, core/browser_interaction_engine.py)"]
    BWORK["Browser Workflows & Forms (core/browser_form_engine.py, core/browser_workflows.py, core/chrome_browser_agent.py)"]
    DESK["Desktop & App Automation (core/mcp_servers/*, vendor/opensky-controls.exe, Gmail/YouTube/WhatsApp/Paint/Chess)"]
    CV["Computer Vision & Gestures (core/camera_tracking_manager.py, Hand/Face/Eye Modes, One Euro Filter)"]
    MEM["Memory & Recall (memory/memory_manager.py, memory/conversation_history.py, memory/cerebro_graph.py, FTS5)"]
    SAFE["Verification & Safety Gate (core/action_verification_engine.py, core/safety_gate.py, LoginCheckpointManager)"]
    VOUT["Voice Output & Lip-Sync (core/voice_manager.py, core/viseme.py, core/tts.py)"]

    UI <--> AI
    DASH <--> ORCH
    VIN --> AI
    AI --> INTENT
    INTENT --> ORCH
    ORCH <--> MEM
    ORCH --> BENG
    BENG --> BWORK
    ORCH --> DESK
    CV --> UI
    CV --> DESK
    BWORK --> SAFE
    DESK --> SAFE
    SAFE --> ORCH
    ORCH --> AI
    AI --> VOUT
    VOUT --> UI
```

---

## Technology Stack

Every dependency below was verified directly from `requirements.txt`, AST import inspection, and runtime execution:

| Layer | Technologies Used | Purpose in ULTRON |
| :--- | :--- | :--- |
| **Core Language & Runtime** | Python `3.11–3.14` *(verified on `3.14.7`)* | Primary backend, orchestration, async event loop, and native Windows integration |
| **Desktop UI & 3D Graphics** | `PyQt6`, `QOpenGLWidget`, `NumPy` | Frameless/glassmorphism desktop shell, Settings/Activity drawers, and real-time 3D Kawaii renderer |
| **Conversational AI & LLMs** | `google-genai` (Gemini Live `models/gemini-3.1-flash-live-preview`), `requests` | Real-time bidirectional voice/tool streaming + REST fallback (`core/llm_client.py`) |
| **Voice & Audio Pipeline** | `sounddevice`, `onnxruntime` (Silero VAD), `edge-tts`, `miniaudio`, `pyttsx3`, `SpeechRecognition` | Microphone capture, neural VAD, acoustic echo suppression, live audio playback, and TTS fallbacks |
| **Autonomous Browser Automation** | **Vercel `agent-browser` CLI** (`v0.45.1`), `Playwright`, `BeautifulSoup4`, `ddgs` | Primary zero-token DOM/accessibility browser automation, SPA interaction, and web research |
| **Computer Vision & OCR** | `opencv-python`, `mediapipe`, `mss`, `Pillow`, `pytesseract`, Windows WinRT OCR | Hand/Face/Eye tracking, screen capture, YouTube/UI OCR, Paint artwork vectorization, Chess board detection |
| **Windows OS & App Automation** | `OpenSky` C# UIA helper (`vendor/opensky-controls.exe`), `pywinauto`, `pywin32`, `comtypes`, `pycaw`, `pyautogui`, `pygetwindow`, `wmi`, `psutil` | Native Win32/UIA element inspection, DPI-aware input, audio volume, Explorer, and process/RAM telemetry |
| **Protocol & Tooling** | Model Context Protocol (5 built-in stdio MCP servers in `core/mcp_servers/`), `yt-dlp` | Standardized 64-tool interface across workspace, desktop, Windows settings, dev apps, and comms |
| **Memory & Document Parsing** | `sqlite3` (SQLite + FTS5), JSON stores, `pdfplumber`, `PyPDF2`, `python-docx`, `python-pptx`, `openpyxl` | Personal memory, conversation history, Cerebro semantic graph, FTS5 search, and office document ingestion |
| **Remote Mobile Dashboard** | `FastAPI`, `Uvicorn`, `cryptography`, `qrcode`, `CryptoJS` | Local HTTPS/HTTP mobile companion interface with QR pairing and encrypted messaging |
| **Optional Integrations** | `google-api-python-client`, `google-auth-oauthlib`, `bleak`, `dnspython`, `tinytuya`, `paho-mqtt`, `openwakeword` | Optional Gmail/Calendar OAuth, network/BLE audits, smart-home plugins, and opt-in local wake word |

---

## Complete Feature Catalogue (217 Verified Features)

ULTRON's full source-verified inventory is documented in **[FEATURE_CATALOGUE.md](FEATURE_CATALOGUE.md)** with individual feature IDs (`F-001` – `F-217`), source module mappings, and evidence-backed status labels.

| Cat | Category | Features | Highlights |
| :---: | :--- | :---: | :--- |
| **A** | Conversational AI | 12 | Gemini Live streaming, Tamil-first protocol, language switching, Cerebro graph, FTS5 recall |
| **B** | Voice Intelligence & Audio Pipeline | 13 | Silero ONNX VAD, echo cancellation, unified voice queue, real-time lip-sync, barge-in |
| **C** | Autonomous Browser Engine & Interaction Core | 21 | Vercel Agent Browser CLI, nested/horizontal/infinite scroll, SPA hydration, zero-reload reuse |
| **D** | Intelligent Form Automation | 22 | Universal Google Forms inspector, all field types, grids, ratings, edit/clear/refill, pre-submit review |
| **E** | E-Commerce Automation | 16 | Flipkart/Amazon/Shopsy product search, budget filter, 5-phone comparison, cart/address/SuperCoins |
| **F** | Food & Grocery Automation | 12 | Zomato/Swiggy/Blinkit/Zepto search, filters, quantity/removal, cart & payment-page handoff |
| **G** | Travel & Transport Workflows | 11 | Train & flight search, fare/class/baggage comparison, strict pre-booking stop & WAF handling |
| **H** | Movie & Entertainment Workflows | 9 | Cinema/showtime search, DOM/SVG seat-map parsing, opaque-canvas detection & manual handoff |
| **I** | Multi-Website Deep Research | 11 | Bounded `<= 3` tab reading, full-page extraction, date/fee comparison, conflict & injection flags |
| **J** | Desktop & Application Automation | 17 | OpenSky UIA, Gmail, YouTube 4K/ad-skip, WhatsApp, Paint vector artist, File Explorer, Win11 controls |
| **K** | Computer Vision & Spatial Gesture / Gaze Control | 15 | MediaPipe Hand/Face/Eye tracking, One Euro filter, ergonomic ROI, pinch/scroll/dwell click |
| **L** | User Interface & 3D Kawaii Character Experience | 15 | 3D OpenGL Kawaii head, shape-key expressions, 3D tear physics, dark/light glassmorphism, Activity Log |
| **M** | System Reliability, Verification & Performance | 14 | Independent verification, single-owner lock, duplicate prevention, 8 GB RAM telemetry & cleanup |
| **N** | Security, Privacy & User Authorization | 11 | `LoginCheckpointManager`, zero credential/OTP capture, `Esc×2` stop, pre-payment boundaries |
| **O** | MCP Server Architecture & Developer / Creative Agents | 10 | 5 built-in MCP servers (64 tools), Coding Agent, Online Compiler, Chess FIDE engine, Git Sentinel |
| **P** | Remote Dashboard, Storytelling & Singing | 8 | Encrypted FastAPI mobile dashboard, chunked storytelling, singing engine + copyright guard |
| | **Total Source-Verified Features** | **217** | **138 `LIVE VERIFIED` · 53 `TESTED LOCALLY` · 21 `IMPLEMENTED` · 2 `PARTIALLY IMPLEMENTED` · 3 `NOT VERIFIED`** |

> Browse every individual entry, source file, and verification artifact in **[FEATURE_CATALOGUE.md](FEATURE_CATALOGUE.md)**.

---

## Browser Automation

ULTRON's autonomous browser stack (`core/agent_browser_client.py`, `core/autonomous_browser_engine.py`, `core/browser_interaction_engine.py`, `actions/autonomous_browser.py`) combines **Vercel Agent Browser (`v0.45.1`)** with deterministic verification:

- **Visible Interactive Execution:** Opens and foregrounds a persistent visible Chrome profile (`~/.ultron_agent_browser_profile`) so users can watch every navigation, search, scroll, form fill, and cart update live.
- **Verified Interaction Contracts:** Window scrolling, nested-container scrolling, horizontal scrolling, infinite scrolling, mouse actions, and keyboard input all follow **Precondition → Execute → Postcondition → Verify → Recover**.
- **Hybrid Session Reuse:** Detects compatible local CDP connections or reuses the persistent interactive session to avoid spawning redundant Chrome processes on 8 GB RAM systems.
- **Safe Recovery:** Recovers from stale DOM references, promo overlays, modal dialogs, and repeated no-op loops, and falls back to `core/chrome_browser_agent.py` when visual targeting is required.

---

## Intelligent Form Automation

`core/browser_form_engine.py` implements a website-independent form automation engine validated live on production Google Forms (Live TEST 1) and local multi-section fixtures (Phase 2 suite):

- **Broad Field Coverage:** Short answer, paragraph, email, phone, number, date, radio buttons, checkboxes (including Google Forms' *"Record email"* checkbox), dropdowns, linear scales, rating questions, multiple-choice grids, and checkbox grids.
- **Contextual Scrolling & Section Navigation:** Scrolls cleanly to each active question as information is collected without erratic jumps during typing, and navigates multi-section `Next` / `Back` flows accurately.
- **Data Integrity & Reset Recovery:** Preserves exact user-provided spelling, supports editing existing answers, detects refreshed or cleared forms, rebuilds the live field map without stale refs, and validates all required fields before showing a complete pre-submission review.
- **Explicit Approval Gate:** Never submits a real form without explicit user approval and verifies actual post-submit confirmation or inline validation errors.

---

## E-Commerce Workflows

ULTRON's shopping automation (`core/browser_workflows.py`) enforces strict product identity, budget compliance, and checkout safety:

| Platform | Verification Status | Observed Capabilities & Notes |
| :--- | :---: | :--- |
| **Flipkart** | `LIVE VERIFIED` | Multi-product comparison under budget (e.g., 5 phones under ₹30,000), exact PID/variant matching, icon/DOM Add-to-Cart, cart item removal & quantity updates, login handoff, saved address switching & new address entry, SuperCoins toggle, and `Place Order` → `Continue` stopping cleanly at the payment window. |
| **Amazon India** | `LIVE VERIFIED` | Live search, product page extraction, budget filtering, Add-to-Cart verification, and login handoff. |
| **Shopsy** | `LIVE VERIFIED` | Live search, product identity extraction, Add-to-Cart, and login handoff. |
| **Meesho** | `PARTIALLY IMPLEMENTED` | Workflow implemented and locally tested; live Akamai CDN WAF (`Access Denied`) is honestly detected and reported without attempting anti-bot bypass. |

---

## Food, Grocery, Travel & Movie Workflows

### Food & Grocery (Live TEST 5 Verified)
Supports **Zomato**, **Swiggy**, **Blinkit**, and **Zepto** with bilingual Tamil/Tanglish/English query cleaning, anti-Flipkart routing locks, zero-reload search-page reuse (`0.78–2.86 s` follow-ups), quantity increase/decrease, item removal, login detection, and handoff to checkout/payment without ever paying automatically:

- **Zomato:** Restaurant & dish search (`/delivery/dish-{slug}`), rating comparison, `Your Orders` sheet management, and live `Continue` → `/order/verify` checkout handoff.
- **Swiggy:** Restaurant & dish matching (`"Dish @ Restaurant"`), clean card parsing, cart updates, and live Login drawer pause/resume.
- **Zepto:** Instant grocery/snack search, `"random ma"` quick pick, quantity/removal controls, delivery-address verification, and live `Click to Pay` → `&payment=open` handoff.
- **Blinkit:** Pack-size disambiguation (`[103.6 g]`), zero-reload follow-ups, and location/login handoff detection.

### Travel & Movie Workflows
- **Train & Flight Search (`TESTED LOCALLY`):** Extracts routes, dates, train/flight names, timings, classes, fares, stops, baggage details, and availability, stopping cleanly before any booking commitment or payment.
- **Movie Seat-Map Inspection (`TESTED LOCALLY`):** Searches movies, cinemas, dates, and showtimes; parses DOM/SVG seat maps into available vs. unavailable seats and detects opaque `<canvas>` seat maps to request manual selection.
- **Honest Live Boundary:** Portals enforcing strict external WAF/CAPTCHA gates (such as IRCTC and BookMyShow) are detected cleanly and handed to the user rather than bypassed; live accessible-portal validation (TEST 6) is tracked on the [Roadmap](ROADMAP.md).

---

## Desktop Automation

Beyond the browser, ULTRON operates Windows 11 applications through **5 built-in stdio MCP servers (`64` tools)** and **73 active action modules**:

- **Windows UIA & System Control (`OpenSky` + Win32):** Out-of-process Per-Monitor DPI v2 accessibility helper (`vendor/opensky-controls.exe`), window management, File Explorer navigation, display brightness/volume, and Windows 11 Quick Settings.
- **Gmail Agent (`core/gmail_browser_agent.py`, `core/gmail_compose_editor.py`, `core/gmail_agent.py`):** Composes, edits recipient/subject/body fields, creates drafts, searches/reads emails, and categorizes subscriptions via browser or optional Gmail OAuth API.
- **YouTube Control (`core/youtube_agent.py`):** Searches/plays videos, toggles theater/fullscreen/quality (`4K`/`480p`), and skips ads using dynamic C++ UIA bounds plus fast local WinRT OCR (`256–936 ms`).
- **WhatsApp Desktop (`core/whatsapp_inspector.py`, `core/whatsapp_intent_guard.py`):** Inspects unread chats, guards ambiguous send intents, and automates messaging only when requested.
- **Microsoft Paint Vector Artist (`core/paint_artist.py`, `core/image_to_vector_pipeline.py`):** Converts reference outlines into multi-stage vector strokes inside Paint with ink-delta verification.
- **Developer & Utility Agents:** Coding/debugging workspace runner, online compiler with local fallback, Git Sentinel, FIDE Chess engine, and document readers (PDF, DOCX, PPTX, XLSX).

---

## Voice Intelligence

- **Tamil-First Bilingual Architecture (`core/language_manager.py`):** Responds in natural Tamil (`ta-IN`) by default while accurately interpreting Tamil, Tanglish, and English inputs, and switches to English only when explicitly asked.
- **Low-Latency Audio Pipeline (`core/audio_devices.py`, `core/audio_preprocess.py`, `core/echo.py`):** Automatically selects live DirectSound/MME Windows endpoints, applies Silero ONNX VAD (`config/models/silero_vad.onnx`), and computes dynamic acoustic echo-tail windows (`~463 ms` at `~213 ms` output latency).
- **Unified Single-Voice Queue (`core/voice_manager.py`):** Prevents overlapping speech across Gemini Live (`Leda`), Edge-TTS (`miniaudio`), and Windows SAPI5 (`pyttsx3`), supports instant barge-in interruption, and drives live 3D jaw/viseme lip-sync (`core/viseme.py`).

---

## Computer Vision & Gestures

ULTRON includes a dedicated multi-mode webcam tracking suite (`core/camera_tracking_manager.py`) powered by **OpenCV** and **MediaPipe** (`config/models/hand_landmarker.task`, `config/models/face_landmarker.task`):

- **Hand Tracking Mode (`core/hand_tracking_mode.py`):** Ergonomic ROI cursor control smoothed with a **One Euro Filter** (`core/precision_cursor_filter.py`), pinch click, double-click, scrolling, and volume gestures.
- **Face Tracking Mode (`core/face_tracking_mode.py`):** Head-pose cursor steering for hands-free desktop navigation.
- **Eye Tracking Mode (`core/eye_tracking_mode.py`):** Iris gaze tracking with a **0.5 s visual dwell-click ring** and bilateral blink detection.
- **Safe Camera Lifecycle:** Cleanly opens, switches, and releases webcam handles without blocking the voice or UI threads.

---

## Memory & Personalization

- **Personal Long-Term Memory (`memory/memory_manager.py`):** Persists user preferences, language choice, and personal facts locally in git-ignored JSON (`memory/long_term.json`) with live view/edit inside the Settings drawer.
- **Session Conversation History (`memory/conversation_history.py`):** Preserves structured multi-turn context across interactions.
- **Cerebro Local Knowledge Graph (`memory/cerebro_graph.py`):** SQLite entity-relationship store with L2-normalized TF-IDF cosine vector retrieval.
- **Workspace FTS5 Recall (`actions/workspace_recall.py`):** Fast local SQLite full-text search over saved notes and snippets.

---

## Reliability & Performance

Engineered specifically to run reliably on an **Intel Core i5-8350U · 8 GB RAM · Intel UHD 620** Windows 11 laptop:

- **Single-Owner Browser Lock:** Prevents Gemini Live from launching competing browser agents mid-task (`core/autonomous_browser_engine.py`).
- **Duplicate-Dispatch & Idempotency Guards:** Blocks repeated identical clicks, duplicate cart additions, and runaway action loops.
- **Zero-Token Deterministic Execution:** Direct DOM/CLI actions (`agent-browser`, search-page reuse, form verification) execute at `0` LLM tokens, reducing both latency and API usage.
- **Bounded Resource Usage:** Caps research tabs at `<= 3`, bounds screenshot retention, monitors process/RAM counts (`psutil`), and runs automatic browser/daemon cleanup on task completion or timeout.
- **Independent Verification (`core/action_verification_engine.py`):** Cross-checks action outcomes against live DOM, OS UIA, or screen-diff (`ChangeGate`) telemetry before announcing completion.

---

## Security & User Authorization

ULTRON follows strict user-sovereignty and safety boundaries:

- **User-Controlled Login Handoff (`LoginCheckpointManager`):** When login, OTP, or CAPTCHA is detected, automation pauses immediately, keeps the browser visible, displays a waiting state, lets the user authenticate directly, and resumes from the saved task checkpoint.
- **Zero Credential Harvesting:** Never requests, reads, logs, or stores passwords, OTPs, or payment details; redacts sensitive patterns from logs and chat history.
- **Hard Pre-Transaction Boundaries:** Never completes payments, final order placement, ticket bookings, or unauthorized form submissions.
- **Hardware Emergency Stop & 4-Layer Safety Gate (`core/safety_gate.py`):** Supports double-tap `Esc×2` low-level keyboard hook and spoken `"ULTRON STOP"` to cancel active automation immediately, plus command obfuscation checks before destructive shell operations.
- **Prompt-Injection Isolation:** Treats scraped web content as untrusted data rather than executable instructions.
- **No Security Bypassing:** Never solves or bypasses CAPTCHAs, WAF blocks, or authentication gates.

---

## Development Timeline

ULTRON evolved across seven documented engineering milestones tracked directly in Git history (`9634040..0d818af`):

1. **Upstream Foundation (`1f16aa1`):** Initial 101-file desktop assistant base.
2. **Core Expansion, 3D Kawaii UI & Camera Tracking (`0ab4fa6`):** 3D OpenGL Kawaii character, glassmorphism PyQt6 UI, Tamil-first Gemini Live, MediaPipe Hand/Face/Eye tracking, Silero VAD, and 5 built-in MCP servers (64 tools).
3. **Desktop Intelligence & Safety Gate (`229698b`):** OpenSky Win32 UIA helper, Freefall 4-layer Safety Gate + `Esc×2`, Gmail/YouTube/Paint/WhatsApp/Chess/Coding agents, and independent action verification.
4. **Vercel Agent Browser & Phases 1–5 Engine (`41d1335`):** Integrated official Vercel Agent Browser, universal Google Forms engine, login checkpoints, e-commerce/food/travel/movie/research workflows, and Live Tests 1–3.
5. **Multi-Store E-Commerce & YouTube Ad-Skip Repair (`90a29d7`):** Live Amazon/Flipkart/Shopsy 4-store login handoff, Flipkart address/SuperCoins checkout flow, and UIA + WinRT OCR `skip_ad()`.
6. **Live 4-App Food & Grocery Hardening (`bea45d4..0d818af`):** Zero-reload search reuse, bilingual query cleaning, live Zomato/Swiggy/Blinkit/Zepto cart & payment-page handoffs, and anti-hallucination voice guards.
7. **Repository Portfolio Transformation (current):** Complete documentation suite, 217-feature verified catalogue, Kawaii hero branding, legal/attribution audit, and clean UI screenshots.

See the full table with modules, test results, and remaining limitations in **[CHANGELOG.md](CHANGELOG.md)**.

---

## Project Structure

```text
Ultron/
├── main.py                              # Main ULTRON entry point (Gemini Live, voice loop, UI bootstrap)
├── ui.py                                # Main PyQt6 desktop window & HUD orchestration
├── setup.py                             # Interactive environment & dependency installer
├── requirements.txt                     # Verified Python dependencies
├── .env.example                         # Safe environment variable template
├── actions/                             # 81 action modules (73 auto-discovered active at runtime)
│   ├── autonomous_browser.py            # Primary autonomous browser tool & intent router
│   ├── language_control.py              # Tamil/English language switching tool
│   ├── workspace_recall.py              # Local SQLite FTS5 workspace recall
│   └── ...                              # Desktop, Gmail, YouTube, Paint, WhatsApp, Git, system actions
├── core/                                # 105 core engine modules
│   ├── agent_browser_client.py          # Vercel Agent Browser CLI wrapper & session lifecycle
│   ├── autonomous_browser_engine.py     # Observe–Understand–Act–Verify loop & LoginCheckpointManager
│   ├── browser_interaction_engine.py    # Verified scroll/mouse/keyboard/modal/iframe primitives
│   ├── browser_form_engine.py           # Website-independent Google Forms & web form engine
│   ├── browser_workflows.py             # E-Commerce, Food/Grocery, Travel, Movie & Research workflows
│   ├── kawaii_gl_renderer.py            # 3D OpenGL Kawaii character renderer
│   ├── minimal_ui_widgets.py            # Glassmorphism drawers, chat bar & activity log widgets
│   ├── language_manager.py              # Tamil-first language & voice protocol controller
│   ├── voice_manager.py                 # Unified voice queue, barge-in & lip-sync hooks
│   ├── camera_tracking_manager.py       # MediaPipe Hand / Face / Eye tracking coordinator
│   ├── safety_gate.py                   # 4-layer Safety Gate & Esc×2 low-level emergency stop
│   ├── action_verification_engine.py    # Independent postcondition verification
│   ├── mcp_manager.py                   # Built-in MCP server lifecycle manager
│   └── mcp_servers/                     # 5 built-in stdio MCP servers (64 live tools)
├── config/
│   ├── api_keys.json.example            # Safe API & voice configuration template
│   ├── mcp_servers.json                 # MCP server definitions
│   └── models/                          # Silero VAD ONNX & MediaPipe Hand/Face task models
├── dashboard/                           # Local FastAPI + Uvicorn encrypted mobile dashboard
├── memory/                              # Local memory manager, history & Cerebro SQLite graph
├── vendor/                              # OpenSky C# Windows UIA helper source & binary
├── assets/kawaii/                       # Original 3D Kawaii character .blend mesh & cache
├── docs/assets/                         # Clean README character render & UI screenshots
├── .github/                             # Issue templates & pull request template
├── FEATURE_CATALOGUE.md                 # Complete 217-feature verified catalogue
├── THIRD_PARTY_NOTICES.md               # Upstream & third-party open-source attributions
├── CREDITS.md                           # Original Nithish modules vs. third-party components
├── LICENSE_REVIEW.md                    # Transparent legal & license audit report
├── CHANGELOG.md                         # Git-verified engineering timeline
├── ROADMAP.md                           # Upcoming validation & engineering milestones
└── CONTRIBUTING.md                      # Contribution & verification guidelines
```

---

## Installation Guide (Windows 11)

### Prerequisites
- **OS:** Windows 11 (64-bit) — *tested on Intel Core i5-8350U, 8 GB RAM, Intel UHD Graphics 620*
- **Python:** `3.11` – `3.14` *(verified on Python `3.14.7`)*
- **Node.js & npm:** Node.js `18+` (required for the official Vercel `agent-browser` CLI)
- **Browser:** Google Chrome installed
- **Hardware Permissions:** Microphone enabled (Camera optional for Hand/Face/Eye tracking)

### Step 1 — Clone the Repository
```powershell
git clone https://github.com/Nithish598/astra.git
cd astra
```
*(If working inside a nested `Ultron/` directory, `cd` into the folder containing `main.py`.)*

### Step 2 — Create and Activate a Virtual Environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

### Step 3 — Install Python Dependencies
```powershell
pip install -r requirements.txt
```
*(Optional: You can also run `python setup.py` for guided setup.)*

### Step 4 — Install Vercel Agent Browser CLI & Playwright Browser Runtime
```powershell
npm install -g agent-browser
agent-browser --version
python -m playwright install chromium
```

### Step 5 — Verify Windows Permissions
- **Microphone:** Windows Settings → *Privacy & security → Microphone* → Enable desktop app access.
- **Camera (for gesture/gaze tracking):** Windows Settings → *Privacy & security → Camera* → Enable desktop app access.

---

## Environment Setup

Copy the safe template files and add your local credentials (both target files are git-ignored by `.gitignore` — **never commit real keys or tokens**):

```powershell
Copy-Item config\api_keys.json.example config\api_keys.json
Copy-Item .env.example .env
```

---

## API Configuration

1. Generate a Google Gemini API key from [Google AI Studio](https://aistudio.google.com/app/apikey).
2. Place your key inside `config/api_keys.json` (and/or `.env` as `GEMINI_API_KEY`):

```json
{
    "assistant_name": "Ultron",
    "gemini_api_key": "YOUR_GEMINI_API_KEY_HERE",
    "os_system": "windows",
    "provider": "gemini",
    "model": "models/gemini-3.1-flash-live-preview",
    "voice_profile": "Leda",
    "language": "ta-IN",
    "ultron_voice_warp": false,
    "user_name": "Boss",
    "camera_index": 0
}
```

3. **Optional Gmail OAuth:** If you want API-level Gmail automation in addition to browser Gmail control, place your Google Cloud Desktop OAuth client file in `config/gmail_credentials.json` (git-ignored) and complete OAuth sign-in on first Gmail API call.

---

## Running ULTRON

From the project root directory (containing `main.py`):

```powershell
python main.py
```

On startup, ULTRON initializes:
1. PyQt6 translucent window + 3D OpenGL Kawaii character renderer (`ui.py`).
2. Active Windows audio devices + Silero ONNX VAD + Gemini Live voice stream (`models/gemini-3.1-flash-live-preview`, `ta-IN`).
3. Dynamic action discovery (`73` active modules) and health verification for all **5 built-in MCP servers (`64` tools)**.
4. Local encrypted FastAPI remote dashboard (`https://<local-ip>:8000`).

To stop any active automation immediately, press **`Esc` twice (`Esc×2`)** or say **`"ULTRON STOP"`**.

---

## Configuration Guide

| Setting | Location | Description |
| :--- | :--- | :--- |
| **Default Response Language** | `config/api_keys.json` (`"language": "ta-IN"`) or spoken command | Defaults to Tamil (`ta-IN`); say *"Switch to English"* or *"Tamil-la pesu"* to switch live. |
| **Voice Profile & Warp** | `config/api_keys.json` (`"voice_profile"`, `"ultron_voice_warp"`) or Settings drawer | Default natural voice `Leda` with DSP warp disabled (`false`). |
| **Camera Index** | `config/api_keys.json` (`"camera_index": 0`) | Selects webcam index for MediaPipe Hand/Face/Eye tracking. |
| **MCP Servers** | `config/mcp_servers.json` | Enables/configures the 5 built-in stdio MCP servers and optional external MCP bridges. |
| **Local Wake Word** | Settings drawer → Wake Word (opt-in `pip install openwakeword`) | Optional offline wake-word detection; disabled by default to keep base installs lightweight. |

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`agent-browser` command not found** | Node global npm bin folder not in Windows `PATH` | Run `npm install -g agent-browser`, reopen PowerShell, and confirm `agent-browser --version` prints `0.45.1` (or newer). |
| **No microphone input or silence** | Windows default audio host API muted or exclusive-mode locked | ULTRON auto-probes DirectSound/MME in `core/audio_devices.py`; check Windows Privacy → Microphone and disable exclusive mode in Sound settings. |
| **Gemini Live connection fails** | Missing/invalid API key or quota limit | Verify `gemini_api_key` in `config/api_keys.json` (no trailing spaces) and confirm network access to `generativelanguage.googleapis.com`. |
| **High RAM usage on 8 GB laptop** | Multiple user Chrome profiles + extra tabs open simultaneously | Close unused Chrome windows before starting autonomous workflows; ULTRON reuses one persistent browser profile and bounds research tabs to `<= 3`. |
| **Website shows `Access Denied` / CAPTCHA** | External CDN WAF (e.g., Akamai on Meesho/IRCTC/BookMyShow) | ULTRON intentionally stops and informs you instead of bypassing security controls. Complete verification directly in the visible browser window. |
| **Camera tracking fails to start** | Webcam held by another application or blocked by Windows Privacy | Close Zoom/Teams/Camera apps, enable desktop camera access, and verify `camera_index` in `config/api_keys.json`. |

---

## Testing

ULTRON strictly distinguishes **local mock/unit verification** from **live production website/hardware verification**.

### Syntax & Core Compilation Check
```powershell
python -m py_compile main.py ui.py actions/autonomous_browser.py core/autonomous_browser_engine.py core/browser_workflows.py core/browser_form_engine.py core/browser_interaction_engine.py
```

### Verification Summary
- **Local Automated Regression Suites (Phases 1–5):** Verified deterministic scrolling/mouse/keyboard contracts, multi-section Google Forms fixture fields, e-commerce/food mock suites (`11/11 PASS`, `orders_placed=0`), travel/movie/deep-research fixtures, single-owner browser lock, duplicate dispatch guards, and RAM/process cleanup.
- **Live Non-Destructive Real-World Tests (Tests 1–5):**
  - **TEST 1 (Live Google Forms):** Checkbox selection (including *"Record email"*), field editing, contextual scrolling, refresh/clear/refill, and required-field validation — **PASS**.
  - **TEST 2 (Live Flipkart Search & Comparison):** 5 distinct mobile phones strictly under ₹30,000 verified across individual product pages — **PASS**.
  - **TEST 3 (Live Flipkart Add-to-Cart, Login & Checkout Prep):** Exact PID/variant verification, cart removal/quantity, login handoff, saved/new delivery address, SuperCoins toggle, stopping safely at payment — **PASS**.
  - **TEST 4 (Live Multi-Store E-Commerce):** Amazon & Shopsy **PASS**; Meesho Akamai WAF honestly detected without bypass.
  - **TEST 5 (Live 4-App Food & Grocery):** Zomato, Swiggy, Blinkit, and Zepto verified live with zero-reload follow-ups (`0.78–2.86 s`), cart verification, and pre-payment handoff (`orders_placed=0`) — **PASS**.
- **Existing Desktop Module Live Checks:** Gemini Live Tamil/English switching, Silero VAD, 3D Kawaii lip-sync, 5 MCP server health checks, YouTube `skip_ad()` UIA + WinRT OCR, Gmail compose/edit, and Paint vector drawing — **PASS**.

---

## Known Limitations

Honest engineering constraints currently documented in ULTRON:

1. **External WAF & Anti-Bot Portals:** Websites enforcing strict CDN/bot protection (Meesho Akamai WAF, IRCTC, BookMyShow) may block automated sessions. ULTRON reports these blocks transparently and hands interaction to the user rather than attempting bypasses.
2. **Pending Live Tests (Tests 6–8):** Travel/movie live validation on accessible portals (TEST 6), non-Google third-party public forms (TEST 7), and cross-workflow interruption stress testing (TEST 8) have passed local fixtures and remain scheduled for live validation (see [ROADMAP.md](ROADMAP.md)).
3. **Blinkit Live Location/Login Flow:** Live Blinkit sessions require user location/login completion before cart checkout; smooth post-location handoff polish is tracked on the roadmap.
4. **Windows-Primary OS Automation:** Native UIA (`OpenSky`), Win32 hooks (`Esc×2`), WinRT OCR, and `pycaw` audio control target Windows 11; Linux/macOS support is partial.
5. **Inherited Unverified Optional Modules:** Legacy upstream plugins such as `android_bridge.py` (ADB), `iot_overlord.py` (Home Assistant/Tuya), and `meeting_scribe.py` require external hardware/setup and are marked `NOT VERIFIED` in [FEATURE_CATALOGUE.md](FEATURE_CATALOGUE.md).
6. **Licensing & Asset Provenance Review:** Repository-wide licensing (specifically `PyQt6` GPLv3 compatibility) and third-party provenance confirmation for raw `.blend` / drawing reference sheets are documented in [LICENSE_REVIEW.md](LICENSE_REVIEW.md) for final review. *(All inherited MCU Ultron artwork and legacy `jarvis.ico` icons have already been replaced with ULTRON's original Kawaii character.)*

---

## Roadmap

Planned milestones—including Live Tests 6–8, Blinkit checkout polish, root license finalization, inherited artwork cleanup, and GitHub Actions CI—are tracked in **[ROADMAP.md](ROADMAP.md)**.

---

## Screenshots & Demonstrations

### 1. ULTRON Minimalist Glassmorphism Interface (3D Kawaii Character Live)
<div align="center">
<img src="docs/assets/ultron_ui_dark.png" alt="ULTRON Desktop UI with 3D Kawaii Character and Audio Visualizer" width="90%" />
</div>

*Maximized ULTRON desktop window displaying the centered 3D OpenGL Kawaii character, live `Online` status badge, multi-color audio waveform visualizer, collapsed `Settings` / `Activity` side tabs, and translucent chat/voice input bar.*

---

### 2. Live Workspace — Settings Drawer & Activity Log
<div align="center">
<img src="docs/assets/ultron_ui_workspace.png" alt="ULTRON Settings Drawer and Live Activity Log" width="90%" />
</div>

*Expanded workspace showing the left `Settings` drawer (`Voice Synthesis`, `Appearance`, `Memory`, `Gmail`, and `About ULTRON`) alongside the right live `Activity Log` stream without obstructing the central 3D assistant.*

---

### 3. GitHub Repository Presentation Banner
<div align="center">
<img src="docs/assets/ultron_social_preview.png" alt="ULTRON – Intelligent AI Desktop Assistant Banner by Nithish" width="90%" />
</div>

---

## Open-Source Credits & Third-Party Acknowledgements

ULTRON builds responsibly on open-source software and preserves all upstream copyright and license obligations:

- **Upstream Foundation:** Originally forked/expanded from [AbuZar-Ansarii/Ultron](https://github.com/AbuZar-Ansarii/Ultron) (`Mohd Abuzar`, 101 baseline files at commit `1f16aa1`), then expanded by **Nithish** with `337` new modules/assets and `374` modified files.
- **Integrated Open-Source Components:** [Vercel Agent Browser](https://github.com/vercel-labs/agent-browser) (Apache-2.0), [OpenSky](https://github.com/saadkamal/opensky) (MIT), [Freefall](https://github.com/walidboulanouar/freefall) (MIT), [CryptoJS](https://github.com/brix/crypto-js) (MIT), [Silero VAD](https://github.com/snakers4/silero-vad) (MIT), and [MediaPipe](https://github.com/google-ai-edge/mediapipe) (Apache-2.0).

See complete attribution, original vs. third-party module breakdowns, and full license texts in:
- **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**
- **[CREDITS.md](CREDITS.md)**
- **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**

---

## License & Copyright Notice

```text
Copyright (c) 2026 Nithish.
Original ULTRON contributions, architectural enhancements, and modifications.
Third-party components and upstream code remain subject to their respective
licenses and copyright notices (see THIRD_PARTY_NOTICES.md).
```

> **License Review Note:** Because the upstream foundation did not include a committed root `LICENSE` file and ULTRON imports `PyQt6` and `edge-tts` (GPLv3), no root `LICENSE` file was assumed automatically. Please review **[LICENSE_REVIEW.md](LICENSE_REVIEW.md)** for full licensing analysis and compatibility notes before redistributing binaries or re-licensing.

---

## Developer Contact & GitHub Profile

- **Developer:** **Nithish** *(Third-Year B.Sc. Computer Science Student | Aspiring AI Engineer)*
- **GitHub Profile & Repository:** [https://github.com/Nithish598/astra](https://github.com/Nithish598/astra)
- **Contributions & Bug Reports:** See [CONTRIBUTING.md](CONTRIBUTING.md) or open an issue using the repository [Issue Templates](.github/ISSUE_TEMPLATE/bug_report.md).
