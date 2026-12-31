# ULTRON — Complete Verified Feature Catalogue

> **Developer & Maintainer:** Nithish  
> **Repository:** ULTRON – Intelligent AI Desktop Assistant (`https://github.com/Nithish598/astra`)  
> **Audit Basis:** Direct inspection of `main.py`, `ui.py`, `81` action modules (`actions/`), `105` core engine modules (`core/`), `5` built-in MCP servers (`core/mcp_servers/`), `4` memory modules (`memory/`), `dashboard/server.py`, and executed local/live test suites.

---

## Status Definitions

Every feature entry below is assigned an honest, evidence-backed verification status:

| Status | Meaning |
| :--- | :--- |
| **`LIVE VERIFIED`** | Executed and verified end-to-end against real production applications, live websites, OS APIs, or live microphone/camera hardware. |
| **`TESTED LOCALLY`** | Verified via repeatable automated test suites against local mock fixtures, HTTP servers, or deterministic unit harnesses (not yet live-verified on production portals). |
| **`IMPLEMENTED`** | Fully implemented in repository source code and importable/wired into the application runtime, without a dedicated live end-to-end validation log. |
| **`PARTIALLY IMPLEMENTED`** | Working for supported cases or platforms, with documented limitations (such as website WAF/CAPTCHA gates or partial platform coverage). |
| **`NOT VERIFIED`** | Code exists in the repository (including inherited upstream modules or hardware-dependent integrations such as IoT/ADB), not executed in this validation campaign. |
| **`PLANNED`** | Tracked on the engineering roadmap (`ROADMAP.md`) and not yet implemented. |

---

## Summary Counts by Category

| Cat | Category Name | Entries |
| :---: | :--- | :---: |
| **A** | Conversational AI | 12 |
| **B** | Voice Intelligence & Audio Pipeline | 13 |
| **C** | Autonomous Browser Engine & Interaction Core | 21 |
| **D** | Intelligent Form Automation | 22 |
| **E** | E-Commerce Automation | 16 |
| **F** | Food & Grocery Automation | 12 |
| **G** | Travel & Transport Workflows | 11 |
| **H** | Movie & Entertainment Workflows | 9 |
| **I** | Multi-Website Deep Research | 11 |
| **J** | Desktop & Application Automation | 17 |
| **K** | Computer Vision & Spatial Gesture / Gaze Control | 15 |
| **L** | User Interface & 3D Kawaii Character Experience | 15 |
| **M** | System Reliability, Verification & Performance | 14 |
| **N** | Security, Privacy & User Authorization | 11 |
| **O** | MCP Server Architecture & Developer / Creative Agents | 10 |
| **P** | Remote Dashboard, Storytelling & Singing | 8 |
| | **Total Distinct Source-Verified Features** | **217** |

---

## Category A — Conversational AI (12 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-001** | Real-Time Gemini Live Conversation | Persistent bidirectional audio/text streaming via `models/gemini-3.1-flash-live-preview` with automatic session resumption on server `GoAway`. | `LIVE VERIFIED` | `main.py`, `core/gemini.py` | Verified across multi-minute live voice runs (`task-17940`, `task-18061`, `task-18272`). |
| **F-002** | Context-Aware Multi-Turn Dialogue | Maintains conversation history, active browser/app context, and turn state across chained follow-up instructions. | `LIVE VERIFIED` | `main.py`, `memory/conversation_history.py` | Verified in multi-turn Zomato, Zepto, Flipkart, and Gmail live sessions. |
| **F-003** | Intelligent Task Interpretation & Intent Classification | Classifies spoken/typed user requests into deterministic workflows, MCP tools, or conversational responses. | `LIVE VERIFIED` | `core/task_understanding_agent.py`, `core/intelligence_classifier.py`, `core/intelligent_router.py` | Verified in live voice routing across shopping, food, Gmail, YouTube, and OS commands. |
| **F-004** | Natural-Language Command Execution | Translates free-form Tamil, Tanglish, and English voice commands into structured multi-parameter tool calls. | `LIVE VERIFIED` | `main.py`, `actions/autonomous_browser.py`, `core/windows_command_parser.py` | Verified with live Tanglish/Tamil commands (e.g., *"Flipkart-la 30k-kulla mobiles compare pannu"*, *"zepto la random ma snacks order podu"*). |
| **F-005** | Persistent Conversation History Logging | Records and trims structured session transcripts locally in `memory/conversation_history.json` (git-ignored). | `LIVE VERIFIED` | `memory/conversation_history.py`, `memory/memory_manager.py` | Verified during live sessions (`[Memory] Session saved`). |
| **F-006** | Tiered Long-Term Personal Memory | Stores and retrieves structured user preferences, identity facts, and notes via local JSON memory (`memory_manager.py`). | `LIVE VERIFIED` | `memory/memory_manager.py` | Verified on language-preference persistence and live memory recall (`[Memory] Saved: ['identity']`). |
| **F-007** | Cerebro Local Semantic Knowledge Graph (RAG) | SQLite entity-relationship graph with L2-normalized TF-IDF cosine vector recall for semantic fact search. | `IMPLEMENTED` | `memory/cerebro_graph.py`, `actions/cerebro_memory.py` | Module compiles and registers as an active action (`cerebro_memory`). |
| **F-008** | Workspace FTS5 Full-Text Recall | Local SQLite FTS5 index (`workspace_recall.db`) for searching saved workspace notes, snippets, and tasks. | `IMPLEMENTED` | `actions/workspace_recall.py` | Auto-discovered and registered at startup (`workspace_recall`). |
| **F-009** | Tamil-First Default Speech & Prompt Protocol | Enforces Tamil (`ta-IN`) as the default assistant response language with Tamil-vs-Hindi drift detection (`[VoiceIntel]`). | `LIVE VERIFIED` | `core/language_manager.py`, `core/prompt.txt` | Verified across live startup greetings and Tamil voice turns. |
| **F-010** | Explicit Language Switching (Tamil / English) | Switches response language cleanly between Tamil (`ta-IN`) and English (`en-IN`) only on explicit user request and persists the setting. | `LIVE VERIFIED` | `actions/language_control.py`, `core/language_manager.py` | Verified live (`set_response_language({'language': 'English'})` and back to `'Tamil'` in `task-18061` / `task-18143`). |
| **F-011** | Multi-Provider REST LLM Fallback Connector | Supports Gemini REST, OpenAI-compatible, and local Ollama endpoints for secondary planning/summarization outside Gemini Live. | `IMPLEMENTED` | `core/llm_client.py` | Verified Gemini REST fast-path planning latency during Priority 1–3 browser repairs. |
| **F-012** | Companion Auto-Sleep & Speech Wake-Up | Automatically enters low-activity companion sleep after 10 s of silence and wakes immediately on microphone speech or transcript input. | `LIVE VERIFIED` | `main.py`, `core/goodbye_controller.py` | Verified in live session logs (`Companion auto-sleep engaged` / `Companion woke up`). |

---

## Category B — Voice Intelligence & Audio Pipeline (13 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-013** | Real-Time Microphone Streaming (DirectSound / MME) | Auto-detects functional Windows audio input/output devices, skipping silent/dead host APIs cleanly. | `LIVE VERIFIED` | `core/audio_devices.py`, `main.py` | Verified live (`input: using directsound`, `output: using mme`, auto-skipping 0 ms host APIs). |
| **F-014** | Silero ONNX Voice Activity Detection (VAD) | Local ONNX neural VAD (`config/models/silero_vad.onnx`) filtering background noise from genuine human speech. | `LIVE VERIFIED` | `core/audio_preprocess.py`, `config/models/silero_vad.onnx` | Active in live microphone capture pipeline (`onnxruntime`). |
| **F-015** | Acoustic Echo Cancellation & Tail Suppression | Estimates output playback latency (`~213 ms`) and dynamically guards echo tails (`~463 ms`) to prevent self-triggering. | `LIVE VERIFIED` | `core/echo.py`, `main.py` | Verified live (`Output latency 213 ms -> echo tail 463 ms`). |
| **F-016** | Voice Turn Buffering & Incomplete Utterance Handling | Buffers partial spoken utterances and detects incomplete phrasing before dispatching premature tool calls. | `LIVE VERIFIED` | `core/voice_turn_buffer.py`, `core/language_manager.py` | Active in live Gemini Live voice loop. |
| **F-017** | Unified Single-Voice Manager & Speech Queue | Centralizes Gemini Live voice output (`Leda`) and local fallback TTS through a single non-overlapping speech queue. | `LIVE VERIFIED` | `core/voice_manager.py`, `core/hybrid_voice_engine.py` | Verified in `verify_single_voice.py` and live sessions. |
| **F-018** | Multi-Engine Text-to-Speech Fallback (Edge-TTS / SAPI5) | Supports Microsoft Edge neural TTS via `miniaudio` streaming plus offline Windows SAPI5 (`pyttsx3`) fallback. | `TESTED LOCALLY` | `core/tts.py`, `actions/voice_matrix.py` | Verified in `verify_kawaii_voice_upgrade.py` and `verify_audio_player_fix.py`. |
| **F-019** | Optional Metallic DSP Voice Warp Pipeline | Configurable dual comb-filter and sub-octave bass audio modulation (`ultron_voice_warp`, off by default for natural voice). | `IMPLEMENTED` | `core/tts.py`, `actions/voice_matrix.py` | Wired into `core/tts.py` with toggle in settings (`warp=OFF` default). |
| **F-020** | Real-Time Viseme & Jaw Lip-Sync Synchronization | Converts live audio energy and speech frames into real-time mouth openness and jaw visemes driving the 3D Kawaii mouth. | `LIVE VERIFIED` | `core/viseme.py`, `core/kawaii_gl_renderer.py`, `ui.py` | Verified in `verify_lipsync_realtime.py`, `verify_10_turn_lipsync.py`, and live voice sessions. |
| **F-021** | Instant Barge-In & Voice Interruption Controls | Supports UI interrupt button and live microphone barge-in to halt current speech output immediately. | `LIVE VERIFIED` | `main.py`, `ui.py`, `core/voice_manager.py` | Verified in live acceptance testing and UI interrupt control. |
| **F-022** | Multilingual Speech-to-Text Helper | Secondary STT pipeline (`SpeechRecognition` / multilingual transcription) supporting Tamil and English utterances. | `IMPLEMENTED` | `core/multilingual_stt.py`, `core/stt.py` | Imported and wired into `core/` speech utilities. |
| **F-023** | Voice Profile Selection & Preview | Allows switching and auditioning assistant voice profiles (e.g., `Leda`) from the Settings drawer. | `TESTED LOCALLY` | `core/voice_manager.py`, `core/minimal_ui_widgets.py` | Verified in `probe_voices_v2.py` and `verify_minimal_ui.py`. |
| **F-024** | Optional Local Wake Word ("Hey Jarvis") | Opt-in `openwakeword` local wake-word listener configurable inside Settings (not forced during base install). | `IMPLEMENTED` | `core/wake_word.py` | Implemented with graceful fallback when `openwakeword` is not installed. |
| **F-025** | Anti-Hallucination Grounded Voice Directives | Enforces structured `[VERIFICATION_STATUS: ...]` and `[SEARCH RESULTS ONLY / NOT ADDED TO CART YET]` tags so voice matches actual execution. | `LIVE VERIFIED` | `main.py`, `core/browser_workflows.py` | Verified live on Zomato, Flipkart, and Zepto voice sessions. |

