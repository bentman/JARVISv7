# Repository Placement Guide

This guide answers one question: **where should repository content live?** Update it only when a placement rule or lasting folder changes.

## Layout

```text
JARVISv7/
├─ .github/               # GitHub rules for assisted work
├─ backend/
│  ├─ app/
│  │  ├─ actions/         # capability contracts, limits, processes, connection lifecycle
│  │  ├─ agents/          # agent profiles, routing, invocation
│  │  ├─ api/             # HTTP routes, schemas, app assembly
│  │  ├─ artifacts/       # saved session and turn records
│  │  ├─ cache/           # cache keys, clients, access
│  │  ├─ cognition/       # prompt building, search and tool policy, response shaping
│  │  ├─ conversation/    # turn and session state, the turn engine
│  │  ├─ core/            # settings, paths, logging, capability types
│  │  ├─ extensions/      # extension catalog, MCP, ACP, skills, hooks, plugins
│  │  ├─ hardware/        # detection, preflight, readiness, provisioning decisions
│  │  ├─ memory/          # working, episodic, semantic, curation, retrieval
│  │  ├─ models/          # model catalog and selection
│  │  ├─ personality/     # personality schemas, loading, policy
│  │  ├─ routing/         # runtime and provider routing
│  │  ├─ runtimes/        # STT, TTS, LLM, wake, and search adapters
│  │  └─ services/        # services that coordinate the packages above
│  └─ tests/
│     ├─ fixtures/        # shared test inputs
│     ├─ unit/            # isolated and deterministic
│     ├─ integration/     # several modules, no live hardware
│     └─ runtime/         # live hardware and runtimes
├─ config/                # declarative settings shipped with the repo
│  ├─ agents/             # built-in agent profiles
│  ├─ extensions/         # built-in extension definitions
│  ├─ hardware/           # hardware prerequisites and notes
│  ├─ models/             # model catalogs
│  ├─ personality/        # personality profiles
│  ├─ prompts/            # reusable prompt templates
│  └─ search/             # search-service configuration
├─ desktop/
│  ├─ src/                # interface and backend API client
│  ├─ src-tauri/          # native shell
│  └─ tests/              # interface tests
├─ docs/
│  ├─ helpers/            # platform setup guides and their scripts
│  ├─ architecture.md     # current architecture rules
│  ├─ OperationsGuide.md  # diagnostics, models, optional services
│  ├─ ProjectVision.md    # where the project is going
│  ├─ QuickStart-*.md     # setup for each platform
│  └─ repo_tree.md        # this guide
├─ scripts/               # setup, provisioning, launch, validation
├─ .env.example           # template for local settings
├─ AGENTS.md              # rules for assisted work; subfolders may add their own
├─ docker-compose.yml     # optional local services
├─ pyproject.toml         # Python dependencies and tool configuration
├─ README.md              # front page
└─ TODO.md                # known unfinished work
```

Generated or local content. Never put source code here:

```text
cache/                    # disposable cache and service state
data/                     # saved application state, and operator agents and extensions
models/                   # downloaded model files
reports/                  # validation, diagnostic, and benchmark output
runtimes/                 # optional LLM server builds from docs/helpers
```

## Placement rules

- Application behavior goes in `backend/app/`, in the package that owns the subject. The desktop and scripts call it; they do not repeat it.
- Routes adapt requests and responses. Services coordinate packages. Neither holds rules that belong to a package.
- Runtime-specific code goes in `backend/app/runtimes/<family>/`.
- `core/` is only for code that several packages genuinely share.
- `config/` is declarative. Generated state, downloads, logs, and databases go in the generated folders above.
- Lasting explanations go in `docs/`. Unfinished work goes in `TODO.md`. Plans and session notes stay out of the repo.
- Use an existing folder before adding one. Add a folder only when several related files need a lasting home.
