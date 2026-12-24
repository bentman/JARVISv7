from __future__ import annotations

from pathlib import Path

import numpy as np
from backend.app.models.catalog import get_model_entry
from backend.app.runtimes.wake.base import WakeBase

WAKE_CHUNK_SAMPLES = 1280
_SAMPLE_RATE = 16000
# The melspectrogram model needs three earlier 10 ms hops to continue a stream.
_CONTEXT_SAMPLES = 480
_MEL_FRAMES = 76
_MEL_BINS = 32
_MEL_STEP = 8
# The classifier's first scores after a reset are unreliable, so they count as silence.
_WARMUP_CALLS = 5


class _WakeModel:
    """Streaming inference over the three openWakeWord ONNX models: audio, mel frames, embeddings, score."""

    def __init__(self, melspec_path: Path, embedding_path: Path, wakeword_path: Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        self._melspec, self._embedding, self._classifier = (
            ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
            for path in (melspec_path, embedding_path, wakeword_path)
        )
        classifier_input = self._classifier.get_inputs()[0]
        self._classifier_input = classifier_input.name
        self._feature_frames = int(classifier_input.shape[1])
        self.reset()

    def reset(self) -> None:
        # The models expect a full history; low noise stands in for it, as in openWakeWord.
        noise = np.random.randint(-1000, 1000, _SAMPLE_RATE * 4).astype(np.int16)
        mel = self._mel_frames(noise)
        windows = np.stack([mel[i : i + _MEL_FRAMES] for i in range(0, len(mel) - _MEL_FRAMES + 1, _MEL_STEP)])
        self._features = self._embed(windows)[-self._feature_frames :]
        self._mel = np.ones((_MEL_FRAMES, _MEL_BINS))
        self._audio = np.empty(0, dtype=np.int16)
        self._pending = np.empty(0, dtype=np.int16)
        self._calls = 0
        self._score = 0.0

    def predict(self, chunk: np.ndarray) -> float:
        """Score up to one chunk of audio; a shorter one is held until a full chunk has arrived."""
        self._pending = np.concatenate((self._pending, chunk))
        if len(self._pending) >= WAKE_CHUNK_SAMPLES:
            samples, self._pending = np.split(self._pending, [WAKE_CHUNK_SAMPLES])
            self._audio = np.concatenate((self._audio, samples))[-(WAKE_CHUNK_SAMPLES + _CONTEXT_SAMPLES) :]
            self._mel = np.vstack((self._mel, self._mel_frames(self._audio)))[-_MEL_FRAMES:]
            self._features = np.vstack((self._features, self._embed(self._mel[None])))[-self._feature_frames :]
            features = self._features.astype(np.float32)[None]
            score = self._classifier.run(None, {self._classifier_input: features})[0]
            self._score = float(score.reshape(-1)[0]) if self._calls >= _WARMUP_CALLS else 0.0
        self._calls += 1
        return self._score

    def _mel_frames(self, audio: np.ndarray) -> np.ndarray:
        mel = self._melspec.run(None, {"input": audio.astype(np.float32)[None]})[0]
        # Matches the scale the embedding model was trained on.
        return np.asarray(np.squeeze(mel) / 10 + 2)

    def _embed(self, windows: np.ndarray) -> np.ndarray:
        embedding = self._embedding.run(None, {"input_1": windows.astype(np.float32)[..., None]})[0]
        return np.asarray(embedding).reshape(len(windows), -1)


class OpenWakeWordRuntime(WakeBase):
    def __init__(
        self,
        device: str = "cpu",
        model_path: Path | None = None,
        threshold: float | None = None,
        model_name: str | None = None,
    ) -> None:
        entry = get_model_entry("wake", model_name)
        super().__init__(device=device, model_path=model_path or entry.local_path)
        self.model_name = model_name
        self.threshold = float(threshold if threshold is not None else entry.config.get("threshold", 0.5))
        self._model: _WakeModel | None = None
        self.last_score = 0.0

    @property
    def wakeword_path(self) -> Path:
        return self.model_path / "hey_jarvis_v0.1.onnx"

    @property
    def melspec_path(self) -> Path:
        return self.model_path / "melspectrogram.onnx"

    @property
    def embedding_path(self) -> Path:
        return self.model_path / "embedding_model.onnx"

    def is_available(self) -> bool:
        return self.wakeword_path.is_file() and self.melspec_path.is_file() and self.embedding_path.is_file()

    def _load_model(self) -> _WakeModel:
        if self._model is None:
            if not self.is_available():
                raise RuntimeError(f"wake model files are unavailable at {self.model_path}")
            self._model = _WakeModel(self.melspec_path, self.embedding_path, self.wakeword_path)
        return self._model

    def warmup(self) -> None:
        """Pre-load model weights and warm up execution providers."""
        if self.is_available():
            self._load_model()

    def detect(self, audio_chunk: np.ndarray) -> bool:
        audio = np.asarray(audio_chunk, dtype=np.int16).reshape(-1)
        model = self._load_model()
        max_score = 0.0
        for start in range(0, len(audio), WAKE_CHUNK_SAMPLES):
            max_score = max(max_score, model.predict(audio[start : start + WAKE_CHUNK_SAMPLES]))
        self.last_score = max_score
        return max_score >= self.threshold

    def reset(self) -> None:
        if self._model is not None:
            self._model.reset()
