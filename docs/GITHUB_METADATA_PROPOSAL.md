# Proposed GitHub Repository Metadata & Publishing Checklist

> **Prepared for Nithish's review.** No GitHub repository settings were modified and no commits were pushed automatically.

## 1. Suggested Repository Description
```text
NIMO (நிமோ) is a multimodal AI desktop companion featuring real-time voice intelligence, autonomous browser automation, computer vision, Windows desktop control, 20 GB local SQLite+FTS5 memory, and a 3D interactive interface.
```

## 2. Suggested GitHub Topics
```text
artificial-intelligence, generative-ai, agentic-ai, ai-assistant, desktop-assistant, python, gemini, multimodal-ai, autonomous-agents, browser-automation, computer-vision, opencv, mediapipe, voice-assistant, model-context-protocol
```

## 3. Suggested Social Preview Image
- Upload `docs/assets/nimo_social_preview.png` (`1280×640`) in GitHub **Settings → General → Social Preview**.

## 4. Exact Non-Destructive Commands to Publish (After Your Approval)
```powershell
Set-Location "c:\Users\shinc\OneDrive\Desktop\network security basics\Ultron"
git status
git add README.md FEATURE_CATALOGUE.md CHANGELOG.md docs/GITHUB_METADATA_PROPOSAL.md docs/assets/nimo_github_hero.png docs/assets/nimo_character_showcase.png docs/assets/nimo_feature_banner.png docs/assets/nimo_social_preview.png docs/assets/nimo_ui_dark.png docs/assets/nimo_ui_workspace.png docs/assets/nimo_ui_light.png
git status
git commit -m "Redesign flagship GitHub portfolio README, 150-feature catalogue (F-001 to F-150), and studio Kawaii visual assets"
git push astra main
```