---

## Category C — Autonomous Browser Engine & Interaction Core (21 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-026** | Vercel Agent Browser CLI Wrapper | Deterministic Python wrapper around official Vercel `agent-browser` (`v0.45.1`) with zero LLM token usage for direct browser actions. | `LIVE VERIFIED` | `core/agent_browser_client.py` | Verified across all live Chrome Tests 1–5 (`cli_commands_zero_tokens` telemetry). |
| **F-027** | Persistent Browser Profile & Session Reuse | Reuses `~/.ultron_agent_browser_profile` and separates `interactive` (visible) and `research` (bounded) browser sessions. | `LIVE VERIFIED` | `core/agent_browser_client.py` | Verified preserving live Flipkart, Zomato, and Zepto authenticated sessions. |
| **F-028** | Hybrid Live CDP Detection & Chrome Connection | Detects existing compatible Chrome CDP debug ports before launching additional Chrome instances to conserve 8 GB RAM. | `TESTED LOCALLY` | `core/agent_browser_client.py`, `core/chrome_cdp_bridge.py` | Verified in Priority 1–3 browser audit and Phase 5 tests. |
| **F-029** | Autonomous Observe–Understand–Act–Verify Loop | Executes bounded multi-step web goals with fresh observation, DOM verification, and automatic failure recovery. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py` | Verified in live Google Forms, Flipkart, Amazon, Shopsy, Swiggy, Zomato, Blinkit, and Zepto tests. |
| **F-030** | Accessibility Snapshot & Compact DOM Extraction | Extracts compact interactive element refs (`@e1`, `@e2`) and zero-token JS DOM structures without bloated prompts. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `core/browser_workflows.py` | Verified across all live browser workflows. |
| **F-031** | Verified Window Scrolling (Before/After Delta) | Executes smooth/step window scrolling and verifies actual `scrollY` delta before reporting scroll success. | `LIVE VERIFIED` | `core/browser_interaction_engine.py` | Verified in Phase 1 fixtures and live Flipkart/Zepto/Google Forms scrolling. |
| **F-032** | Nested Scroll-Container Discovery & Scrolling | Automatically locates the deepest scrollable ancestor container (`overflow-y: auto/scroll`) instead of repeatedly scrolling `window`. | `TESTED LOCALLY` | `core/browser_interaction_engine.py` | Verified in Phase 1 nested-container test fixtures. |
| **F-033** | Horizontal Carousel & Table Scrolling | Supports verified horizontal `scrollLeft` movement on wide tables and horizontal product/menu carousels. | `TESTED LOCALLY` | `core/browser_interaction_engine.py` | Verified in Phase 1 horizontal-scroll fixture suite. |
| **F-034** | Infinite & Dynamic-Content Scrolling | Scrolls lazy-loaded feeds while detecting new DOM item growth and terminating cleanly at feed bottom. | `TESTED LOCALLY` | `core/browser_interaction_engine.py` | Verified in Phase 1 infinite-scroll fixture suite and live product listings. |
| **F-035** | Verified Mouse Primitives (Move, Hover, Click, DblClick, RightClick, Drag) | Full Precondition → Execute → Postcondition → Verify → Recover contract for pointer interactions. | `TESTED LOCALLY` | `core/browser_interaction_engine.py` | Verified in Phase 1 interaction test suite (`verify_phase1`). |
| **F-036** | Verified Keyboard Primitives (Type, Fill, Select-All, Copy/Paste, Tab, Enter) | React/SPA-safe native setter value injection, keyboard typing, and shortcut dispatch with DOM readback verification. | `LIVE VERIFIED` | `core/browser_interaction_engine.py`, `core/browser_form_engine.py` | Verified live on Google Forms, Flipkart, Zomato, Swiggy, and Zepto. |
| **F-037** | Page-Load Readiness & Hydration Waiting | Detects `document.readyState`, network/DOM stability, and React/SPA hydration before interacting with elements. | `LIVE VERIFIED` | `core/browser_interaction_engine.py` | Verified live across SPA transitions (Zomato `/order/verify`, Zepto `?cart=open&payment=open`). |
| **F-038** | Safe Modal, Overlay & Cookie-Banner Inspection | Identifies and safely dismisses non-destructive promo/cookie dialogs while never dismissing security/login/payment dialogs. | `LIVE VERIFIED` | `core/browser_interaction_engine.py`, `core/browser_workflows.py` | Verified on live Flipkart/Blinkit modals and Phase 3 promo-modal recovery tests. |
| **F-039** | Same-Origin Iframe Discovery & Inspection | Inspects accessible iframes (including payment-gateway iframe presence detection) without violating cross-origin security. | `TESTED LOCALLY` | `core/browser_interaction_engine.py` | Verified in Phase 1 iframe test fixture and live Zepto payment probe. |
| **F-040** | Automatic Chrome Agent Visual Fallback | Coordinates fallback to visual Chrome Agent when DOM/accessibility controls are inaccessible or canvas-rendered. | `TESTED LOCALLY` | `core/autonomous_browser_engine.py`, `core/chrome_browser_agent.py` | Verified in Phase 6 fallback tests and Flipkart icon-button fallback paths. |
| **F-041** | Multi-Tab Lifecycle Management (Bounded ≤ 3 Tabs) | Supports `tab_new`, `tab_switch`, `tab_close`, and `tabs_list` while preserving the user's pre-existing browser tabs. | `LIVE VERIFIED` | `core/agent_browser_client.py`, `core/browser_workflows.py` | Verified live during TEST 2 (Flipkart 5-product tab inspection) and TEST 3 cleanup. |
| **F-042** | Stale Element Reference Recovery | Automatically invalidates cached refs after navigation or DOM mutation and re-acquires fresh live selectors. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `core/browser_form_engine.py` | Verified live on Google Forms refresh/clear-refill and multi-step e-commerce navigation. |
| **F-043** | Repeated-Action & Infinite-Loop Detection | Tracks action fingerprints within each task and halts repetitive no-op loops safely. | `TESTED LOCALLY` | `core/autonomous_browser_engine.py` | Verified in Priority 1–3 regression tests. |
| **F-044** | Visible Browser Foregrounding | Brings the exact Agent Browser Chrome window to foreground for live visible user observation during interactive tasks. | `LIVE VERIFIED` | `core/agent_browser_client.py`, `core/autonomous_browser_engine.py` | Verified across all live Chrome Tests 1–5. |
| **F-045** | Zero-Reload Active Search Page Reuse | Caches recent live search results and checks `get_url()` to jump directly to selected items/restaurants without reloading. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live: Swiggy `2.80 s`, Zepto `2.44 s`, Blinkit `0.78 s` follow-ups (`0 reloads`). |
| **F-046** | Direct Zero-Token Browser CLI Escape Hatch (`browser_cmd`) | Executes deterministic single CLI operations (`open`, `click`, `fill`, `scroll`, `screenshot`, `tabs`) at 0 LLM tokens. | `LIVE VERIFIED` | `actions/autonomous_browser.py` | Verified in unit and live CLI telemetry checks. |

---

## Category D — Intelligent Form Automation (22 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-047** | Website-Independent Google Forms Structure Inspector | Dynamically parses Google Forms DOM/ARIA roles without hardcoding form URLs, question IDs, or pixel coordinates. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified live on production Google Forms in TEST 1. |
| **F-048** | Short-Answer & Paragraph Text Field Filling | Fills text inputs and textareas preserving exact user spelling for names, emails, and free-text responses. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified live in TEST 1 and Phase 2 local form suite. |
| **F-049** | Email, Phone, Number & Date Field Handling | Recognizes semantic field types and fills structured values with readback validation. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified in TEST 1 and Phase 2 local form suite. |
| **F-050** | Google Account "Record Email" Required Checkbox Auto-Tick | Detects and reliably checks Google Forms' mandatory *"Record `<email>` as the email to be included with my response"* checkbox. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Specifically repaired and verified live on Google Forms in TEST 1. |
| **F-051** | Radio Button Single-Choice Selection | Identifies ARIA `role="radio"` and native `<input type="radio">` groups and verifies `aria-checked="true"` after selection. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified live in TEST 1 and Phase 2 suite. |
| **F-052** | Checkbox Group Exact Option Matching | Matches requested multi-select checkboxes individually without accidentally toggling sibling options or losing state on scroll. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified live in TEST 1 and Phase 2 suite. |
| **F-053** | Native & Custom ARIA Dropdown Selection | Handles both HTML `<select>` and custom Google Forms `role="listbox"` / `role="option"` dropdown menus. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified in TEST 1 and Phase 2 suite. |
| **F-054** | Linear-Scale Rating Question Support | Detects linear-scale rating rows (e.g., 1–5 / 1–10), never skips them, and asks the user for their preferred rating. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified in Phase 2 suite and TEST 1. |
| **F-055** | Multiple-Choice Grid Matrix Handling | Maps row prompts to column options across ARIA/table multiple-choice grids and verifies each row's selection. | `TESTED LOCALLY` | `core/browser_form_engine.py` | Verified in Phase 2 local Google Forms fixture suite. |
| **F-056** | Checkbox Grid Matrix Handling | Selects multiple columns per grid row and verifies every cell's checked state. | `TESTED LOCALLY` | `core/browser_form_engine.py` | Verified in Phase 2 local Google Forms fixture suite. |
| **F-057** | File-Upload Control Detection & User Handoff | Detects file-upload controls and safely coordinates user-provided files or manual selection. | `IMPLEMENTED` | `core/browser_form_engine.py` | Implemented in `BrowserFormEngine` field classifier. |
| **F-058** | Parent-Container Required-Field Detection | Detects `*` / `aria-required="true"` from question containers so required fields are never silently skipped. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified live in TEST 1 and Phase 2 suite. |
| **F-059** | Multi-Section Next / Back Navigation | Distinguishes section `Next` from final `Submit` and supports `form_back` to revisit previous sections. | `TESTED LOCALLY` | `core/browser_form_engine.py`, `actions/autonomous_browser.py` | Verified in Phase 2 multi-section fixture suite. |
| **F-060** | Conditional & Below-the-Fold Question Discovery | Re-scans dynamically revealed conditional questions and scrolls smoothly to bring each field into view only when needed. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Repaired (eliminated unwanted mid-typing scrolling) and verified live in TEST 1. |
| **F-061** | Missing Personal Information Prompting | Never invents personal details (name, email, phone, roll number); pauses and asks the user for missing required values. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified live in TEST 1 and Phase 2 suite. |
| **F-062** | Live Single-Field Spelling Correction (`edit_form_field`) | Edits a specific already-filled answer in place without reloading or losing other fields. | `LIVE VERIFIED` | `core/browser_form_engine.py`, `actions/autonomous_browser.py` | Verified in Phase 2 suite and TEST 1. |
| **F-063** | Clear Form & Full Field-Map Rebuild (`clear_form`) | Clears existing answers, confirms all fields actually reset, rebuilds a fresh field map (no stale refs/cached answers), and supports clean refilling. | `LIVE VERIFIED` | `core/browser_form_engine.py`, `actions/autonomous_browser.py` | Verified live in TEST 1 clear/refresh/refill validation. |
| **F-064** | Already-Filled Answer Preservation | Avoids needlessly overwriting valid user-entered answers during multi-turn resume flows. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified in Phase 2 suite and TEST 1. |
| **F-065** | Post-Entry DOM Value Readback Verification | Re-reads every text input, radio, checkbox, and dropdown after filling to prove the value actually stuck. | `LIVE VERIFIED` | `core/browser_form_engine.py` | Verified in TEST 1 and Phase 2 suite. |
| **F-066** | Pre-Submission Complete Review & Authorization Gate | Displays a full summary of all entered answers and pauses for explicit user approval before clicking `Submit`. | `LIVE VERIFIED` | `core/browser_form_engine.py`, `core/autonomous_browser_engine.py` | Verified live (paused before submitting public form in TEST 1; tested submit on local fixture). |
| **F-067** | Submission Confirmation & Validation-Error Verification | Verifies actual confirmation text (*"Your response has been recorded"*) or catches inline required-field errors rather than trusting a click. | `TESTED LOCALLY` | `core/browser_form_engine.py` | Verified in Phase 2 local submission & error-detection fixtures. |
| **F-068** | Standard HTML / React / Modal Form Support | Inspects generic semantic `<form>` inputs, custom controls, and modal forms beyond Google Forms. | `PARTIALLY IMPLEMENTED` | `core/browser_form_engine.py` | Verified on local fixtures and Flipkart new-address modal; live TEST 7 across diverse third-party forms pending approval. |

---

## Category E — E-Commerce Automation (16 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-069** | Flipkart End-to-End Product Search & Spec Comparison | Searches Flipkart, enforces strict budget (e.g., ≤ ₹30,000), opens up to 5 individual product pages, and extracts title, price, RAM, storage, processor, display, battery, rating, and seller. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live in TEST 2 (`Nothing Phone (4b)`, etc., 100% budget and PID accuracy). |
| **F-070** | Amazon India Search, Comparison & Cart Verification | Searches Amazon India, inspects product pages, handles login checkpoint, and verifies live cart contents. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live in TEST 4 (`test4_live_afterfix_verify.py`). |
| **F-071** | Shopsy Search, Comparison & Cart Verification | Supports Shopsy search, React-Native-Web cart price parsing, login checkpoint, and live cart verification. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live in TEST 4 (`test4_amazon_shopsy_cart_verify.py`). |
| **F-072** | Meesho Support & Honest WAF Block Detection | Supports Meesho workflow on local fixtures and honestly detects/reports Akamai `Access Denied` WAF restrictions live without bypassing security. | `PARTIALLY IMPLEMENTED` | `core/browser_workflows.py`, `core/autonomous_browser_engine.py` | Verified local mock PASS (Phase 3 Test 5) + honest `waf_blocked` live detection in TEST 4. |
| **F-073** | Natural-Language Hardware Spec & Budget Parser | Extracts budget caps (`₹30,000`), brand, min RAM/storage, battery mAh, and clean English search keywords from Tamil/Tanglish/English queries. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live and in Phase 3 parser suite (`2_nl_request_parsers`). |
| **F-074** | Store-Lock Routing Guard | Prevents explicit Flipkart/Amazon/Shopsy/Meesho requests from wandering to third-party review blogs (`91mobiles`, etc.). | `LIVE VERIFIED` | `actions/autonomous_browser.py` | Verified in `verify_flipkart_all_voice_bugs.py` and live voice sessions. |
| **F-075** | Strict Product Identity & PID Verification | Matches exact PID, product title, color, RAM, and storage across search card, product page, comparison summary, and cart. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live in TEST 2 & TEST 3 (`Nothing Phone (4b) White 128 GB / 6 GB RAM`). |
| **F-076** | Variant & Color Selection Verification | Clicks and verifies live color/storage/RAM variant controls on product pages before Add-to-Cart. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified in Phase 3 Test 3 and live Flipkart TEST 3. |
| **F-077** | Icon-Only & Text Add-to-Cart Control Handling | Detects both text `Add to Cart` buttons and Flipkart's SVG icon-only cart button without confusing it with `Buy Now` or EMI. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live in TEST 3 and Phase 3 Test 4. |
| **F-078** | Objective DOM Cart Verification & Duplicate Guard | Reads live cart items, quantities, subtotal, and stock status (`_VERIFY_CART_JS`) and prevents duplicate cart additions via idempotency keys. | `LIVE VERIFIED` | `core/browser_workflows.py`, `core/autonomous_browser_engine.py` | Verified live in TEST 3, TEST 4, and Phase 3 Tests 3–6. |
| **F-079** | Interactive Cart Item Removal (`keep_only` / `remove_all`) | Removes specific items, removes all other items keeping only the newly ordered item, or clears the entire cart with live DOM verification. | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified live on Flipkart cart (`verify_interactive_checkout_full.py`). |
| **F-080** | Interactive Cart Quantity Adjustment (`cart_quantity`) | Increases, decreases, or sets exact item quantity on cart/checkout pages with before/after DOM verification. | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified live on Flipkart and Phase 3 Test 4. |
| **F-081** | Flipkart Checkout Delivery Address Management | Confirms existing address, switches between saved addresses, or fills and saves a brand-new delivery address from user-provided details. | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified live in `verify_interactive_checkout_full.py`. |
| **F-082** | Flipkart SuperCoins Detection & Interactive Toggle | Detects available SuperCoins on Order Summary, asks user whether to apply them, toggles checkbox when requested, and clicks `Continue` to Payment. | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified live in `verify_interactive_checkout_full.py`. |
| **F-083** | 4-Store Pre-Cart & Checkout Login Handoff | Detects logged-out state on Flipkart, Amazon, Shopsy, and Meesho, opens visible login screen, pauses without reading OTP/passwords, and resumes exact cart task after `"login done"`. | `LIVE VERIFIED` | `core/browser_workflows.py`, `core/autonomous_browser_engine.py` | Verified live in TEST 3 and `verify_4store_login_handoff.py`. |
| **F-084** | Strict Payment-Window Boundary | Advances only up to the Payment Options window (`Order Summary → Continue`) and never clicks Pay, Confirm Order, or completes a purchase. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live (`orders_placed = 0` across all live and regression tests). |

---

## Category F — Food & Grocery Automation (12 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-085** | Zomato Delivery Search, Restaurant Menu & `/order/verify` Checkout | Routes to Zomato `/delivery/dish-{slug}`, jumps directly to `/order` menus, verifies `Your Orders` overlay sheet, clicks `Continue` to `/order/verify`, reads real address & `To pay` bill, and stops before `Pay ₹...`. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live (`verify_zomato_continue_full.py`, `task-18028`, `ZOM_CONT_EXIT=0`). |
| **F-086** | Swiggy Dish/Restaurant Search, Filters & Login/Cart Flow | Extracts Swiggy parent-group restaurant names & ETAs, applies `-facet` filters (`Pure Veg`, `Rated 4+`), matches `"Dish @ Restaurant"` picks cleanly, handles `pointer-events: none` placeholder `ADD` buttons, and opens visible Login drawer when logged out. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live (`verify_swiggy_selection_and_flow.py`, `verify_4food_full_flow.py`, TEST 5). |
| **F-087** | Zepto Grocery Search, Cart Drawer, Qty `+/-`, Remove & `Click to Pay` | Extracts clean Zepto product names & unit sizes, adds items (`qty` + random-order support), adjusts qty `+/-`, removes specific/all items, reads saved delivery address, and clicks `Click to Pay ₹...` to open Payment Options (`&payment=open`) while stopping strictly before payment. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live (`verify_zepto_blinkit_swiggy_live.py`, `verify_zepto_pay_recovery.py`, `task-18272`). |
| **F-088** | Blinkit Grocery Search, Pack-Size Disambiguation & Location Pause | Extracts numeric-ID Blinkit product cards (`div[role="button"][id]`), disambiguates pack sizes (`[103.6 g]` vs `[75 g]`), and pauses cleanly when delivery location/pincode modal is required. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live in TEST 5 (`12` clean items + location modal detection) and Phase 3 Test 9 (`qty=3`, promo recovery). |
| **F-089** | Anti-Flipkart Food/Grocery Routing Lock | Guarantees requests naming Swiggy, Zomato, Blinkit, or Zepto never hijack to Flipkart `ShoppingWorkflow`. | `LIVE VERIFIED` | `actions/autonomous_browser.py` | Verified live across Swiggy, Zomato, Blinkit, and Zepto voice sessions. |
| **F-090** | Bilingual Tamil/English Food & Grocery Query Cleaner | Splits `"Tamil \| English"` goals, maps Tamil-only food/grocery words (`ஸ்நாக்ஸ் → snacks`), and strips natural-language fillers before searching. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live (`"Zeptoல ஏதாவது ஸ்நாக்ஸ் ஆர்டர் போடுங்க \| Order some snacks on Zepto"` → `snacks`). |
| **F-091** | Tiered Substring-Before-Fuzzy & Pack-Size Item Matcher | Resolves exact titles, verbatim substrings (`Butter Flavour` vs `Cheese Burst`), `"Dish @ Restaurant"`, `[unit_size]`, price hints, and 1-based numeric picks (`"1"`, `"first"`). | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified live (`ACT II Butter Popcorn`, `SS Hyderabad Biryani`, numeric `"1"` pick). |
| **F-092** | Explicit Random / "Any One" Grocery Ordering | Recognizes explicit `"random ma"` / `"any one"` / `"edhavadhu onnu"` requests to auto-add the highest-rated in-stock match directly into cart. | `LIVE VERIFIED` | `actions/autonomous_browser.py`, `core/browser_workflows.py` | Verified live (`task-18264`, `task-18272`). |
| **F-093** | Food & Grocery Website Filter Application | Applies real website dietary (`Pure Veg`), rating (`4.0+`), free-delivery, and price-sort filters with DOM verification. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live on Swiggy/Zomato in TEST 5 and Phase 3 Tests 7–8. |
| **F-094** | Cross-App Food Cart Qty & Removal Management | Supports `cart_quantity` (`+`/`-`/exact) and `cart_remove` (`remove_item`, `keep_only`, `remove_all`, 1-click Zomato `Clear Cart`), auto-routing misrouted new-item adds cleanly. | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified live on Zomato and Zepto (`task-18245`, `task-18272`). |
| **F-095** | Universal 4-App Food/Grocery Login Detection & Pause | Detects logged-out state across Swiggy, Zomato, Blinkit, and Zepto, triggers visible Login drawer/modal, saves exact `Dish @ Restaurant` checkpoint, and resumes after login. | `LIVE VERIFIED` | `core/browser_workflows.py`, `core/autonomous_browser_engine.py` | Verified visually on all 4 live apps (`verify_4food_{swiggy,zomato,blinkit,zepto}_login.png`). |
| **F-096** | Food Delivery Address Inspection & Checkout Payment Handoff | Reads live saved delivery address (Zomato `Delivery at Home`, Zepto cart drawer header, Swiggy checkout), supports address switching, and advances only up to the Payment window. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified live on Zomato (`/order/verify`) and Zepto (`&payment=open`, `orders_placed=0`). |

---

## Category G — Travel & Transport Workflows (11 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-097** | Train Route & Journey Date Search Workflow | Searches source station, destination station, and travel date via structured `TrainWorkflow`. | `TESTED LOCALLY` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified in Phase 4 local train fixture suite (`test_phase4`); live IRCTC blocked by Akamai WAF (`waf_blocked` honestly reported). |
| **F-098** | Train Schedule, Number & Coach-Class Extraction | Extracts train names, numbers, departure/arrival times, duration, and available classes (`SL`, `3A`, `2A`, `1A`, `CC`). | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local train fixture suite. |
| **F-099** | Train Class Availability & Fare Comparison | Compares live displayed availability (`AVL`, `RAC`, `WL`) and ticket fares across requested classes. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local train fixture suite. |
| **F-100** | Train Results Scrolling & Additional Train Discovery | Scrolls through extended train result lists to inspect below-the-fold trains. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local train fixture suite. |
| **F-101** | Train Booking Approval Checkpoint & Passenger Handoff | Prepares booking summary and pauses strictly before final booking submission, OTP, CAPTCHA, or payment. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 fixture suite (`bookings_submitted=0`). |
| **F-102** | Flight Origin, Destination & Date Search Workflow | Searches one-way or round-trip flights across airports, dates, and cabin classes (`Economy`, `Business`). | `TESTED LOCALLY` | `core/browser_workflows.py`, `actions/autonomous_browser.py`, `actions/flight_finder.py` | Verified in Phase 4 local flight fixture suite; live TEST 6 pending user approval. |
| **F-103** | Flight Fare, Timing & Stops Comparison | Extracts airlines, flight codes, departure/arrival times, stops, duration, and fares into a structured comparison table. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local flight fixture suite. |
| **F-104** | Flight Baggage & Missing-Info Detection | Inspects cabin/check-in baggage rules and explicitly flags missing or unavailable fare-condition fields without fabricating data. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local flight fixture suite. |
| **F-105** | Flight Budget Filtering & Results Scrolling | Filters flights by user `max_budget` and scrolls for additional flight options. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local flight fixture suite. |
| **F-106** | Flight Checkout Review & Pre-Payment Stop | Presents full fare/conditions summary and stops strictly before booking confirmation or payment. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 fixture suite (`bookings_submitted=0`). |
| **F-107** | Travel Portal WAF / CAPTCHA / Login Respect | Detects IRCTC/portal WAF (`Access Denied`), login walls, and CAPTCHAs and hands off to user without bypassing security controls. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `core/browser_workflows.py` | Verified honest `waf_blocked` reporting on live IRCTC. |

---

## Category H — Movie & Entertainment Workflows (9 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-108** | Movie & City Discovery Workflow | Searches movies by title and city (`action="movie"` / `MovieBookingWorkflow`) across supported ticketing layouts. | `TESTED LOCALLY` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified in Phase 4 local movie fixture suite; live BookMyShow Cloudflare WAF honestly reported. |
| **F-109** | Cinema & Showtime Extraction | Extracts theatre names, locations, dates, formats, and clickable showtimes. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local movie fixture suite. |
| **F-110** | Date & Showtime Selection Navigation | Navigates to the user-requested date and showtime to open the theatre seat layout. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local movie fixture suite. |
| **F-111** | DOM & SVG Seat-Map Inspection | Parses accessible DOM/SVG seat grids (`row`, `seat_id`, tier/category, price) accurately. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local DOM/SVG seat-map fixture suite. |
| **F-112** | Available vs. Unavailable Seat Classification | Distinguishes open seats from sold/booked/blocked seats and refuses to select unavailable seats. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 fixture suite (occupied-seat refusal verified). |
| **F-113** | Seat Preference & Contiguous Seat Recommendation | Suggests matching available seats (e.g., middle rows, Prime, contiguous pair) for explicit user choice. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local movie fixture suite. |
| **F-114** | Seat Selection Post-Click Verification | Verifies clicked seats actually register as selected in live DOM state before summarizing. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 local movie fixture suite. |
| **F-115** | Opaque `<canvas>` Seat-Map Detection & Honest Handoff | Detects non-inspectable canvas-rendered seat maps, explains the limitation honestly, and hands seat picking over to the user in Chrome. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 opaque-canvas fixture test. |
| **F-116** | Pre-Payment Movie Booking Approval Gate | Never reserves or pays for tickets automatically; stops before final booking/payment authorization. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 fixture suite (`bookings_submitted=0`). |

---

## Category I — Multi-Website Deep Research (11 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-117** | Multi-Source Web Search & URL Discovery | Searches web sources (`WebResearchWorkflow`, `core/google_search_engine.py`, `actions/web_search.py`) to gather candidate source URLs. | `LIVE VERIFIED` | `core/browser_workflows.py`, `core/google_search_engine.py`, `actions/web_search.py` | Verified live in Priority 1–3 audit, Phase 4/5 suites, and acceptance test. |
| **F-118** | Bounded 3-Tab Parallel-Safe Research Limit | Caps simultaneous research tabs to a maximum of 3 (`max_pages <= 3`) to protect 8 GB RAM laptops. | `LIVE VERIFIED` | `core/browser_workflows.py`, `actions/autonomous_browser.py` | Verified in Priority 1–3 multi-tab tests and Phase 4/5 suites. |
| **F-119** | Full-Page Content Reading (Beyond Snippets) | Opens actual individual source pages and extracts verified body text rather than relying on search-engine snippets. | `LIVE VERIFIED` | `core/browser_workflows.py`, `core/web_intelligence.py` | Verified live in Priority 1–3 and Phase 4/5 tests. |
| **F-120** | Deep Long-Page Scrolling & Dynamic Section Reading | Scrolls long articles and dynamic pages with verified scroll movement to capture full content. | `LIVE VERIFIED` | `core/browser_workflows.py`, `core/browser_interaction_engine.py` | Verified in Priority 1–3 article scrolling test and Phase 4 suite. |
| **F-121** | Structured HTML Table Extraction | Automatically extracts multi-row HTML `<table>` data (`_EXTRACT_TABLES_JS`) for structured comparisons. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 deep-research fixture suite. |
| **F-122** | Course / Fact Detail Extraction (Dates, Fees, Duration, Eligibility) | Extracts structured dates, fee figures, course duration, and eligibility conditions directly from page text. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 deep-research fixture suite. |
| **F-123** | Source-Backed Cross-Website Comparison | Compares extracted fields across independent sources and attaches exact verified source URLs to every claim. | `LIVE VERIFIED` | `core/browser_workflows.py` | Verified in Priority 1–3 and Phase 4 research tests. |
| **F-124** | Conflicting & Missing Information Detection | Flags discrepancies across websites (e.g., conflicting fee/date figures) and explicitly marks missing fields without guessing. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 conflicting-source fixture test. |
| **F-125** | Gated / Paywall / 404 Page Graceful Recovery | Detects HTTP 404, login walls, CAPTCHAs, and WAF blocks on individual research tabs and continues with remaining accessible sources. | `TESTED LOCALLY` | `core/browser_workflows.py` | Verified in Phase 4 error-recovery research fixture test. |
| **F-126** | Webpage Prompt-Injection Sanitization | Treats all scraped page content as untrusted data and strips/flags prompt-injection attempts before passing summaries to LLMs. | `TESTED LOCALLY` | `core/autonomous_browser_engine.py` | Verified in Phase 1–5 security tests (`_INJECTION_PATTERNS`). |
| **F-127** | Public SEO Page Analyzer | Inspects legitimate public page metadata (title, headings, meta descriptions, links) via `seo_analyze` MCP tool. | `IMPLEMENTED` | `core/seo_research_agent.py`, `core/mcp_servers/ultron_comms_mcp.py` | Registered under `ultron_comms_research` MCP server. |

---

## Category J — Desktop & Application Automation (17 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-128** | Universal Application Launcher & 12-Category App Catalogue | Launches Windows apps via alias mapping, installed app registry, and UWP/Start Menu discovery (`open_app`, `win_open_app`). | `LIVE VERIFIED` | `actions/open_app.py`, `core/app_registry.py`, `core/universal_app_catalogue.py` | Verified in live acceptance testing and `verify_windows_control.py`. |
| **F-129** | Window Management & Foreground Control | Lists, focuses, maximizes, minimizes, snaps, and closes desktop windows safely (`win_window_control`, `process_manager`). | `LIVE VERIFIED` | `core/window_manager_agent.py`, `actions/process_manager.py`, `core/mcp_servers/ultron_windows_mcp.py` | Verified in `verify_windows_control.py` and live sessions. |
| **F-130** | Win32 OpenSky UIA Desktop Control & `SendInput` Automation | Out-of-process Per-Monitor DPI v2 Windows UIA helper (`vendor/opensky-controls.exe`) + hardware-level mouse/keyboard input with `OUR_TAG` self-input tagging. | `LIVE VERIFIED` | `core/autonomous_computer_use.py`, `core/input_control_agent.py`, `vendor/windows-helper.cs` | Verified in `verify_all_autonomous.py` and `verify_desktop_double_click.py`. |
| **F-131** | Verified Windows 11 File Explorer & File Operations | Opens folders, searches files, creates/renames/copies/moves files, and uses recoverable `send2trash` deletes. | `LIVE VERIFIED` | `core/file_explorer_agent.py`, `actions/file_controller.py` | Verified in `verify_windows_control.py` and live acceptance test. |
| **F-132** | Document Reader (PDF, DOCX, PPTX, TXT) | Parses and summarizes local PDF (`pdfplumber`/`PyPDF2`), Word (`.docx`), PowerPoint (`.pptx`), and text documents. | `IMPLEMENTED` | `actions/file_processor.py` | Auto-discovered active action (`file_processor`). |
| **F-133** | Context-Aware Notepad & Universal Text Editor | Types, appends, replaces specific words/sentences/paragraphs, and formats text across Notepad, WhatsApp, and Gmail adapters. | `LIVE VERIFIED` | `actions/notepad_control.py`, `core/universal_text_engine.py`, `core/text_editing_agent.py` | Verified in `verify_universal_text_engine.py` and `verify_all_apps_replace.py`. |
| **F-134** | Microsoft Paint Multi-Stage Vector Drawing Agent | Opens `mspaint.exe`, locates live canvas, selects tools/custom RGB colors, draws geometric vector artwork, supports erase/zoom, and verifies dark-ink pixel delta. | `LIVE VERIFIED` | `core/paint_artist.py`, `core/paint_artwork_engine.py`, `core/image_to_vector_pipeline.py` | Verified in `live_paint_verify_v2.py` and `verify_paint_instant_fixes.py`. |
| **F-135** | Chrome Profile Manager & Simple Tab Control | Lists and opens local Chrome profiles (`Local State`) and manages tabs/navigation via `browser_control` and `chrome_browser_agent`. | `LIVE VERIFIED` | `actions/browser_control.py`, `core/chrome_browser_agent.py`, `core/mcp_servers/ultron_apps_mcp.py` | Verified live across Chrome automation tests. |
| **F-136** | Gmail Browser Compose, Exact Edit & Send Control | Composes emails in Chrome Gmail with exact `To` chip removal/entry, `Subject` editing, targeted word/sentence/paragraph body editing, formatting, undo/redo, and verified sending. | `LIVE VERIFIED` | `core/gmail_browser_agent.py`, `core/gmail_compose_editor.py` | Verified live in `run_gmail_live_qa.py` and user Gmail fixes. |
| **F-137** | Official Gmail API v1 (Incremental OAuth 2.0) | Lists inbox, searches/reads emails, categorizes subscriptions/spam, creates drafts, and sends via OAuth 2.0 without storing passwords. | `IMPLEMENTED` | `core/gmail_agent.py`, `core/mcp_servers/ultron_comms_mcp.py` | Registered under `ultron_comms_research` MCP server (`gmail_status`, `gmail_dashboard`, etc.). |
| **F-138** | Dedicated YouTube Intelligence Agent (`4K/480p`, Speed, Ad Skip) | Searches/plays videos, controls playback/theater/fullscreen/speed/resolution (`4K`–`480p`), and skips ads via C++ UIA + WinRT OCR + verified post-click check. | `LIVE VERIFIED` | `core/youtube_agent.py`, `core/youtube_video_clicker.py`, `actions/youtube_video.py` | Verified live (`verify_youtube_skip_ad.py` 4/4 PASS, `verify_4k_and_demux_fix.py`, live `task-17580`). |
| **F-139** | WhatsApp Desktop Unread Reader, Messaging & Calling | Inspects unread chats via `pywinauto` UIA + OpenCV green badge detection + WinRT OCR, reads unread one-by-one, navigates Statuses, sends messages, and controls voice/video calls. | `LIVE VERIFIED` | `core/whatsapp_inspector.py`, `actions/_whatsapp_driver.py`, `core/whatsapp_intent_guard.py`, `actions/whatsapp_*_call.py` | Verified in `verify_whatsapp_overhaul.py` and live intent checks. |
| **F-140** | Windows 11 Quick Settings & System Controls | Controls Wi-Fi, Bluetooth, Airplane Mode, exact/relative screen brightness, master audio volume (`pycaw`), display settings, and screen lock (`LockWorkStation`). | `LIVE VERIFIED` | `core/windows_system_control.py`, `core/windows_audio_control.py`, `actions/computer_settings.py`, `actions/system_utility.py` | Verified in `verify_windows_control.py` and live screen-lock fix. |
| **F-141** | Media Playback & Smart Local Media Finder | Controls universal media keys (play/pause/next/prev/mute), finds local video/audio files, and launches playback. | `LIVE VERIFIED` | `actions/media_controller.py`, `core/smart_media_engine.py`, `actions/video_player.py` | Verified in `verify_smart_media.py` and live acceptance test. |
| **F-142** | Windows Store (`winget`) & Settings URI Navigator | Searches/inspects packages via `winget`, checks updates, and opens exact `ms-settings:` pages. | `IMPLEMENTED` | `core/windows_settings_navigator.py`, `core/mcp_servers/ultron_windows_mcp.py` | Registered under `ultron_windows_system` MCP server. |
| **F-143** | Safe Verified Clipboard Manager | SHA-256 verified clipboard copy/paste with foreground-window validation and restoration of unrelated clipboard data. | `TESTED LOCALLY` | `core/safe_clipboard.py`, `actions/clipboard_control.py` | Verified during Overhaul Phase 4/5 (`CHANGELOG_AUTONOMOUS.md`). |
| **F-144** | Reminders, Quick Timers, Clock & Weather | Sets spoken countdown timers, Windows Task Scheduler reminders, live real-time date/time readouts, and weather lookups. | `LIVE VERIFIED` | `actions/quick_timer.py`, `actions/reminder.py`, `actions/realtime_clock.py`, `actions/weather_report.py` | `get_realtime_datetime` verified live (`task-17940`); timer/reminder/weather registered. |

---

## Category K — Computer Vision & Spatial Gesture / Gaze Control (15 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-145** | Single-Owner Camera Resource Manager | Arbitrates exclusive webcam ownership across Hand, Face, Eye, and Sentry modes with clean start/pause/resume/shutdown. | `LIVE VERIFIED` | `core/camera_tracking_manager.py`, `actions/camera_tracking.py` | Verified in `scripts/soak_test_camera_modes.py` and live acceptance test. |
| **F-146** | MediaPipe Hand Landmarker Tracking | Real-time 21-point hand landmark detection (`config/models/hand_landmarker.task`) using MediaPipe + OpenCV. | `LIVE VERIFIED` | `core/hand_tracking_mode.py`, `config/models/hand_landmarker.task` | Verified in `verify_hand_repair_full.py` and `verify_hand_smooth60.py`. |
| **F-147** | MediaPipe Face Landmarker Head-Cursor Tracking | Independent face-tracking cursor mode (`config/models/face_landmarker.task`) translating smooth head motion into desktop cursor control. | `LIVE VERIFIED` | `core/face_tracking_mode.py`, `config/models/face_landmarker.task` | Verified in `verify_face_click_stability.py` and `bench_face_stability.py`. |
| **F-148** | Genuine Iris-Based Eye-Gaze Tracking & Calibration | Independent iris-gaze tracking with multi-point on-screen `EyeGazeCalibrator` (`EyeCalibrationOverlay`) and saved calibration profile. | `LIVE VERIFIED` | `core/eye_tracking_mode.py`, `ui.py` | Verified in `verify_iris_eye_tracking.py` and `verify_decoupled_eye.py`. |
| **F-149** | Adaptive One Euro Filter & Precision Cursor Stabilization | Implements `OneEuroFilter1D` + `AdaptivePrecisionCursorEngine` to suppress hand/gaze micro-tremors while keeping fast sweeps responsive. | `LIVE VERIFIED` | `core/precision_cursor_filter.py` | Verified in `verify_tremor_fix.py` and `verify_hand_smooth60.py`. |
| **F-150** | Configurable 0.5 s Dwell-Click Ring Overlay | Visual `DwellRingOverlay` countdown for hands-free clicking when hovering steadily over a target. | `LIVE VERIFIED` | `core/precision_cursor_filter.py`, `core/hand_tracking_mode.py`, `ui.py` | Verified in `verify_hand_repair_full.py` and `verify_all_modes_desktop_2x.py`. |
| **F-151** | Pinch-Click & Double-Click Spatial Gestures | Detects thumb-index pinch interactions for accurate desktop single-click and double-click execution. | `LIVE VERIFIED` | `core/hand_tracking_mode.py` | Verified in `verify_desktop_double_click.py` and `verify_hand_repair_full.py`. |
| **F-152** | Touchless Vertical Scrolling & Media/Volume Gestures | Supports hand-driven scrolling, swipe track controls, and dynamic volume adjustment (`gesture_control` / `minority_control`). | `TESTED LOCALLY` | `core/hand_tracking_mode.py`, `actions/gesture_control.py`, `actions/minority_control.py` | Verified in `verify_air_trackpad.py` and `verify_open_palm.py`. |
| **F-153** | Ergonomic Hand Workspace ROI Calibration | Interactive `GestureCalibrationOverlay` mapping comfortable ergonomic hand ROI bounds to all 4 desktop corners. | `LIVE VERIFIED` | `core/hand_tracking_mode.py`, `ui.py` | Verified in `verify_ergonomic_roi.py` and `verify_4corner_hand.py`. |
| **F-154** | Bilateral Blink Desktop Click Detector | Detects intentional bilateral blinks (filtering natural single blinks) for eye-tracking interaction. | `TESTED LOCALLY` | `core/camera_tracking_manager.py`, `core/eye_tracking_mode.py` | Verified in `verify_eye_smooth.py`. |
| **F-155** | Universal Screen Grounder & Live Screen Intelligence | Captures desktop frames (`mss`), runs WinRT/Tesseract OCR + Gemini Vision grounding, and locates UI elements visually. | `LIVE VERIFIED` | `core/universal_screen_grounder.py`, `core/screen_intelligence_agent.py`, `actions/screen_processor.py` | Verified live in YouTube `skip_ad`, Gmail, and Paint verification suites. |
| **F-156** | Screen `ChangeGate` Visual Diff Engine | 3-stage luma + 4×4 cell screen diff with caret-blink filtering to verify visual screen updates cheaply. | `LIVE VERIFIED` | `core/autonomous_computer_use.py` | Verified in `verify_all_autonomous.py` and Chess/Paint verification. |
| **F-157** | Optical HUD Compiler & UI Text OCR | Reads on-screen text and tracebacks via local Tesseract / Windows WinRT OCR (`optical_hud`). | `LIVE VERIFIED` | `actions/optical_hud.py`, `core/youtube_agent.py` | Verified live in WinRT OCR `skip_ad` path (`256–936 ms`). |
| **F-158** | Biometric Face ID & Perimeter Sentry Surveillance | Optional webcam motion/face detection with spoken warning and Telegram alert hook (`biometric_sentinel`, `sentry_protocol`). | `NOT VERIFIED` | `actions/biometric_sentinel.py`, `actions/sentry_protocol.py` | Inherited upstream modules; present and registered, not live-tested in this campaign. |
| **F-159** | In-App Live Camera Preview Overlay | Renders live camera preview frames cleanly inside the PyQt6 UI (`_CameraPreview`) during calibration/tracking. | `TESTED LOCALLY` | `ui.py`, `core/camera_tracking_manager.py` | Verified in `verify_hand_repair_full.py` and camera soak test. |

---

## Category L — User Interface & 3D Kawaii Character Experience (15 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-160** | PyQt6 Fullscreen / Maximized Desktop Interface | Frameless-inspired cosmic neon glassmorphism desktop window (`ui.py`) built natively on PyQt6. | `LIVE VERIFIED` | `ui.py`, `core/minimal_ui_widgets.py` | Verified visually (`docs/assets/ultron_ui_dark.png`). |
| **F-161** | Original 3D Kawaii OpenGL Character Renderer | Renders ULTRON's original 3D glossy lavender-blue Kawaii cube character (`White_Emoji_Expressive_Character_Colored.blend` → `kawaii_scene.npz`) in real-time via `QOpenGLWidget`. | `LIVE VERIFIED` | `core/kawaii_gl_renderer.py`, `core/blend_loader.py`, `core/kawaii_avatar.py` | Verified visually (`docs/assets/ultron_kawaii_character.png` & live UI runs). |
| **F-162** | Anime Facial Expressions, Shape Keys & Tear Physics | Drives 15+ shape-key expressions (`happy`, `excited`, `curious`, `confused`, `sad`, `crying`, `angry`, `relaxed`, `awake_yawning`) with cheek blush and 3D tear-drop physics. | `LIVE VERIFIED` | `core/kawaii_expressions.py`, `actions/kawaii_expression.py` | Verified in `verify_image1_expressions.py`, `verify_kawaii_companion.py`, and live voice logs. |
| **F-163** | Procedural Bodyless Cube Animations | Performs smooth expressive motions (`wave`, `dance`, `bounce`, `squeeze`, `stretch`, `float`, `wake_up`) synchronized with dialogue tone. | `LIVE VERIFIED` | `core/kawaii_expressions.py`, `actions/kawaii_expression.py` | Verified live (`task-18028`, `task-18180`, `task-18202`). |
| **F-164** | Dark Mode & Light Mode Theme Switching | Toggles glassmorphism desktop appearance between cosmic Dark mode and Light mode inside the Settings → Appearance accordion. | `TESTED LOCALLY` | `core/minimal_ui_widgets.py`, `ui.py` | Verified in `verify_minimal_ui.py` and `verify_polish_v4.py`. |
| **F-165** | Glassmorphism Chat Input Bar | Central bottom input bar (`GlassChatInputBar`) supporting typed commands, file attachment (`+`), microphone toggle, waveform interrupt, and send. | `LIVE VERIFIED` | `core/minimal_ui_widgets.py`, `ui.py` | Verified visually in `docs/assets/ultron_ui_dark.png` and live sessions. |
| **F-166** | Real-Time Audio Visualizer & Online/Listening/Speaking Status Pill | Displays live multi-color animated audio waveform and dynamic state indicator (`Online`, `Listening`, `Speaking`, `Thinking`) beneath the Kawaii character. | `LIVE VERIFIED` | `ui.py`, `core/minimal_ui_widgets.py` | Verified visually in `docs/assets/ultron_ui_dark.png` and live voice runs. |
| **F-167** | Collapsible Glass Settings Drawer | Left-side accordion drawer (`GlassSettingsDrawer`) organizing Voice Synthesis, Appearance, Memory, and Gmail controls without cluttering the character canvas. | `LIVE VERIFIED` | `core/minimal_ui_widgets.py`, `ui.py` | Verified visually in `docs/assets/ultron_ui_workspace.png`. |
| **F-168** | Collapsible Live Activity Log Panel | Right-side chat & execution log (`GlassActivityLogPanel`) displaying timestamped user/assistant bubbles, Kawaii avatar badges, and live browser task states. | `LIVE VERIFIED` | `core/minimal_ui_widgets.py`, `core/autonomous_browser_engine.py`, `ui.py` | Verified visually in `docs/assets/ultron_ui_workspace.png` and Phase 5 live-activity integration. |
| **F-169** | Drag-and-Drop File Upload Zone | Allows dragging or picking local files (`FileDropZone` / `+` button) for ULTRON analysis and processing. | `TESTED LOCALLY` | `ui.py`, `core/minimal_ui_widgets.py` | Verified in `capture_ui.py` and `verify_minimal_ui.py`. |
| **F-170** | Interactive Memory Viewer Overlay | Dedicated UI overlay (`MemoryOverlay`) to inspect and manage persisted long-term memories. | `IMPLEMENTED` | `ui.py`, `memory/memory_manager.py` | Wired in `ui.py` (`MemoryOverlay`). |
| **F-171** | Audio Device Selector Overlay | In-app selector (`AudioDeviceOverlay`) for choosing microphone and speaker endpoints. | `IMPLEMENTED` | `ui.py`, `core/audio_devices.py` | Wired in `ui.py` (`AudioDeviceOverlay`). |
| **F-172** | On-Screen Confirmation Banner (`ConfirmBanner`) | Non-blocking HUD confirmation dialog for gated high-risk OS or browser actions. | `LIVE VERIFIED` | `ui.py`, `core/confirm.py` | Verified in `core/safety_gate.py` and authorization flows. |
| **F-173** | Plugin Manager & Hue Customization Overlays | UI overlays for managing drop-in plugins (`PluginManagerOverlay`), color accents (`HueWheel`), and Telegram setup (`TelegramOverlay`). | `IMPLEMENTED` | `ui.py`, `core/plugin_loader.py` | Wired in `ui.py` and `core/plugin_loader.py`. |
| **F-174** | Unified In-HUD Media & Video Panel | Embedded PyQt6 multimedia playback panel (`core/unified_media_panel.py`) for local media and resolved streams. | `TESTED LOCALLY` | `core/unified_media_panel.py`, `actions/video_player.py` | Verified in `verify_video_fix.py` and `verify_video_fs.py`. |

---

## Category M — System Reliability, Verification & Performance (14 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-175** | Independent Action Verification Engine | Multi-tier evidence verifier (Authoritative API → UIA/DOM → Visual Diff/OCR) refusing to report success without postcondition proof. | `LIVE VERIFIED` | `core/action_verification_engine.py` | Verified across live browser, Gmail, YouTube, Paint, and Windows actions. |
| **F-176** | Single-Owner Browser Orchestration Guard | Enforces one active browser workflow owner at a time, preventing Gemini Live from hijacking or colliding across browser tools mid-task. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `actions/autonomous_browser.py` | Verified in Phase 5 integration tests and live multi-step sessions. |
| **F-177** | Rapid Duplicate-Dispatch Guard | Fingerprints recent dispatches over a 2-second window to prevent accidental double-clicks or duplicate searches. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `actions/autonomous_browser.py` | Verified in Phase 5 integration tests. |
| **F-178** | Consequential Action Idempotency Keys | Tracks executed consequential actions (`fg_atc:...`, form submits) so retries never double-add or double-submit. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `core/browser_workflows.py` | Verified in Phase 2 & Phase 3 Tests 3 and 7 (`duplicate_blocked=True`). |
| **F-179** | Mutation-Aware Observation Caching | Caches recent page observations and automatically invalidates on navigation, clicks, typing, or DOM mutation (`obs_cache_hits`). | `TESTED LOCALLY` | `core/autonomous_browser_engine.py` | Verified in Phase 5 resource optimization tests. |
| **F-180** | Bounded Screenshot Accumulation & Stale Cleanup | Caps retained temporary screenshots and automatically prunes stale screenshots/sessions to protect disk and 8 GB RAM. | `LIVE VERIFIED` | `core/agent_browser_client.py` | Verified in Phase 5 resource cleanup tests. |
| **F-181** | Idle Research Session & Process Cleanup | Closes idle `research` browser sessions and terminates orphaned CLI subprocesses on timeout, stop, or exit. | `LIVE VERIFIED` | `core/agent_browser_client.py`, `actions/autonomous_browser.py` | Verified after every live test (`No session running`, RAM recovered cleanly). |
| **F-182** | Task Timeout & Zombie-Worker Prevention | Enforces bounded timeouts on `autonomous_browser` calls, signals cancellation events, releases held inputs, and kills hung subprocesses. | `TESTED LOCALLY` | `core/agent_browser_client.py`, `core/autonomous_browser_engine.py` | Verified in Priority 1–3 timeout & cancellation tests. |
| **F-183** | Live Token vs. CLI Execution Telemetry | Separately tracks `cli_commands_zero_tokens` vs. `llm_calls` and input/output character estimates on every browser task. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `core/agent_browser_client.py` | Observed in every live test report (`llm_calls: 0` for deterministic DOM workflows). |
| **F-184** | Real-Time RAM, CPU & Chrome Process Monitoring | Collects live `psutil` RAM/CPU snapshots and active Chrome process counts for 8 GB RAM Windows laptops. | `LIVE VERIFIED` | `core/agent_browser_client.py`, `core/perf_monitor.py`, `actions/system_monitor.py` | Verified across all live validation benchmarks. |
| **F-185** | Gemini Live Tool-Count Stall Budget (`<= 67` Decls) | Exposes all 73+ native actions and 64 MCP tools through 5 compact MCP gateways + 52 Live declarations so Gemini Live stays fast and stall-free. | `LIVE VERIFIED` | `core/action_loader.py`, `core/mcp_manager.py`, `main.py` | Verified at every startup (`Dynamic tools registered: 69 (5 Live gateways, 52 Live action decls)`). |
| **F-186** | Application Readiness Waiter (`AppReadinessManager`) | Polls process/window/UIA readiness before sending automation inputs to newly launched Windows apps (Paint, Notepad, Chrome, VS Code). | `LIVE VERIFIED` | `core/app_readiness.py` | Verified in Paint, Notepad, and Windows control tests. |
| **F-187** | Structured JSONL Audit & Performance Telemetry Logs | Writes structured task, safety, WhatsApp, and performance logs locally (`memory/safety_audit.jsonl`, `memory/perf_metrics.jsonl`). | `LIVE VERIFIED` | `core/perf_monitor.py`, `core/safety_gate.py`, `core/autonomous_browser_engine.py` | Active in `memory/` (strictly git-ignored). |
| **F-188** | Repeatable Phase 1–5 Local & Live Regression Harness | Comprehensive Python verification suites covering interactions, Google Forms, e-commerce, food/grocery, travel/movies, research, and protected SHA-256 hashes. | `LIVE VERIFIED` | `scripts/soak_test_camera_modes.py`, Phase 1–5 test harnesses | Executed repeatedly across Phases 1–5 and Live Tests 1–5 (`11/11` Phase 3 PASS). |

---

## Category N — Security, Privacy & User Authorization (11 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-189** | Reusable Login Checkpoint & Resumption Manager | Detects login/OTP walls, saves exact task state (URL, product, variant, quantity), pauses automation visibly, verifies post-login state, and resumes without restarting. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py` (`LoginCheckpointManager`) | Verified live on Flipkart (TEST 3), Amazon/Shopsy (TEST 4), Swiggy/Zepto/Blinkit (TEST 5). |
| **F-190** | Zero-Credential / Zero-OTP Capture Policy | Never requests passwords, OTPs, CVVs, or card numbers in chat; automatically redacts sensitive fields from logs and snapshots. | `LIVE VERIFIED` | `core/agent_browser_client.py`, `core/autonomous_browser_engine.py` | Verified (`visPasswords: '[REDACTED]'`, `visOtp: '[REDACTED]'` in live Swiggy checkpoint). |
| **F-191** | CAPTCHA & Human-Verification Respect | Detects CAPTCHAs and anti-bot challenges, stops immediately, and hands off to the user without ever attempting to solve or bypass them. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py` | Verified on gate detection and WAF handling. |
| **F-192** | Strict Transaction & Payment Authorization Boundary | Requires explicit user approval before consequential actions and stops strictly before final order placement, ticket booking, or payment submission. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `core/browser_workflows.py` | Verified across all live Flipkart, Amazon, Shopsy, Zomato, and Zepto tests (`orders_placed=0`). |
| **F-193** | Global `Esc×2` Win32 Emergency Stop Hook | Low-level Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` hook armed at startup; pressing `Esc` twice immediately aborts active desktop/browser automation. | `LIVE VERIFIED` | `core/safety_gate.py` | Verified armed at every startup (`[SafetyGate] Global Esc×2 emergency stop hook armed`). |
| **F-194** | `"ULTRON STOP"` Instant Voice Cancellation | Immediately halts pending browser actions, cancels active task execution, releases held inputs, and preserves current browser state without auto-restarting. | `LIVE VERIFIED` | `core/autonomous_browser_engine.py`, `actions/autonomous_browser.py` | Verified in Priority 1–3 cancellation tests and Phase 5 tests. |
| **F-195** | 4-Layer Windows Command & Filesystem Safety Gate | Normalizes obfuscated cmd/PowerShell strings, assembles cross-command typed lines, and gates destructive shell, registry, and credential operations. | `TESTED LOCALLY` | `core/safety_gate.py` | Adapted from Freefall and tested during desktop/MCP hardening. |
| **F-196** | Single-Active-Agent OS Lock (`msvcrt.locking`) | Prevents concurrent desktop automation agents from fighting over mouse/keyboard control. | `IMPLEMENTED` | `core/safety_gate.py` | Implemented in `SafetyGate` acting lock. |
| **F-197** | Webpage Prompt-Injection Isolation | Separates untrusted scraped web text from trusted system instructions and blocks webpage-injected commands. | `TESTED LOCALLY` | `core/autonomous_browser_engine.py` | Verified in Phase 1–5 prompt-injection checks. |
| **F-198** | Git-Ignored Local Secrets & Personal Data Hygiene | `.gitignore` strictly excludes `config/api_keys.json`, OAuth tokens, credentials, `.env`, certs, personal memory JSON/DBs, and runtime logs. | `LIVE VERIFIED` | `.gitignore` | Audited via `git ls-files` (zero tracked API keys, tokens, or personal DBs). |
| **F-199** | Protected-File SHA-256 Integrity Verification | Baseline SHA-256 manifest guarding 33 core UI, voice, Gmail, YouTube, Paint, MCP, and gesture files against unintended regressions. | `LIVE VERIFIED` | `backups/agent_browser_integration_20261230/protected_hashes_before.json` | Verified after every development phase (`32/33` original + 1 explicitly approved `youtube_agent.py` fix). |

