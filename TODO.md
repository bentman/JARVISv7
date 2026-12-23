# TODO

Known unfinished work. Delete an entry in the change that finishes it.

## Voice

- No setting forces speech onto the CPU. If cuDNN becomes available on `PATH`, readiness selects CUDA for speech and takes VRAM from the LLM.
- Speed up CPU speech first: 12 threads instead of the default cut transcription from 1.37 s to 0.88 s in a quick test, and speaking the first sentence while the rest is generated would start a typical reply about 0.8 s sooner.
- Turns do not record time to first audio, memory retrieval, prompt assembly, hooks, or audio saving, and there is no repeatable voice latency benchmark.
- With the quieter speech gate (0.012, continuing at 80%), 1 of 15 noise-only recordings started a capture and 3 of 15 replayed clips never ended. Tune against real microphone use.

## Local LLM runtime

- Linux ARM64, and Windows ARM64 without a Qualcomm NPU, still use `runtimes/llama.cpp`. Move them to the installed `llama` after testing on real hardware.
- Windows ARM64 serves the NPU through GenieX. Only the portable model (`Qwen3-4B-Q4_K_M`) has run there.
- GenieX at 16,384 tokens left under 1 GB of a 16 GB machine available in one run with speech loaded. Decide whether to fit the context to free memory, as Windows x64 does.
- Windows and Linux x64, and Windows ARM64, keep the bundled runtime as their fallback. Once the installed one is proven, delete the bundled download, its catalog entries, and its process cleanup.
- Setup neither installs `llama` or GenieX nor checks for them; QuickStart lists each as a manual step.
- Show whether each model fits this machine, then compare Qwen3.5-9B with the current model on real turns.

## Startup

- Without Redis, the first turn after startup waits about 25 s: `memory/retrieval.py` retries the connection repeatedly through `CacheManager.is_available`, and `/readiness` waits about 10 s in `_probe_redis`.

## MCP connections (`backend/app/extensions/mcp.py`)

Checked against the 2026-07-28 specification.

- A dropped `subscriptions/listen` stream is never reopened (`_pump_list_changes`), so on 2026-07-28 connections the operation list stops refreshing.
- `ttlMs` of zero, negative, or absent is cached indefinitely; it should mean immediately stale. This is the common case because the SDK defaults to zero.
- The subscription acknowledgment is not inspected, so lists the server declined to watch go stale without notice.
- Cache metadata from the first page is applied to every page; each page has its own freshness.
- `_list_all_optional` turns any resource-template failure, including authorization, into an empty list with no reported problem.
- No tool call reports `outcome_unknown`: a call past its deadline is recorded as `cancelled`, and a server that dies mid-call as `failure`. The SDK raises the same error whether the server died before or after the request was sent, so first decide how to establish liveness before a call.

## MCP authorization (`backend/app/extensions/mcp_oauth.py`)

- Security: a missing `iss` is accepted even when the authorization server advertises `authorization_response_iss_parameter_supported` (RFC 9207).
- Security: issuer comparison ignores trailing slashes; it must be an exact string match.
- Security: the `issuer` in authorization-server metadata is never compared with the identifier used to fetch it.
- Discovery fails for issuers with a path, such as tenant or realm URLs: the well-known suffix is appended instead of inserted before the path, and only two of the three required URLs are tried (RFC 8414).
- Refreshing a token empties the operation list until rediscovery, because `_mcp_credential_context_hash` hashes the raw token.
- The full flow has never run against a live authorization server.

## ACP

- Outbound: finish ACP v2 version and auth negotiation, `session/list`, `session/close`, elicitation, and separate prompt acceptance from completion.
- Inbound (`acp_server.py`): replace the handshake and message shapes with ACP v2.
- Ship disabled default definitions for Antigravity, Claude Code, Codex, GitHub Copilot, and Qwen, with runtime discovery, setup, and unavailable reasons. Check that each real agent resumes with its content.
- Make session resume survive a JARVIS restart, or decide that it is process-scoped.

## Hooks and plugins

- Decide which events hooks bind to, how they declare effects, how failures surface, and whether a hook can block its event.
- Decide what removing a plugin does to its child definitions, stored state, and credentials.
- Decide whether remote plugin sources and install scripts are in scope.
- Then build the operator workflows for both.

## Lowest priority: speech on the GPU

Minimal gain for the added overhead. Measured on an RTX 3060 12 GB with the selected LLM loaded:

- All speech on the GPU starts a reply in 1.5-2.4 s instead of 4.2 s, but takes about 3.6 GB more VRAM. The gain shrinks to the 2.4 s end once other apps use 1.7 GB, and it leaves no room for a larger LLM context.
- Speech output alone gives 2.4 s for about 1.1 GB, so it is the only part worth trying if CPU speech is still too slow.
- Upkeep: cuDNN must be on `PATH` (adding a DLL directory is not enough), and the CPU and GPU `onnxruntime` wheels share one folder, so whichever installs last wins.
