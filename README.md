# J.A.R.V.I.S (Mark 7)

![Not Magic](https://img.shields.io/badge/Not-Magic-purple)
![Evidence Required](https://img.shields.io/badge/Evidence-Required-orange)
![Status: Building](https://img.shields.io/badge/Status-Building-green)
![License: MIT](https://img.shields.io/badge/License-MIT-blue)

* * *

## 📚 **J**arvis **A**ctually **R**uns, **V**ery **I**ndependently **S**ometimes

* Still not sentient.
* Still not flying the suit.
* Still not allowed to call vibes a validation strategy.

JARVISv7 is a local-first, voice-first personal assistant built for (almost) real conversation on hardware you own. The goal is not a browser chat box with a microphone button taped to it—it is a desktop assistant that listens, thinks, searches when asked, speaks aloud, remembers useful context, and says plainly when something fails.

> A project that has finally become disciplined enough to discover how much work remains.

![JARVISv7](docs/JARVISv7.png)

* * *

## 🚀 Quick Start

Create `backend\.venv`, run `scripts\bootstrap.py`, and launch the desktop app with `npm --prefix desktop run dev`.

* [docs/QuickStart-windows.md](docs/QuickStart-windows.md) — Windows setup and desktop launch
* [docs/QuickStart-linux.md](docs/QuickStart-linux.md) — Linux and WSL setup
* [docs/ProjectVision.md](docs/ProjectVision.md) — the conceptual premise and goals
* [docs/OperationsGuide.md](docs/OperationsGuide.md) — deep-dive guide: models, voice, extensions, diagnostics, validation, and architecture appendix
* [AGENTS.md](AGENTS.md) — contributor and assisted-work rules

> If you need commands, use the Quick Start. If you want the deep dive, head to the Operations Guide.

* * *

## 🧱 What Works Now

* **Desktop & Backend:** Tauri desktop shell backed by FastAPI with hardware profiling, readiness checks, and copyable diagnostics.
* **Local Models:** Runs chat GGUFs via `llama` (NVIDIA CUDA GPU or CPU) or `geniex` (Windows ARM64 Snapdragon NPU), with Hugging Face search/downloads, per-model drafters, MoE expert splitting, a header **Model** switcher, and a live context meter.
* **Voice & Text Loop:** Shared conversation engine for push-to-talk, wake word, follow-up windows, barge-in interruption, and typed turns with **Think** and **Web Search** toggles, collapsible reasoning, and Markdown replies.
* **Memory & Continuity:** Saved conversations you can resume, delete, or let the model search, plus editable user notes (`Your Jarvis`).
* **Governed Extensions & Optional Search:** Approval-gated tools, MCP/ACP connections, skills, agents, and optional local SearXNG/DDGS/Tavily search.

> Increasingly, things either work, degrade visibly, or have documented reasons why they do not.

* * *

## 🤝 Contributions

Pull requests that improve voice latency, hardware parity, memory, or live validation are welcome—surprise architecture is less welcome.  

> See [AGENTS.md](AGENTS.md).

## 🪪 License
Distributed under the **MIT License** ([LICENSE](LICENSE)).  

> The British synthetic voice does not include an arc reactor or legal permission to blame the repo for decisions made after midnight.

* * *

## 🧱 Lineage

Built on the accumulated successes, mistakes, redesigns, overcorrections, and occasional moments of accidental competence from:

* [**JARVISv1** (Just A Rough Very Incomplete Start)](https://github.com/bentman/JARVISv1)  
  The beginning — many milestones, alpha nonetheless.

* [**JARVISv2** (Just Almost Real Viable Intelligent System)](https://github.com/bentman/JARVISv2)  
  The first version that hinted this might actually be possible.

* [**JARVISv3** (Just A Reliable Variant In Service)](https://github.com/bentman/JARVISv3)  
  The version that introduced stability.

* [**JARVISv4** (Just A Reimagined Version In Stabilization)](https://github.com/bentman/JARVISv4)  
  The version that introduced discipline.

* [**JARVISv5** (Just A Runnable, Verified Iterative System)](https://github.com/bentman/JARVISv5)  
  The first version that behaved like a system — without voice.

* [**JARVISv6** (Just Another Restart, Voice Included System)](https://github.com/bentman/JARVISv6)  
  The version that proved the vision could work and exposed what still needed to be fixed.

* [**JARVISv7** (Jarvis Actually Runs, Very Independently Sometimes)](README.md) << this one >>  
  The version proving that "under construction" and "making progress" can, occasionally, be the same thing.

> Not magic. Not done. Definitely in progress.  
> “Sometimes you gotta run before you can walk.” — Tony Stark
