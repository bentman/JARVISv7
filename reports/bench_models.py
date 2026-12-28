"""Simple model benchmark against JARVISv7's real local serving stack.

Usage (from JARVISv7 repo root):
    backend\\.venv\\Scripts\\python.exe -B reports\\bench_models.py --skip nemotron

Writes stdout and `reports/<YYYYMMDD_HHMMSS>_bench.log`.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.cognition.prompt_envelope import PromptEnvelope, PromptSegment
from backend.app.core.settings import load_settings
from backend.app.hardware.profiler import run_profiler
from backend.app.models.library import list_local_models
from backend.app.models.llm_profiles import resolve_llm_serve_profile
from backend.app.runtimes.llm.base import ToolDefinition
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.services.local_llm_sidecar import LocalLLMSidecarService
from backend.app.services.model_library import ModelLibrary
from backend.app.services.secret_store import SecretStore

SEARXNG_URL = "http://127.0.0.1:8910"
WEB_SEARCH_TOOL = ToolDefinition(
    name="web_search",
    description="Search the web for current information and return short snippets with URLs.",
    input_schema={
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Search query"}},
        "required": ["query"],
    },
)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def searxng_search(query: str, max_results: int = 5) -> str:
    url = f"{SEARXNG_URL}/search?{urllib.parse.urlencode({'q': query, 'format': 'json'})}"
    with urllib.request.urlopen(url, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    rows = []
    for idx, item in enumerate((data.get("results") or [])[:max_results], 1):
        title = str(item.get("title") or "").strip()
        link = str(item.get("url") or "").strip()
        snippet = str(item.get("content") or "").strip()
        rows.append(f"[{idx}] {title} — {link}\n{snippet}")
    return "\n\n".join(rows) or "No results."


def make_envelope(prompt: str, *, system: str = "You are a concise, accurate assistant.", tool_text: str | None = None) -> PromptEnvelope:
    segments = [PromptSegment("application", "instruction", True, system)]
    if tool_text is not None:
        segments.append(PromptSegment("tool", "tool_result", False, tool_text))
    segments.append(PromptSegment("user", "user_input", False, prompt))
    return PromptEnvelope(segments=tuple(segments))


def post_timed(llm: LlamaCppLLM, payload: dict[str, object]) -> tuple[str, float | None, str | None, dict[str, object]]:
    t0 = time.perf_counter()
    try:
        data = llm._post_chat_completion(payload)  # noqa: SLF001
    except Exception as exc:
        return "", None, str(exc), {}
    elapsed = round(time.perf_counter() - t0, 2)
    choices = data.get("choices") or []
    msg = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
    content = str(msg.get("content") or "").strip()
    reasoning = str(msg.get("reasoning_content") or "").strip()
    timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
    tok_s = timings.get("predicted_per_second")
    tok_s = round(float(tok_s), 1) if isinstance(tok_s, (int, float)) else None
    return content, tok_s, None, {"elapsed_s": elapsed, "reasoning_chars": len(reasoning), "msg": msg, "tok_s": tok_s}


def run_model_tests(llm: LlamaCppLLM) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []

    # 1. basic-prompt
    env1 = make_envelope("What is 17 * 24? Reply with just the number.")
    from backend.app.cognition.prompt_chat_renderer import render_chat_prompt
    cp1 = render_chat_prompt(env1)
    p1 = llm._chat_payload_from_messages(cp1.messages)  # noqa: SLF001
    p1.update(cp1.generation)
    p1["max_tokens"] = 64
    p1["chat_template_kwargs"] = {"enable_thinking": False}
    txt, tok_s, err, meta = post_timed(llm, p1)
    results.append({
        "test": "basic-prompt",
        "passed": (not err) and ("408" in txt),
        "elapsed_s": meta.get("elapsed_s"),
        "tok_s": tok_s,
        "think_ch": meta.get("reasoning_chars", 0),
        "tools": [],
        "reply": txt,
        "error": err,
    })

    # 2. think-prompt
    env2 = make_envelope(
        "A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. "
        "How much does the ball cost in cents? Reply with the number and a one-sentence explanation."
    )
    cp2 = render_chat_prompt(env2)
    p2 = llm._chat_payload_from_messages(cp2.messages)  # noqa: SLF001
    p2.update(cp2.generation)
    p2["max_tokens"] = 2048
    p2["chat_template_kwargs"] = {"enable_thinking": True}
    txt, tok_s, err, meta = post_timed(llm, p2)
    results.append({
        "test": "think-prompt",
        "passed": (not err) and bool(re.search(r"\b5\b|\$0\.05|five\s+cents", txt, re.I)),
        "elapsed_s": meta.get("elapsed_s"),
        "tok_s": tok_s,
        "think_ch": meta.get("reasoning_chars", 0),
        "tools": [],
        "reply": txt,
        "error": err,
    })

    # 3. search-prompt (via generate_with_tools contract)
    t0 = time.perf_counter()
    tools_called: list[str] = []
    err3: str | None = None
    txt3 = ""
    tok_s3: float | None = None
    try:
        env3 = make_envelope(
            "What is the current latest stable Python 3 release version? Cite your source.",
            system="You are a concise assistant. Use web_search when asked for current releases or facts you need to verify.",
        )
        t_res = llm.generate_with_tools(env3, (WEB_SEARCH_TOOL,), max_tokens=256, chat_template_kwargs={"enable_thinking": False})
        if t_res.call is not None:
            tools_called.append(t_res.call.name)
            q = str(t_res.call.arguments.get("query") or "latest stable Python 3 release")
            snippet = searxng_search(q)
            env3b = make_envelope(
                "What is the current latest stable Python 3 release version? Cite your source.",
                system="Answer concisely using the search results below and cite the source URL.",
                tool_text=snippet,
            )
            cp3 = render_chat_prompt(env3b)
            p3 = llm._chat_payload_from_messages(cp3.messages)  # noqa: SLF001
            p3.update(cp3.generation)
            p3["max_tokens"] = 256
            p3["chat_template_kwargs"] = {"enable_thinking": False}
            txt3, tok_s3, err3, _ = post_timed(llm, p3)
        else:
            txt3 = str(t_res.text or "")
    except Exception as exc:
        err3 = str(exc)
    elapsed3 = round(time.perf_counter() - t0, 2)
    results.append({
        "test": "search-prompt",
        "passed": (not err3) and ("web_search" in tools_called) and bool(re.search(r"\b3\.1[2-9]\.\d+\b", txt3)),
        "elapsed_s": elapsed3,
        "tok_s": tok_s3,
        "think_ch": 0,
        "tools": tools_called,
        "reply": txt3,
        "error": err3,
    })

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark cached models through JARVISv7.")
    parser.add_argument("--model", help="Optional substring filter.")
    parser.add_argument("--skip", help="Optional comma-separated substrings to skip.")
    args = parser.parse_args()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = REPORTS_DIR / f"{stamp}_bench.log"

    def log(msg: str = "") -> None:
        print(msg, flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(msg + "\n")

    report = run_profiler()
    profile = report.profile
    settings = load_settings()
    library = ModelLibrary(SecretStore(), settings)
    skips = [s.strip().lower() for s in str(args.skip or "").split(",") if s.strip()]
    models = [
        m for m in list_local_models()
        if (not args.model or args.model.lower() in m.model_id.lower())
        and not any(s in m.model_id.lower() for s in skips)
    ]

    log(f"=== JARVISv7 Model Benchmark ({stamp}) ===")
    log(f"Host: {profile.arch} | GPU: {profile.gpu_name} ({profile.gpu_vram_gb} GB) | SearXNG: {SEARXNG_URL}")
    log(f"Models ({len(models)}): {', '.join(m.model_id for m in models)}")
    log()

    if not models:
        log("No matching models found.")
        return 1

    rows: list[dict[str, object]] = []
    for model in models:
        log(f"--- {model.model_id} ---")
        port = free_port()
        base_url = f"http://127.0.0.1:{port}"
        resolution = library.configure(
            resolve_llm_serve_profile("voice_chat", model.entry, profile, settings=settings, flags=report.flags)
        )
        resolution = replace(resolution, base_url=base_url)
        if resolution.degraded_reason:
            log(f"  SKIPPED (degraded): {resolution.degraded_reason}")
            continue

        sidecar = LocalLLMSidecarService()
        t_start = time.perf_counter()
        try:
            status = sidecar.start(resolution)
            load_s = round(time.perf_counter() - t_start, 2)
            if not status.running:
                log(f"  LOAD FAILED ({load_s}s): {status.last_error or status.degraded_reason}")
                continue
            log(
                f"  loaded in {load_s}s | ctx={resolution.launch.get('ctx_size')} "
                f"| drafter={status.drafter_id or 'none'} "
                f"| moe_split={status.moe_split} (cache={status.moe_cache_mib} MiB)"
            )
            llm = LlamaCppLLM(
                base_url=base_url,
                model=resolution.server_model,
                generation_defaults=library.generation(model.model_id),
                timeout=180.0,
                context_size=int(resolution.launch.get("ctx_size") or 2048),
            )
            try:
                for res in run_model_tests(llm):
                    rows.append({"model": model.model_id, **res})
                    mark = "PASS" if res["passed"] else "FAIL"
                    preview = str(res["reply"]).replace("\n", " ")[:140]
                    log(
                        f"  [{res['test']:<13}] {mark} | {res['elapsed_s']}s "
                        f"(tok/s={res['tok_s']}, think={res['think_ch']}ch, tools={res['tools']})"
                    )
                    if res["error"]:
                        log(f"    ERROR: {res['error']}")
                    else:
                        log(f"    reply: {preview}")
            finally:
                llm.close()
        finally:
            sidecar.stop()
        log()

    log("=== Summary ===")
    log(f"{'Model':<48} {'Test':<14} {'Pass':<6} {'Time':>7} {'Tok/s':>7}")
    log("-" * 86)
    for r in rows:
        tok = f"{r['tok_s']}" if r["tok_s"] is not None else "-"
        t_s = f"{r['elapsed_s']}s" if r["elapsed_s"] is not None else "-"
        log(f"{str(r['model']):<48} {str(r['test']):<14} {('PASS' if r['passed'] else 'FAIL'):<6} {t_s:>7} {tok:>7}")
    log(f"\nLog written to: {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
