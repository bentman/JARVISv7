# backend/AGENTS.md

## Ownership

Behavior belongs to the layer that owns it, never to a script, prompt, route handler, UI code, or test fixture. In `backend/app/`:

- `api/`: routes and schemas only, no runtime policy
- `conversation/`: turn and session flow
- `cognition/`: prompt assembly and policy helpers
- `services/`: startup, server processes, and runtime lifecycle
- `runtimes/`: STT, TTS, LLM, and wake adapters
- `agents/`: explicit, policy-gated, and honest about disabled or dry-run states

## Hardware

- `hardware/` alone decides what the host can run: `profiler.py` holds host facts, `provisioning.py` picks extras, and `preflight.py` probes DLLs and providers.
- Runtimes take the device decision as input. They never detect hardware, set host policy, or call `os.add_dll_directory`.
- Handle a hardware difference as a branch inside the existing runtime family, never as a new family.

## Tests

- Test new or changed logic branches. Without new logic, import or structure coverage is enough.
- Put unit tests in `tests/unit/<app folder>/` (plus `tests/unit/scripts/` for top-level `scripts/`), and runtime adapter tests in `tests/unit/runtimes/<family>/`.
- Put tests that need real hardware or services in `tests/runtime/`. Extend an existing file there before adding one.
- Put cross-device checks in `tests/runtime/acceleration_matrix/`. Do not repeat per-family assertions there or add per-family device matrices elsewhere.
- Use only markers declared in `pyproject.toml`; pytest rejects others.
- Use the skip flags and fixtures in `tests/conftest.py`. Do not detect hardware inside a test.
- Reuse `tests/fakes.py` (`StubSTT`, `StubTTS`, `StubLLM`, `make_sidecar_stub`) only when injecting runtime boundaries; avoid adding new fake classes unless necessary.
- `live` tests need `JARVISV7_LIVE_TESTS=true`. Run or repair them only when the task changes runtime or hardware paths.

## Validation

Finish with `validate_backend.py unit`. Add `integration` or `runtime --families ... --devices ...` only when the change touches those layers.
