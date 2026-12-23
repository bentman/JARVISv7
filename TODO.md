# TODO

Known unfinished work. Delete an entry in the change that finishes it.

## Voice

- No setting forces speech onto the CPU. If cuDNN becomes available on `PATH`, readiness selects CUDA for speech and takes VRAM from the LLM.
- Speech speed against VRAM is open for the backend revisit. Measured on an i9-12900K with an RTX 3060 12 GB: Whisper-small takes 1.3-1.5 s per clip on CPU and 0.09-0.16 s on CUDA with identical transcripts, but holds 2.5-3.3 GB of VRAM; Kokoro holds about 0.65 GB.
- If CUDA speech is reopened: the cuDNN folder must be on `PATH` (adding a DLL directory is not enough), and the CPU and GPU `onnxruntime` wheels share one folder, so whichever installs last wins.
- Turns do not record time to first audio, memory retrieval, prompt assembly, hooks, or audio saving, and there is no repeatable voice latency benchmark.
- With the quieter speech gate (0.012, continuing at 80%), 1 of 15 noise-only recordings started a capture and 3 of 15 replayed clips never ended. Tune against real microphone use.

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
