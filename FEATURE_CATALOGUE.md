# ULTRON — Feature Catalogue (F-001 to F-150)

> **Project:** ULTRON — Intelligent AI Desktop Assistant  
> **Developer:** Nithish ([github.com/Nithish598/astra](https://github.com/Nithish598/astra))  
> **Catalogue Structure:** 150 source-verified entries organized across 15 engineering categories (10 entries per category).

---

## Verification Status Definitions

| Status | Meaning |
| :--- | :--- |
| **`Live Verified`** | Executed and verified end-to-end against live applications, websites, OS APIs, or audio/camera hardware. |
| **`Tested Locally`** | Verified via repeatable automated test suites against local fixtures, mock HTTP servers, or deterministic unit harnesses. |
| **`Implemented`** | Implemented in repository source code and wired into the runtime architecture, without a dedicated live end-to-end run log. |

---

## Category Index

| # | Category | Feature Range | Entries |
| :---: | :--- | :---: | :---: |
| **1** | [AI Conversation & Intelligence](#category-1--ai-conversation--intelligence) | `F-001` – `F-010` | 10 |
| **2** | [Multilingual Voice Intelligence](#category-2--multilingual-voice-intelligence) | `F-011` – `F-020` | 10 |
| **3** | [Voice & Audio Engineering](#category-3--voice--audio-engineering) | `F-021` – `F-030` | 10 |
| **4** | [3D Kawaii Assistant UI](#category-4--3d-kawaii-assistant-ui) | `F-031` – `F-040` | 10 |
| **5** | [Autonomous Browser Engine](#category-5--autonomous-browser-engine) | `F-041` – `F-050` | 10 |
| **6** | [Intelligent Form Automation](#category-6--intelligent-form-automation) | `F-051` – `F-060` | 10 |
| **7** | [E-Commerce Intelligence](#category-7--e-commerce-intelligence) | `F-061` – `F-070` | 10 |
| **8** | [Food & Grocery Automation](#category-8--food--grocery-automation) | `F-071` – `F-080` | 10 |
| **9** | [Travel & Entertainment](#category-9--travel--entertainment) | `F-081` – `F-090` | 10 |
| **10** | [Deep Web Research](#category-10--deep-web-research) | `F-091` – `F-100` | 10 |
| **11** | [Windows Desktop Automation](#category-11--windows-desktop-automation) | `F-101` – `F-110` | 10 |
| **12** | [Computer Vision & Gesture Control](#category-12--computer-vision--gesture-control) | `F-111` – `F-120` | 10 |
| **13** | [Memory & Personalization](#category-13--memory--personalization) | `F-121` – `F-130` | 10 |
| **14** | [MCP, Developer & Productivity Tools](#category-14--mcp-developer--productivity-tools) | `F-131` – `F-140` | 10 |
| **15** | [Security, Reliability & System Engineering](#category-15--security-reliability--system-engineering) | `F-141` – `F-150` | 10 |
| | **Total Verified Entries** | **`F-001` – `F-150`** | **150** |

---

## Category 1 — AI Conversation & Intelligence

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-001** | Multimodal AI Conversation | Unified voice, text, screen-context, and webcam conversational interaction inside one assistant session. | `main.py`, `core/gemini.py` | `Live Verified` |
| **F-002** | Gemini Live Integration | Persistent bidirectional streaming connection to Gemini Live with session resumption across reconnects. | `main.py`, `core/gemini.py` | `Live Verified` |
| **F-003** | Real-Time Conversational Processing | Low-latency streaming turn loop coordinating audio input, tool calls, and spoken/text output. | `main.py`, `core/voice_turn_buffer.py` | `Live Verified` |
| **F-004** | Multi-Turn Context Management | Preserves active task state, follow-up references, and prior dialogue turns across chained commands. | `main.py`, `memory/conversation_history.py` | `Live Verified` |
| **F-005** | Intelligent Intent Recognition | Classifies incoming requests into deterministic tool workflows, MCP operations, or direct conversation. | `core/task_understanding_agent.py`, `core/intelligence_classifier.py` | `Live Verified` |
| **F-006** | Natural Language Understanding | Parses free-form spoken and typed user instructions into structured parameters, budgets, and targets. | `core/intelligent_router.py`, `core/windows_command_parser.py` | `Live Verified` |
| **F-007** | AI Response Generation | Produces concise, action-grounded responses constrained by verified execution outcomes. | `main.py`, `core/gemini.py`, `core/prompt.txt` | `Live Verified` |
| **F-008** | Context-Aware Assistant | Combines active application state, saved preferences, and session memory during task execution. | `main.py`, `core/task_orchestrator.py`, `actions/proactive.py` | `Live Verified` |
| **F-009** | LLM Integration | Supports Gemini Live alongside REST Gemini APIs for secondary planning, summarization, and vision reasoning. | `core/llm_client.py`, `core/gemini.py` | `Live Verified` |
| **F-010** | Conversational Fallback Engine | Optional secondary connector supporting OpenAI-compatible and local Ollama endpoints outside Gemini Live. | `core/llm_client.py` | `Implemented` |

---

## Category 2 — Multilingual Voice Intelligence

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-011** | Multilingual Voice Interaction | Understands and responds across multiple languages depending on the configured model and voice profile. | `core/language_manager.py`, `main.py` | `Live Verified` |
| **F-012** | Speech Recognition | Secondary multilingual speech-to-text helper supporting offline and online transcription paths. | `core/multilingual_stt.py`, `core/stt.py` | `Implemented` |
| **F-013** | Text-to-Speech | Multi-engine speech synthesis combining Gemini Live audio, neural Edge TTS streaming, and SAPI5 fallback. | `core/tts.py`, `core/voice_manager.py`, `actions/voice_matrix.py` | `Tested Locally` |
| **F-014** | Tamil Language Understanding | Understands natural spoken Tamil queries and maps Tamil intents into structured desktop and browser actions. | `core/language_manager.py`, `core/browser_workflows.py` | `Live Verified` |
| **F-015** | English Language Interaction | Full conversational, voice, and command-execution support in English across all assistant workflows. | `core/language_manager.py`, `actions/language_control.py` | `Live Verified` |
| **F-016** | Tanglish Command Understanding | Accurately interprets mixed Tamil-English (Tanglish) phrasing for web search, shopping, messaging, and OS tasks. | `core/language_manager.py`, `core/whatsapp_intent_guard.py`, `core/browser_workflows.py` | `Live Verified` |
| **F-017** | Language Switching | Switches active response language cleanly on user request and persists preference across sessions. | `actions/language_control.py`, `core/language_manager.py` | `Live Verified` |
| **F-018** | Voice Activity Detection | Distinguishes genuine user speech from ambient room noise before streaming audio frames. | `core/audio_preprocess.py`, `config/models/silero_vad.onnx` | `Live Verified` |
| **F-019** | Voice Interruption and Barge-In | Immediately halts active assistant playback when the user speaks or triggers the interrupt control. | `main.py`, `ui.py`, `core/voice_manager.py` | `Live Verified` |
| **F-020** | Unified Voice Management | Routes all speech requests through a single non-overlapping voice identity and playback controller. | `core/voice_manager.py`, `core/hybrid_voice_engine.py` | `Live Verified` |

---

## Category 3 — Voice & Audio Engineering

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-021** | Real-Time Audio Streaming | Full-duplex PCM microphone capture and low-latency speaker output streaming via `sounddevice`. | `main.py`, `core/audio_devices.py` | `Live Verified` |
| **F-022** | Microphone Device Management | Automatically selects active Windows DirectSound/MME endpoints and provides in-app device selection. | `core/audio_devices.py`, `ui.py` | `Live Verified` |
| **F-023** | Audio Preprocessing | Normalizes, frames, and filters live microphone PCM audio prior to voice activity and cloud streaming. | `core/audio_preprocess.py` | `Live Verified` |
| **F-024** | Acoustic Echo Handling | Measures output playback latency and applies dynamic echo-tail suppression to prevent self-triggering. | `core/echo.py`, `main.py` | `Live Verified` |
| **F-025** | Silero VAD Integration | Runs the bundled local Silero neural voice activity detector (`silero_vad.onnx`) on live audio streams. | `core/audio_preprocess.py`, `config/models/silero_vad.onnx` | `Live Verified` |
| **F-026** | ONNX Audio Inference | Executes local neural VAD inference on CPU via `onnxruntime` without cloud overhead. | `core/audio_preprocess.py`, `config/models/silero_vad.onnx` | `Live Verified` |
| **F-027** | Voice Queue Management | Serializes queued speech utterances with duplicate-message suppression and clean queue flushing. | `core/voice_manager.py` | `Live Verified` |
| **F-028** | Audio Playback Management | Streams decoded output audio cleanly through `sounddevice` and `miniaudio` without thread contention. | `main.py`, `core/tts.py`, `core/audio_devices.py` | `Live Verified` |
| **F-029** | Speech Synchronization | Coordinates live speech chunks, UI status pills, waveform bars, and animation state transitions. | `core/viseme.py`, `core/voice_manager.py`, `main.py` | `Live Verified` |
| **F-030** | Real-Time Lip Synchronization | Extracts live speech energy and viseme frames to articulate the 3D character's mouth in sync with voice output. | `core/viseme.py`, `core/kawaii_gl_renderer.py`, `ui.py` | `Live Verified` |

---

## Category 4 — 3D Kawaii Assistant UI

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-031** | Original 3D Kawaii Character | Loads ULTRON's original 3D Kawaii character mesh and textures directly from the repository `.blend` asset. | `assets/kawaii/White_Emoji_Expressive_Character_Colored.blend`, `core/blend_loader.py` | `Live Verified` |
| **F-032** | OpenGL Character Rendering | Renders the 3D character in real time inside a hardware-accelerated PyQt6 `QOpenGLWidget`. | `core/kawaii_gl_renderer.py`, `core/kawaii_avatar.py` | `Live Verified` |
| **F-033** | Animated Character Expressions | Blends 3D shape-key facial expressions (happy, curious, surprised, sleepy, sad, singing) dynamically. | `core/kawaii_expressions.py`, `actions/kawaii_expression.py` | `Live Verified` |
| **F-034** | Eye Blinking Animation | Performs natural randomized blinking transitions with smooth eyelid closure curves. | `core/kawaii_expressions.py`, `core/kawaii_gl_renderer.py` | `Live Verified` |
| **F-035** | Idle Breathing Animation | Subtle procedural floating and breathing motion keeps the assistant alive while idle. | `core/kawaii_expressions.py`, `core/kawaii_gl_renderer.py` | `Live Verified` |
| **F-036** | Listening State Animation | Displays attentive eye/posture animation and live listening indicator when microphone input is active. | `core/kawaii_expressions.py`, `ui.py` | `Live Verified` |
| **F-037** | Thinking State Animation | Shifts visual expression and status indicators cleanly during model reasoning and multi-step tool execution. | `core/kawaii_expressions.py`, `ui.py` | `Live Verified` |
| **F-038** | Speaking State Animation | Synchronizes expressive facial motion, head sway, and neon audio waveform while speaking. | `core/kawaii_expressions.py`, `ui.py` | `Live Verified` |
| **F-039** | Audio-Driven Jaw Animation | Maps real-time vocal amplitude and viseme cues to smooth 3D mouth and jaw openness. | `core/viseme.py`, `core/kawaii_gl_renderer.py`, `ui.py` | `Live Verified` |
| **F-040** | Interactive Desktop Interface | Translucent PyQt6 glassmorphism desktop window with Dark/Light themes, chat bar, Settings drawer, and Activity Log. | `ui.py`, `core/minimal_ui_widgets.py` | `Live Verified` |

---

## Category 5 — Autonomous Browser Engine

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-041** | Autonomous Browser Control | Executes multi-step observe–understand–act–verify web workflows using the Vercel Agent Browser CLI and Playwright. | `actions/autonomous_browser.py`, `core/autonomous_browser_engine.py` | `Live Verified` |
| **F-042** | Browser Session Management | Reuses a persistent interactive Chrome profile, supports CDP attachment, and isolates research sessions. | `core/agent_browser_client.py`, `core/chrome_cdp_bridge.py` | `Live Verified` |
| **F-043** | Intelligent Web Navigation | Navigates URLs, handles SPA hydration and page-load readiness, and avoids unnecessary reloads on active pages. | `core/autonomous_browser_engine.py`, `core/agent_browser_client.py` | `Live Verified` |
| **F-044** | DOM-Based Interaction | Performs deterministic clicks, typing, selection, and state inspection directly through live DOM evaluation. | `core/browser_interaction_engine.py`, `core/agent_browser_client.py` | `Live Verified` |
| **F-045** | Accessibility Tree Inspection | Extracts compact semantic accessibility snapshots and interactive element refs (`@e1`, `@e2`) for targeting. | `core/autonomous_browser_engine.py`, `core/agent_browser_client.py` | `Live Verified` |
| **F-046** | Automated Scrolling | Executes window scrolling with verified before/after `scrollY` delta checks. | `core/browser_interaction_engine.py` | `Live Verified` |
| **F-047** | Nested Container Scrolling | Detects the deepest scrollable ancestor container (`overflow-y: auto/scroll`) instead of scrolling the wrong container. | `core/browser_interaction_engine.py` | `Tested Locally` |
| **F-048** | Horizontal Scrolling | Performs verified horizontal `scrollLeft` scrolling across wide tables and product carousels. | `core/browser_interaction_engine.py` | `Tested Locally` |
| **F-049** | Infinite Scroll Handling | Scrolls lazy-loaded feeds while tracking newly appended DOM items and terminating cleanly at feed bottom. | `core/browser_interaction_engine.py` | `Tested Locally` |
| **F-050** | Browser Action Verification | Enforces Precondition → Execute → Postcondition → Verify → Recover checks on every browser interaction. | `core/browser_interaction_engine.py`, `core/autonomous_browser_engine.py` | `Live Verified` |

---

## Category 6 — Intelligent Form Automation

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-051** | Google Forms Automation | Website-independent Google Forms inspector and filler operating via semantic ARIA/DOM roles without hardcoded layouts. | `core/browser_form_engine.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-052** | Short Answer Field Handling | Fills short-text, email, phone, number, and date fields while preserving exact user-provided spelling. | `core/browser_form_engine.py` | `Live Verified` |
| **F-053** | Paragraph Field Handling | Enters multi-line long-text answers into textarea controls with post-entry DOM value verification. | `core/browser_form_engine.py` | `Live Verified` |
| **F-054** | Radio Button Selection | Selects exact single-choice options across native and ARIA `role="radio"` groups and verifies `aria-checked="true"`. | `core/browser_form_engine.py` | `Live Verified` |
| **F-055** | Checkbox Selection | Matches requested multi-select checkboxes individually (including account email-recording checkboxes) without disturbing siblings. | `core/browser_form_engine.py` | `Live Verified` |
| **F-056** | Dropdown Handling | Supports both native `<select>` elements and custom ARIA `role="listbox"` / `role="option"` dropdown menus. | `core/browser_form_engine.py` | `Live Verified` |
| **F-057** | Rating and Linear Scale Handling | Detects linear-scale and rating rows reliably, prompts the user for their rating, and verifies the chosen score. | `core/browser_form_engine.py` | `Live Verified` |
| **F-058** | Grid Question Handling | Maps row prompts to column choices across multiple-choice grids and checkbox grids with cell verification. | `core/browser_form_engine.py` | `Tested Locally` |
| **F-059** | Multi-Section Navigation | Distinguishes section `Next` from `Submit`, supports `Back` navigation, and detects conditional questions. | `core/browser_form_engine.py`, `actions/autonomous_browser.py` | `Tested Locally` |
| **F-060** | Form Validation and Review | Checks required fields, supports field editing and clear/refill rebuilds, and displays a complete pre-submit review. | `core/browser_form_engine.py`, `core/autonomous_browser_engine.py` | `Live Verified` |

---

## Category 7 — E-Commerce Intelligence

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-061** | Product Search | Searches supported e-commerce storefronts using structured query parsing with store-lock routing. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-062** | Product Comparison | Opens individual product pages to extract and compare titles, prices, specifications, ratings, and availability. | `core/browser_workflows.py` | `Live Verified` |
| **F-063** | Budget-Based Filtering | Strictly enforces user-specified price ceilings and hardware constraints when filtering candidate products. | `core/browser_workflows.py` | `Live Verified` |
| **F-064** | Product Identity Verification | Maintains exact product title, product ID, color, RAM, and storage consistency across search, detail page, and cart. | `core/browser_workflows.py` | `Live Verified` |
| **F-065** | Product Variant Selection | Selects and verifies requested color, storage, or RAM variants on product pages prior to cart actions. | `core/browser_workflows.py` | `Live Verified` |
| **F-066** | Add-to-Cart Interaction | Locates and activates both text and icon-based Add-to-Cart controls without confusing them with instant-buy buttons. | `core/browser_workflows.py` | `Live Verified` |
| **F-067** | Cart Quantity Management | Increases, decreases, or sets exact item quantities inside the live cart with before/after readback verification. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-068** | Cart Item Removal | Removes targeted items, keeps only the newly selected item, or clears the cart with live DOM verification. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-069** | Cart State Verification | Reads live cart entries, quantities, prices, and subtotals to prove cart state before reporting completion. | `core/browser_workflows.py` | `Live Verified` |
| **F-070** | Login and Checkout Handoff | Pauses cleanly for user login, supports delivery-address confirmation/editing, and stops strictly before payment. | `core/browser_workflows.py`, `core/autonomous_browser_engine.py` | `Live Verified` |

---

## Category 8 — Food & Grocery Automation

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-071** | Restaurant Search | Searches restaurants across supported food platforms, extracting restaurant names, ratings, and delivery estimates. | `core/browser_workflows.py` | `Live Verified` |
| **F-072** | Food Item Search | Locates requested dishes across restaurant menus using exact, substring, and dish-at-restaurant matching. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-073** | Rating-Based Comparison | Applies platform dietary, delivery, and rating filters to compare top-rated menu options within budget. | `core/browser_workflows.py` | `Live Verified` |
| **F-074** | Food Delivery Platform Integration | Supports live workflows across Zomato, Swiggy, Blinkit, and Zepto with zero-reload follow-up selection. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-075** | Grocery Search | Searches instant-delivery grocery items with unit/pack-size disambiguation and price inspection. | `core/browser_workflows.py` | `Live Verified` |
| **F-076** | Quantity Management | Adjusts food and grocery cart quantities via live `+`/`-` steppers and verifies updated item counts. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-077** | Cart Verification | Inspects live cart drawers and order sheets to confirm exact items, quantities, and bill totals. | `core/browser_workflows.py` | `Live Verified` |
| **F-078** | Delivery Location Handling | Reads saved delivery addresses and pauses cleanly when a platform requests location or pincode selection. | `core/browser_workflows.py` | `Live Verified` |
| **F-079** | Food & Grocery Login Checkpoint | Detects logged-out food/grocery sessions, opens the visible login dialog, and resumes after user sign-in. | `core/browser_workflows.py`, `core/autonomous_browser_engine.py` | `Live Verified` |
| **F-080** | Checkout Preparation | Advances through cart review up to the payment screen and halts strictly before placing any real order. | `core/browser_workflows.py` | `Live Verified` |

---

## Category 9 — Travel & Entertainment

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-081** | Train Search | Structured train journey search workflow accepting origin station, destination station, and travel date. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Tested Locally` |
| **F-082** | Train Schedule Inspection | Extracts train names, numbers, departure/arrival timings, and total journey duration from result listings. | `core/browser_workflows.py` | `Tested Locally` |
| **F-083** | Train Class Comparison | Compares coach classes (`SL`, `3A`, `2A`, `1A`, `CC`) alongside displayed availability status (`AVL`/`RAC`/`WL`). | `core/browser_workflows.py` | `Tested Locally` |
| **F-084** | Fare Inspection | Extracts displayed ticket fares across travel options while stopping strictly before booking or payment. | `core/browser_workflows.py` | `Tested Locally` |
| **F-085** | Flight Search | Searches one-way and round-trip flights across airports, dates, cabin classes, and budget constraints. | `core/browser_workflows.py`, `actions/flight_finder.py` | `Tested Locally` |
| **F-086** | Flight Comparison | Compares airlines, flight numbers, departure/arrival schedules, stop counts, and displayed fares. | `core/browser_workflows.py` | `Tested Locally` |
| **F-087** | Baggage Information Extraction | Inspects cabin and check-in baggage allowances and flags missing fare details honestly without fabrication. | `core/browser_workflows.py` | `Tested Locally` |
| **F-088** | Movie Search | Searches movies by title, city, and date across supported cinema ticketing layouts. | `core/browser_workflows.py`, `actions/autonomous_browser.py` | `Tested Locally` |
| **F-089** | Cinema and Showtime Inspection | Extracts theatre names, locations, formats, and clickable showtime slots for user selection. | `core/browser_workflows.py` | `Tested Locally` |
| **F-090** | Movie Seat Map Inspection | Parses DOM/SVG seat maps into available vs. unavailable seats and hands off opaque canvas layouts to the user. | `core/browser_workflows.py` | `Tested Locally` |

---

## Category 10 — Deep Web Research

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-091** | Multi-Website Research | Researches complex topics across multiple independent web sources instead of relying on search snippets alone. | `core/browser_workflows.py`, `core/google_search_engine.py`, `actions/web_search.py` | `Live Verified` |
| **F-092** | Multi-Tab Browsing | Manages bounded multi-tab inspection (`<= 3` research tabs) while preserving existing user browser tabs. | `core/agent_browser_client.py`, `core/browser_workflows.py` | `Live Verified` |
| **F-093** | Dynamic Content Extraction | Opens full source pages and extracts rendered article content after client-side page hydration. | `core/browser_workflows.py`, `core/web_intelligence.py` | `Live Verified` |
| **F-094** | Long-Page Content Inspection | Scrolls long articles and multi-section web pages with verified scroll progression to read deep content. | `core/browser_workflows.py`, `core/browser_interaction_engine.py` | `Live Verified` |
| **F-095** | Structured Information Extraction | Parses HTML tables, dates, durations, fees, and eligibility criteria into structured comparison records. | `core/browser_workflows.py` | `Tested Locally` |
| **F-096** | Price and Fee Comparison | Compares extracted fee figures and structured attributes side-by-side across independent web sources. | `core/browser_workflows.py` | `Tested Locally` |
| **F-097** | Source URL Collection | Preserves and returns exact source page URLs alongside extracted research findings. | `core/browser_workflows.py` | `Live Verified` |
| **F-098** | Conflicting Information Detection | Identifies and surfaces contradictory dates, prices, or specifications across sources. | `core/browser_workflows.py` | `Tested Locally` |
| **F-099** | Missing Information Detection | Explicitly marks fields unavailable on source pages rather than inventing missing facts. | `core/browser_workflows.py` | `Tested Locally` |
| **F-100** | Untrusted Web Content Isolation | Sanitizes scraped page text and guards against prompt-injection strings embedded in external web pages. | `core/autonomous_browser_engine.py` | `Tested Locally` |

---

## Category 11 — Windows Desktop Automation

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-101** | Windows Application Control | Operates native Windows 11 desktop software and system utilities through structured automation bridges. | `core/windows_system_control.py`, `core/mcp_servers/ultron_windows_mcp.py` | `Live Verified` |
| **F-102** | Application Launching | Launches desktop and UWP apps via alias mapping, installed registry lookup, and Start Menu discovery. | `actions/open_app.py`, `core/app_registry.py`, `core/universal_app_catalogue.py` | `Live Verified` |
| **F-103** | Window Management | Lists, focuses, maximizes, minimizes, snaps, and safely closes active desktop windows. | `core/window_manager_agent.py`, `actions/process_manager.py` | `Live Verified` |
| **F-104** | File Explorer Automation | Opens directories, searches files, performs file operations, and uses recoverable recycle-bin deletion. | `core/file_explorer_agent.py`, `actions/file_controller.py` | `Live Verified` |
| **F-105** | Keyboard Automation | Dispatches DPI-aware Win32 keyboard typing, shortcuts, and verified text editing across desktop apps. | `core/input_control_agent.py`, `core/autonomous_computer_use.py` | `Live Verified` |
| **F-106** | Mouse Automation | Performs accurate coordinate-converted mouse movement, clicking, double-clicking, and dragging. | `core/input_control_agent.py`, `core/autonomous_computer_use.py` | `Live Verified` |
| **F-107** | Windows UI Automation | Inspects and invokes native Windows UIA controls using an out-of-process C# Per-Monitor DPI v2 helper. | `core/autonomous_computer_use.py`, `vendor/windows-helper.cs`, `vendor/opensky-controls.exe` | `Live Verified` |
| **F-108** | Display and System Controls | Adjusts screen brightness, Wi-Fi/Bluetooth Quick Settings, display modes, and workstation screen lock. | `core/windows_system_control.py`, `actions/computer_settings.py`, `actions/system_utility.py` | `Live Verified` |
| **F-109** | Volume Management | Controls Windows master audio volume, mute state, and relative adjustments via COM/Core Audio (`pycaw`). | `core/windows_audio_control.py`, `actions/computer_settings.py` | `Live Verified` |
| **F-110** | Process Monitoring | Monitors running processes, CPU load, and RAM usage in real time via `psutil`. | `actions/process_manager.py`, `actions/system_monitor.py`, `core/perf_monitor.py` | `Live Verified` |

---

## Category 12 — Computer Vision & Gesture Control

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-111** | OpenCV Integration | Real-time webcam frame capture, image processing, UI badge detection, and screen-diff pipelines via OpenCV. | `core/camera_tracking_manager.py`, `core/universal_screen_grounder.py` | `Live Verified` |
| **F-112** | MediaPipe Integration | Runs bundled MediaPipe Hand Landmarker and Face Landmarker task models for real-time spatial tracking. | `core/hand_tracking_mode.py`, `core/face_tracking_mode.py`, `config/models/hand_landmarker.task` | `Live Verified` |
| **F-113** | Hand Tracking | Real-time 21-point hand landmark tracking with ergonomic workspace ROI calibration. | `core/hand_tracking_mode.py`, `actions/camera_tracking.py` | `Live Verified` |
| **F-114** | Face Tracking | Independent head-pose tracking mode enabling hands-free desktop cursor control. | `core/face_tracking_mode.py`, `config/models/face_landmarker.task` | `Live Verified` |
| **F-115** | Eye Tracking | Dedicated webcam eye-tracking pipeline with exclusive camera resource ownership. | `core/eye_tracking_mode.py` | `Live Verified` |
| **F-116** | Iris-Based Gaze Tracking | Maps calibrated iris gaze coordinates across the desktop with saved multi-point calibration profiles. | `core/eye_tracking_mode.py`, `ui.py` | `Live Verified` |
| **F-117** | Gesture-Based Cursor Control | Stabilizes hand and gaze pointer motion using an adaptive One Euro Filter to eliminate jitter. | `core/precision_cursor_filter.py`, `core/hand_tracking_mode.py` | `Live Verified` |
| **F-118** | Pinch Interaction | Detects thumb-index pinch gestures for accurate desktop single-click and double-click triggers. | `core/hand_tracking_mode.py` | `Live Verified` |
| **F-119** | Gesture-Based Scrolling | Supports touchless vertical scrolling and media/volume gestures via hand movement. | `core/hand_tracking_mode.py`, `actions/gesture_control.py` | `Tested Locally` |
| **F-120** | Gaze Dwell Interaction | Displays a visual 0.5-second dwell countdown ring for hands-free clicking when hovering steadily on a target. | `core/precision_cursor_filter.py`, `core/eye_tracking_mode.py`, `ui.py` | `Live Verified` |

---

## Category 13 — Memory & Personalization

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-121** | Persistent Personal Memory | Stores structured user facts, identity details, and long-term notes locally across restarts. | `memory/memory_manager.py` | `Live Verified` |
| **F-122** | Conversation History | Logs structured multi-turn session exchanges locally for continuity and context injection. | `memory/conversation_history.py` | `Live Verified` |
| **F-123** | Memory Retrieval | Automatically recalls relevant stored user preferences and facts into active assistant turns. | `memory/memory_manager.py`, `main.py` | `Live Verified` |
| **F-124** | Memory Editing | Allows viewing, updating, and clearing stored personal memory entries from the desktop Settings drawer. | `memory/memory_manager.py`, `core/minimal_ui_widgets.py`, `ui.py` | `Implemented` |
| **F-125** | SQLite Storage | Persists graph entities, relationships, and indexed workspace records in local SQLite databases. | `memory/cerebro_graph.py`, `actions/workspace_recall.py` | `Implemented` |
| **F-126** | SQLite FTS5 Search | Full-text SQLite FTS5 indexing for rapid keyword recall over workspace notes and saved snippets. | `actions/workspace_recall.py` | `Implemented` |
| **F-127** | Cerebro Knowledge Graph | Local entity-relationship graph connecting user projects, tasks, contacts, and concepts. | `memory/cerebro_graph.py`, `actions/cerebro_memory.py` | `Implemented` |
| **F-128** | Semantic Retrieval | L2-normalized TF-IDF cosine similarity search over stored Cerebro knowledge graph nodes. | `memory/cerebro_graph.py`, `actions/cerebro_memory.py` | `Implemented` |
| **F-129** | User Preference Management | Persists language, voice profile, theme mode, camera index, and assistant configuration locally. | `memory/config_manager.py`, `memory/memory_manager.py` | `Live Verified` |
| **F-130** | Context Persistence | Retains session summaries and active preferences smoothly across application restarts. | `memory/conversation_history.py`, `memory/memory_manager.py` | `Live Verified` |

---

## Category 14 — MCP, Developer & Productivity Tools

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-131** | Model Context Protocol Integration | Manages stdio MCP server lifecycles, startup health probes, and standardized tool invocation. | `core/mcp_manager.py`, `core/mcp_client.py` | `Live Verified` |
| **F-132** | Built-In MCP Servers | Runs 5 built-in MCP servers (`ultron_workspace`, `ultron_desktop`, `ultron_windows_system`, `ultron_dev_apps`, `ultron_comms_research`) exposing 64 tools. | `config/mcp_servers.json`, `core/mcp_servers/ultron_workspace_mcp.py`, `core/mcp_servers/ultron_desktop_mcp.py` | `Live Verified` |
| **F-133** | MCP Tool Discovery | Auto-discovers 73 active action modules and 64 MCP server tools into one unified tool registry. | `core/mcp_manager.py`, `core/action_loader.py` | `Live Verified` |
| **F-134** | Workspace Automation | Filesystem operations, Git inspection, shell utilities, and multi-app workspace presets. | `core/mcp_servers/ultron_workspace_mcp.py`, `actions/workspace_matrix.py`, `actions/git_sentinel.py` | `Live Verified` |
| **F-135** | Gmail Automation | Composes, edits recipients/subjects/bodies, drafts, searches, and manages Gmail via browser or optional OAuth API. | `core/gmail_browser_agent.py`, `core/gmail_compose_editor.py`, `core/gmail_agent.py` | `Live Verified` |
| **F-136** | YouTube Automation | Searches/plays videos, adjusts playback speed/resolution, and skips ads using UIA bounds and WinRT OCR. | `core/youtube_agent.py`, `core/youtube_video_clicker.py`, `actions/youtube_video.py` | `Live Verified` |
| **F-137** | WhatsApp Desktop Integration | Reads unread messages via UIA + OpenCV + OCR, guards ambiguous send intents, and navigates chats/calls. | `core/whatsapp_inspector.py`, `core/whatsapp_intent_guard.py`, `actions/_whatsapp_driver.py` | `Live Verified` |
| **F-138** | Microsoft Paint Automation | Opens Paint, locates the active canvas, renders multi-stage vector strokes, and verifies canvas ink delta. | `core/paint_artist.py`, `core/paint_artwork_engine.py`, `core/image_to_vector_pipeline.py` | `Live Verified` |
| **F-139** | Coding and Debugging Tools | Isolates VS Code workspaces, checks syntax across languages, and executes code via online compilers or local runtimes. | `core/coding_agent.py`, `core/online_compiler.py`, `actions/dev_agent.py` | `Tested Locally` |
| **F-140** | Chess and Productivity Utilities | Pure-Python FIDE chess engine with board vision, PDF/DOCX/PPTX document reader, and encrypted FastAPI mobile dashboard. | `core/chess_engine.py`, `actions/file_processor.py`, `dashboard/server.py` | `Tested Locally` |

---

## Category 15 — Security, Reliability & System Engineering

| ID | Feature Name | Description | Source Module(s) | Status |
| :---: | :--- | :--- | :--- | :---: |
| **F-141** | Action Verification Engine | Independently verifies execution outcomes across API, DOM, UIA, and visual screen-diff evidence before announcing success. | `core/action_verification_engine.py` | `Live Verified` |
| **F-142** | Precondition and Postcondition Checks | Validates target visibility, readiness, and post-action state deltas before and after critical interactions. | `core/browser_interaction_engine.py`, `core/action_verification_engine.py` | `Live Verified` |
| **F-143** | Duplicate Action Prevention | Blocks rapid duplicate tool dispatches, repeated clicks, and duplicate cart or form submissions using idempotency keys. | `core/autonomous_browser_engine.py`, `core/task_state_machine.py` | `Live Verified` |
| **F-144** | Single-Owner Browser Control | Enforces one active workflow owner over the browser at a time so concurrent model calls never collide mid-task. | `core/autonomous_browser_engine.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-145** | Login Checkpoint Management | Pauses automation for login, OTP, or CAPTCHA directly in the visible browser without reading credentials, then resumes from checkpoint. | `core/autonomous_browser_engine.py`, `core/browser_workflows.py` | `Live Verified` |
| **F-146** | User Authorization Gates | Requires explicit user confirmation before sensitive actions and halts strictly before payments, final orders, or real bookings. | `core/safety_gate.py`, `core/confirm.py`, `core/browser_workflows.py` | `Live Verified` |
| **F-147** | Emergency Stop | Supports hardware-level double-tap `Esc×2` keyboard hook and spoken `"ULTRON STOP"` to cancel automation immediately. | `core/safety_gate.py`, `main.py`, `core/autonomous_computer_use.py` | `Live Verified` |
| **F-148** | Resource and Memory Monitoring | Tracks live RAM, CPU, Chrome process counts, and token vs. deterministic CLI usage for low-memory laptops. | `core/perf_monitor.py`, `core/agent_browser_client.py`, `actions/system_monitor.py` | `Live Verified` |
| **F-149** | Browser Session Cleanup | Closes idle research sessions, prunes temporary screenshots, and terminates orphaned CLI subprocesses cleanly. | `core/agent_browser_client.py`, `actions/autonomous_browser.py` | `Live Verified` |
| **F-150** | Error Recovery and Safe Execution | Recovers from stale DOM refs, promo modals, timeouts, and shell obfuscation risks without silently faking completion. | `core/autonomous_browser_engine.py`, `core/browser_interaction_engine.py`, `core/safety_gate.py` | `Live Verified` |

---

## Verification Summary

| Verification Status | Count |
| :--- | :---: |
| **`Live Verified`** | 119 |
| **`Tested Locally`** | 24 |
| **`Implemented`** | 7 |
| **Total Ordered Features (`F-001` – `F-150`)** | **150** |
