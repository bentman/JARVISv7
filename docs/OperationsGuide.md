# Operations Guide

Shared operational reference for JARVISv7 setup, troubleshooting, model configuration, optional services, and validation.

Start with the platform QuickStart first:

- [QuickStart-windows.md](QuickStart-windows.md)
- [QuickStart-linux.md](QuickStart-linux.md)

## Command Ownership

- Python dependency authority: `pyproject.toml`
- Generated base requirements: `backend/requirements.txt`
- Python setup and the installed LLM server: `scripts/provision.py`
- Model artifacts: `scripts/ensure_models.py`
- Backend validation: `scripts/validate_backend.py`
- Desktop commands: `npm --prefix desktop ...`

Use the repo venv Python for repository commands:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py verify
```

```bash
backend/.venv/bin/python scripts/provision.py verify
```

Do not install Python packages globally. Do not hand-edit `backend/requirements.txt`; regenerate it with:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py lock
```

```bash
backend/.venv/bin/python scripts/provision.py lock
```

## Host-Class Support

Host-class support means JARVIS has researched and wired the expected configuration shape for a targeted class: dependency extras, model/runtime profile, readiness behavior, CPU fallback, and deterministic skip or degraded reasons.

Validation is separate. A host-class path is proven only when it has command evidence from matching hardware. Do not skip host-class configuration just because the current machine cannot validate it; label it unvalidated until hardware is available.

## Configuration

Use `.env` for operator configuration. `.env.example` is the starter template.

Configuration load order:

1. Existing process environment values.
2. `.env`, preserving existing process values.
3. `.env.example` when `.env` is absent.
4. Defaults in `backend/app/core/settings.py`.

Common starter settings:

```dotenv
LLM_SERVE_PORT=8080
USE_SEARXNG=false
USE_DDGS=false
USE_TAVILY=false
```