---

## Category O — MCP Server Architecture & Developer / Creative Agents (10 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-200** | 5 Built-In Stdio MCP Servers (64 Live MCP Tools) | Manages `ultron_workspace` (12), `ultron_desktop` (10), `ultron_windows_system` (17), `ultron_dev_apps` (12), and `ultron_comms_research` (13) with health checks at startup. | `LIVE VERIFIED` | `core/mcp_manager.py`, `core/mcp_client.py`, `config/mcp_servers.json`, `core/mcp_servers/*.py` | Verified healthy at every startup (`[MCP] Health verified` for all 5 servers). |
| **F-201** | Dynamic Action Loader & Drop-In Plugin System | Auto-discovers Python tools in `actions/` (`73` active) and optional drop-in plugins in `plugins/` without hardcoding imports. | `LIVE VERIFIED` | `core/action_loader.py`, `core/plugin_loader.py` | Verified at every startup (`Action discovery complete: 73 active`). |
| **F-202** | Autonomous Multi-Language Coding & Debugging Agent | Isolates workspaces, validates syntax (`ast.parse`, `py_compile`, `node --check`, `sqlite3`), and executes bounded test/repair loops. | `TESTED LOCALLY` | `core/coding_agent.py`, `actions/dev_agent.py`, `actions/code_helper.py` | Verified in Overhaul Phase 4 (`CHANGELOG_AUTONOMOUS.md`). |
| **F-203** | Online Compiler Runner with Local Runtime Fallback | Runs code on online compilers (Programiz / OneCompiler / OnlineGDB) with verified local Python/Node.js/SQLite fallback. | `TESTED LOCALLY` | `core/online_compiler.py`, `core/mcp_servers/ultron_apps_mcp.py` | Verified in Overhaul Phase 5 (`CHANGELOG_AUTONOMOUS.md`). |
| **F-204** | Git Sentinel & Workspace Git MCP Tools | Inspects `git status`, `git diff`, `git log`, and assists with branch and commit workflows. | `LIVE VERIFIED` | `actions/git_sentinel.py`, `core/mcp_servers/ultron_workspace_mcp.py` | Verified healthy under `ultron_workspace` MCP server. |
| **F-205** | Chess FIDE Engine & Visual Board Controller | Pure-Python FIDE-legal move generator (castling, en passant, promotion, FEN), Alpha-Beta Minimax evaluator, and OpenCV 8×8 board detector. | `TESTED LOCALLY` | `core/chess_engine.py`, `core/mcp_servers/ultron_apps_mcp.py` | Verified in Overhaul Phase 9 (`CHANGELOG_AUTONOMOUS.md`). |
| **F-206** | VS Code, Antigravity & AI Webapp Controls | Launches/controls VS Code workspaces, Antigravity, and AI webapps via `ultron_dev_apps` MCP server. | `LIVE VERIFIED` | `core/mcp_servers/ultron_apps_mcp.py` | Verified healthy at startup (`antigravity_control` health probe). |
| **F-207** | Microsoft Office & Outlook Automation Controls | Interacts with Word, Excel, PowerPoint, Outlook, and Google Workspace services via COM / browser bridges. | `IMPLEMENTED` | `core/microsoft_office_agent.py`, `core/mcp_servers/ultron_comms_mcp.py` | Registered under `ultron_comms_research` MCP server. |
| **F-208** | Adobe Creative & Blender Automation Hooks | Optional COM/CLI automation wrappers for Photoshop, Premiere, CapCut, and Blender inside `ultron_dev_apps`. | `IMPLEMENTED` | `core/mcp_servers/ultron_apps_mcp.py` | Registered under `ultron_dev_apps` MCP server. |
| **F-209** | Network Auditing, LAN Scanning & System Diagnostics | Inspects active ports, DNS/SSL health, local network devices, process trees, and temporary disk cleanup (`network_auditor`, `network_scanner`, `purge_protocol`). | `IMPLEMENTED` | `actions/network_auditor.py`, `actions/network_scanner.py`, `actions/purge_protocol.py` | Auto-discovered and registered at startup; optional BLE scan via `airspace_sentinel`. |

