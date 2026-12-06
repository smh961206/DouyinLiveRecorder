"""Optional local MRX speech/music separation for live and recorded-video ASR."""

from __future__ import annotations

import io
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any, Callable

from src.utils import logger

_MODEL_LOCK = threading.Lock()
_SEPARATION_LOCK = threading.Lock()
_MODEL: Any = None
_SEPARATE_SOUNDTRACK: Any = None
_MODEL_NAME: str | None = None
_MODEL_SAMPLE_RATE = 44_100
_CHUNK_SECONDS = 20
_CHUNK_OVERLAP_SECONDS = 2


def _audio_runtime() -> tuple[Any, Any, Any]:
    try:
        import mlx.core as mx
        import numpy as np
    except ImportError as exc:
        raise RuntimeError(
            "MRX 音频分离运行库不可用；请在 Apple Silicon、Python 3.11+ 环境重新同步项目依赖"
        ) from exc
    try:
        import soundfile as sf
    except ImportError as exc:
        raise RuntimeError(
            "缺少 soundfile 音频 I/O 依赖；请运行 uv sync 或 pip install -r requirements.txt 后重启"
        ) from exc
    return mx, np, sf


def _load_model(model_name: str) -> tuple[Any, Any]:
    global _MODEL, _SEPARATE_SOUNDTRACK, _MODEL_NAME
    with _MODEL_LOCK:
        if _MODEL is None:
            try:
                from cocktail_fork_mlx.separate import separate_soundtrack
                from cocktail_fork_mlx.weights import from_pretrained
            except ImportError as exc:
                raise RuntimeError(
                    "主播语音/歌曲分离需要可选依赖 cocktail-fork-mlx；请按 README 安装 audio-separation extra"
                ) from exc
            _MODEL = from_pretrained(model_name)
            _SEPARATE_SOUNDTRACK = separate_soundtrack
            _MODEL_NAME = model_name
        elif _MODEL_NAME != model_name:
            raise RuntimeError("同一进程中不能为不同主播加载多个 MRX 分离模型")
        return _MODEL, _SEPARATE_SOUNDTRACK


