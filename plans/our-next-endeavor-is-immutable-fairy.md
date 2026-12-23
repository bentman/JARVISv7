# Voice Performance - Results

Host: windows-amd64 (i9-12900K, 64 GB RAM, RTX 3060 12 GB, driver 617.14 / CUDA 13.4).
Stack: Whisper-small ONNX (STT), Kokoro ONNX (TTS), Qwen3-8B Q5_K_M on managed llama.cpp (`gpu_layers: all`, ctx 8192), openWakeWord (CPU).

## CUDA execution path

Findings before changes:
- `onnxruntime` (CPU) and `onnxruntime-gpu` 1.28.0 were both installed into `onnxruntime/`. `onnxruntime_pybind11_state.pyd` on disk matched the CPU wheel RECORD (18,444,600 bytes; GPU wheel 18,574,136). `get_device()` returned `CPU`; providers were `AzureExecutionProvider`, `CPUExecutionProvider`. STT and TTS ran on CPU.
- `kokoro-onnx` and `openwakeword` require `onnxruntime`, so the base install pulls the CPU wheel alongside the GPU wheel.
- Preflight read only `CUDA_PATH`, `CUDA_PATH_V12_0`, `CUDA_PATH_V11_8`. Installed toolkits are v13.0-v13.4. CUDA 13 runtime DLLs sit in `bin\x64`, which preflight did not add.
- cuDNN was absent: `LoadLibrary failed for cudnn64_9.dll`.
- With the pip cuDNN folder added via `os.add_dll_directory` only, `cudnnGetVersion` failed (`Invalid handle. Cannot load symbol cudnnGetVersion`). With the folder on `PATH`, `cudnnGetVersion` returned 92700.

Result after changes: `onnxruntime-gpu` 1.30.0, providers `TensorrtExecutionProvider`, `CUDAExecutionProvider`, `CPUExecutionProvider`; readiness selects `cuda` for STT and TTS; `provision.py verify` reports `pip_check=PASS`. Installed through `provision.py install`: `nvidia-cudnn-cu13` 9.27.0.42, `nvidia-cublas` 13.8.0.4, `nvidia-cuda-nvrtc` 13.4.92.

## STT: CPU vs CUDA (22 clips, Whisper-small)

| | CPU | CUDA |
|---|---|---|
| Per clip (excluding first call) | 1,308-1,498 ms | 85-162 ms |
| First call | 2,950 ms | 1,963 ms |
| Model load | 9,305 ms | 9,351 ms |

Transcripts are identical on CPU and CUDA for all 22 clips. CPU time is flat across clip lengths of 0.7-8.0 s.

## GPU memory (MiB, `nvidia-smi`)

| State | Used |
|---|---|
| Idle, no backend (desktop only) | 1,033 |
| Whisper session loaded (default options) | +1,729 |
| Whisper after 3 transcribes (default options) | +3,339 |
| Whisper after 6 transcribes (arena `kSameAsRequested`, cuDNN `HEURISTIC`) | +2,451 (per-call time unchanged, ~105-110 ms) |
| Kokoro loaded / after 4 synths (options applied) | +519 / +651 (150 ms per short sentence after the first, 617 ms) |
| Backend started, no turns | 9,693-9,733 |
| Backend stopped | 1,027 |

Startup trace (1 s samples): 1,020 -> 1,576 -> 3,245 (voice models, ~2.2 GB) -> 9,693 (llama.cpp, ~6.5 GB). Memory held flat at ~9.7 GB for 40 s afterwards. Peak VRAM during live voice turns was not measured.

## Live turn timings (CUDA, 9 voice turns, `phase_durations_ms`)

| Phase | Range |
|---|---|
| `stt_ms` | 340-547 |
| `llm_ms` | 884-1,904 |
| `memory_retrieval_ms` | 13-45 |
| `hooks_ms` | 5.1-6.1 |
| `persist_voice_audio_ms` | 0.9-2.2 |
| `ttfa_ms` | 1,795-3,543 (first turn of each session 3,283 and 3,543; others 1,795-2,600) |
| `tts_synth_ms` ≈ `playback_ms` | 7,350-13,362 |
| `total_voice_turn_ms` | 8,785-15,348 |

llama.cpp log: first request 2,128 prompt tokens, prompt eval 1,120 ms; later requests 376-634 tokens, prompt eval 278-483 ms; generation ~51 tokens/s.

## Benchmark harness (`test_voice_latency_live.py`)

Runs the real STT, LLM and TTS through `TurnEngine.run_voice_turn` with a silent player on `hello_world.wav` and `hey_jarvis.wav`, 5 repeats each, CUDA.

| Phase | Cold first turn | Warm p50 | Warm p95 |
|---|---|---|---|
| `stt_ms` | 337 | 115 | 120 |
| `memory_retrieval_ms` | 61 | 19 | 33 |
| `hooks_ms` | 5.3 | 5.5 | 6.3 |
| `llm_ms` | 1,486 | 427 | 436 |
| `tts_synth_ms` | 405 | 135 | 146 |
| `ttfa_ms` | 2,290 | 702 | 724 |
| `total_voice_turn_ms` | 2,299 | 711 | 729 |

