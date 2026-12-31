# License & Attribution Review Report

> **Audit Date:** 2026-12-31  
> **Scope:** Complete audit of repository files, git history (`9634040..0d818af`), bundled binaries/assets, and installed Python/Node dependencies.  
> **Policy:** No root `LICENSE` file was created or overwritten automatically. This report documents every legal, license, and attribution finding so **Nithish** can make an informed decision before publishing or re-licensing.

---

## 1. Summary of Findings

| Area | Finding | Severity | Recommended Action |
| :--- | :--- | :---: | :--- |
| **Upstream Root `LICENSE` File** | Upstream `https://github.com/AbuZar-Ansarii/Ultron` (`101` files at commit `1f16aa1`) declared *"This project is licensed under the MIT License"* in its `README.md`, **but never committed a root `LICENSE` file**. | **HIGH** | Do not invent an upstream `LICENSE` file or strip upstream attribution. Retain attribution to `Mohd Abuzar` (`AbuZar-Ansarii/Ultron`) in `THIRD_PARTY_NOTICES.md` and `CREDITS.md`, and scope Nithish's copyright notice strictly to Nithish's original additions and modifications. |
| **Inherited `"MARK LIV"` / Legacy Strings** | Upstream `setup.py`, `requirements.txt`, `core/installer.py`, `core/llm_client.py`, `core/stt.py`, `core/tts.py`, and `actions/cerebro_memory.py` contained inherited `"MARK LIV"` / `"MARK XL"` / `'user:abuzar'` strings, and `Prompt.txt` contained an unused external reverse-engineering prompt (`FatihMakes/Mark-LVI`). | **RESOLVED** | Rebranded all project-owned strings cleanly to ULTRON / Nithish and removed unused `Prompt.txt` (backed up locally), while keeping upstream attribution transparent in `THIRD_PARTY_NOTICES.md` and `CREDITS.md`. |
| **PyQt6 & `edge-tts` GPLv3 Copyleft** | `PyQt6` (Riverbank Computing) and `edge-tts` are licensed under **GPLv3** (PyQt6 also offers a commercial license). | **HIGH (if distributing binaries/source publicly)** | Fine for personal/portfolio use, **but** if publicly distributing ULTRON under a single project license while importing `PyQt6`, review GPLv3 compatibility (MIT-licensed source files are GPLv3-compatible when combined into a GPLv3 whole, whereas distributing the whole combined app strictly under MIT without a Qt/PyQt commercial license is generally incompatible with PyQt6's GPLv3 terms). |
| **Inherited MCU Ultron Artwork & `jarvis.ico`** | Inherited `ultron.jpeg`, `ultron_avatar.png`, `dashboard/static/ultron_avatar.png`, and `config/jarvis.ico` depicted copyrighted MCU Ultron / Iron Man arc-reactor imagery. | **RESOLVED** | Replaced `ultron_avatar.png` and `dashboard/static/ultron_avatar.png` with ULTRON's original unmodified Kawaii character (`512×512` RGBA), replaced `config/jarvis.ico` with `config/ultron.ico` (Kawaii multi-size `.ico`), updated `ui.py` and `core/ultron_avatar.py` references, and removed unused `ultron.jpeg`. |
| **3D Kawaii Character Asset (`White_Emoji_Expressive_Character_Colored.blend`)** | Located in `assets/kawaii/`. `meta.json` contains mesh/shape-key technical metadata only—**no creator or redistribution license metadata is stored in the repository**. | **MEDIUM** | Confirm origin (whether original to Nithish or downloaded under a specific 3D model license such as CC-BY / CC0 / Royalty-Free). If third-party, add the artist's required credit and license text to `THIRD_PARTY_NOTICES.md`. |
| **Drawing Reference Sheets (`memory/drawing_references/sheets/*.jpg`)** | Three reference collage sheets (`sheet1_30_pro_categories.jpg`, `sheet2_30_clean_vector.jpg`, `sheet3_everything_in_our_world.jpg`) plus extracted PNGs are currently tracked in git without recorded source URLs/licenses. | **MEDIUM** | Verify whether these reference sheets are original or third-party images before public redistribution; if third-party, consider moving them out of tracked git history or adding source attribution. |
| **OpenSky & Freefall (MIT)** | Properly attributed with full MIT license text in `THIRD_PARTY_LICENSES.md` and `THIRD_PARTY_NOTICES.md`. | **OK** | Keep both notices intact (`vendor/windows-helper.cs`, `vendor/opensky-controls.exe`, `core/safety_gate.py`, `core/autonomous_computer_use.py`). |
| **Vercel Agent Browser (Apache-2.0)** | External CLI tool (`v0.45.1`, Apache-2.0), not vendored in source. | **OK** | Attribution added in `THIRD_PARTY_NOTICES.md` and `CREDITS.md`. |
| **CryptoJS, Silero VAD, MediaPipe Models** | Bundled files (`dashboard/static/crypto-js.min.js` MIT, `config/models/silero_vad.onnx` MIT, `config/models/*.task` Apache-2.0). | **OK** | Attribution added in `THIRD_PARTY_NOTICES.md`. |

---

## 2. Existing Copyright Scope Recommendation

Until Nithish finalizes a repository-wide license choice (e.g., **GPLv3** for full PyQt6 compatibility, or **MIT** for Nithish's original modules with a clear PyQt6 dependency note), use the following accurate scoped notice:

```text
Copyright (c) 2026 Nithish.
Original ULTRON contributions and modifications.
Third-party components and upstream code remain subject to their respective
licenses and copyright notices (see THIRD_PARTY_NOTICES.md).
```

---

## 3. Privacy & Secret Hygiene Check

- `git ls-files` verified **zero tracked API keys, OAuth tokens, `.env` files, or personal memory databases**.
- Local files such as `config/api_keys.json`, `config/gmail_credentials.json`, `config/gmail_token.json`, `credentials.json.json`, `memory/long_term.json`, and `memory/conversation_history.json` are excluded by `.gitignore`.
- **Note on Git Commit Metadata:** Prior local commits (`0ab4fa6..0d818af`) contain a personal email in git commit author headers (`git log`). Never rewrite published git history without explicit planning; if desired for future commits, configure GitHub's `users.noreply.github.com` address locally via `git config user.email`.
