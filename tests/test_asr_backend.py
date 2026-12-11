"""VAD and decoder-option handling for the MLX ASR adapter."""

from types import SimpleNamespace

import numpy as np
import pytest

from src.asr_backend import MLXWhisperModel, configure_vad_settings


def _model(calls):
    def transcribe(audio, **options):
        calls.append((audio, options))
        return {
            "language": "zh",
            "segments": [{
                "start": 0.25,
                "end": 0.75,
                "text": "正常语音",
                "avg_logprob": -0.2,
                "no_speech_prob": 0.1,
                "compression_ratio": 1.2,
            }],
        }

    model = MLXWhisperModel.__new__(MLXWhisperModel)
    model._mlx_whisper = SimpleNamespace(transcribe=transcribe)
    model.model_repo = "test-model"
    return model


def test_mlx_adapter_runs_real_vad_and_offsets_timestamps(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda *args, **kwargs: [{"start": 16000, "end": 32000}],
    )
    model = _model(calls)

    segments, info = model.transcribe(
        np.zeros(48000, dtype=np.float32),
        language="zh",
        vad_filter=True,
        condition_on_previous_text=False,
        hotwords="李大霄",
    )

    assert len(calls) == 1
    assert calls[0][0].shape == (16000,)
    assert calls[0][1]["condition_on_previous_text"] is False
    assert calls[0][1]["beam_size"] is None
    assert calls[0][1]["initial_prompt"] == "李大霄"
    assert info == {"language": "zh"}
    assert segments[0].start == pytest.approx(1.25)
    assert segments[0].end == pytest.approx(1.75)
    assert segments[0].no_speech_prob == pytest.approx(0.1)


def test_mlx_adapter_skips_model_when_vad_finds_no_speech(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda *args, **kwargs: [],
    )
    model = _model(calls)

    segments, info = model.transcribe(
        np.zeros(16000, dtype=np.float32),
        language="zh",
        vad_filter=True,
    )

    assert calls == []
    assert segments == []
    assert info == {"language": None}


def test_mlx_adapter_fails_instead_of_running_without_vad(monkeypatch):
    calls = []

    def unavailable(*args, **kwargs):
        raise RuntimeError("VAD unavailable")

    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", unavailable)
    model = _model(calls)
    audio = np.zeros(16000, dtype=np.float32)

    with pytest.raises(RuntimeError, match="VAD 推理失败"):
        model.transcribe(audio, language="zh", vad_filter=True)

    assert calls == []


def test_configured_vad_thresholds_reach_silero(monkeypatch):
    captured = {}

    def speech_timestamps(audio, vad_options, sampling_rate):
        captured.update({
            'threshold': vad_options.threshold,
            'min_speech_duration_ms': vad_options.min_speech_duration_ms,
            'max_speech_duration_s': vad_options.max_speech_duration_s,
            'min_silence_duration_ms': vad_options.min_silence_duration_ms,
            'speech_pad_ms': vad_options.speech_pad_ms,
        })
        return [{'start': 0, 'end': 8000}]

    monkeypatch.setattr(
        'faster_whisper.vad.get_speech_timestamps', speech_timestamps,
    )
    configure_vad_settings(
        threshold=0.72,
        min_speech_duration_ms=400,
        max_speech_duration_s=24,
        min_silence_duration_ms=800,
        speech_pad_ms=300,
    )
    try:
        model = _model([])
        model.transcribe(
            np.zeros(8000, dtype=np.float32),
            language='zh',
            vad_filter=True,
        )
    finally:
        configure_vad_settings(
            threshold=0.5,
            min_speech_duration_ms=250,
            max_speech_duration_s=30,
            min_silence_duration_ms=1000,
            speech_pad_ms=200,
        )

    assert captured == {
        'threshold': 0.72,
        'min_speech_duration_ms': 400,
        'max_speech_duration_s': 24.0,
        'min_silence_duration_ms': 800,
        'speech_pad_ms': 300,
    }