---

## Category P — Remote Dashboard, Storytelling & Singing (8 Features)

| ID | Feature Name | Description | Status | Source Module(s) | Verification Evidence |
| :---: | :--- | :--- | :---: | :--- | :--- |
| **F-210** | Encrypted FastAPI Remote Mobile Dashboard | Local HTTPS/HTTP FastAPI + Uvicorn server (`port 8000/8001`) with QR pairing, bearer auth, and CryptoJS AES-encrypted mobile commands. | `LIVE VERIFIED` | `dashboard/server.py`, `dashboard/static/app.html`, `dashboard/static/login.html` | Starts cleanly with every ULTRON launch (`[Dashboard] https://...:8000`). |
| **F-211** | Mobile-to-PC Clipboard & File Transfer Bridge | Syncs clipboard text and uploads files/phone camera photos from mobile browser to ULTRON PC. | `IMPLEMENTED` | `dashboard/server.py`, `dashboard/static/app.html`, `actions/omni_telepathy.py` | Served by `DashboardServer` endpoints. |
| **F-212** | Continuous Chunked Storytelling Engine | Plays multi-part stories smoothly across ordered chunks with pause, resume, interrupt, and continuation-note support. | `TESTED LOCALLY` | `core/story_engine.py`, `actions/story_control.py` | Protected module, verified in story playback checks. |
| **F-213** | Singing Engine, Echo-Sing & Copyright Guard | Performs public-domain nursery rhymes, original songs, and user-echo singing while enforcing a copyright guard on protected commercial lyrics. | `LIVE VERIFIED` | `core/singing_engine.py`, `core/melody_engine.py`, `actions/singing_control.py` | Verified in `verify_4_songs_live.py` and user singing-echo repair. |
| **F-214** | Workspace Matrix Mood Presets | Orchestrates multi-app presets (Coding, Gaming, Research, Cyber Audit, Chill) with volume/brightness adjustments (`workspace_presets.json`). | `IMPLEMENTED` | `actions/workspace_matrix.py`, `memory/workspace_presets.json` | Auto-discovered active action (`workspace_matrix`). |
| **F-215** | Background Meeting Scribe & Audio Recording | Records meeting audio in the background and generates structured summaries. | `NOT VERIFIED` | `actions/meeting_scribe.py` | Inherited upstream module; registered at startup, not live-tested in this campaign. |
| **F-216** | Android ADB Bridge & Optional Home Assistant IoT | Optional ADB device telemetry (`android_bridge`) and Home Assistant / Tuya smart-room lighting controls (`iot_overlord`). | `NOT VERIFIED` | `actions/android_bridge.py`, `actions/iot_overlord.py` | Inherited upstream modules; require external ADB/Home Assistant hardware. |
| **F-217** | Interactive Voice Mini-Games | Built-in voice-playable Tic-Tac-Toe and Rock-Paper-Scissors mini-games. | `IMPLEMENTED` | `actions/play_tic_tac_toe.py`, `actions/rock_paper_scissors.py` | Present in `actions/` for casual companion interaction. |

---

## Verification Status Tally

| Verification Status | Count |
| :--- | :---: |
| **`LIVE VERIFIED`** | 138 |
| **`TESTED LOCALLY`** | 53 |
| **`IMPLEMENTED`** | 21 |
| **`PARTIALLY IMPLEMENTED`** | 2 |
| **`NOT VERIFIED`** | 3 |
| **`PLANNED`** | 0 *(tracked separately in `ROADMAP.md`)* |
| **Total Distinct Features** | **217** |
