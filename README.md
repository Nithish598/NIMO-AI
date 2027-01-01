<div align="center">

<img src="docs/assets/nimo_ui_dark.png" alt="NIMO (நிமோ) — Your Intelligent AI Companion Running on Windows 11" width="100%" />

# NIMO (நிமோ)

### Your Intelligent AI Companion

*A Multimodal AI Companion for Intelligent Automation, Autonomous Web Interaction, Computer Vision, and Real-Time Voice Intelligence.*

[![Python](https://img.shields.io/badge/Python-3.11%E2%80%933.14-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Windows 11](https://img.shields.io/badge/Windows-11-0078D4?style=for-the-badge&logo=windows11&logoColor=white)](https://www.microsoft.com/windows)
[![PyQt6 + OpenGL](https://img.shields.io/badge/UI-PyQt6%20%2B%20OpenGL-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://www.riverbankcomputing.com/software/pyqt/)
[![Gemini Live](https://img.shields.io/badge/AI-Gemini%20Live-4285F4?style=for-the-badge&logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![MCP](https://img.shields.io/badge/MCP-5%20Servers%20%C2%B7%2064%20Tools-6D28D9?style=for-the-badge)](config/mcp_servers.json)
[![Features](https://img.shields.io/badge/Catalogue-150%20Features-EC4899?style=for-the-badge)](FEATURE_CATALOGUE.md)

[Overview](#overview) ·
[Capabilities](#core-capabilities) ·
[3D Interface](#3d-kawaii-assistant-interface) ·
[Architecture](#system-architecture) ·
[Tech Stack](#technology-stack) ·
[Feature Catalogue](FEATURE_CATALOGUE.md) ·
[Installation](#installation-guide-windows-11) ·
[Developer](#developer)

</div>

---

## Overview

**NIMO (நிமோ)** is a multimodal AI desktop companion engineered for Windows 11 by **Nithish**. It connects real-time conversational AI with deterministic web automation, native Windows desktop control, real-time computer vision, persistent local memory, and a live 3D OpenGL interface inside a single cohesive system.

*(Launch via `python nimo.py` or `python main.py`.)*

Designed for practical everyday workflows rather than isolated demos, **NIMO** interprets natural-language voice and text commands, plans multi-step operations across browsers and desktop applications, verifies execution outcomes through live DOM, UI Automation, and visual checks, and enforces explicit human-in-the-loop safety gates before sensitive actions.

---

## Core Capabilities

### 1. Multimodal AI Intelligence
**NIMO** combines real-time conversational streaming (`Gemini Live`) with structured intent recognition, multi-turn context management, and secondary REST LLM connectors (`core/gemini.py`, `core/llm_client.py`, `core/task_understanding_agent.py`). Requests are classified cleanly into direct responses, deterministic browser workflows, MCP tool calls, or native desktop actions.

### 2. Multilingual Voice Assistant
**NIMO** supports natural multilingual voice interaction with **English** as the primary documentation and presentation language alongside **Tamil**, **Tanglish**, and configurable language switching—subject to the configured AI model, voice provider, and language capabilities (`core/language_manager.py`, `core/voice_manager.py`). Full-duplex audio streaming combines **Silero ONNX VAD**, acoustic echo handling, instant barge-in interruption, and unified speech-queue management (`core/audio_preprocess.py`, `core/echo.py`, `core/tts.py`).

### 3. Autonomous Browser Agent
Powered by **Vercel Agent Browser** and **Playwright** (`core/agent_browser_client.py`, `core/autonomous_browser_engine.py`, `core/browser_interaction_engine.py`), **NIMO** operates live visible browser sessions using DOM and accessibility-tree inspection rather than brittle screen coordinates. It supports verified window scrolling, nested-container scrolling, horizontal scrolling, infinite scroll handling, SPA readiness waiting, and automatic recovery from stale elements or modal overlays.

### 4. Intelligent Web Form Automation
A website-independent form automation engine (`core/browser_form_engine.py`) dynamically inspects Google Forms and semantic web forms without hardcoding form URLs or field IDs. It handles short answers, paragraphs, radio buttons, checkboxes, dropdowns, ratings, linear scales, multiple-choice and checkbox grids, multi-section navigation (`Next` / `Back`), spelling corrections, clear-and-refill rebuilds, and pre-submission review gates.

### 5. E-Commerce Intelligence
Structured product research and shopping workflows (`core/browser_workflows.py`) support product search, strict budget filtering, multi-page specification comparison, exact product identity and variant verification, text and icon-based Add-to-Cart interaction, cart quantity updates, item removal, live cart verification, and interactive login/checkout handoff—stopping strictly before payment.

### 6. Food & Grocery Automation
Supports natural-language restaurant, dish, and instant-grocery workflows (`core/browser_workflows.py`) across platforms such as Zomato, Swiggy, Blinkit, and Zepto. **NIMO** compares ratings and prices, applies platform filters, manages cart quantities and removals, inspects delivery location prompts, pauses for user sign-in when required, and hands off cleanly at checkout.

### 7. Travel & Entertainment Workflows
Dedicated workflow modules (`core/browser_workflows.py`, `actions/flight_finder.py`) support train route, schedule, class, and fare inspection; flight schedule, fare, and baggage comparison; and movie discovery, cinema showtimes, and DOM/SVG seat-map inspection with manual handoff when opaque canvas layouts or portal verification checks appear.

### 8. Deep Web Research
Multi-website research (`core/browser_workflows.py`, `core/google_search_engine.py`, `core/web_intelligence.py`) opens bounded research tabs (`<= 3`), scrolls and extracts full dynamic page content beyond search snippets, parses HTML tables and structured details, attaches verified source URLs, highlights conflicting or missing information, and isolates untrusted web content against prompt injection.

### 9. Windows Desktop Automation
Native Windows 11 integration (`core/autonomous_computer_use.py`, `core/windows_system_control.py`, `core/file_explorer_agent.py`) combines an out-of-process C# **Windows UI Automation** helper (`vendor/windows-helper.cs`) with Win32 APIs (`pywin32`, `pywinauto`, `pyautogui`, `pycaw`, `psutil`) for application launching, window management, File Explorer operations, keyboard/mouse control, display settings, volume control, and live process monitoring.

### 10. Computer Vision & Gesture Control
Real-time webcam intelligence (`core/camera_tracking_manager.py`, `core/hand_tracking_mode.py`, `core/face_tracking_mode.py`, `core/eye_tracking_mode.py`) uses **OpenCV** and **MediaPipe** to enable hand tracking, face-pose navigation, and iris-based eye-gaze tracking—complete with **One Euro Filter** cursor stabilization (`core/precision_cursor_filter.py`), pinch clicks, gesture scrolling, and a 0.5-second visual gaze dwell ring.

### 11. 3D Kawaii Assistant Interface
At the center of NIMO's translucent **PyQt6** glassmorphism desktop UI (`ui.py`, `core/minimal_ui_widgets.py`) sits NIMO's original 3D Kawaii character rendered live via **QOpenGLWidget** (`core/kawaii_gl_renderer.py`, `core/kawaii_expressions.py`, `core/viseme.py`). The character responds dynamically with blinking, idle breathing, listening/thinking/speaking states, facial expressions, and real-time audio-driven jaw lip-sync.

### 12. Memory & Personalization
**NIMO** pairs local JSON personal memory and multi-turn conversation history (`memory/memory_manager.py`, `memory/conversation_history.py`) with a **20 GB configurable SQLite + FTS5 local memory database & storage manager** (`memory/nimo_memory_db.py`, `memory/storage_manager.py`, `actions/memory_control.py`) featuring SHA-256 backup/restore and the **Cerebro** local semantic knowledge graph (`memory/cerebro_graph.py`) for contextual recall across sessions.

### 13. MCP Tool Integration
A built-in **Model Context Protocol (MCP)** architecture (`core/mcp_manager.py`, `core/mcp_client.py`, `config/mcp_servers.json`) orchestrates **5 stdio MCP servers exposing 64 live tools** alongside **74 auto-discovered action modules** spanning workspace Git/SQLite/shell operations, Windows UIA desktop controls, Windows system settings, developer apps, and communication workflows.

### 14. Developer & Productivity Tools
Specialized desktop agents handle **Gmail** composition and editing (`core/gmail_browser_agent.py`, `core/gmail_agent.py`), **YouTube** playback and OCR-assisted ad skipping (`core/youtube_agent.py`), **WhatsApp Desktop** unread inspection (`core/whatsapp_inspector.py`), **Microsoft Paint** vector artwork (`core/paint_artist.py`), **VS Code** coding/debugging & online compiler execution (`core/coding_agent.py`, `core/online_compiler.py`), a FIDE **Chess** engine (`core/chess_engine.py`), and an encrypted **FastAPI** mobile companion dashboard (`dashboard/server.py`).

### 15. Security & Action Verification
Every consequential operation passes through independent postcondition verification (`core/action_verification_engine.py`), single-owner browser locking, duplicate-action and idempotency guards, a 4-layer safety gate (`core/safety_gate.py`), hardware-level double-tap **`Esc×2`** emergency stop, DPAPI credential storage (`core/secure_credentials.py`), and user-controlled login checkpoints. **NIMO** never captures passwords or OTPs, never bypasses CAPTCHA or authentication protections, and always stops before payments, final orders, real bookings, or unauthorized submissions.

---

## 3D Kawaii Assistant Interface

### Workspace View — Settings, `About NIMO` & Live Activity Log

<div align="center">
<img src="docs/assets/nimo_ui_workspace.png" alt="NIMO Desktop Workspace with Settings Drawer, About NIMO, and Live Activity Log" width="100%" />
</div>

*Live capture of NIMO's interactive workspace on Windows 11: centered real-time 3D OpenGL Kawaii character with luminous reflection and audio waveform, left Settings drawer (`Voice Synthesis`, `Appearance`, `Memory`, `Gmail`, `Performance & Hardware`, `Gemini API Key`, and `About NIMO`), and right real-time Activity Log.*

### Frosted Light Theme Mode

<div align="center">
<img src="docs/assets/nimo_ui_light.png" alt="NIMO Desktop Interface in Light Theme Mode" width="100%" />
</div>

*NIMO running in Light Theme mode with frosted glassmorphism controls, live `Online` indicator, multi-color audio waveform, and radiant 3D Kawaii presence.*

---

## System Architecture

```mermaid
flowchart TD
    USER["User Input (Voice, Text, Webcam Gestures, Mobile Dashboard)"]
    VUI["Voice & Text Interface (core/audio_devices.py, Silero VAD, ui.py)"]
    AI["Gemini Live & LLM Intelligence (core/gemini.py, core/llm_client.py, core/language_manager.py)"]
    INTENT["Intent Recognition (core/task_understanding_agent.py, core/intelligence_classifier.py)"]
    ROUTER["Intelligent Router & Orchestrator (core/intelligent_router.py, core/task_orchestrator.py)"]

    BROWSER["Autonomous Browser Engine (core/autonomous_browser_engine.py, Vercel Agent Browser, Workflows & Forms)"]
    DESKTOP["Desktop Automation (core/autonomous_computer_use.py, Windows UIA, App Agents)"]
    CV["Computer Vision (core/camera_tracking_manager.py, OpenCV, MediaPipe Hand/Face/Eye)"]
    MCP["MCP Tool Layer (core/mcp_manager.py, 5 Built-In MCP Servers, 64 Tools)"]
    MEM["Memory System (memory/memory_manager.py, SQLite FTS5, Cerebro Graph)"]

    VERIFY["Action Verification (core/action_verification_engine.py, DOM & UIA Checks)"]
    SAFE["Safety & Authorization (core/safety_gate.py, Login Checkpoints, Esc x2 Stop)"]
    UI3D["3D Kawaii User Interface (ui.py, core/kawaii_gl_renderer.py, core/minimal_ui_widgets.py)"]
    AUDIO["Audio Output & Lip-Sync (core/voice_manager.py, core/tts.py, core/viseme.py)"]

    USER --> VUI
    USER --> CV
    VUI --> AI
    AI --> INTENT
    INTENT --> ROUTER
    ROUTER <--> MEM
    ROUTER --> BROWSER
    ROUTER --> DESKTOP
    ROUTER --> MCP
    CV --> UI3D
    CV --> DESKTOP
    BROWSER --> VERIFY
    DESKTOP --> VERIFY
    MCP --> VERIFY
    VERIFY --> SAFE
    SAFE --> ROUTER
    ROUTER --> AI
    AI --> AUDIO
    AUDIO --> UI3D
```

---

## Feature Catalogue Summary (F-001 to F-150)

NIMO's capabilities are documented across **150 ordered, source-verified feature entries (`F-001` – `F-150`)** in **[FEATURE_CATALOGUE.md](FEATURE_CATALOGUE.md)**, each mapped to real repository modules and honest verification status (`Live Verified`, `Tested Locally`, or `Implemented`).

| # | Category | Feature IDs | Focus Area |
| :---: | :--- | :---: | :--- |
| **1** | AI Conversation & Intelligence | `F-001` – `F-010` | Gemini Live streaming, intent classification, multi-turn context, LLM fallback |
| **2** | Multilingual Voice Intelligence | `F-011` – `F-020` | Multilingual voice, English/Tamil/Tanglish, language switching, barge-in |
| **3** | Voice & Audio Engineering | `F-021` – `F-030` | Real-time PCM streaming, Silero ONNX VAD, echo handling, real-time lip-sync |
| **4** | 3D Kawaii Assistant UI | `F-031` – `F-040` | 3D OpenGL rendering, blinking, breathing, expressions, jaw animation, glass UI |
| **5** | Autonomous Browser Engine | `F-041` – `F-050` | Agent Browser sessions, DOM/a11y tree, nested/horizontal/infinite scroll |
| **6** | Intelligent Form Automation | `F-051` – `F-060` | Google Forms fields, checkboxes, ratings, grids, multi-section & validation |
| **7** | E-Commerce Intelligence | `F-061` – `F-070` | Product search, comparison, budget filtering, variants, cart & checkout handoff |
| **8** | Food & Grocery Automation | `F-071` – `F-080` | Restaurant/dish/grocery search, filters, quantity, location & cart verification |
| **9** | Travel & Entertainment | `F-081` – `F-090` | Train & flight search/comparison, baggage extraction, movie seat-map inspection |
| **10** | Deep Web Research | `F-091` – `F-100` | Multi-website/multi-tab reading, structured extraction, conflict & injection checks |
| **11** | Windows Desktop Automation | `F-101` – `F-110` | App launching, window/Explorer control, Win32/UIA input, display, volume, processes |
| **12** | Computer Vision & Gesture Control | `F-111` – `F-120` | OpenCV, MediaPipe Hand/Face/Eye/Iris tracking, One Euro filter, pinch & dwell click |
| **13** | Memory & Personalization | `F-121` – `F-130` | Personal memory, conversation history, SQLite, FTS5 search, Cerebro graph |
| **14** | MCP, Developer & Productivity Tools | `F-131` – `F-140` | 5 built-in MCP servers (64 tools), Gmail, YouTube, WhatsApp, Paint, Coding, Chess |
| **15** | Security, Reliability & System Engineering | `F-141` – `F-150` | Verification engine, single-owner lock, idempotency, login gates, `Esc×2` stop, cleanup |

> Explore all 150 verified entries with exact source module mappings in **[FEATURE_CATALOGUE.md](FEATURE_CATALOGUE.md)**.

---

## Technology Stack

<div align="center">

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-F7DF1E?style=flat-square&logo=javascript&logoColor=black)
![C#](https://img.shields.io/badge/C%23-239120?style=flat-square&logo=csharp&logoColor=white)
![HTML5](https://img.shields.io/badge/HTML5-E34F26?style=flat-square&logo=html5&logoColor=white)
![CSS3](https://img.shields.io/badge/CSS3-1572B6?style=flat-square&logo=css3&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite%20%2B%20FTS5-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Gemini Live](https://img.shields.io/badge/Gemini%20Live-4285F4?style=flat-square&logo=googlegemini&logoColor=white)
![PyQt6](https://img.shields.io/badge/PyQt6-41CD52?style=flat-square&logo=qt&logoColor=white)
![OpenGL](https://img.shields.io/badge/OpenGL-5586A4?style=flat-square&logo=opengl&logoColor=white)
![OpenCV](https://img.shields.io/badge/OpenCV-5C3EE8?style=flat-square&logo=opencv&logoColor=white)
![MediaPipe](https://img.shields.io/badge/MediaPipe-0097A7?style=flat-square&logo=google&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-2EAD33?style=flat-square&logo=playwright&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![ONNX Runtime](https://img.shields.io/badge/ONNX%20Runtime-005CED?style=flat-square&logo=onnx&logoColor=white)
![NumPy](https://img.shields.io/badge/NumPy-013243?style=flat-square&logo=numpy&logoColor=white)
![MCP](https://img.shields.io/badge/Model%20Context%20Protocol-6D28D9?style=flat-square)

</div>

Every technology below is verified directly against the repository's source files, imports, and configuration manifests:

| Category | Verified Technologies |
| :--- | :--- |
| **Programming Languages** | Python (`206` files), JavaScript (browser DOM evaluation & dashboard client), C# (Windows UIA helper), HTML, CSS, SQL |
| **Artificial Intelligence & Generative AI** | Google Gemini Live, Gemini API (`google-genai`), Multimodal AI, Agentic AI Architecture, Natural Language Processing, Speech Recognition, Text-to-Speech, Context Management |
| **Desktop Application Development** | PyQt6, Qt (`QOpenGLWidget`, QtMultimedia), OpenGL, NumPy, Native Windows 11 Desktop Integration |
| **Browser Automation** | Vercel Agent Browser CLI, Playwright, Browser DOM Interaction, Accessibility Tree Snapshots, Persistent Session & CDP Management, BeautifulSoup4 |
| **Computer Vision** | OpenCV (`cv2`), MediaPipe (Hand & Face Landmarker models), Image Processing, Hand/Face/Eye Tracking, Iris Gaze Estimation, Windows WinRT OCR, Tesseract OCR (`pytesseract`), MSS Screen Capture, Pillow |
| **Voice & Audio Engineering** | Silero VAD (`silero_vad.onnx`), ONNX Runtime (`onnxruntime`), `sounddevice`, `SpeechRecognition`, `edge-tts`, `miniaudio`, `pyttsx3`, Audio Preprocessing, Acoustic Echo Suppression, Real-Time Viseme Lip-Sync |
| **Windows Automation** | Win32 APIs (`pywin32`, `ctypes`, `comtypes`), Windows UI Automation (C# helper + `pywinauto`), `pyautogui`, `pycaw`, `psutil`, `wmi`, `send2trash`, System & Process Monitoring |
| **Backend & APIs** | FastAPI, Uvicorn, REST APIs (`requests`), HTTP/HTTPS Serving, WebSockets (Gemini Live, Chrome CDP, Remote Dashboard), AES-256 Encryption (`cryptography`) |
| **Database & Memory** | SQLite, SQLite FTS5 Full-Text Search, JSON Persistence, Cerebro Local Knowledge Graph, TF-IDF Semantic Retrieval |
| **MCP & Tool Integration** | Model Context Protocol (stdio), 5 Built-In MCP Servers (64 tools) for Workspace, Desktop UIA, Windows System, Dev/Creative Apps, and Communications |
| **Security & Reliability** | User-Controlled Login Checkpoints, Explicit Authorization Gates, 4-Layer Safety Gate, Hardware `Esc×2` Emergency Stop, Independent Action Verification, Idempotency Guards, Automated Resource Cleanup |
| **Development Tools** | Git, GitHub, VS Code Workspace Integration, Node.js, npm, pip, Python Virtual Environments |

---

## Project Structure

```text
NIMO/
├── nimo.py                      # Official NIMO (நிமோ) desktop launcher
├── main.py                      # Application bootstrap, Gemini Live voice loop & orchestration
├── ui.py                        # PyQt6 translucent window, HUD & desktop integration
├── setup.py                     # Guided dependency & browser setup utility
├── requirements.txt             # Python package manifest
├── .env.example                 # Safe environment variable template
├── actions/                     # Dynamic action modules (74 active auto-discovered tools)
├── core/                        # Core AI, browser, vision, voice, UI & verification engines
│   └── mcp_servers/             # 5 built-in stdio MCP servers (64 live tools)
├── config/
│   ├── api_keys.json.example    # Safe configuration template
│   ├── mcp_servers.json         # MCP server configuration
│   ├── nimo.ico                 # Application icon
│   └── models/                  # Silero VAD ONNX & MediaPipe Hand/Face task models
├── dashboard/                   # Encrypted FastAPI + Uvicorn remote mobile dashboard
├── memory/                      # Local personal memory, SQLite+FTS5 & Cerebro graph
├── assets/kawaii/               # Original 3D Kawaii character mesh & render cache
├── docs/assets/                 # README banners, character showcase & UI screenshots
├── FEATURE_CATALOGUE.md         # Ordered 150-feature verified catalogue (F-001 to F-150)
├── CHANGELOG.md                 # Engineering changelog
├── ROADMAP.md                   # Upcoming development roadmap
└── CONTRIBUTING.md              # Contribution & verification guidelines
```

---

## Installation Guide (Windows 11)

### Prerequisites
- **Operating System:** Windows 11 (64-bit)
- **Python:** Python `3.11` – `3.14`
- **Node.js & npm:** Node.js `18+` (for the Vercel `agent-browser` CLI)
- **Browser:** Google Chrome
- **Hardware:** Microphone enabled (webcam optional for computer-vision tracking)

### 1. Clone the Repository
```powershell
git clone https://github.com/Nithish598/NIMO-AI.git
cd NIMO-AI
```

### 2. Create & Activate a Virtual Environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

### 3. Install Python & Browser Dependencies
Run the guided setup script (installs `requirements.txt` + Playwright Chromium/Firefox):
```powershell
python setup.py
```
And install the Node-based browser automation CLI:
```powershell
npm install -g agent-browser
agent-browser --version
```
*(Or manually: `pip install -r requirements.txt` followed by `python -m playwright install chromium`.)*

### 4. Configure & Activate Your Gemini API Key

**Option A — Recommended (In-App Activation, Encrypted Windows DPAPI):**
1. Launch NIMO directly (`python main.py` or `python nimo.py`). NIMO stays calmly offline until activated.
2. Open **⚙ Settings → Gemini API Key**.
3. Paste your key from [Google AI Studio](https://aistudio.google.com/app/apikey) and click **`ACTIVATE NIMO`**.

**Option B — Config File or `.env` Setup:**
Copy the safe configuration templates (target files are git-ignored—never commit real API keys or tokens):

```powershell
Copy-Item config\api_keys.json.example config\api_keys.json
Copy-Item .env.example .env
```

Set `GEMINI_API_KEY` inside `.env` (or `"gemini_api_key"` inside `config/api_keys.json`):

```json
{
    "assistant_name": "NIMO",
    "gemini_api_key": "YOUR_GEMINI_API_KEY_HERE",
    "os_system": "windows",
    "ai_provider": "gemini",
    "ai_model": "models/gemini-3.1-flash-live-preview",
    "tts_backend": "gemini_live",
    "voice_name": "Leda",
    "response_language": "en",
    "proactive_audio": false,
    "nimo_voice_warp": false,
    "wake_word_enabled": false,
    "user_name": "Boss",
    "camera_index": 0
}
```
> If you launch cleanly first and paste the key in **Settings → Gemini API Key → `ACTIVATE NIMO`**, NIMO automatically encrypts it using Windows DPAPI and configures Gemini Live (`models/gemini-3.1-flash-live-preview`, `Leda` voice) for you.

### 5. Enable Windows Permissions
- **Microphone:** *Settings → Privacy & security → Microphone* → Allow desktop apps to access your microphone.
- **Camera (optional):** *Settings → Privacy & security → Camera* → Allow desktop apps to access your camera.

### 6. Run NIMO
```powershell
python main.py
```
*(Or `python nimo.py` — both launch NIMO with the exact same configuration and runtime.)*

Press **`Esc` twice (`Esc×2`)** or say **`"Goodbye NIMO"`** to stop automation or exit cleanly.

### Troubleshooting

| Issue | Resolution |
| :--- | :--- |
| **NIMO starts Offline / asks to activate** | Open **⚙ Settings → Gemini API Key**, paste your Gemini API key, and click **`ACTIVATE NIMO`**. Wait until the indicator transitions from Connecting to online. |
| **`agent-browser` not recognized** | Run `npm install -g agent-browser`, restart PowerShell so global npm binaries are on `PATH`, and confirm with `agent-browser --version`. |
| **Microphone not capturing or noisy room pickup** | Verify Windows Privacy → Microphone permissions and ensure your input device is not exclusively locked by another app. NIMO uses Silero VAD + adaptive noise gating; mute via the mic button whenever needed. |
| **Gemini connection error on activation** | Ensure your key is valid in Google AI Studio with no extra whitespace, and confirm `"ai_provider": "gemini"` and `"ai_model": "models/gemini-3.1-flash-live-preview"` (default) with outbound HTTPS/WebSocket access enabled. |
| **Camera tracking does not open** | Close other apps using the webcam and adjust `"camera_index"` (`0`, `1`, …) in `config/api_keys.json`. |
| **Website prompts for login or CAPTCHA** | Complete verification directly in the visible Chrome window; **NIMO** pauses safely and resumes from its checkpoint once authenticated. |

---

## Developer

**Nithish**  
Third-Year B.Sc. Computer Science Student · Aspiring AI Engineer

**Technical Interests:** Artificial Intelligence · Generative AI · Agentic AI · Autonomous AI Agents · Python Development · Machine Learning · Deep Learning · Natural Language Processing · Computer Vision · Multimodal AI · Intelligent Automation · Human-Computer Interaction · Software Engineering

**GitHub:** [github.com/Nithish598/NIMO-AI](https://github.com/Nithish598/NIMO-AI)

---

<div align="center">

```text
Copyright © 2026 Nithish.
NIMO (நிமோ) — Your Intelligent AI Companion.
```

</div>
