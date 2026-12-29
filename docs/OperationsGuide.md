# Operations Guide

Deep-dive reference for JARVISv7—organized progressively from setup and configuration through models, conversation, extensions, diagnostics, validation, and architecture.

New to the repo? Start with a platform Quick Start first:

- [QuickStart-windows.md](QuickStart-windows.md)
- [QuickStart-linux.md](QuickStart-linux.md)

---

## 1. Setup, Configuration & Command Ownership

### Command Ownership

- Python dependency authority: `pyproject.toml`
- Generated base requirements: `backend/requirements.txt`
- Python setup and installed LLM server: `scripts/provision.py`
- Model artifacts: `scripts/ensure_models.py`
- Backend validation: `scripts/validate_backend.py`
- Desktop commands: `npm --prefix desktop ...`

Always run repo Python commands with the repo venv (`.\backend\.venv\Scripts\python` on Windows, `backend/.venv/bin/python` on Linux). Do not install Python packages globally or hand-edit `backend/requirements.txt`—regenerate it with `scripts/provision.py lock`.

### Host-Class Support

Host-class support means JARVIS defines the dependency extras, runtime profile, readiness behavior, CPU fallback, and skip/degraded reasons for a target class (`windows-amd64`, `windows-arm64`, `linux-amd64`, `linux-arm64`). A path is considered proven only when command evidence exists from matching hardware; otherwise it stays labeled unvalidated.

### Configuration (`.env`)

Use `.env` for local overrides (`.env.example` holds shared defaults). Load order:

1. Existing process environment values
2. `.env`
3. `.env.example` (when `.env` is absent)
4. Defaults in `backend/app/core/settings.py`

Common starter settings:

```dotenv
LLM_SERVE_PORT=8080
USE_SEARXNG=false
USE_DDGS=false
USE_TAVILY=false
```

The answering model is chosen in the app, not `.env`. API keys (such as Tavily or Hugging Face tokens) are saved under **Settings** and stored encrypted in `data/operator.sqlite` (keyed by `JARVIS_SECRET_STORE_KEY` in `.env`).

### Bootstrap Checkpoints

`scripts/bootstrap.py` runs six ordered checkpoints and stops on the first failure:

| # | Checkpoint | Operation |
|---|---|---|
| 1 | `profile` | Load hardware profile and resolve provisioning extras |
| 2 | `provision` | Run `scripts/provision.py install` (Python dependencies, then LLM server if missing) |
| 3 | `ensure_models` | Acquire voice models and the default LLM |
| 4 | `preflight` | Check STT, TTS, LLM, wake, and probe errors |
| 5 | `validate_profile` | Run `scripts/validate_backend.py profile` |
| 6 | `desktop` | Run `npm ci` when needed and check Node.js / Rust versions (`SKIPPED` if missing) |

Inspect dependency resolution without modifying the environment:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py explain
.\backend\.venv\Scripts\python scripts\provision.py dry-run
```

---

## 2. Models & Local Serving

### Installed LLM Server

`scripts/provision.py install` installs the server when missing:

| Host | Server | Runs on |
|---|---|---|
| Windows / Linux x64 with NVIDIA GPU | `llama` (`https://llama.app`) | GPU (CUDA), or CPU if CUDA is unavailable |
| Windows ARM64 with Snapdragon NPU | GenieX (`Qualcomm.GenieX.CLI`) | NPU, or CPU via `llama` if GenieX is unavailable |
| All other hosts (including AMD/Intel GPUs) | `llama` (`https://llama.app`) | CPU |

The server binds `127.0.0.1:${LLM_SERVE_PORT:-8080}`. JARVIS manages only its own child server process; if another process holds the port, `llm` reports unavailable.

