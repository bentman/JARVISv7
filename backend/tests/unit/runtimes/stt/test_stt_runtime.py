from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from backend.app.core.capabilities import HardwareProfile
from backend.app.hardware.preflight import PreflightResult
from backend.app.runtimes.stt.barge_in import BargeInDetector
from backend.app.runtimes.stt.onnx_whisper_runtime import (
    SHARED_WHISPER_FILES,
    STT_SILENCE_PEAK_THRESHOLD,
    STT_SILENCE_RMS_THRESHOLD,
    OnnxWhisperRuntime,
    QnnWhisperRuntime,
)
from backend.app.runtimes.stt.stt_runtime import DegradedSTTRuntime, select_stt_runtime
from backend.tests.conftest import SKIP_UNLESS_QNN

_SPEECH = np.full(16000, 0.1, dtype=np.float32)


def _preflight(*tokens: str) -> PreflightResult:
    return PreflightResult(tokens=list(tokens), dll_discovery_log=[], probe_errors={})


@pytest.mark.parametrize(
    ("tokens", "profile", "device", "providers"),
    [
        ((), HardwareProfile(), "cpu", ["CPUExecutionProvider"]),
        (
            ("ep:CUDAExecutionProvider",),
            HardwareProfile(gpu_vendor="nvidia", cuda_available=True),
            "cuda",
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
        ),
        (
            ("ep:DmlExecutionProvider",),
            HardwareProfile(os_name="windows", gpu_available=True, gpu_vendor="amd"),
            "directml",
            ["DmlExecutionProvider", "CPUExecutionProvider"],
        ),
    ],
)
def test_speech_runs_on_the_best_ready_device(
    tokens: tuple[str, ...], profile: HardwareProfile, device: str, providers: list[str]
) -> None:
    runtime = select_stt_runtime(_preflight("import:onnxruntime", *tokens), profile)

    assert isinstance(runtime, OnnxWhisperRuntime)
    assert (runtime.device, runtime.providers) == (device, providers)


@pytest.mark.parametrize(
    ("present", "used"),
    [
        ({"whisper-qualcomm-qnn", "whisper-base-en-qnn-snapdragon-x-elite"}, ("qnn", "whisper-qualcomm-qnn")),
        ({"whisper-base-en-qnn-snapdragon-x-elite"}, ("qnn", "whisper-base-en-qnn-snapdragon-x-elite")),
        (set(), ("cpu", None)),
    ],
    ids=["hand-built", "downloaded", "neither"],
)
def test_the_npu_is_used_when_one_of_its_models_is_present(
    monkeypatch: pytest.MonkeyPatch, present: set[str], used: tuple[str, str | None]
) -> None:
    monkeypatch.setattr(QnnWhisperRuntime, "is_available", lambda runtime: runtime.model_name in present)
    preflight = _preflight("import:onnxruntime-qnn", "ep:QNNExecutionProvider", "dll:QnnHtp")

    runtime = select_stt_runtime(preflight, HardwareProfile(npu_available=True, npu_vendor="qualcomm"))

    assert isinstance(runtime, (OnnxWhisperRuntime, QnnWhisperRuntime))
    assert (runtime.device, runtime.model_name) == used


def test_speech_that_cannot_run_says_why() -> None:
    runtime = select_stt_runtime(_preflight(), HardwareProfile())

    assert isinstance(runtime, DegradedSTTRuntime)
    assert not runtime.is_available()
    with pytest.raises(RuntimeError, match="onnxruntime"):
        runtime.transcribe(_SPEECH, 16000)


def test_npu_model_files_are_found_by_name_or_by_configured_path(tmp_path: Path) -> None:
    runtime = QnnWhisperRuntime(model_path=tmp_path)
    # Its tokenizer and audio settings come with the CPU model, which setup downloads on every host.
    runtime._shared_path = tmp_path / "shared"
    for name in ("artifact/encoder.onnx", "artifact/decoder.onnx", *(f"shared/{name}" for name in SHARED_WHISPER_FILES)):
        assert not runtime.is_available()
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert runtime.is_available()

    runtime._model_config = {"model_files": {"encoder": "encoder/model.onnx", "decoder": "decoder/model.onnx"}}
    for name in ("encoder/model.onnx", "decoder/model.onnx"):
        assert not runtime.is_available()
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert runtime.is_available()
    assert runtime._configured_model_file("encoder", "encoder.onnx") == tmp_path / "encoder/model.onnx"


