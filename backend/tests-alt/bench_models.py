"""Model benchmark against JARVISv7's real TurnEngine + local serving stack.

Usage (from JARVISv7 repo root):
    backend\\.venv\\Scripts\\python.exe -B backend\\tests-alt\\bench_models.py --skip nemotron --limit 3
    backend\\.venv\\Scripts\\python.exe -B backend\\tests-alt\\bench_models.py --model qwen3-4b

Writes stdout and `reports/benchmarks/<YYYYMMDD_HHMMSS>_bench.log`.
"""

from __future__ import annotations

import argparse
import re
import socket
import sys
import tempfile
import time
import urllib.request
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

TESTS_ALT_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_ALT_DIR.parent.parent
BENCHMARKS_DIR = REPO_ROOT / "reports" / "benchmarks"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.conversation.engine import TurnEngine, TurnResult
from backend.app.conversation.session_manager import SessionManager
from backend.app.core.capabilities import CapabilityFlags, HardwareProfile
from backend.app.core.settings import Settings, load_settings
from backend.app.hardware.profiler import run_profiler
from backend.app.models.library import list_local_models
from backend.app.models.llm_profiles import resolve_llm_serve_profile
from backend.app.runtimes.llm.local_runtime import LlamaCppLLM
from backend.app.runtimes.stt.base import STTBase
from backend.app.runtimes.tts.base import TTSBase
from backend.app.services.llm_execution_coordinator import LLMExecutionCoordinator
from backend.app.services.local_llm_sidecar import LocalLLMSidecarService
from backend.app.services.model_library import ModelLibrary
from backend.app.services.search_service import SearchService
from backend.app.services.secret_store import SecretStore

CORE_TESTS = [
    {
        "name": "basic-prompt",
        "prompt": "What is 17 * 24? Reply with just the number.",
        "enable_thinking": False,
        "web_search": False,
        "check": lambda txt, searched: "408" in txt,
    },
    {
        "name": "think-prompt",
        "prompt": (
            "A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. "
            "How much does the ball cost in cents? Reply with the number and a one-sentence explanation."
        ),
        "enable_thinking": True,
        "web_search": False,
        "check": lambda txt, searched: bool(re.search(r"\b5\b|\$0\.05|five\s+cents", txt, re.I)),
    },
    {
        "name": "search-prompt",
        "prompt": "What is the current latest stable Python 3 release version? Cite your source.",
        "enable_thinking": False,
        "web_search": True,
        "check": lambda txt, searched: searched and bool(re.search(r"\b3\.1[2-9]\.\d+\b", txt)),
    },
]

CAPITAL_TESTS = [
    {
        "name": "cap-q1",
        "prompt": "what is the capital of united states?",
        "enable_thinking": False,
        "web_search": False,
        "check": lambda txt, searched: bool(re.search(r"washington", txt, re.I)),
    },
    {
        "name": "cap-q2",
        "prompt": "what other locations were considered as the capital for the united states?",
        "enable_thinking": False,
        "web_search": True,
        "check": lambda txt, searched: bool(
            re.search(r"philadelphia|new york|baltimore|lancaster|annapolis|trenton|princeton|york", txt, re.I)
        ),
    },
    {
        "name": "cap-q3",
        "prompt": "what could the united states look like if philadelphia had been selected instead?",
        "enable_thinking": True,
        "web_search": True,
        "check": lambda txt, searched: bool(re.search(r"philadelphia", txt, re.I)) and len(txt.strip()) >= 80,
    },
]


class _NoOpSTT(STTBase):
    def __init__(self) -> None:
        super().__init__(device="cpu", model_path=None)

    def runtime_name(self) -> str:
        return "bench-noop-stt"

    def is_available(self) -> bool:
        return False

    def warmup(self) -> None:
        return None

    def transcribe(self, audio_bytes: bytes, sample_rate: int = 16000) -> str:
        return ""


