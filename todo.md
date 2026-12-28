# Remaining Audit Backlog

Ordered **Easy → Medium → Advanced**, based on live codebase inspection.

## Easy

*(none remaining)*

## Medium

1. **Hardware detectors** *(validate on target hardware)*:
   - Fix false-positive NPU detection (`"intel"`/`"amd "` substring matches) and gate PowerShell WMI to Windows in `backend/app/hardware/detectors/npu_detector.py`.
   - Add subprocess `timeout`s to `cuda_detector.py`, `gpu_detector.py`, and `npu_detector.py`; stop swallowing detector crashes in `backend/app/hardware/profiler.py`; replace 32-bit WMI `AdapterRAM` cap in `backend/app/hardware/detectors/gpu_detector.py`.
   - Derive CPU thread counts from `profile.cpu_physical_cores` in `backend/app/models/llm_profiles.py`.
2. **Voice streaming API coupling** *(needs voice qualification)*: replace private `kokoro_onnx` calls (`_split_phonemes`, `_create_audio`, `trim`) in `backend/app/runtimes/tts/kokoro_onnx_runtime.py` when a public streaming API is available.

## Advanced

1. **Upstream dependency & cross-platform qualification**:
   - Re-evaluate `cryptography>=44,<46.0.4` on Windows ARM64 (avoids `46.0.4` where `win_arm64` wheels were dropped; `51.0.1+` restored them).
   - Validate `onnxruntime` / `onnxruntime-qnn` plugin ABI pairing on real ARM64/NPU and Linux hosts.

## Cross-device verification notes

- **`linux-amd64`**: Run `scripts/provision.py install` / `verify` (confirm `onnxruntime` CPU installs for NVIDIA, AMD, and Intel without `onnxruntime-gpu`/`onnxruntime-directml`), confirm STT/TTS select CPU, and confirm `llama.cpp` CUDA works with host CUDA 12.4.
- **`windows-arm64`**: Confirm `_DLL_DIRECTORY_HANDLES` keeps `QnnHtp` loaded, validate `onnxruntime` / `onnxruntime-qnn` ABI pairing, and re-evaluate the `cryptography` pin.
- **`windows-amd64`**: Run a live `llama serve` turn with an MoE model + drafter (e.g., `Qwen3.6-35B-A3B` + `DFlash2`).
