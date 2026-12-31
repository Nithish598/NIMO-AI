# Third-Party Open-Source Notices & Attribution

Copyright (c) 2026 Nithish.  
Original ULTRON contributions, architectural enhancements, autonomous browser intelligence, UI/character integrations, MCP servers, and workflow modules.  
Third-party components, upstream code, and external dependencies remain subject to their respective licenses and copyright notices below.

---

## 1. Upstream Base Repository

### Ultron (Upstream Foundation)
- **Upstream Repository:** https://github.com/AbuZar-Ansarii/Ultron
- **Upstream Author:** Mohd Abuzar (`AbuZar-Ansarii`)
- **Upstream Baseline Commit:** `1f16aa1` (October 2026, `101` baseline files)
- **Upstream License Claim:** The upstream `README.md` stated *"This project is licensed under the MIT License"*, though no standalone `LICENSE` file was committed in the upstream repository. (See `LICENSE_REVIEW.md` for details.)
- **Upstream Lineage Note:** Inherited setup boilerplate originally carried `"MARK LIV"` strings from an earlier assistant template (rebranded to ULTRON in this repository while preserving upstream attribution).
- **Modifications & Extensions by Nithish:** Expanded from `101` upstream files to `438+` files (`337` newly authored modules/assets and extensive modifications across `374` files), adding the Vercel Agent Browser autonomous engine, Universal Google Forms engine, 4-store E-Commerce & 4-app Food/Grocery workflows, Travel/Movie/Deep Research engines, 5 built-in MCP servers (64 tools), MediaPipe Hand/Face/Eye tracking + One Euro filtering, Tamil-first Gemini Live language controller, 3D Kawaii OpenGL avatar & glassmorphism UI, Gmail browser/API agents, YouTube 4K/ad-skip agent, Paint vector drawing agent, Chess engine, and independent verification/safety layers.

---

## 2. Integrated Open-Source Reference Components

### 2.1 OpenSky
- **Repository:** https://github.com/saadkamal/opensky (commit `e989d925e477414e50a037dc09d64e72e03d965a`, v0.9.15)
- **License:** MIT License
- **Used / Adapted Components:**
  - `app/controls/windows-helper.cs` → included and compiled as `vendor/windows-helper.cs` and `vendor/opensky-controls.exe` (out-of-process Windows UIA accessibility helper with Per-Monitor DPI v2, DWM extended bounds, occlusion checks, and two-phase `InvokePattern`).
  - Win32 input hardening patterns (`MapVirtualKeyExW`, `KEYEVENTF_EXTENDEDKEY`, `ClipCursor`, `DWMWA_CLOAKED`) and observation binding / epoch cancellation patterns adapted into `core/autonomous_computer_use.py`.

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

### 2.2 Freefall
- **Repository:** https://github.com/walidboulanouar/freefall (commit `98c9b94ebe03bff926fb18f60092273ea39835f6`, v0.3.1)
- **License:** MIT License
- **Used / Adapted Components:**
  - 4-layer Windows Safety Gate rules (cmd/PowerShell obfuscation normalization, cross-command typed-line assembly, destructive/credential/payment confirmation floors, `msvcrt.locking` single-active-agent lock) adapted into `core/safety_gate.py`.
  - Low-level Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` Esc×2 emergency stop and `OUR_TAG = 0x05C7D1FE` self-input tagging adapted into `core/safety_gate.py` and `core/autonomous_computer_use.py`.
  - 3-stage Screen `ChangeGate` (luma diff + 4×4 cell diff with caret-blink filtering), 6-clock telemetry, and MCP desktop-tool schema conventions adapted into `core/autonomous_computer_use.py`, `core/mcp_servers/ultron_desktop_mcp.py`, and `core/task_orchestrator.py`.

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

---

### 2.3 Vercel Agent Browser (External CLI Dependency)
- **Repository:** https://github.com/vercel-labs/agent-browser
- **Package Version Verified:** `agent-browser` `v0.45.1`
- **License:** Apache License 2.0
- **Integration:** Invoked as an external CLI tool by `core/agent_browser_client.py` (not vendored in source). All Vercel Agent Browser commands, accessibility snapshots, and session features remain the work of Vercel Labs and its contributors under Apache-2.0.

---

### 2.4 Bundled Client-Side & Model Assets

| Component | Repository Path | Upstream Project / Author | License | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **CryptoJS** | `dashboard/static/crypto-js.min.js` | Jeff Mott / Evan Vosberg (`brix/crypto-js`) | MIT License | Used by the local remote dashboard for AES/SHA-256 payload encryption. |
| **Silero VAD ONNX** | `config/models/silero_vad.onnx` | Silero Team (`snakers4/silero-vad`) | MIT License | Local neural voice activity detection model. |
| **MediaPipe Hand & Face Landmarkers** | `config/models/hand_landmarker.task`, `config/models/face_landmarker.task` | Google MediaPipe (`google-ai-edge/mediapipe`) | Apache-2.0 | Pretrained hand and face landmark detection task bundles. |

---

## 3. Key Third-Party Python Libraries (Installed via `requirements.txt`)

ULTRON depends on external open-source Python packages installed separately via `pip` (not vendored in this repository), including:

| Library | License | Role in ULTRON |
| :--- | :--- | :--- |
| **PyQt6** (Riverbank Computing / Qt) | GPLv3 / Commercial | Desktop GUI windowing, widgets, multimedia, and OpenGL rendering (`ui.py`, `core/kawaii_gl_renderer.py`). |
| **google-genai** | Apache-2.0 | Gemini Live bidirectional streaming and REST reasoning. |
| **Playwright** | Apache-2.0 | Browser automation runtime. |
| **OpenCV (`opencv-python`)** | Apache-2.0 | Webcam vision, badge/board detection, and image processing. |
| **MediaPipe** | Apache-2.0 | Hand, face, and iris landmark tracking. |
| **ONNX Runtime (`onnxruntime`)** | MIT | Local Silero VAD inference. |
| **NumPy** | BSD-3-Clause | Audio DSP, 3D mesh/camera math, and vector scoring. |
| **FastAPI / Uvicorn** | MIT / BSD-3-Clause | Local HTTPS/HTTP remote control dashboard server. |
| **pywinauto / pywin32 / comtypes / pycaw** | BSD / PSF / MIT | Windows UIA automation, Win32 APIs, and audio mixer control. |
| **edge-tts / pyttsx3 / miniaudio / sounddevice** | GPLv3 / MPL-2.0 / MIT | Voice synthesis, audio decoding, and microphone/speaker streaming. |
| **yt-dlp** | Unlicense | Stream resolution for media/YouTube playback. |
| **Pillow / mss / pytesseract / psutil / cryptography** | HPND / MIT / Apache-2.0 / BSD-3-Clause | Screen capture, OCR, telemetry, and TLS certificates. |

*(See `LICENSE_REVIEW.md` for compatibility notes—particularly regarding PyQt6 GPLv3 and assets whose redistribution licenses require verification before public binary packaging.)*