class _NoOpTTS(TTSBase):
    def __init__(self) -> None:
        super().__init__(device="cpu", model_path=None)

    def runtime_name(self) -> str:
        return "bench-noop-tts"

    def is_available(self) -> bool:
        return False

    def warmup(self) -> None:
        return None

    def synthesize(self, text: str) -> bytes:
        return b""

    def sample_rate(self) -> int:
        return 16000


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_health(sidecar: LocalLLMSidecarService, base_url: str, timeout_s: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not sidecar.status().running:
            return False
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=2.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def _run_turn(engine: TurnEngine, spec: dict[str, object]) -> dict[str, object]:
    t0 = time.perf_counter()
    res: TurnResult = engine.run_text_turn(
        str(spec["prompt"]),
        enable_thinking=bool(spec["enable_thinking"]),
        web_search=bool(spec["web_search"]),
    )
    elapsed = round(time.perf_counter() - t0, 2)
    reply = (res.response_text or "").strip()
    reasoning_chars = len((res.reasoning or "").strip())
    search_info = res.search if isinstance(res.search, dict) else {}
    sources = search_info.get("sources") if isinstance(search_info.get("sources"), list) else []
    searched = bool(sources) or str(search_info.get("status") or "").lower() == "completed"
    err = res.failure_reason
    passed = (err is None) and bool(spec["check"](reply, searched))
    return {
        "test": str(spec["name"]),
        "cfg_think": bool(spec["enable_thinking"]),
        "cfg_search": bool(spec["web_search"]),
        "passed": passed,
        "elapsed_s": elapsed,
        "think_ch": reasoning_chars,
        "sources": len(sources),
        "searched": searched,
        "ctx": res.context_usage or {},
        "reply": reply,
        "error": err,
    }


def run_model_suite(
    llm: LlamaCppLLM,
    settings: Settings,
    profile: HardwareProfile,
    flags: CapabilityFlags,
    suite: str,
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    search_service = SearchService.configured(settings)
    coordinator = LLMExecutionCoordinator()
    flags_snapshot = asdict(flags)

    def make_engine(tmp_dir: Path) -> TurnEngine:
        return TurnEngine(
            stt=_NoOpSTT(),
            tts=_NoOpTTS(),
            llm=llm,
            session_manager=SessionManager(turns_base_dir=tmp_dir),
            llm_coordinator=coordinator,
            search_service=search_service,
            hardware_profile_id=profile.profile_id,
            capability_flags_snapshot=flags_snapshot,
        )

    if suite in ("all", "core"):
        for spec in CORE_TESTS:
            with tempfile.TemporaryDirectory(prefix="jarvis_bench_core_") as tmp:
                engine = make_engine(Path(tmp))
                results.append(_run_turn(engine, spec))

    if suite in ("all", "capital"):
        with tempfile.TemporaryDirectory(prefix="jarvis_bench_cap_") as tmp:
            engine = make_engine(Path(tmp))
            for spec in CAPITAL_TESTS:
                results.append(_run_turn(engine, spec))

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark cached models through JARVISv7 TurnEngine.")
    parser.add_argument("--model", help="Optional substring filter.")
    parser.add_argument("--skip", help="Optional comma-separated substrings to skip.")
    parser.add_argument("--limit", type=int, default=0, help="Max number of models to benchmark (0 = all).")
    parser.add_argument("--suite", choices=("all", "core", "capital"), default="all", help="Test suite to run.")
    args = parser.parse_args()

    BENCHMARKS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = BENCHMARKS_DIR / f"{stamp}_bench.log"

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
    if args.limit > 0:
        models = models[: args.limit]

    log(f"=== JARVISv7 Model Benchmark ({stamp}) ===")
    log(f"Host: {profile.arch} | GPU: {profile.gpu_name} ({profile.gpu_vram_gb} GB) | Suite: {args.suite}")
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
            if status.running:
                wait_for_health(sidecar, base_url)
            load_s = round(time.perf_counter() - t_start, 2)
            status = sidecar.status()
            if not status.running:
                log(f"  LOAD FAILED ({load_s}s): {status.last_error or status.degraded_reason}")
                continue
            log(
                f"  ready in {load_s}s | ctx={resolution.launch.get('ctx_size')} "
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
                for res in run_model_suite(llm, settings, profile, report.flags, args.suite):
                    rows.append({"model": model.model_id, **res})
                    mark = "PASS" if res["passed"] else "FAIL"
                    preview = str(res["reply"]).replace("\n", " ")[:140]
                    cfg = f"T={'on' if res['cfg_think'] else 'off'},S={'on' if res['cfg_search'] else 'off'}"
                    log(
                        f"  [{res['test']:<13}] {mark} | {res['elapsed_s']:>6}s "
                        f"({cfg} -> think={res['think_ch']}ch, src={res['sources']})"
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
    log(f"{'Model':<48} {'Test':<14} {'Pass':<6} {'Time':>7} {'Think':>7} {'Src':>4}")
    log("-" * 92)
    for r in rows:
        t_s = f"{r['elapsed_s']}s" if r["elapsed_s"] is not None else "-"
        log(
            f"{str(r['model']):<48} {str(r['test']):<14} "
            f"{('PASS' if r['passed'] else 'FAIL'):<6} {t_s:>7} {str(r['think_ch']) + 'c':>7} {r['sources']:>4}"
        )
    log(f"\nLog written to: {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
