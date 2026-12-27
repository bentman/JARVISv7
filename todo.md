# Remaining Audit Backlog

Ordered **Easy → Medium → Advanced**, based on live codebase inspection.

## Easy

*(none remaining)*

## Medium

1. **Hardware detectors & DLL search path** *(validate on target hardware)*:
   - Retain `os.add_dll_directory()` return handles in `backend/app/hardware/preflight.py` so GC does not drop DLL paths.
   - Fix false-positive NPU detection (`"intel"`/`"amd "` substring matches) and gate PowerShell WMI to Windows in `backend/app/hardware/detectors/npu_detector.py`.
   - Add subprocess `timeout`s to `cuda_detector.py`, `gpu_detector.py`, and `npu_detector.py`; stop swallowing detector crashes in `backend/app/hardware/profiler.py`; replace 32-bit WMI `AdapterRAM` cap in `backend/app/hardware/detectors/gpu_detector.py`; drop stale `CUDA_PATH_V12_0`/`V11_8` fallbacks in `backend/app/hardware/preflight.py`.
   - Derive CPU thread counts from `profile.cpu_physical_cores` in `backend/app/models/llm_profiles.py`.
3. **Voice streaming API coupling** *(needs voice qualification)*: replace private `kokoro_onnx` calls (`_split_phonemes`, `_create_audio`, `trim`) in `backend/app/runtimes/tts/kokoro_onnx_runtime.py` when a public streaming API is available.
4. **Cross-boundary contracts** *(requires Rust build verification or config/storage approval)*:
   - Make `expected_fingerprint` required across backend, Rust bridge, and desktop for `delete_definition`, `write_skill`, `delete_skill`, and `delete_profile`.
   - Standardize `desktop/src-tauri/src/backend.rs` IPC error envelopes (`{status, body}`) instead of mixing plain strings and treating `409` as `Ok`.
   - Migrate `TAVILY_API_KEY` from plaintext `.env` to encrypted `SecretStore` (`settings.py`, `test_settings.py`, `tavily_runtime.py`, `.env.example`).

## Advanced

1. **Localhost FastAPI hardening** (`backend/app/api/app.py`): add `Host` allowlist (`127.0.0.1`, `localhost`, `[::1]`) against DNS rebinding and `Origin`/`Sec-Fetch-Site` checks on state-changing routes against localhost CSRF (keep Starlette patched past CVE-2026-48710); review caller-supplied `proposed_by` on `POST /actions/propose`.
2. **`AcpServer` hardening or removal** (`backend/app/api/routes/acp_server.py`, `backend/app/extensions/acp_server.py`): currently test-only. Remove it, or bind loopback-only, require auth, enforce `assert_active_session()`, await `writer.wait_closed()`, join `self._thread`, and stop it inside FastAPI `lifespan`.
3. **Harden `mcp_oauth.py`** (`backend/app/extensions/mcp_oauth.py`): replace `urllib.request.urlopen` (auto-redirects, skips `https://` validation on discovery URLs) with `httpx`/`httpx2` (`follow_redirects=False`, strict `https://`), bound `_pending` size/TTL, fail-closed on unparseable `expires_at`, require matching `iss` when configured, guard missing `access_token`, and reconcile `client_secret` between `mcp.py` and `discovery.py`.
4. **Async Tauri commands & orphan-proof backend lifecycle**:
   - Convert blocking `#[tauri::command]` handlers (`start_backend`, `stop_backend`, `invoke_resident_ptt`, `propose_action`, OAuth, disconnect, cancel, `end_handoff`) to `async` + `spawn_blocking` in `desktop/src-tauri/src/lib.rs`; give `invoke_resident_ptt` a timeout longer than the shared 30s client; avoid blocking tray/window-close threads (allow Quit if `/session/close` fails).
   - Add Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) / Unix process-group cleanup in `desktop/src-tauri/src/backend.rs` so force-killing Tauri cannot orphan the backend or LLM sidecar, and URL-encode/validate `extension_id`, `proposal_id`, and `profile_id` path segments.
5. **Tauri 2 standards & dynamic port alignment**:
   - Add explicit `desktop/src-tauri/capabilities/` manifests and `connect-src ipc: http://ipc.localhost` in `desktop/src-tauri/tauri.conf.json` (current Tauri 2 standard alongside `withGlobalTauri: true`).
   - Replace hardcoded port `8765` in `backend.rs`, `index.html`, and CSP when adopting/launching on another port.
6. **Upstream dependency & cross-platform qualification**:
   - Re-evaluate `cryptography>=44,<46.0.4` on Windows ARM64 (avoids `46.0.4` where `win_arm64` wheels were dropped; `51.0.1+` restored them).
   - Validate `onnxruntime` / `onnxruntime-qnn` plugin ABI pairing on real ARM64/NPU and Linux hosts; replace `desktop/tests/shell.test.mjs` source-grep coupling (`"taskkill"` byte array in `backend.rs`) with behavior tests.
