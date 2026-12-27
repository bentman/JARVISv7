from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
from backend.app.models.catalog import get_model_path
from backend.app.runtimes.tts.base import TTSBase

KOKORO_SAMPLE_RATE = 24000


def _provider_for_device(device: str) -> str | None:
    if device == "cpu":
        return None
    if device == "directml":
        return "DmlExecutionProvider"
    if device == "qnn":
        return "QNNExecutionProvider"
    raise ValueError(f"unsupported TTS device '{device}'")


def _lang_for_voice(voice: str) -> str:
    return "en-gb" if voice.startswith("b") else "en-us"


class KokoroOnnxRuntime(TTSBase):
    def __init__(
        self,
        device: str = "cpu",
        model_path: Path | None = None,
        model_name: str | None = None,
        voice: str = "bf_isabella",
    ) -> None:
        super().__init__(device=device, model_path=model_path or get_model_path("tts", model_name))
        self.model_name = model_name
        self.voice = voice
        self._model: Any | None = None
        self._sample_rate = KOKORO_SAMPLE_RATE

    @property
    def supports_streaming(self) -> bool:
        return True

    @property
    def onnx_path(self) -> Path:
        return self.model_path / "kokoro-v1.0.onnx"

    @property
    def voices_path(self) -> Path:
        return self.model_path / "voices-v1.0.bin"

    def is_available(self) -> bool:
        return self.onnx_path.is_file() and self.voices_path.is_file()

    def _load_model(self) -> Any:
        if self._model is None:
            if not self.is_available():
                raise RuntimeError(f"TTS model files are unavailable at {self.model_path}")
            import onnxruntime as rt
            from kokoro_onnx import Kokoro

            provider_name = _provider_for_device(self.device)
            if provider_name == "QNNExecutionProvider":
                from backend.app.hardware.qnn_provider import create_qnn_session

                session, _ = create_qnn_session(self.onnx_path, disable_cpu_fallback=False)
                self._model = Kokoro.from_session(session, str(self.voices_path))
            elif provider_name is not None:
                providers = [provider_name]
                if provider_name != "CPUExecutionProvider":
                    providers.append("CPUExecutionProvider")
                session = rt.InferenceSession(str(self.onnx_path), providers=providers)
                self._model = Kokoro.from_session(session, str(self.voices_path))
            else:
                self._model = Kokoro(str(self.onnx_path), str(self.voices_path))
        return self._model

    def warmup(self) -> None:
        """Pre-load model weights and warm up execution providers."""
        if self.is_available():
            self._load_model()

    def synthesize(self, text: str) -> np.ndarray:
        if not text.strip():
            return np.array([], dtype=np.float32)
        audio, sample_rate = self._load_model().create(
            text, voice=self.voice, lang=_lang_for_voice(self.voice)
        )
        self._sample_rate = int(sample_rate)
        return np.asarray(audio, dtype=np.float32)

    def sample_rate(self) -> int:
        return self._sample_rate

    def synthesize_stream(self, text: str) -> Iterator[tuple[np.ndarray, int]]:
        if not text.strip():
            return
        model = self._load_model()
        voice = self.voice
        if isinstance(voice, str):
            voice = model.get_voice_style(voice)

        phonemes = model.tokenizer.phonemize(text, _lang_for_voice(self.voice))
        batched_phonemes = model._split_phonemes(phonemes)
        from kokoro_onnx.trim import trim as trim_audio

        for phonemes in batched_phonemes:
            audio_part, sample_rate = model._create_audio(phonemes, voice, 1.0)
            audio_part, _ = trim_audio(audio_part)
            yield np.asarray(audio_part, dtype=np.float32), int(sample_rate)
