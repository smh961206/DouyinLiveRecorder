"""Browser launch failure still produces a readable summary image."""

from pathlib import Path
from types import SimpleNamespace
import time

from PIL import Image, ImageStat

import src.live_transcription as live_transcription
from src.live_transcription import LiveTranscriber


def test_markdown_image_survives_browser_launch_failure(tmp_path, monkeypatch):
    source = tmp_path / '总结.md'
    source.write_text('# 总结\n\n科创50与市场讨论。\n', encoding='utf-8')

    def unavailable(*_args):
        raise RuntimeError('Chromium failed to launch')

    monkeypatch.setattr('src.live_transcription._render_markdown_png', unavailable)
    errors = []
    LiveTranscriber._write_markdown_image(source, errors)

    image = source.with_suffix('.png')
    with Image.open(image) as rendered:
        assert rendered.size[0] >= 1000
        assert ImageStat.Stat(rendered.convert('L')).var[0] > 10
    assert not errors


def test_markdown_image_reports_both_renderer_failures(tmp_path, monkeypatch):
    source = tmp_path / '总结.md'
    source.write_text('# 总结\n', encoding='utf-8')

    def browser_unavailable(*_args):
        raise RuntimeError('Chromium failed to launch')

    def fallback_unavailable(*_args):
        raise RuntimeError('Pillow font unavailable')

    monkeypatch.setattr('src.live_transcription._render_markdown_png', browser_unavailable)
    monkeypatch.setattr('src.fallback_render.render_markdown_fallback', fallback_unavailable)
    errors = []
    LiveTranscriber._write_markdown_image(source, errors)

    assert len(errors) == 1
    assert 'Chromium failed to launch' in errors[0]
    assert 'Pillow font unavailable' in errors[0]
    assert not source.with_suffix('.png').exists()


def test_browser_launch_failure_uses_fallback_until_cooldown_expires(tmp_path, monkeypatch):
    source = tmp_path / '总结.md'
    source.write_text('# 总结\n\n浏览器不可用时继续生成图片。\n', encoding='utf-8')
    monkeypatch.setattr(live_transcription, '_browser_render_retry_after', 0.0)
    monkeypatch.setattr(live_transcription, '_ensure_mdimg_cli', lambda: None)
    attempts = []

    def failed_launch(*args, **kwargs):
        attempts.append(1)
        return SimpleNamespace(returncode=1, stderr='Error: Failed to launch the browser process', stdout='')

    monkeypatch.setattr(live_transcription.subprocess, 'run', failed_launch)
    errors = []
    LiveTranscriber._write_markdown_image(source, errors)
    LiveTranscriber._write_markdown_image(source, errors)
    assert len(attempts) == 1
    assert source.with_suffix('.png').is_file()
    assert not errors

    monkeypatch.setattr(live_transcription, '_browser_render_retry_after', 0.0)
    LiveTranscriber._write_markdown_image(source, errors)
    assert len(attempts) == 2


def test_markmap_still_runs_during_markdown_browser_cooldown(tmp_path, monkeypatch):
    destination = tmp_path / '思维导图.png'
    monkeypatch.setattr(live_transcription, '_browser_render_retry_after', time.monotonic() + 600)
    monkeypatch.setattr(live_transcription, '_ensure_markmap_cli', lambda: tmp_path / 'markmap-cli.js')
    calls = []
    markdown_inputs = []

    def render(args, **kwargs):
        calls.append(args)
        markdown_inputs.append(Path(args[2]).read_text(encoding='utf-8'))
        destination.write_bytes(b'PNG')
        return SimpleNamespace(returncode=0, stderr='', stdout='')

    monkeypatch.setattr(live_transcription.subprocess, 'run', render)
    live_transcription._render_mindmap_png(
        destination, '直播主题', [{'name': '市场观点', 'children': [{'name': '投资纪律'}]}])
    assert destination.read_bytes() == b'PNG'
    assert len(calls) == 1
    assert 'wrapWidth: 320' in markdown_inputs[0]
