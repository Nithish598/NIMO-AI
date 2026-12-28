# Third-Party Open-Source Licenses & Attribution

ULTRON incorporates adapted architectural components and Windows-compatible utilities from the following MIT-licensed open-source reference projects. Neither project is OpenAI's proprietary Skydive source code.

---

## 1. OpenSky
- **Repository:** https://github.com/saadkamal/opensky.git (commit `e989d925e477414e50a037dc09d64e72e03d965a`, v0.9.15)
- **Used / Adapted Components:**
  - `app/controls/windows-helper.cs` → copied & compiled as `vendor/opensky-controls.exe` (out-of-process Windows UIA accessibility helper with Per-Monitor DPI v2, DWM extended bounds, occlusion checks, and two-phase `InvokePattern`).
  - Win32 input hardening patterns (`MapVirtualKeyExW` + `KEYEVENTF_EXTENDEDKEY`, `ClipCursor`, `DWMWA_CLOAKED`) and observation binding / epoch cancellation patterns adapted into `core/autonomous_computer_use.py`.
- **License:** MIT License

```text
MIT License

Copyright (c) 2026 Saad Kamal and Opensky contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 2. Freefall
- **Repository:** https://github.com/walidboulanouar/freefall.git (commit `98c9b94ebe03bff926fb18f60092273ea39835f6`, v0.3.1)
- **Used / Adapted Components:**
  - 4-layer Windows Safety Gate rules (cmd/PowerShell obfuscation normalization, cross-command typed-line assembly, destructive/credential/payment confirmation floors, `msvcrt.locking` single-active-agent lock) adapted into `core/safety_gate.py`.
  - Low-level Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` Esc×2 emergency stop and `OUR_TAG = 0x05C7D1FE` self-input tagging adapted into `core/safety_gate.py` & `core/autonomous_computer_use.py`.
  - 3-stage Screen `ChangeGate` (luma diff + 4×4 cell diff with caret-blink filtering), 6-clock performance telemetry, and MCP desktop-tool schema conventions adapted into `core/autonomous_computer_use.py`, `core/mcp_servers/ultron_desktop_mcp.py`, and `core/task_orchestrator.py`.
- **License:** MIT License

```text
MIT License

Copyright (c) 2026 Freefall contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
