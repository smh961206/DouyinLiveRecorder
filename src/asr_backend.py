"""Select a local Whisper implementation for the current machine."""

from __future__ import annotations

import platform
import threading
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import Any


_MLX_DECODE_LOCK = threading.RLock()
_VAD_DECODE_LOCK = threading.Lock()
_VAD_SAMPLE_RATE = 16_000


@dataclass(frozen=True)
class VadSettings:
    threshold: float = 0.5
    min_speech_duration_ms: int = 250
    max_speech_duration_s: float = 30.0
    min_silence_duration_ms: int = 1_000
    speech_pad_ms: int = 200


_VAD_SETTINGS = VadSettings()


def configure_vad_settings(**values: float | int) -> None:
    global _VAD_SETTINGS
    defaults = _VAD_SETTINGS
    _VAD_SETTINGS = VadSettings(
        threshold=min(0.95, max(0.05, float(values.get("threshold", defaults.threshold)))),
        min_speech_duration_ms=max(
            0, int(values.get("min_speech_duration_ms", defaults.min_speech_duration_ms)),
        ),
        max_speech_duration_s=max(
            5.0, float(values.get("max_speech_duration_s", defaults.max_speech_duration_s)),
        ),
        min_silence_duration_ms=max(
            100, int(values.get("min_silence_duration_ms", defaults.min_silence_duration_ms)),
        ),
        speech_pad_ms=max(0, int(values.get("speech_pad_ms", defaults.speech_pad_ms))),
    )


_MLX_MODELS = {
    "tiny": "mlx-community/whisper-tiny",
    "base": "mlx-community/whisper-base",
    "small": "mlx-community/whisper-small",
    "medium": "mlx-community/whisper-medium",
    "large-v1": "mlx-community/whisper-large-v1",
    "large-v2": "mlx-community/whisper-large-v2",
    "large-v3": "mlx-community/whisper-large-v3",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
}


def _is_apple_silicon() -> bool:
    return platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}


def _supports_mlx() -> bool:
    return _is_apple_silicon() and find_spec("mlx_whisper") is not None


def resolve_asr_models(model_name: str, refine_model_name: str) -> tuple[str, str]:
    """Resolve hardware-aware defaults and keep MLX on one cached model."""
    apple_silicon = _is_apple_silicon()
    live_model = model_name.strip()
    refine_model = refine_model_name.strip()
    if live_model == "auto":
        live_model = "large-v3-turbo" if apple_silicon else "small"
    if refine_model == "auto":
        refine_model = live_model if apple_silicon else "medium"
    return live_model, refine_model


class MLXWhisperModel:
    """Adapt mlx-whisper's dict result to faster-whisper's segment interface."""

    def __init__(self, model_name: str) -> None:
        try:
            import mlx_whisper
        except ImportError as exc:
            raise RuntimeError(
                "Apple Silicon ASR requires mlx-whisper; install the Darwin arm64 dependencies"
            ) from exc
        self._mlx_whisper = mlx_whisper
        self.model_name = model_name
        self.model_repo = _MLX_MODELS.get(model_name, model_name)

    @staticmethod
    def _speech_regions(audio: Any) -> tuple[Any, list[dict[str, int]]]:
        """Decode audio and return real speech regions for the MLX backend."""
        try:
            import numpy as np
            from faster_whisper.audio import decode_audio
            from faster_whisper.vad import VadOptions, get_speech_timestamps
        except ImportError as exc:
            raise RuntimeError("MLX VAD 依赖不可用，拒绝无 VAD 转写") from exc

        if isinstance(audio, (str, Path)):
            try:
                waveform = decode_audio(str(audio), sampling_rate=_VAD_SAMPLE_RATE)
            except Exception as exc:
                raise RuntimeError(f"MLX VAD 音频解码失败：{exc}") from exc
        elif isinstance(audio, np.ndarray):
            waveform = np.asarray(audio, dtype=np.float32)
        else:
            raise TypeError(f"MLX VAD 不支持该音频类型：{type(audio).__name__}")
        if waveform.ndim != 1 or not waveform.size:
            return waveform, []

        settings = _VAD_SETTINGS
        options = VadOptions(
            threshold=settings.threshold,
            min_speech_duration_ms=settings.min_speech_duration_ms,
            max_speech_duration_s=settings.max_speech_duration_s,
            min_silence_duration_ms=settings.min_silence_duration_ms,
            speech_pad_ms=settings.speech_pad_ms,
        )
        try:
            with _VAD_DECODE_LOCK:
                regions = get_speech_timestamps(
                    waveform, vad_options=options, sampling_rate=_VAD_SAMPLE_RATE,
                )
        except Exception as exc:
            raise RuntimeError(f"MLX VAD 推理失败：{exc}") from exc
        return waveform, regions

    def _decode_segments(self, result: dict[str, Any], offset: float = 0.0) -> list[SimpleNamespace]:
        segments = []
        for segment in result.get("segments", []):
            decoded = SimpleNamespace(
                start=offset + float(segment.get("start", 0.0)),
                end=offset + float(segment.get("end", 0.0)),
                text=str(segment.get("text", "")),
            )
            for name in ("avg_logprob", "no_speech_prob", "compression_ratio"):
                value = segment.get(name)
                try:
                    decoded_value = float(value) if value is not None else None
                except (TypeError, ValueError):
                    decoded_value = None
                setattr(decoded, name, decoded_value)
            segments.append(decoded)
        return segments

    def transcribe(self, audio: Any, **options: Any) -> tuple[list[SimpleNamespace], dict[str, Any]]:
        vad_filter = bool(options.pop("vad_filter", False))
        # mlx-whisper's DecodingOptions rejects every non-None beam_size. Set it
        # explicitly so caller defaults cannot enable the unimplemented beam search.
        options["beam_size"] = None
        hotwords = options.pop("hotwords", None)
        if hotwords:
            options["initial_prompt"] = hotwords
        options.pop("compute_type", None)

        if vad_filter:
            waveform, regions = self._speech_regions(audio)
            if not regions:
                return [], {"language": None}
            segments = []
            language = None
            for region in regions:
                start = max(0, int(region["start"]))
                end = min(len(waveform), int(region["end"]))
                if end <= start:
                    continue
                with _MLX_DECODE_LOCK:
                    result = self._mlx_whisper.transcribe(
                        waveform[start:end],
                        path_or_hf_repo=self.model_repo,
                        verbose=None,
                        **options,
                    )
                segments.extend(self._decode_segments(
                    result, start / _VAD_SAMPLE_RATE))
                language = result.get("language") or language
                if language and not options.get("language"):
                    options["language"] = language
            return segments, {"language": language}

        with _MLX_DECODE_LOCK:
            result = self._mlx_whisper.transcribe(
                audio,
                path_or_hf_repo=self.model_repo,
                verbose=None,
                **options,
            )
        return self._decode_segments(result), {"language": result.get("language")}


def load_whisper_model(model_name: str, *, device: str = "auto", compute_type: str = "int8") -> Any:
    """Prefer MLX on Apple Silicon and keep faster-whisper for other platforms."""
    if _supports_mlx():
        return MLXWhisperModel(model_name)

    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device=device, compute_type=compute_type)


def preferred_backend() -> str:
    return "mlx-whisper" if _supports_mlx() else "faster-whisper"
