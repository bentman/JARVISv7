# desktop/AGENTS.md

## Boundaries

- The backend is the authority for readiness, hardware, models, voice state, settings, and agents. Get that state from its API; never work it out in the UI, scrape logs, or run shell commands for it.
- If the UI needs new behavior, change the backend API and schema, then validate both sides.
- Show degraded and error states plainly. Never show a feature as available unless the backend reports it ready.
- UI code lives in `src/`. `src-tauri/` holds only shell integration: window, tray, hotkeys, platform bridge, and backend launch.
- Get approval before adding Tauri filesystem, shell, or process permissions.
- `scripts/run_jarvis.py` is a diagnostic tool, not the desktop app.

## Dependencies

- Tauri's npm and Rust packages must stay on the same major.minor version. Update both in the same change:
  1. `npm --prefix desktop update`
  2. `cargo update --manifest-path desktop/src-tauri/Cargo.toml tauri tauri-build tauri-plugin-opener`
- Commit `package-lock.json` and `src-tauri/Cargo.lock` together.
- The tests do not catch a mismatch. Run `npm --prefix desktop run dev` and confirm it starts without a version error.
- If the update needs a newer Rust, report the minimum version and which hosts are below it.

## Validation

- While working, run `npm --prefix desktop test`. Finish with `scripts/validate_desktop.py regression`.
- If the change touches backend lifecycle, API contracts, readiness, settings, voice, or agents, also run the smallest relevant backend check.
- Report missing live hardware as `SKIPPED`.
- Build on the target architecture. If you cross-compile, name both the target and the validation host.
