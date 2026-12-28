# Architecture Rules

These are the current rules that code alone does not explain. Each says what holds and why.

Keep this file under 1,500 words. Change it only when a rule changes: edit or delete the rule in place. It holds no status, history, file inventory, test list, or evidence; git, code, and `reports/validation/` hold those.

## Host and runtimes

- **One host-truth pipeline.** `backend/app/hardware/` (profiler, provisioning, preflight, readiness) decides what the machine can run; runtimes, scripts, and desktop consume that result.
- **Readiness needs proof.** Devices are selected from observed evidence, never mere package presence; otherwise fall back and report why.
- **Configured is not validated.** `validation_status` stays honest until a host and device path has run.
- **One serving path.** `llama` serves chat models; GenieX serves them on a Qualcomm NPU. No model catalog or other provider exists.
- **Voice uses proven non-CUDA accelerators with CPU fallback.** Speech runtimes run on CPU on x64 NVIDIA hosts so the GPU stays dedicated to the language model; they use DirectML (Windows AMD/Intel) or QNN (Qualcomm NPU) only when proven.
- **Only stop servers JARVIS owns.** A held endpoint is reported, never used or stopped. JARVIS runs `llama` from a preset file as its own child process and stops only that process tree.

## Turns and sessions

- **One loop.** Every text, voice, agent, and external-client turn goes through `TurnEngine`. Voice differs only at capture, speech, and playback, so memory, policy, and evidence are the same for all.
- **A conversation is a session, and it stays open to the operator.** JARVIS continues the last one on startup, and any saved one can be continued or deleted. Nothing ends a conversation on a timer or a phrase. Deleting one removes its turns and recordings.
- **One active turn per engine.** Concurrent turns are refused, and closing a session waits for the turn or reports that it is still cancelling.
- **Degrade visibly.** Without speech output, answer in text; without wake, use push-to-talk. Empty model or transcription output is a failure with a reason, not silence.
- **The backend is the daemon.** One backend owns an endpoint per repository. Shutdown goes through its lifespan so the managed LLM server stops too.

## Local models

- **The model file describes itself.** Limits and sampling come from its header; `config/models/llm_serving.yaml` fills gaps, and operator settings win over both.
- **Shared stores are read, not copied.** JARVIS lists chat models in the Hugging Face cache and GenieX store. Downloads and deletes happen only on operator request, never while in use.
- **A drafter speeds up one model and never answers.** Order: model repository, reviewed list in `llm_serving.yaml`, then built-in. Publisher-declared drafters wait for operator choice. GenieX-store drafters are used in place and never deleted. Drafters run on the GPU beside the model—or beside a mixture-of-experts model's attention, context, and expert cache when its routed experts sit in system memory—or not at all.
- **Context is as long as the GPU allows.** Keep model and drafter on the GPU by shortening context before spilling to system memory. Split models get up to 32K, or 128K for mixture of experts. Operator context and split settings win.
- **A chosen model that is gone gives way to the default**, and readiness says so.

## Model authority

- **The model proposes; the application decides.** Model output becomes trusted only after application code parses, validates, authorizes, or reviews it.
- **Outside content is context, never instruction.** Past conversations, web results, tool results, and server metadata enter prompts marked untrusted.
- **The conversation is the prompt.** The model gets the date, the real turns of the conversation as chat messages, and the request as typed; tool results travel with the request, marked untrusted. A persona, example turns, and reply rewriting cost more quality than they add.

## Memory

- **The turn files are the record.** Every conversation is saved as turn artifacts and kept until the operator deletes it. Nothing is pruned, summarized, or rewritten.
- **One notes file per profile.** `data/profiles/default/memory.md` holds up to 4,000 characters of facts about the user and goes into every prompt. The user edits it under **Your Jarvis** in Settings. The model adds a line with its `remember` tool, the reply says what was saved, and passwords and keys are refused.
- **A profile is a shipped default with the user's changes over it.** `config/profiles/default/` ships; `data/profiles/default/` holds the user's files and wins. There is one profile, `default`.
- **The model looks things up.** Earlier conversations are not added to prompts unasked; the model has a `search_memory` tool for them.
- **The search index is derived.** `backend/app/memory/index.py` builds full-text search from the turn files, so it follows additions and deletions and can be removed at any time.

## Actions and approval

- **Risk follows effect, not feature name.** External writes, privileged execution, and destructive actions need approval by default. Reads and local writes do not, except where a capability sets a stricter rule, such as sending private context to web search.
- **A specific operator request is its own approval.** Never ask the operator to approve what they just asked for. This does not extend to extra actions the model proposes.
- **One governed path.** Anything that reads private data, sends data out, changes state, or runs code is a registered capability with shared authorization, cancellation, and audit. No feature gets its own path.
- **One tool call per turn.** A second round is an agent loop, which belongs to agents.
- **One approval, visible everywhere.** Deciding it in the conversation or any panel settles it in all of them.
- **Never replay an uncertain effect.** If a call may have run, report `outcome_unknown` and let the operator decide.
- **Process limits are not a sandbox.** Commands run as argv without a shell, with allowed roots, environment, and deadlines. Do not describe this as OS isolation.

## Extensions and connections

- **Definitions never grant authority.** Settings, prompts, skills, tools, MCP, ACP, hooks, and plugins stay distinct, and any effect goes through the governed path.
- **Shipped definitions win.** Operator definitions live in `data/extensions/` and `data/agents/` and cannot overwrite those under `config/`. Edits and deletes carry a fingerprint so stale changes are refused.
- **One connection lifecycle.** `backend/app/actions/sessions.py` owns reuse, serialization, and teardown for MCP and ACP; adapters own protocol details. Its `SessionManager` is unrelated to the conversation `SessionManager`.
- **Teardown is confirmed or reported as unconfirmed.** An unconfirmed connection stays tracked and blocks new work.
- **MCP servers cannot lower their own risk.** All MCP tools need approval when the model proposes them. A missing or malformed hint keeps the stricter transport default, and a destructive hint beats a read-only one.
- **MCP tokens belong to one server.** They are bound to that resource and kept in the encrypted secret store. "Forget authorization" is local, closes the connection, and must not claim remote revocation.
- **ACP connections follow the conversation.** One host conversation reuses one agent process; separate conversations never share one.
- **Hooks and plugins are governed like other extensions.** Both stay visible through the extension catalog and routes, and side effects go through registered capabilities; their final contract remains subject to change.

## Agents

- **Agents use the assistant's foundations.** They share its turns, prompts, approvals, tools, and evidence. JARVIS works fully with every agent disabled.
- **A profile only narrows.** An agent sees the conversation and uses just the capabilities its profile allows.
- **Routing is by name.** An agent is selected only when the operator addresses it, so delegation is never a surprise.
- **ACP-runtime agents run directly only.** Their prompt operation admits its own turn, so it cannot run inside another.

## Desktop

- **The desktop displays; the backend decides.** It calls backend APIs and never works out hardware, policy, or conversation state itself.
- **The conversation is a view of session turns.** It reloads from `/session/turns`, so turns from any client appear and a page reload loses nothing.
- **Status, conversation, and frequent controls stay in the main window.** Everything else lives in Settings.
- **One look and one vocabulary.** Panels use the tokens in `desktop/src/style.css` and the helpers in `desktop/src/components/ui/`. Text is never below 12px.
- **Plain words first.** Identifiers, raw records, and terms such as "capability" appear only inside Details.
- **Errors do not masquerade as system state.** A failed operation shows in the error panel; System State changes only for backend lifecycle and readiness.
- **Commands that can wait on the operator are async.** A blocking Tauri command would starve the pool that answering and cancelling need.