## Endpointing

Wake-path capture: silence end 0.8 s, trailing pad 0.8 s, start gate `RESIDENT_VOICE_SPEECH_RMS_THRESHOLD` 0.02.

- Three clips from one session ended exactly 0.8 s after their last chunk at or above 0.02 RMS (0.64 + 0.8 = 1.44 s; 0.48 + 0.8 = 1.28 s; 1.36 + 0.8 = 2.16 s).
- Truncated clip (transcript "What's the answer to the", 1.44 s, identical on CPU and CUDA), chunk RMS per 80 ms: `0.000 0.000 0.000 0.023 0.017 0.023 0.040 0.022 0.020 0.010 0.011 0.012 0.018 0.010 0.001 0.003 0.011 0.003`.
- Operator quiet and trailing-off phrases at the 0.02 gate produced `No speech detected after wake`. No capture diagnostics were persisted for those failures.

Replay of 15 recorded clips (speech scaled by gain; each clip preceded by 3 copies of its pre-roll and followed by 14 copies of its tail). Cells are captured-in-full / no-speech / never-ended:

| Start gate, continuation ratio | gain 1.0 | gain 0.6 | gain 0.4 |
|---|---|---|---|
| 0.02, 1.0 (previous) | 13 / 1 / 0 | 8 / 7 / 0 | 1 / 14 / 0 |
| 0.012, 1.0 | 15 / 0 / 2 | 14 / 0 / 1 | 12 / 2 / 2 |
| 0.012, 0.8 (applied) | 15 / 0 / 3 | 14 / 0 / 3 | 12 / 2 / 2 |

Noise-only streams (tails of the 15 clips) that falsely started a capture: gate 0.02: 0/15; 0.012: 1/15; 0.01: 1/15; 0.008: 4/15.

## Changes in the working tree (uncommitted)

- `backend/app/conversation/engine.py`: `phase_durations_ms` gains `hooks_ms`, `memory_retrieval_ms`, `prompt_assembly_ms`, `persist_voice_audio_ms`, `ttfa_ms`; `llm_ms` excludes the `prompt_assembled` hook time.
- `scripts/provision.py`: after `install` on Windows with `onnxruntime-gpu` selected, runs `pip install --force-reinstall --no-deps` for that wheel when `CUDAExecutionProvider` is absent from the active providers.
- `pyproject.toml`: `hw-gpu-nvidia-cuda` requires `onnxruntime-gpu[cudnn]>=1.17` (win32).
- `backend/app/hardware/preflight.py`: reads `CUDA_PATH` then every `CUDA_PATH_V*` (newest first); adds `bin\x64`; on Windows NVIDIA CUDA hosts adds `site-packages\nvidia\*\bin` (and `bin\x86_64`, `bin\x64`) to DLL directories and `PATH`; emits token `dll:nvidia-pip`.
- `backend/app/runtimes/onnx_provider_options.py` (new): `arena_extend_strategy=kSameAsRequested`, `cudnn_conv_algo_search=HEURISTIC`; applied in the CUDA branches of `onnx_whisper_runtime.py` and `kokoro_onnx_runtime.py`.
- `backend/app/services/utterance_segmenter.py`: `end_threshold_ratio` 0.8; once speech has started, a chunk at or above start threshold × 0.8 counts as speech (energy VAD only).
- `backend/app/core/settings.py`: `RESIDENT_VOICE_SPEECH_RMS_THRESHOLD` default 0.012.
- `backend/app/services/session_service.py`: `fail_voice_invocation` appends a `voice_invocation_failed` timeline event with reason, failure phase and capture diagnostics.
- Tests: `test_preflight.py` (versioned CUDA root, `bin\x64`, pip NVIDIA DLL dirs), `test_provision_script.py` (GPU wheel reinstall only when shadowed), `test_utterance_segmenter.py` (quiet tail stays open), `test_session_service.py` (failure timeline event), `test_stt_runtime.py` and `test_tts_runtime.py` (provider options), `test_voice_latency_live.py` (new, live).

## Validation (windows-amd64)

| Command | Outcome |
|---|---|
| `backend/.venv/Scripts/python scripts/provision.py verify` | `pip_check=PASS` |
| `backend/.venv/Scripts/python scripts/validate_backend.py unit` | PASS (latest run after the threshold and ratio changes) |
| `pytest backend/tests/unit/runtimes -q` | 168 passed |
| `pytest backend/tests/unit/services backend/tests/unit/api -q` | 418 passed |
| `JARVISV7_LIVE_TESTS=1 pytest backend/tests/runtime/voice/test_voice_latency_live.py` | 1 passed (report `reports/benchmarks/voice_latency_20261003193838.json`) |

## Repo Guardrails

