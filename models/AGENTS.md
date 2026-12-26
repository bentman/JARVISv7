# models/AGENTS.md

`models/` holds the voice model files. The catalogs in `config/models/` define which of them exist; code reads the catalog and never guesses a voice model from files on disk. Language models are not kept here: they are the GGUF files in the Hugging Face cache and the GenieX store.

- Get and check models with `scripts/ensure_models.py`. Use `--verify-only` to check without downloading, and `--family <family> --model <name>` for one model; an `llm` model is named `repository:QUANTIZATION`.
- Do not download, rename, move, or commit model files by hand unless the task asks for it.
- Store each model at `models/<family>/<catalog model id>/`. Keep the component names used by the catalog or source.
- Add a new variant beside the existing model. Never replace a model in place.
- For a model staged by hand, record its source, ID, date, host class, and verification result in `provenance/manifest.json`. Leave out private paths and account details.
- Report missing files as missing or degraded. Never change runtime code to hide them.
- A verified file does not prove the model runs. Run the matching `runtime` validation before saying it works.
