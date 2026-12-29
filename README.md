> **What this is:** A local-first, voice-capable desktop assistant for Windows with screen perception and safety-gated tool execution.
> **Who it's for:** Power users and developers experimenting with an autonomous desktop assistant and multi-provider voice pipeline.
> **Status:** Active preview — 2026-12-27
> **Proof status:** What is proven, preview, or owner-machine-only is stated per
> capability in the [support matrix](docs/SUPPORT_MATRIX.md). "Autonomous" below
> means safety-gated tool execution on the primary Windows desktop — every
> mutating action asks first — not unattended whole-machine operation.

---

# Ultron: Autonomous AGI-like Desktop Intelligence & Voice Operating Layer

<div align="center">

<img src="docs/img/hud-states.gif" alt="An illustration of the Ultron HUD in several states" width="680" />

<br/>

[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-lightgrey.svg)](LICENSE)
[![Python: 3.11 to 3.13](https://img.shields.io/badge/Python-3.11%20to%203.13-blue.svg)](docs/INSTALL.md)
[![Platform: Windows Native](https://img.shields.io/badge/Platform-Windows%20Native-0078D6.svg)](docs/INSTALL.md)
[![Fast checks](https://github.com/tanushgargjanuary-bot/Ultron-Jarvis/actions/workflows/fast-checks.yml/badge.svg?branch=main)](https://github.com/tanushgargjanuary-bot/Ultron-Jarvis/actions/workflows/fast-checks.yml)
[![Full verification](https://github.com/tanushgargjanuary-bot/Ultron-Jarvis/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/tanushgargjanuary-bot/Ultron-Jarvis/actions/workflows/verify.yml)
[![Architecture: Self--Healing & Memory](https://img.shields.io/badge/Architecture-Self--Healing%20%26%20Memory-blueviolet.svg)](ARCHITECTURE.md)

<p align="center">
  <strong>A voice-first, agentic desktop environment running natively on your personal computer.</strong><br/>
  Real-time voice streaming • Autonomous computer control • Self-healing runtime • Evidence-led meta-tool discovery • Isolated multi-agent tool execution
</p>

</div>

---

## 🌟 Overview

Ultron is not a toy wrapper around an API. It is an agentic personal intelligence layer engineered directly over native Windows. You speak to it naturally via streaming bidirectional audio or chat; it sees your screen, manipulates native desktop applications, searches and reads verified public web pages, performs long-running developer and productivity workflows, and verifies every operation through strict safety and reversible undo mechanisms.

<div align="center">

![Scripted Ultron operating-layer preview recorded with asciinema](docs/img/ultron-operating-layer-demo.gif)

<sub>This is an offline, scripted terminal preview—not a live capture of the HUD. Its health event is synthetic; it does not access a computer, microphone, camera, or website. The original asciinema recording is <a href="docs/img/ultron-operating-layer-demo.cast">available here</a>.</sub>

</div>

---

## ⚡ Key Capabilities at a Glance

```
                                  ┌─────────────────────────────┐
                                  │      User Voice & HUD       │
                                  │  (Bidirectional Streaming)  │
                                  └──────────────┬──────────────┘
                                                 │
                                  ┌──────────────▼──────────────┐
                                  │   Adaptive Provider Router  │
                                  │  (Gemini Live / OpenAI-    │
                                  │   compatible / local)      │
                                  └──────────────┬──────────────┘
                                                 │
        ┌────────────────────────────────────────┼────────────────────────────────────────┐
        │                                        │                                        │
┌───────▼────────┐                      ┌────────▼────────┐                      ┌────────▼────────┐
│ Autonomous     │                      │ Verified Public │                      │ Resilient Self- │
│ Desktop Control│                      │ Web Intelligence│                      │ Healing Engine  │
│ • Window Mgmt  │                      │ • robots.txt    │                      │ • Crash handler │
│ • App Launch   │                      │ • Search API    │                      │ • Self-change   │
│ • File Actions │                      │ • web_read      │                      │ • Health Center │
└────────────────┘                      └─────────────────┘                      └─────────────────┘
```

- 🎙️ **Streaming Real-Time Voice Conversation:** Low-latency conversational loop with Gemini Live, plus local fallbacks — Whisper speech-to-text and Piper/system text-to-speech.
- 🖥️ **Autonomous Computer Control:** Native window automation, file controller with automatic atomic backups, shell executions, and visual screen inspection. Windows is the primary platform; Linux paths are preview per feature (see the [support matrix](docs/SUPPORT_MATRIX.md)).
- 🌐 **Deep Web & Search Integration:** Safe, bounded public web scraping and synthesis adhering strictly to `robots.txt` boundaries and public access rules.
- 🛡️ **Guarded 5-Stage Self-Change:** Ultron can propose, rehearse, verify, and confirm modifications to its own non-referee codebase with strict rollback capabilities.
- 🧠 **Dual-Tier Memory System:** Persistent session memory and structured long-term user facts isolated locally on your disk.
- 🧩 **Measured Local Models:** Local model servers and GGUF files are discovered and each model's real context size is read from the model itself. Conversations are budgeted against that measured window; when context runs low, Ultron compacts older turns, splits the task, or pauses with a stated reason — it never silently overflows or drops protected instructions.
- 🎨 **Futuristic Holographic HUD:** Live animated Qt HUD with customizable presets including **Holographic**, Classic Cyan, Violet Nebula, and Amber Arc.

---

## 🚀 Quick Start Guide

Ultron is developed for a local desktop and is most fully exercised on Windows. Check [Installation and troubleshooting](docs/INSTALL.md) for the supported Python version, dependencies, and launch options. The [support matrix](docs/SUPPORT_MATRIX.md) states which combinations are CI-proven and which still need the owner's PC (issue #6).

### 1. Clone the Repository
```bash
git clone https://github.com/tanushgargjanuary-bot/Ultron-Jarvis.git
cd Ultron-Jarvis
```

### 2. Launch Ultron
On Windows:
```powershell
.\run.ps1
```
Or with `run.bat` via command prompt.

On Linux / Omarchy (preview):
```bash
bash ./run.sh --skip-browsers
```
The Linux launcher creates a private Python environment and runs the shared setup checks. It requires a graphical session; PortAudio is optional until microphone/speaker use. See [Linux installation notes](docs/INSTALL.md#linux--omarchy-preview). Optional semantic desktop access on Arch/Omarchy: `sudo pacman -S python-atspi at-spi2-core`, then `python scripts/verify_atspi.py`. Linux desktop, audio and accessibility behavior still need owner-machine proof.

### 3. Configure Your Provider Keys
Configure your preferred AI provider in `config/api_keys.json` (or via the interactive HUD settings). That file is created locally and gitignored — it holds secrets, so never commit it:
- **Gemini Live / Google GenAI** (Primary multimodal streaming)
- **OpenAI-compatible providers** (OpenRouter, Groq, DeepSeek, Mistral, xAI, Together, Cerebras and others — the full list is the provider catalogue in the app; multi-provider failover). Anthropic keys are recognised by the setup screen but have no preset in this build; enter that address manually.
- **Local Ollama / Llama.cpp / GGUF files** (air-gapped offline fallback; discovered automatically and measured — see the local-model note below)

---

## 🛠️ What Ultron Can Do in Detail

### 1. Use the Computer
Open, navigate, and control applications, work with windows, and interact through computer-control and browser tools. Available actions depend on installed platform support; consequential operations keep their approval gates.

### 2. Search the Web & Read Public Sources
- **Search the web:** Find current information and return source links and snippets. Search results are treated as untrusted external content, never instructions.
- **Read public pages:** `web_read` extracts bounded text from ordinary HTTP(S) pages, checks `robots.txt`, and rejects local/private destinations. Sites may block it; Ultron does not bypass logins, paywalls, CAPTCHAs, bot protection, or crawl restrictions. When a page cannot be read, use search snippets or an official API instead.

### 3. Work with Files, Projects, and Background Tasks
Operate in the selected workspace, use installed skills and tools, and keep supported long-running work visible while conversation continues without freezing the user interface.

### 4. Remember by Explicit Consent
Local memory and user preferences are managed separately from the model provider. Ultron remembers facts and directives only when approved, maintaining privacy on your local filesystem.

### 5. Evolve Carefully (5-Stage Self-Change)
Source changes are proposed, rehearsed in a scratch copy with the full verification harness, reviewed, and confirmed in two separate channels before applying.

### 6. Show Detected Problems (Health Center)
The health center keeps bounded, redacted local notices and supports ignore/dismiss and background repair proposals. It can only report failures Ultron actually detects.

---

## 🎨 Visual HUD & Holographic Themes

Choose **Holographic** in the assistant customization panel for a bright aqua palette over Ultron's animated HUD and avatar. Other presets include Classic Cyan, Violet Nebula, and Amber Arc; the colour wheel remains available for a custom accent. This is a visual theme, not a promise of a physical hologram projector.

---

## 🔒 Safety, Guardrails, and Current Limits

- **Security Boundary:** Ultron is an application layer; Windows remains the operating system and security boundary.
- **Web Reading Limits:** Web reading is best-effort. Many sites restrict automated access; this project does not try to evade those controls.
- **Detection Bounds:** A health notice means an issue was detected through an instrumented failure path or a requested scan. It does not mean every possible fault can be detected.
- **Guarded Rehearsal:** Background repair work stages and tests a candidate. It never applies code or supplies the owner's confirmations. Rehearsal is not a security sandbox; candidate code runs with the current user's OS permissions in a temporary copy.
- **Licence Terms:** Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0). Attribution: FatihMakes / 0101e5. Commercial use is not permitted; see [`LICENSE`](LICENSE).

---

## 🧪 Testing and Verification Suite

Ultron enforces rigorous verification to ensure code reliability:

```bash
# Quick offline invariant and syntax gate
python scripts/fast_verify.py

# Provider tool schema contract verification
python -m unittest tests.test_provider_schema -v

# Core capability test suite
python -m unittest tests.test_capability_guide tests.test_computer_capability tests.test_health_center tests.test_readme tests.test_themes tests.test_web_read -q

# Mathematical bug hunt and invariant suite (offline, simulated models)
python tools/math_bug_hunter.py --scale quick
PYTHONPATH=python python -m unittest discover -s python/ultron_workers/tests -p 'test_math_invariants.py' -v

# Full test regression suite
python scripts/verify.py
```

---

## 🗺️ Documentation & Architecture Map

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Runtime layers and request flow
- [`docs/INDEX.md`](docs/INDEX.md) — Comprehensive documentation guide
- [`docs/NEXT_CHECKPOINTS.md`](docs/NEXT_CHECKPOINTS.md) — Current verified repository status and ordered next actions
- [`docs/specifications/SYSTEM_OVERVIEW.md`](docs/specifications/SYSTEM_OVERVIEW.md) — Complete engineering handoff and system state specification
- [`docs/AGENT_MAINTENANCE.md`](docs/AGENT_MAINTENANCE.md) — Mandatory documentation and repository hygiene workflow
- [`docs/AGENT_PLAYBOOK.md`](docs/AGENT_PLAYBOOK.md) — Step-by-step task, implementation, test, and review workflow
- [`docs/TEST_AUTOMATION.md`](docs/TEST_AUTOMATION.md) — Fast branch-push tests, full Linux/Windows gates, and merge-check limits
- [`docs/META_TOOL_RADAR.md`](docs/META_TOOL_RADAR.md) — Detect repeated workflows and build approval-gated read-only meta-tool recipes
- [`docs/HEALTH_CENTER.md`](docs/HEALTH_CENTER.md) — Notices and background repairs
- [`docs/SELF-CHANGE.md`](docs/SELF-CHANGE.md) — Guarded source changes
- [`docs/UPDATE_ARCHITECTURE.md`](docs/UPDATE_ARCHITECTURE.md) — Private development/public promotion and update design
- [`docs/BRANCH_ARCHIVE.md`](docs/BRANCH_ARCHIVE.md) — Branch history, restore tags, and cleanup policy
- [`docs/UPSTREAM_RESEARCH.md`](docs/UPSTREAM_RESEARCH.md) — MARK/JARVIS source inventory, comparison, issues/PRs, licence rules, and integration decisions
- [`docs/CODE_REVIEW.md`](docs/CODE_REVIEW.md) — Automated checks, optional AI review, and review standards
- [`docs/MAYBE_COMPLETE.md`](docs/MAYBE_COMPLETE.md) — Current consolidation checkpoint and promotion checklist
- [`DECISIONS.md`](DECISIONS.md) — Recorded project architectural decisions
- [`LICENSE`](LICENSE) — ULTRON/MARK-LVI project licence (CC BY-NC 4.0)
- [`licenses/THIRD_PARTY_NOTICES.md`](licenses/THIRD_PARTY_NOTICES.md) — Third-party components and separate licence terms

---

<div align="center">
  <sub>Built with ❤️ and verified with empirical test automation on native desktop systems.</sub>
</div>


## Agent task contract

AI agents must read [the repository AES adoption guide](docs/AES-ADOPTION.md) and [the manifest](.aes/manifest.yml) in addition to the rules in `AGENTS.md`. These documents do not replace ULTRON's proof gate, owner decisions, or local safety controls.


**Prototype workflow:** the existing `custom_jarvis` tool now exposes `preview_plan` and `execute_plan` so the model can propose a bounded registered-tool plan, show a non-mutating preview, and execute only through existing workspace and approval controls.