class _NpuSession:
    """Stands in for a compiled NPU model, which only Snapdragon hardware can load."""

    def __init__(self, replies: tuple[int, ...] = ()) -> None:
        self.replies = replies
        self.fed: list[tuple[int, int, list[float]]] = []

    def get_providers(self) -> list[str]:
        return ["QNNExecutionProvider"]

    def get_inputs(self) -> list[SimpleNamespace]:
        if not self.replies:
            return [SimpleNamespace(name="input_features")]
        return [
            SimpleNamespace(name="input_ids", shape=[1, 1], type="tensor(int32)"),
            SimpleNamespace(name="attention_mask", shape=[1, 1, 1, 4], type="tensor(float16)"),
            SimpleNamespace(name="position_ids", shape=[1], type="tensor(int32)"),
        ]

    def get_outputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="logits")] if self.replies else []

    def run(self, _names: None, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        if not self.replies:
            return []
        self.fed.append((int(feed["input_ids"][0][0]), int(feed["position_ids"][0]), feed["attention_mask"].flatten().tolist()))
        logits = np.zeros((1, 50258, 1, 1), dtype=np.float32)
        logits[0, self.replies[len(self.fed) - 1], 0, 0] = 1.0
        return [logits]


def _npu_runtime(decoder: _NpuSession, text: str) -> QnnWhisperRuntime:
    runtime = QnnWhisperRuntime(model_path=Path("unused"))
    runtime._encoder_session, runtime._decoder_session = _NpuSession(), decoder
    runtime._feature_extractor = lambda _waveform, **_options: SimpleNamespace(input_features=np.zeros((1, 80, 3000)))
    runtime._tokenizer = SimpleNamespace(decode=lambda ids, **_options: text if ids == [50258, 42, 50257] else "")
    runtime._whisper_config = SimpleNamespace(decoder_start_token_id=50258, eos_token_id=50257, mask_neg=-100.0)
    return runtime


def test_npu_speech_is_decoded_one_token_at_a_time_until_the_end_token() -> None:
    decoder = _NpuSession(replies=(42, 50257))

    assert _npu_runtime(decoder, " Hello Siobhan. ").transcribe(_SPEECH, 16000) == "Hello Siobhan."
    assert decoder.fed == [
        (50258, 0, [-100.0, -100.0, -100.0, 0.0]),
        (42, 1, [-100.0, -100.0, 0.0, 0.0]),
    ]


def test_npu_speech_that_decodes_to_nothing_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="empty transcript for non-silent audio"):
        _npu_runtime(_NpuSession(replies=(50257,)), "").transcribe(_SPEECH, 16000)


def test_silence_is_not_sent_to_the_model() -> None:
    processor = OnnxWhisperRuntime(model_path=Path("unused"))
    processor._model = object()
    npu = QnnWhisperRuntime(model_path=Path("unused"))
    npu._encoder_session = npu._decoder_session = object()

    for level in (0.0, STT_SILENCE_PEAK_THRESHOLD, STT_SILENCE_RMS_THRESHOLD):
        assert processor.transcribe(np.full(16000, level, dtype=np.float32), 16000) == ""
        assert npu.transcribe(np.full(16000, level, dtype=np.float32), 16000) == ""
    assert processor.transcribe(np.array([], dtype=np.float32), 16000) == ""


@pytest.mark.qnn
@pytest.mark.stt
@pytest.mark.skipif(SKIP_UNLESS_QNN, reason="requires QNN execution provider readiness")
def test_qnn_runtime_real_transformers_preprocessor_path(tmp_path):
    runtime = QnnWhisperRuntime(model_path=tmp_path)

    runtime._ensure_preprocessors()

    assert runtime._feature_extractor is not None
    assert runtime._tokenizer is not None
    assert runtime._whisper_config is not None
    assert runtime._whisper_config.return_dict is False
    assert runtime._whisper_config.tie_word_embeddings is False
    assert runtime._whisper_config.mask_neg == -100.0


def test_whisper_loads_once_from_a_complete_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[object] = []

    def load_model(model: str, *, path: Path, providers: list[str]) -> SimpleNamespace:
        calls.append((model, path, providers))
        return SimpleNamespace(recognize=recognize)

    def recognize(waveform: np.ndarray, *, sample_rate: int) -> str:
        calls.append((waveform.dtype, sample_rate))
        return "hello world"

    monkeypatch.setitem(sys.modules, "onnx_asr", SimpleNamespace(load_model=load_model))
    runtime = OnnxWhisperRuntime(device="cpu", model_path=tmp_path)
    for name in (
        "encoder_model.onnx",
        "decoder_model_merged.onnx",
        "config.json",
        "generation_config.json",
        "preprocessor_config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.json",
        "merges.txt",
        "normalizer.json",
        "added_tokens.json",
    ):
        assert not runtime.is_available()
        (tmp_path / name).write_text("x", encoding="utf-8")

    assert [runtime.transcribe(np.full(16000, 0.1), 16000) for _ in range(2)] == ["hello world"] * 2
    heard = (np.dtype("float32"), 16000)
    assert calls == [("onnx-community/whisper-small", tmp_path, ["CPUExecutionProvider"]), heard, heard]


def test_speech_right_after_jarvis_starts_talking_does_not_interrupt() -> None:
    now = 100.0
    detector = BargeInDetector(guard_time_s=0.5, min_speech_s=0.0, time_source=lambda: now)

    detector.reset()
    assert detector.detect(np.ones(160, dtype=np.float32)) is False
    now = 100.6
    assert detector.detect(np.array([], dtype=np.float32)) is False
    assert detector.detect(np.full(160, 0.01, dtype=np.float32)) is False
    assert detector.detect(np.ones(160, dtype=np.float32)) is True


@pytest.mark.parametrize("limits", [{"min_speech_s": 0.02}, {"min_speech_s": 0.0, "min_speech_chunks": 2}])
def test_only_unbroken_speech_interrupts(limits: dict[str, float]) -> None:
    detector = BargeInDetector(sample_rate=1000, time_source=lambda: 1.0, **limits)  # type: ignore[arg-type]
    loud, quiet = np.full(10, 0.1, dtype=np.float32), np.zeros(10, dtype=np.float32)

    assert [detector.detect(chunk) for chunk in (loud, quiet, loud, loud)] == [False, False, False, True]
