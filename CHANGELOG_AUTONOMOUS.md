# ULTRON – Intelligent AI Desktop Assistant: Autonomous Agent Overhaul Changelog

> **Developed and maintained by Nithish** (`https://github.com/Nithish598/astra`)

## Overhaul Phase 1–17: Autonomous Intelligence, MCP Repair, Live Tool Budget, WhatsApp, Coding, Paint & Chess
- Backed up pre-overhaul files to `backups/overhaul_backup_v3/`.
- **Critical Gemini Live Tool-Count Stall Fix (`core/action_loader.py`, `core/mcp_manager.py`, `main.py`):**
  - Bisected live Gemini Live (`models/gemini-3.1-flash-live-preview`) stall at ~71+ function declarations vs. ~633 ms at <=67.
  - Added `expose_to_live` flag on `ActionRecord`: keeps all 26 legacy sci-fi actions and all 43 individual `mcp_<tool>` tools 100% runnable inside `ActionRegistry` (114 total runnable tools), while exposing **45 crisp high-signal tools** (including all **4 dynamic per-server MCP gateways**: `mcp_srv_ultron_workspace`, `mcp_srv_ultron_desktop`, `mcp_srv_ultron_windows_system`, `mcp_srv_ultron_dev_apps`) to Gemini Live!
- **Phase 3 — WhatsApp Complete Functional Repair (`core/whatsapp_inspector.py`, `ultron_apps_mcp.py`):**
  - Multi-layer WhatsApp Desktop inspection combining full `pywinauto` UIA sidebar walk + OpenCV green unread-badge detector (`#25D366`, excluding unrelated red/gray badges, Archived, and right chat pane) + Windows native WinRT OCR fallback.
  - Never reports `0` unread messages if WhatsApp is unreadable; clearly distinguishes `unread_chats_count` from `unread_messages_total`.
  - Added `WhatsAppReaderState` (`read_next_unread`, `continue_reading`, `stop_reading`) and screen-verified WhatsApp Status opening & navigation (`view_statuses`, `next_status`, `prev_status`).
- **Phase 4 & 5 — Autonomous Coding Agent, Safe Clipboard & Online Compiler (`core/coding_agent.py`, `core/safe_clipboard.py`, `core/online_compiler.py`):**
  - Existing VS Code workspace isolation (`~/Desktop/UltronProjects/<ProjectName>/`).
  - Real syntax validation (`ast.parse`/`py_compile`, `node --check`, `sqlite3`) + bounded run/diagnose/repair/retest loop.
  - SHA-256 verified clipboard copy/paste with OS foreground-window verification and unrelated clipboard restoration.
  - Online compiler runner (Programiz/OneCompiler/OnlineGDB) with verified local runtime fallback (Python, Node.js, SQLite).
- **Phase 8 — Microsoft Paint Drawing Intelligence (`core/paint_artist.py`):**
  - Opens `mspaint.exe`, waits via `AppReadinessManager`, locates real Paint canvas, draws multi-stroke geometric vector artwork (Elephant, Cat, Dog, House, Tree, Car, Human Face, Star, Diagram), and independently verifies real dark ink pixel delta on the Paint canvas.
- **Phase 9 — Chess Game Intelligence (`core/chess_engine.py`):**
  - Pure-Python FIDE-legal move generator & validator (castling, en passant, promotion, pins, check/checkmate/stalemate, FEN), Alpha-Beta Minimax tactical evaluator, OpenCV `findChessboardCornersSB` + grid-parity 8×8 board detector, and fair-play practice-mode move execution with `ChangeGate` board verification.
- **100% UI & Character Preserved:** `ui.py` SHA-256 hash verified byte-identical to backup.
