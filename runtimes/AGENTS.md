# runtimes/AGENTS.md

`runtimes/` holds optional LLM server builds made by `docs/helpers/`. JARVIS uses one only when it is present and the installed `llama` or GenieX cannot serve. A missing build is not a fault.

- Each build lives at the `binary_path` its profile names in `config/models/llm.yaml`. Get approval before adding a path.
- Build only with the matching helper. If there is none, propose the catalog change and stop.
- Keep only the files needed to run. Build trees, caches, and archives stay outside the repo. Do not commit any of it.
- Stage a new build beside a working one. Replacing a working build needs approval.
- A present build is not proof. Before calling an accelerator verified, show it in readiness output, server logs, or a live test.
