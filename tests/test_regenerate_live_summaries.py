"""Live summary regeneration resumes validated parts without publishing partial results."""

import pytest

from scripts import regenerate_live_summaries as script
from src.live_transcription import LiveTranscriber
from src.summary_response import SummaryGenerationError


def test_regeneration_resumes_after_json_failure_and_invalidates_changed_transcript(
        tmp_path, monkeypatch):
    folder = tmp_path / '奇点财情' / '奇点财情_2026-12-05_20-02-38'
    folder.mkdir(parents=True)
    (folder / '直播逐字稿.md').write_text('# 整场\n\n开始\n\n整场原话', encoding='utf-8')
    transcripts = []
    for index in (1, 2):
        path = folder / f'奇点财情_2026-12-05_20-0{index}-38_逐段逐字稿.md'
        path.write_text(f'# 第{index}段\n\n- 时间范围：00:00:00 至 00:10:00\n\n'
                        f'- **00:00:00 → 00:00:01** 第{index}段原话', encoding='utf-8')
        transcripts.append(path)
    old = folder / f'{transcripts[0].name.removesuffix("_逐段逐字稿.md")}_逐段总结.png'
    old.write_bytes(b'OLD')
    calls = []
    fail_second = [True]

    def summarize(self, task, title, **kwargs):
        calls.append((title, kwargs))
        if title == '第 2 段直播总结' and fail_second[0]:
            raise SummaryGenerationError('第 2 段直播总结：模型 JSON 无效或不完整')
        return f'{title}观点【逐字稿 00:00:00】', title, [{'name': '观点'}]

    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap', summarize)
    monkeypatch.setattr(script, '_render_markdown_png',
                        lambda _md, png: png.write_bytes(b'MDIMG'))
    monkeypatch.setattr(script, '_render_mindmap_png',
                        lambda png, _title, _branches: png.write_bytes(b'MARKMAP'))
    kwargs = dict(api_key='test', api_base_url='https://example.invalid', api_model='test')

    with pytest.raises(SummaryGenerationError, match='模型 JSON 无效或不完整'):
        script.regenerate(folder, **kwargs)
    assert old.read_bytes() == b'OLD'
    stage = folder / '.live-summary-regenerate-stage'
    assert (stage / f'{transcripts[0].name.removesuffix("_逐段逐字稿.md")}.done').is_file()
    assert not (folder / '整场直播总结.png').exists()

    fail_second[0] = False
    assert script.regenerate(folder, **kwargs) == 2
    assert [title for title, _ in calls] == [
        '第 1 段直播总结', '第 2 段直播总结',
        '第 2 段直播总结', '奇点财情 整场直播总结']
    assert old.read_bytes() == b'MDIMG'
    assert (folder / '整场直播思维导图.png').read_bytes() == b'MARKMAP'
    assert not stage.exists()

    fail_second[0] = True
    with pytest.raises(SummaryGenerationError):
        script.regenerate(folder, **kwargs)
    transcripts[0].write_text(transcripts[0].read_text(encoding='utf-8') + '\n修订原话', encoding='utf-8')
    with pytest.raises(SummaryGenerationError):
        script.regenerate(folder, **kwargs)
    assert [title for title, _ in calls[-4:]] == [
        '第 1 段直播总结', '第 2 段直播总结',
        '第 1 段直播总结', '第 2 段直播总结']
