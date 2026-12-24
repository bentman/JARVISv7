# scripts/AGENTS.md

Scripts run and coordinate backend code; they hold no application logic. If a script needs app behavior, add it to `backend/app/` and call it.

- Each script is the only path for its job. Get approval before adding another for setup, provisioning, models, launch, or validation.
- Find the repo root from the script's own location, not the current directory.
- Parse arguments before doing any work. Support `--verbose`, `--dry-run`, and `--trace-to <path>` where they apply.
- `--dry-run` must not install, download, or change files.
- Prompt only before a dangerous or costly action.
- Stop on the first failed subprocess, pass on its exit code, and show its stderr. Do not retry a failure when nothing has changed.
- In PowerShell, do not let stderr from a successful native command appear as a failure.
- Put tests in `backend/tests/unit/scripts/`. Cover arguments, dry run, failures, and reported status.