- **NVIDIA on Windows:** `llama.app` selects CUDA only when CUDA Toolkit is present (`winget install Nvidia.CUDA`). Re-run `irm https://llama.app/install.ps1 | iex` if it fell back to CPU. Speech (STT/TTS) stays on CPU on x64 NVIDIA so GPU VRAM goes to the LLM.
- **Context sizing (NVIDIA):** Automatically picks the longest context (up to the model's limit) that fits model + drafter on GPU with ~1 GB margin using `q8_0` KV cache. Oversized dense models spill up to 32K; MoE models split routed experts to RAM with a GPU expert cache up to 128K. Override anytime under **Context** in **Your models**.
- **GenieX on Windows ARM64:** Serves models from `~\.cache\geniex` (`GENIEX_DATADIR`), defaults to 8,192 context (since NPU shares system RAM), and relies on `TurnEngine` wrappers for grammar/stop/context-overflow checks.
- **Updates:** Run `llama update` (or update GenieX via `winget`); JARVIS uses whichever version is installed.

### Your Models & Explore (`Settings -> Models`)

Until you pick a model, `unsloth/Qwen3.5-2B-GGUF:Q4_K_M` answers (`default` in `config/models/llm_serving.yaml`).

- **Your models:** Lists GGUFs in the Hugging Face cache (`HF_HOME`) and GenieX store with fit badge, file info, drafter selector, and live settings. Sampling/length changes apply on the next reply; **Context**, **GPU layers**, **Context memory**, and **Model split** apply after restart. On ARM64, use **Get for NPU** to pull a Hugging Face model into the GenieX store.
- **Explore:** Searches Hugging Face GGUFs on demand with family filters, best-fit quant recommendations, and **Recommended** / **Downloaded** drafter badges (**Download + drafter** or **Download only**). Optional Hugging Face tokens are encrypted in `data/operator.sqlite`; use **Rotate encryption key** there rather than editing `.env` by hand.

### CLI Model Acquisition

`scripts/ensure_models.py` verifies or downloads `stt`, `tts`, `wake` (under `models/`), and `llm` artifacts:

```powershell
.\backend\.venv\Scripts\python scripts\ensure_models.py --family llm --verify-only
.\backend\.venv\Scripts\python scripts\ensure_models.py --family llm --dry-run
.\backend\.venv\Scripts\python scripts\ensure_models.py --family llm
```

Pass `--model repo:QUANTIZATION` to pull a specific model.

---

## 3. Conversation, Composer, Voice & Memory

- **Conversation header:** Pick the active model directly from the top-left **Model** selector (an inline **Restart** button appears when switching models requires a backend restart) and manage saved conversations in the left sidebar.
- **Composer controls:** Typed turns follow the **Think** (default off) and **Web Search** (default off) toggles and show live context usage (`used / max`) beside **Send**. Replies render safe Markdown (headings, lists, tables, code blocks, quotes, links) with a collapsed **Reasoning** toggle when the model emits reasoning output.
- **Voice loop:** Push-to-talk (`Talk` / `Ctrl+Space`), wake word, follow-up windows, and barge-in share the same `TurnEngine` path as typed turns (voice turns run without thinking).
- **Your Jarvis (`Settings -> Your Jarvis`):** Displays and edits `data/profiles/default/memory.md` (up to 4,000 characters injected into every prompt). The model can also append facts via `remember` and look up earlier conversations via `search_memory`.

---

## 4. Optional Services, Extensions & Agents

### Optional Local Services

`docker-compose.yml` provides optional Redis (`127.0.0.1:${REDIS_PORT:-6379}`) and SearXNG (`127.0.0.1:${SEARXNG_PORT:-8910}` using `config/search/searxng/settings.yml`). JARVIS runs cleanly without them; search providers run in order `DDGS -> SearXNG -> Tavily` when enabled.

```powershell
docker compose up --detach
docker compose down
```

### Extensions & Agents

Built-in definitions ship under `config/`; operator definitions live in `data/extensions/` and `data/agents/` and cannot shadow shipped ones. Every side effect, external connection (MCP/ACP), tool, skill, or agent goes through the governed capability, authorization, approval, and audit path.

---

## 5. Diagnostics & Validation

### In-App & CLI Diagnostics

- **In-app:** Expand **Diagnostics** below the composer for `Conversation debug details`, `Backend diagnostics`, and `Degraded list detail`.
- **CLI diagnostics:**

```powershell
.\backend\.venv\Scripts\python scripts\run_backend.py          # http://127.0.0.1:8765
.\backend\.venv\Scripts\python scripts\run_jarvis.py --profile
.\backend\.venv\Scripts\python scripts\run_jarvis.py --text-only --turns 1
.\backend\.venv\Scripts\python scripts\run_jarvis.py --voice-only --turns 1
```

### Validation Commands

Reports are written to `reports/validation/` and pruned after 30 days:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py verify
.\backend\.venv\Scripts\python scripts\validate_backend.py profile
.\backend\.venv\Scripts\python scripts\validate_backend.py unit
.\backend\.venv\Scripts\python scripts\validate_backend.py integration
.\backend\.venv\Scripts\python scripts\validate_backend.py runtime
.\backend\.venv\Scripts\python scripts\validate_backend.py ci
.\backend\.venv\Scripts\python scripts\validate_desktop.py regression
npm --prefix desktop run build
```

Set `JARVISV7_LIVE_TESTS=1` to enable hardware/live-service tests under `backend/tests/runtime/`.

---

## 6. Troubleshooting & Platform Notes

### Common Fixes

- **Python rejected:** Use Python 3.11+ (per `pyproject.toml`) and recreate `backend/.venv`.
- **Provisioning failed:** Run `scripts/provision.py explain`, then `scripts/provision.py install`.
- **Models missing:** Run `scripts/ensure_models.py`.
- **Degraded readiness:** Run `scripts/validate_backend.py profile`.
- **Desktop fails before launch:** Run `npm --prefix desktop ci` and `scripts/validate_desktop.py regression`.

### Windows Desktop Build Requirements

Compiling the Tauri shell from source requires Rust stable, Node.js LTS, WebView2, and MSVC C++ build tools (`Microsoft.VisualStudio.2022.BuildTools` with `VCTools`; ARM64 C++ tools and native ARM64 Node.js on ARM64).

### Windows ARM64 Whisper Helper

`docs/helpers/jarvis-arm-whisper.md` is an optional manual guide to prepare the Qualcomm QNN Whisper model on x64 for staging in `models\stt\whisper-qualcomm-qnn`.

### Linux Audio & WSL

Requires a graphical session (`DISPLAY` / `WAYLAND_DISPLAY`) and visible audio devices (`pactl list short sources`, `pactl list short sinks`, `backend/.venv/bin/python -m sounddevice`, `systemctl --user status pipewire pipewire-pulse wireplumber`).

### Ubuntu 22.04 Python

Ubuntu 22.04 ships Python 3.10; install Python 3.12+ side-by-side (`altinstall`) without replacing `/usr/bin/python3`, then create `backend/.venv`.

### Additional Linux Desktop Packages

- **openSUSE:** `webkit2gtk3-devel libopenssl-devel curl wget file libappindicator3-1 librsvg-devel` + `devel_basis`
- **Alpine:** `build-base webkit2gtk-4.1-dev curl wget file openssl libayatana-appindicator-dev librsvg font-dejavu`

---

## Appendix A: Architecture Rules

1. **One host-truth pipeline:** `backend/app/hardware/` owns profiling, provisioning, preflight, and readiness; devices are proven from observed evidence, never assumed.
2. **One serving & fallback posture:** `llama` serves chat models (`geniex` on Snapdragon NPU). Only processes owned by JARVIS are managed or stopped. Speech uses proven non-CUDA accelerators with CPU fallback so CUDA stays dedicated to the LLM.
3. **One interaction loop:** All text, voice, agent, and external-client turns run through `TurnEngine` (one active turn at a time), degrading visibly rather than failing silently.
4. **Model proposes, application decides:** External/tool/memory outputs enter prompts marked untrusted; prompt history uses real conversation turns without hidden persona rewriting.
5. **Memory separation:** Turn artifacts are the durable record until deleted; `data/profiles/default/memory.md` holds user notes; `backend/app/memory/index.py` builds derived FTS search.
6. **Governed actions & extensions:** Every side effect, tool, MCP/ACP connection, skill, hook, or plugin flows through registered capabilities, approval gates, lifecycle tracking, and audit logs. Shipped `config/` definitions cannot be overwritten by `data/`.
7. **Agents share the base:** Agents narrow capability/memory scope, route explicitly by name, and leave the assistant fully functional when disabled.
8. **Desktop displays, backend decides:** The Tauri UI renders backend state via `desktop/src/style.css` tokens (`>= 12px`) and `desktop/src/components/ui/` helpers, with async commands for operator-blocking calls.

---

## Appendix B: Repository Layout

```text
JARVISv7/
├─ backend/app/           # Core Python backend
│  ├─ actions/            # capability contracts, limits, process & MCP/ACP lifecycles
│  ├─ agents/             # agent profiles, routing, invocation
│  ├─ api/                # HTTP routes, schemas, app assembly
│  ├─ artifacts/          # saved session and turn records
│  ├─ cache/              # optional Redis client
│  ├─ cognition/          # prompt assembly, search & tool policy, response shaping
│  ├─ conversation/       # turn and session state, TurnEngine
│  ├─ core/               # settings, paths, logging, capability types
│  ├─ extensions/         # extension catalog, MCP, ACP, skills, hooks, plugins
│  ├─ hardware/           # detection, preflight, readiness, provisioning
│  ├─ memory/             # notes and derived conversation search
│  ├─ models/             # speech catalogs and local model discovery
│  ├─ routing/            # runtime selection trace
│  ├─ runtimes/           # STT, TTS, LLM, wake, VAD, and search adapters
│  └─ services/           # lifecycle and orchestration services
├─ backend/tests/         # unit/, integration/, runtime/, fixtures/, fakes.py
├─ config/                # shipped agents, extensions, hardware, models, profiles, prompts, search
├─ desktop/               # Tauri native shell (src-tauri/) + vanilla JS UI (src/, tests/)
├─ docs/                  # ProjectVision, QuickStart-*, OperationsGuide, helpers/
├─ scripts/               # bootstrap, provision, ensure_models, launch, validate_*
└─ data/, cache/, models/, reports/   # local/generated runtime state (never source)
```

Placement rules: put application behavior in `backend/app/<domain>/`, declarative defaults in `config/`, and runtime/generated files only in `data/`, `cache/`, `models/`, or `reports/`.