class SpeechMusicSeparator:
    """Extract the speech stem from mixed speech, music, and effects."""

    def __init__(self, model_name: str = "mlx-community/Cocktail-Fork-MRX") -> None:
        self.model_name = model_name.strip() or "mlx-community/Cocktail-Fork-MRX"
        self.failed = False
        self._reported_failure = False

    def _mark_failed(self, exc: Exception, stage: str) -> None:
        self.failed = True
        if not self._reported_failure:
            logger.warning("主播语音/歌曲分离{}，当前场次回退原音频：{}: {}",
                           stage, type(exc).__name__, str(exc)[:300])
            self._reported_failure = True

    @staticmethod
    def _infer_speech(audio: Any, model: Any, separate_soundtrack: Any, mx: Any, np: Any) -> Any:
        with _SEPARATION_LOCK:
            stems = separate_soundtrack(mx.array(audio.T), model)
            return np.array(stems["speech"], dtype=np.float32).T

    def _separate_file(
        self,
        source: Path,
        target: Path,
        on_chunk: Callable[[float, Any, float, bool, bool], None] | None = None,
    ) -> Path:
        if self.failed:
            return source
        emitted_chunks = 0
        try:
            mx, np, sf = _audio_runtime()
            model, separate_soundtrack = _load_model(self.model_name)
            with tempfile.TemporaryDirectory(prefix="mrx-speech-music-") as temporary:
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=noprint_wrappers=1:nokey=1", str(source)],
                    capture_output=True, text=True, timeout=30, check=True,
                )
                duration = float(probe.stdout.strip())
                if duration <= 0:
                    raise RuntimeError("MRX 输入音频时长无效")
                overlap_frames = int(_CHUNK_OVERLAP_SECONDS * _MODEL_SAMPLE_RATE)
                step_seconds = _CHUNK_SECONDS - _CHUNK_OVERLAP_SECONDS
                offset = 0.0
                pending_tail = None
                with sf.SoundFile(str(target), mode="w", samplerate=_MODEL_SAMPLE_RATE,
                                  channels=2, subtype="PCM_16") as output:
                    while offset < duration:
                        chunk_duration = min(_CHUNK_SECONDS, duration - offset)
                        decoded = subprocess.run(
                            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", str(offset),
                             "-i", str(source), "-t", str(chunk_duration), "-vn", "-ac", "2",
                             "-ar", str(_MODEL_SAMPLE_RATE), "-c:a", "pcm_f32le", "-f", "wav", "pipe:1"],
                            capture_output=True, timeout=max(60, int(chunk_duration * 4)), check=True,
                        )
                        audio, sample_rate = sf.read(io.BytesIO(decoded.stdout), always_2d=True, dtype="float32")
                        if sample_rate != _MODEL_SAMPLE_RATE or not audio.size:
                            raise RuntimeError("MRX 输入音频采样率或内容无效")
                        try:
                            speech = audio if self.failed else self._infer_speech(
                                audio, model, separate_soundtrack, mx, np)
                        except Exception as exc:
                            self._mark_failed(exc, "暂不可用")
                            speech = audio
                        if not speech.size:
                            raise RuntimeError("MRX 没有生成说话声轨")
                        is_last = offset + chunk_duration >= duration - 0.01
                        # The preceding 20-second window already covers the final
                        # <=2 seconds, so do not transcribe that overlapping tail twice.
                        redundant_tail = offset > 0 and duration - offset <= _CHUNK_OVERLAP_SECONDS
                        if on_chunk and not redundant_tail:
                            on_chunk(offset, speech, chunk_duration, offset == 0, is_last)
                            emitted_chunks += 1
                        if pending_tail is None:
                            if is_last:
                                output.write(speech)
                            else:
                                split_at = max(0, len(speech) - overlap_frames)
                                output.write(speech[:split_at])
                                pending_tail = speech[split_at:]
                        else:
                            blend_frames = min(len(pending_tail), len(speech), overlap_frames)
                            if blend_frames:
                                ramp = np.linspace(0.0, 1.0, blend_frames, dtype=np.float32)[:, None]
                                output.write(pending_tail[-blend_frames:] * (1.0 - ramp)
                                             + speech[:blend_frames] * ramp)
                            remainder = speech[blend_frames:]
                            if is_last:
                                output.write(remainder)
                                pending_tail = None
                            else:
                                split_at = max(0, len(remainder) - overlap_frames)
                                output.write(remainder[:split_at])
                                pending_tail = remainder[split_at:]
                        if is_last:
                            break
                        offset += step_seconds
            if not target.is_file() or target.stat().st_size == 0:
                raise RuntimeError("MRX 没有生成目标语音文件")
            separated_duration = float(sf.info(str(target)).duration)
            if abs(separated_duration - duration) > 0.25:
                raise RuntimeError("分离结果时长与原始音频偏差超过 250 毫秒")
            return target
        except Exception as exc:
            if on_chunk and emitted_chunks:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                raise RuntimeError("MRX 分块处理中断；本轮转写将整体重试") from exc
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            self._mark_failed(exc, "暂不可用")
            return source

    def process_pcm(self, pcm_bytes: bytes, sample_rate: int = 16_000) -> bytes:
        """Separate one live ASR window, returning mono 16-bit PCM at input rate."""
        if self.failed or not pcm_bytes:
            return pcm_bytes
        try:
            mx, np, sf = _audio_runtime()
            model, separate_soundtrack = _load_model(self.model_name)
            mixed_wav = io.BytesIO()
            with wave.open(mixed_wav, "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(sample_rate)
                output.writeframes(pcm_bytes)
            decoded = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", "pipe:0",
                 "-vn", "-ac", "2", "-ar", str(_MODEL_SAMPLE_RATE), "-c:a", "pcm_f32le",
                 "-f", "wav", "pipe:1"],
                input=mixed_wav.getvalue(), capture_output=True,
                timeout=max(60, len(pcm_bytes) // (sample_rate * 2) * 8), check=True,
            )
            audio, actual_rate = sf.read(io.BytesIO(decoded.stdout), always_2d=True, dtype="float32")
            if actual_rate != _MODEL_SAMPLE_RATE or not audio.size:
                raise RuntimeError("实时窗口重采样结果无效")
            speech = self._infer_speech(audio, model, separate_soundtrack, mx, np)
            if not speech.size:
                raise RuntimeError("MRX 没有生成实时说话声轨")
            speech_wav = io.BytesIO()
            sf.write(speech_wav, speech, _MODEL_SAMPLE_RATE, format="WAV", subtype="PCM_16")
            encoded = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", "pipe:0",
                 "-vn", "-ac", "1", "-ar", str(sample_rate), "-acodec", "pcm_s16le", "-f", "s16le", "pipe:1"],
                input=speech_wav.getvalue(), capture_output=True,
                timeout=max(60, len(pcm_bytes) // (sample_rate * 2) * 8), check=True,
            )
            separated_pcm = encoded.stdout
            if not separated_pcm or len(separated_pcm) % 2:
                raise RuntimeError("分离结果为空或 PCM 字节数不完整")
            expected_bytes = len(pcm_bytes)
            sample_delta = abs(expected_bytes - len(separated_pcm)) // 2
            if sample_delta > sample_rate // 4:
                raise RuntimeError("分离结果时长与原始窗口偏差超过 250 毫秒")
            if len(separated_pcm) < expected_bytes:
                separated_pcm += b"\x00" * (expected_bytes - len(separated_pcm))
            elif len(separated_pcm) > expected_bytes:
                separated_pcm = separated_pcm[:expected_bytes]
            return separated_pcm
        except Exception as exc:
            self._mark_failed(exc, "转码失败")
            return pcm_bytes

    def process_file(
        self,
        source: Path,
        *,
        on_chunk: Callable[[float, Any, float, bool, bool], None] | None = None,
    ) -> Path:
        """Create a speech-only sibling WAV for recorded-video/refinement ASR."""
        source = Path(source)
        target = source.with_name(f"{source.stem}_speech.wav")
        return self._separate_file(source, target, on_chunk=on_chunk)
