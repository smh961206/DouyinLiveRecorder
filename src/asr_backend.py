"""Select a local Whisper implementation for the current machine."""

from __future__ import annotations

import platform
import threading
from importlib.util import find_spec
from types import SimpleNamespace
from typing import Any


_MLX_DECODE_LOCK = threading.RLock()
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

    def transcribe(self, audio: Any, **options: Any) -> tuple[list[SimpleNamespace], dict[str, Any]]:
        options.pop("vad_filter", None)  # mlx-whisper uses Whisper's no-speech detection.
        # mlx-whisper's DecodingOptions rejects every non-None beam_size. Set it
        # explicitly so caller defaults cannot enable the unimplemented beam search.
        options["beam_size"] = None
        hotwords = options.pop("hotwords", None)
        if hotwords:
            options["initial_prompt"] = hotwords
        options.pop("compute_type", None)

        with _MLX_DECODE_LOCK:
            result = self._mlx_whisper.transcribe(
                audio,
                path_or_hf_repo=self.model_repo,
                verbose=None,
                **options,
            )
        segments = [
            SimpleNamespace(
                start=float(segment.get("start", 0.0)),
                end=float(segment.get("end", 0.0)),
                text=str(segment.get("text", "")),
            )
            for segment in result.get("segments", [])
        ]
        return segments, {"language": result.get("language")}


def load_whisper_model(model_name: str, *, device: str = "auto", compute_type: str = "int8") -> Any:
    """Prefer MLX on Apple Silicon and keep faster-whisper for other platforms."""
    if _supports_mlx():
        return MLXWhisperModel(model_name)

    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device=device, compute_type=compute_type)


def preferred_backend() -> str:
    return "mlx-whisper" if _supports_mlx() else "faster-whisper"