Dependencies
- `pyproject.toml` is the only source of Python dependencies.
- `backend/requirements.txt` is generated by `scripts/provision.py lock` from the base extra; it is not hand-edited.
- Dependency changes go through the correct `pyproject.toml` group or hardware extra, then `scripts/provision.py`.
- Direct `pip install` is not allowed and is not repo evidence.
- Version operator is `>=`; `==` needs a documented reason.
- Runtime-specific ML packages stay out of base dependencies and go in hardware extras.
- `.env` overrides `.env.example` key by key; `.env.example` is not edited for local changes.
- Settings are classified by `SETTING_ENV_CLASSIFICATION`; `primary` settings are preferred.
- New environment variables, dependency groups, setup paths, and storage roots are added only as the narrowest approved solution.

Provisioning
- `scripts/provision.py` is the only install, verify, lock, and explain authority (`install`, `verify`, `dry-run`, `explain`, `lock`).
- `provisioning.py::resolve_required_extras` is the only hardware-to-extras resolver. Gating that PEP 508 markers cannot express (NPU vendor, CUDA availability) lives there.
- Extras: `hw-cpu-base`, `hw-x64-base`, `hw-x64-ort-cpu`, `hw-arm64-base`, `hw-arm64-ort-cpu`, `hw-gpu-nvidia-cuda`, `hw-gpu-amd`, `hw-gpu-intel`, `hw-npu-qualcomm-qnn`, `dev`.
- `hw-x64-ort-cpu` and `hw-arm64-ort-cpu` are selected only when no accelerator ORT package is selected for that architecture.
- `onnxruntime-gpu` is gated to `sys_platform=='win32'`. On Linux the CUDA extra is selected for llama.cpp artifact selection only; application ONNX runtimes use the CPU ORT extra.
- Linux `openwakeword` installs by uninstall, `--no-deps` editable install, requirements install, `--no-deps` reinstall. The pip-check waiver covers the `tflite-runtime` metadata line only.

Hardware authority
- `profiler.py` is the only source of hardware facts; `preflight.py` owns DLL, provider, and bootstrap probes; `readiness.py` derives per-family device readiness.
- Runtime modules do not call `os.add_dll_directory` or hold host policy.
- STT, TTS, LLM, and wake runtimes take device and profile as inputs. A new device is a branch inside an existing runtime family.
- Device order: x64 STT and TTS are CUDA, DirectML, CPU. ARM64 is QNN, CPU. Wake is CPU only.
- Preflight evidence is string tokens (`import:`, `ep:`, `dll:`); a missing token fails closed with a named reason.
- A device path is validated only with observable evidence on that host class. Catalog `validation_status` values are `validated`, `declared-not-validated`, `declared-degraded`.
- Recognized host classes: Windows AMD64, Windows ARM64, Linux AMD64. Linux ARM64 is declared only.

ARM64
- QNN STT uses `QnnWhisperRuntime`; QNN TTS uses a Kokoro QNN session with CPU fallback enabled.
- QNN needs the QAIRT runtime libraries and `QAIRT_SDK_PATH` when discovery is insufficient.
- QNN and Hexagon LLM are unavailable. llama.cpp on Windows ARM64 CPU and user-staged Adreno OpenCL are verified.
- Tauri on ARM64 needs MSVC ARM64 build tools; x64-to-ARM64 cross-compile is an escape hatch.

Commands and validation
- Python: `.\backend\.venv\Scripts\python` (Windows), `backend/.venv/bin/python` (Linux). No global installs. A broken `backend/.venv` stops work and gets reported.
- Scripts orchestrate backend modules and hold no application logic. Shared flags: `--verbose`, `--dry-run`, `--trace-to`, `--profile`.
- Closeout evidence comes from `scripts/validate_backend.py` and `scripts/validate_desktop.py`; raw `pytest` is inner-loop only.
- Validator commands: `profile`, `unit`, `integration`, `runtime --families --devices`, `regression`, `matrix`, `all`, `ci`. Exit codes: 0 pass, 1 fail, 2 skipped, 3 environment unsatisfied.
- Reports state the exact command, outcome, host class, and a minimal excerpt.
- Tests live in `backend/tests/unit`, `integration`, `runtime`, marker-gated (`x64`, `arm64`, `cuda`, `directml`, `qnn`, `live`, ...) with `conftest.py` skip helpers. `live` tests run only when runtime or hardware paths change.
- Generated and runtime data live only in `data/`, `cache/`, `reports/`, `models/`, `runtimes/`.
- Desktop is a thin Tauri adapter over backend APIs; commands use `npm --prefix desktop`.

Governance
- Destructive Git operations (`restore`, `reset`, `clean`, `rebase`, history rewrites) need explicit approval.
- `.agentignore` is honored.
- Source artifacts default to no comments and carry no session residue.
- A change that implements or alters ADR-described behavior updates that ADR's Status, Implementation, Confirmation, and Follow-up in the same change.