The model that answers is chosen in the app, not in `.env`; see [Models](#models). If using Tavily, save its API key under Settings (stored encrypted in `data/operator.sqlite`, not `.env`).

## Bootstrap Checkpoints

`scripts/bootstrap.py` runs six ordered checkpoints and stops at the first failure:

| # | Checkpoint | Operation |
|---|---|---|
| 1 | `profile` | Load hardware profile and resolve provisioning extras. |
| 2 | `provision` | Run `scripts/provision.py install`: Python dependencies, then the LLM server when it is missing. |
| 3 | `ensure_models` | Acquire the voice models and the default LLM. |
| 4 | `preflight` | Check STT, TTS, LLM, wake, and probe errors. |
| 5 | `validate_profile` | Run `scripts/validate_backend.py profile`. |
| 6 | `desktop` | Run `npm ci` when the desktop packages do not match the lock file, and check the Node.js and Rust versions. A missing or old tool is `SKIPPED`, not a failure. |

Inspect dependency resolution without changing the environment:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py explain
.\backend\.venv\Scripts\python scripts\provision.py dry-run
```

```bash
backend/.venv/bin/python scripts/provision.py explain
backend/.venv/bin/python scripts/provision.py dry-run
```

## Your Jarvis

**⚙️ Settings -> Your Jarvis** shows the profile in use and its memory notes. Every conversation reads the notes, so keep them short: up to 4,000 characters. Ask JARVIS to remember something and it adds a line and tells you. Edit or delete lines there at any time.

The notes are saved in `data/profiles/default/memory.md`. To change what the profile ships with, such as `display_name`, put a `profile.yaml` in `data/profiles/default/`.

## Models

Open **⚙️ Settings -> Models** in the desktop app.

JARVIS answers with the model you choose there. Until you choose one, it uses the default, `unsloth/Qwen3.5-2B-GGUF:Q4_K_M` (`default` in `config/models/llm_serving.yaml`). If your chosen model is no longer on the computer, the default answers and `/readiness` says so.

### Your Models

This tab lists the chat models on this computer: GGUF files in the Hugging Face cache (`~/.cache/huggingface`, or `HF_HOME`) and in the GenieX store. Each entry shows its size, whether it fits the GPU, NPU, or memory, what its file says about it, and where it is stored. Select the path to open its folder.

1. Choose a model and select **Use this model**, then **Restart now**.
2. Change its settings if you want to; they save as you change them. The line under each setting says where its value comes from. Clear a field, or use **Reset to standard**, to bring the model's own value back.

Temperature, reply length, and the sampling settings apply to the next reply. Context, GPU layers, and context memory apply after a restart. Answers written after a tool call are held to 384 tokens. Voice turns answer without a thinking step; typed turns follow the **Think** (default off) and **Web Search** (default on) toggles in the composer.

On a Snapdragon NPU host, GenieX serves only models in its own store. A model that is only in the Hugging Face cache runs on the CPU until you select **Get for NPU**.

**Delete from this computer** removes that version's files from where they are stored, so other programs that share the Hugging Face cache or the GenieX store lose it too. The model that is answering, and the one that answers after a restart, cannot be deleted.

### Explore

This tab searches Hugging Face for chat models in GGUF form. JARVIS contacts Hugging Face only when you open it.

1. Search by name or filter by model family, then choose a model. Each version shows its size and whether it fits this computer; the suggested one is the best quality that leaves room to talk.
2. When compatible drafters exist, they are listed with **Recommended** and **Downloaded** badges. Select one to queue it right after the model (**Download + drafter**), or grab it on its own with **Download only**.
3. Select **Download**. One download runs at a time, continues while the panel is closed, and stops if the backend stops. **Cancel download** removes the unfinished file.
4. When it is ready, choose it in **Your models**.

Downloads go to the Hugging Face cache, or to the GenieX store on a Snapdragon NPU host with GenieX installed.

**Hugging Face token** is optional: it makes downloads faster and opens models that need a sign-in. JARVIS uses a token already set up on this computer; one saved here is encrypted and is used first. For a model that asks you to accept terms, accept them on its page before downloading.

Saved tokens and extension secrets are encrypted in `data/operator.sqlite`. The first save generates `JARVIS_SECRET_STORE_KEY` in `.env`; do not replace it by hand while secrets exist. **Rotate encryption key**, in the token section, replaces it safely.

### Installed LLM Server

`scripts/provision.py install`, which bootstrap runs, installs the server when it is missing:

| Host | Server | Runs on |
|---|---|---|
| Windows or Linux x64 with an NVIDIA GPU | `llama` from https://llama.app | GPU (CUDA), or CPU when `llama` lists no CUDA device |
| Windows ARM64 with a Snapdragon NPU | GenieX from `winget` | NPU, or CPU through `llama` when GenieX cannot be used |
| Every other host, including AMD and Intel GPUs | `llama` from https://llama.app | CPU |

`scripts/provision.py dry-run` shows the server found, or the command that would install one. `scripts/provision.py verify` fails when none is usable. The `llm` family's `selected_reason` in `/readiness` names the server in use and why a preferred one was skipped.

The server listens on `127.0.0.1` at `LLM_SERVE_PORT` (`8080` by default), the only server setting in `.env`. JARVIS uses only a server it started: if another program holds that port, the local model is reported unavailable.

- **NVIDIA on Windows:** the llama.app installer picks its CUDA build only when the CUDA Toolkit is present (`winget install Nvidia.CUDA`). When provisioning reports `CPU only`, install the toolkit and rerun the installer: `irm https://llama.app/install.ps1 | iex`. On x64 NVIDIA hosts (Windows and Linux), CUDA is reserved for the LLM server; STT and TTS run on CPU.
- **Context:** on NVIDIA, JARVIS serves the longest context, up to the model's own limit, that keeps the model and its drafter on the GPU with 1 GB to spare. It uses Q8 context memory and measures free GPU memory at each start, so closing other GPU programs first can give more. A model too big for the GPU shares system memory and gets up to 32K. A mixture-of-experts model gets up to 128K and keeps its busiest experts on the GPU, so it can still reply quickly. Choose a size yourself under **Context** in **Your models**.
- **Update:** run `llama update`. JARVIS uses whichever version is installed.

### Installed GenieX on Windows ARM64

On a Snapdragon NPU host, JARVIS serves the local model with the `geniex` command found on `PATH` or in `%LOCALAPPDATA%\GenieX CLI`. Provisioning installs the `winget` package `Qualcomm.GenieX.CLI` and accepts its terms. JARVIS uses whichever version is installed.

- **Server:** JARVIS runs its own `geniex serve` on `LLM_SERVE_PORT` and stops only that process. It never uses or stops another server; if something else holds the port, the model is reported unavailable.
- **Context:** 8,192 tokens unless you choose another under **Context**. NPU memory comes out of system memory; at 16,384 a 16 GB machine was left with under 1 GB.
- **Model:** GenieX serves only models in its own store (`~\.cache\geniex`, or `GENIEX_DATADIR`). `scripts/ensure_models.py` and Explore have GenieX pull by the Hugging Face name, and other programs that use GenieX can share the store. Starting JARVIS never downloads or removes a model. `llama` reads the same file when it has no copy of its own.
- **Differences handled by JARVIS:** GenieX ignores `response_format` and stop sequences and silently truncates an oversized prompt, so JARVIS sends a grammar, trims stop sequences, and reports the overflow as an error.

## Model Acquisition

`scripts/ensure_models.py` manages `stt`, `tts`, `wake`, and `llm` model families. Voice models go in `models/`. For `llm` it pulls the default model when it is missing, into the Hugging Face cache, or the GenieX store on a Snapdragon NPU host. Name another with `--model repository:QUANTIZATION`.

Verify one family:

```powershell
.\backend\.venv\Scripts\python scripts\ensure_models.py --family llm --verify-only
.\backend\.venv\Scripts\python scripts\ensure_models.py --family stt --verify-only
.\backend\.venv\Scripts\python scripts\ensure_models.py --family tts --verify-only
.\backend\.venv\Scripts\python scripts\ensure_models.py --family wake --verify-only
```

```bash
backend/.venv/bin/python scripts/ensure_models.py --family llm --verify-only
backend/.venv/bin/python scripts/ensure_models.py --family stt --verify-only
backend/.venv/bin/python scripts/ensure_models.py --family tts --verify-only
backend/.venv/bin/python scripts/ensure_models.py --family wake --verify-only
```

Remove `--verify-only` to acquire a missing or mismatched artifact.

Preview or acquire the local LLM model:

```powershell
.\backend\.venv\Scripts\python scripts\ensure_models.py --family llm --dry-run
.\backend\.venv\Scripts\python scripts\ensure_models.py --family llm
```

```bash
backend/.venv/bin/python scripts/ensure_models.py --family llm --dry-run
backend/.venv/bin/python scripts/ensure_models.py --family llm
```

## Optional Local Services

Redis and SearXNG are optional. Bootstrap does not install or start Docker, Redis, or SearXNG.

The backend runs without them:

- Redis unavailable: it is reported unavailable; no feature depends on it.
- SearXNG disabled/unavailable: local SearXNG search is skipped; enabled search providers continue in configured order.

The configured search provider order is DDGS, SearXNG, then Tavily. Defaults:

```dotenv
USE_DDGS=false
USE_SEARXNG=false
USE_TAVILY=false
```

Tavily's API key is saved under Settings and stored encrypted in `data/operator.sqlite`.

`docker-compose.yml` exposes:

- Redis on `127.0.0.1:${REDIS_PORT:-6379}`
- SearXNG on `127.0.0.1:${SEARXNG_PORT:-8910}`

`config/search/searxng/settings.yml` is the mounted SearXNG settings file.

Start or stop optional services:

```powershell
docker compose up --detach
docker compose down
```

```bash
docker compose up --detach
docker compose down
```

## Backend Diagnostics

Run the backend directly only for API work or diagnosis:

```powershell
.\backend\.venv\Scripts\python scripts\run_backend.py
```

```bash
backend/.venv/bin/python scripts/run_backend.py
```

Default URL:

```text
http://127.0.0.1:8765
```

Text diagnostic:

```powershell
.\backend\.venv\Scripts\python scripts\run_jarvis.py --text-only --turns 1
```

```bash
backend/.venv/bin/python scripts/run_jarvis.py --text-only --turns 1
```

Profile diagnostic:

```powershell
.\backend\.venv\Scripts\python scripts\run_jarvis.py --profile
```

```bash
backend/.venv/bin/python scripts/run_jarvis.py --profile
```

Voice diagnostic requires working STT, TTS, microphone, and audio output:

```powershell
.\backend\.venv\Scripts\python scripts\run_jarvis.py --voice-only --turns 1
```

```bash
backend/.venv/bin/python scripts/run_jarvis.py --voice-only --turns 1
```

## Validation

Environment and readiness:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py verify
.\backend\.venv\Scripts\python scripts\validate_backend.py profile
```

```bash
backend/.venv/bin/python scripts/provision.py verify
backend/.venv/bin/python scripts/validate_backend.py profile
```


Validation reports for unit, integration, ci, and regression (for both backend and desktop) are written to reports/validation/ and automatically cleaned up after 30 days. Desktop regression runs the renderer tests (`npm --prefix desktop test`) and the Tauri shell tests (`cargo test --manifest-path desktop/src-tauri/Cargo.toml`).

Repository validation:

```powershell
.\backend\.venv\Scripts\python scripts\validate_backend.py unit
.\backend\.venv\Scripts\python scripts\validate_backend.py integration
.\backend\.venv\Scripts\python scripts\validate_backend.py runtime
.\backend\.venv\Scripts\python scripts\validate_backend.py ci
.\backend\.venv\Scripts\python scripts\validate_desktop.py regression
npm --prefix desktop run build
```

```bash
backend/.venv/bin/python scripts/validate_backend.py unit
backend/.venv/bin/python scripts/validate_backend.py integration
backend/.venv/bin/python scripts/validate_backend.py runtime
backend/.venv/bin/python scripts/validate_backend.py ci
backend/.venv/bin/python scripts/validate_desktop.py regression
npm --prefix desktop run build
```

Live tests are gated behind hardware/service availability and are off by default.

```powershell
$env:JARVISV7_LIVE_TESTS = "1"
```

```bash
export JARVISV7_LIVE_TESTS=1
```

## Common Fixes

Python version rejected:

```text
Use a Python version allowed by `pyproject.toml`, then recreate `backend/.venv`.
```

Provisioning failed:

```powershell
.\backend\.venv\Scripts\python scripts\provision.py explain
.\backend\.venv\Scripts\python scripts\provision.py install
```

```bash
backend/.venv/bin/python scripts/provision.py explain
backend/.venv/bin/python scripts/provision.py install
```

Models missing:

```powershell
.\backend\.venv\Scripts\python scripts\ensure_models.py
```

```bash
backend/.venv/bin/python scripts/ensure_models.py
```

Backend starts but readiness is degraded:

```powershell
.\backend\.venv\Scripts\python scripts\validate_backend.py profile
```

```bash
backend/.venv/bin/python scripts/validate_backend.py profile
```

Desktop shell fails before app launch:

```powershell
npm --prefix desktop ci
.\backend\.venv\Scripts\python scripts\validate_desktop.py regression
```

```bash
npm --prefix desktop ci
backend/.venv/bin/python scripts/validate_desktop.py regression
```

## Windows Desktop Build Requirements

Visual Studio and MSVC are required when Windows must compile the Tauri desktop shell from source, including a clean checkout with no existing Tauri build output or a checkout containing Rust changes.

Install the C++ build workload when needed:

```powershell
winget install --exact --id Microsoft.VisualStudio.2022.BuildTools --source winget --override "--wait --passive --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
```

Windows x64 needs Rust stable, Node.js LTS, MSVC C++ build tools, and WebView2.

Windows ARM64 needs Rust stable, native ARM64 Node.js where available, MSVC C++ ARM64 build tools, and WebView2.

## Windows ARM64 Whisper Helper

Provisioning and model selection choose matching host extras and default runtimes automatically. The LLM needs no helper.

`docs\helpers\jarvis-arm-whisper.md` is optional. It prepares the Qualcomm QNN Whisper model on a Windows AMD64 host, for staging in `models\stt\whisper-qualcomm-qnn` and validation on Windows ARM64. Model artifacts stay out of source commits.

## Linux Audio And WSL

Linux and WSL runs need a graphical session and visible audio devices.

Inspect WSL display bridge:

```bash
printf 'DISPLAY=%s\nWAYLAND_DISPLAY=%s\n' "$DISPLAY" "$WAYLAND_DISPLAY"
```

Inspect audio device visibility:

```bash
pactl info
pactl list short sources
pactl list short sinks
backend/.venv/bin/python -m sounddevice
```

Inspect PipeWire:

```bash
systemctl --user --no-pager status pipewire pipewire-pulse wireplumber
```

On PulseAudio-only hosts:

```bash
systemctl --user --no-pager status pulseaudio
```

Device visibility does not prove STT, TTS, wake, interruption, or a completed voice turn; validate those separately.

## Ubuntu 22.04 Python

Ubuntu 22.04 ships Python 3.10 as the system interpreter. Preserve `/usr/bin/python3` for distribution tools and install a supported interpreter side by side.

Build Python 3.12.10 as one supported option:

```bash
sudo apt-get update
sudo apt-get install --yes build-essential pkg-config curl ca-certificates xz-utils libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev libffi-dev liblzma-dev libncursesw5-dev tk-dev uuid-dev libasound2-plugins
cd /tmp
curl --fail --location --remote-name https://www.python.org/ftp/python/3.12.10/Python-3.12.10.tar.xz
tar --extract --file Python-3.12.10.tar.xz
cd Python-3.12.10
./configure --prefix=/usr/local --with-ensurepip=install --enable-optimizations
make -j"$(nproc)"
sudo make altinstall
```

Create the repo venv:

```bash
/usr/local/bin/python3.12 -m venv backend/.venv
backend/.venv/bin/python -m pip install --upgrade pip
backend/.venv/bin/python --version
```

## Additional Linux Desktop Packages

For distributions not covered in QuickStart:

openSUSE:

```bash
sudo zypper up
sudo zypper in webkit2gtk3-devel libopenssl-devel curl wget file libappindicator3-1 librsvg-devel
sudo zypper in -t pattern devel_basis
```

Alpine:

```bash
sudo apk add build-base webkit2gtk-4.1-dev curl wget file openssl libayatana-appindicator-dev librsvg font-dejavu
```
