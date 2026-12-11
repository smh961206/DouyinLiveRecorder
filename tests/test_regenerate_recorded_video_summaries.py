"""Recorded video regeneration preserves the project's native image style."""

import pytest
import json

from scripts import regenerate_recorded_video_summaries as regenerate_script
from src.live_transcription import LiveTranscriber
from src.summary_response import (SummaryGenerationError, SummaryResponseError, _mindmap_from_summary,
                                  decode_summary_response)


def test_regeneration_uses_native_renderers_and_keeps_old_images_on_failure(tmp_path, monkeypatch):
    folder = tmp_path / 'censensr' / 'censensr_2026-12-05_11-45-07'
    folder.mkdir(parents=True)
    (folder / 'P001_视频逐字稿.md').write_text(
        '# 逐字稿\n\n- 时间戳：本 P 内相对时间\n\n- **00:00:00 → 00:00:01** 主播谈市场。\n',
        encoding='utf-8')
    (folder / '视频逐字稿.md').write_text('## P1：市场观点\n', encoding='utf-8')
    old = folder / 'P001_内容总结.png'
    old.write_bytes(b'OLD')
    monkeypatch.setattr(regenerate_script, '_previous_video_summary', lambda *_: '')
    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap',
                        lambda *_args, **_kwargs: ('主播谈市场。', '市场', [{'name': '观点'}]))

    def fallback_used(*_args):
        raise AssertionError('重生成脚本不应调用回退渲染')

    monkeypatch.setattr(LiveTranscriber, '_write_markdown_image', staticmethod(fallback_used))
    monkeypatch.setattr(LiveTranscriber, '_write_mindmap', fallback_used)

    def failed_native(*_args):
        raise RuntimeError('Chromium 无法启动')

    monkeypatch.setattr(regenerate_script, '_render_markdown_png', failed_native)
    with pytest.raises(RuntimeError, match='Chromium 无法启动'):
        regenerate_script.regenerate(folder, api_key='test', api_base_url='https://example.invalid', api_model='test')
    assert old.read_bytes() == b'OLD'

    calls = []

    def markdown_image(_source, destination):
        calls.append('mdimg')
        destination.write_bytes(b'NATIVE-MARKDOWN')

    def mindmap_image(destination, _title, _branches):
        calls.append('markmap')
        destination.write_bytes(b'NATIVE-MINDMAP')

    monkeypatch.setattr(regenerate_script, '_render_markdown_png', markdown_image)
    monkeypatch.setattr(regenerate_script, '_render_mindmap_png', mindmap_image)
    assert regenerate_script.regenerate(
        folder, api_key='test', api_base_url='https://example.invalid', api_model='test') == 2
    assert calls == ['mdimg', 'markmap', 'mdimg', 'markmap']
    assert old.read_bytes() == b'NATIVE-MARKDOWN'
    assert (folder / 'P001_思维导图.png').read_bytes() == b'NATIVE-MINDMAP'


def test_mindmaps_only_reuses_model_and_markmap_without_rewriting_summary(tmp_path, monkeypatch):
    folder = tmp_path / 'censensr' / 'censensr_2026-12-05_11-45-07'
    folder.mkdir(parents=True)
    summary = ('# P1 内容总结\n\n## 一分钟速览\n- 冗余速览\n'
               '## 外围市场\n主播谈市场波动和避险。\n'
               '## 关键数据卡片\n| 指标 | 数值 |\n|---|---|\n| 股市 | 5 |\n'
               '## 风险教育\n主播强调量力而为。\n')
    part = folder / 'P001_内容总结.md'
    merged = folder / '内容总结.md'
    part.write_text(summary, encoding='utf-8')
    merged.write_text(summary, encoding='utf-8')
    (folder / 'P001_思维导图.png').write_bytes(b'OLD')
    captured = []

    def summarize(self, task, title, **kwargs):
        captured.append(kwargs)
        return '概览', '市场与风险', [{'name': '外围市场', 'children': [{'name': '市场避险'}]}]

    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap', summarize)
    monkeypatch.setattr(regenerate_script, '_render_mindmap_png',
                        lambda output, title, branches: output.write_bytes(b'MARKMAP'))
    assert regenerate_script.regenerate_mindmaps(
        folder, api_key='test', api_base_url='https://example.invalid', api_model='test') == 2
    assert all(call['_require_mindmap'] for call in captured)
    assert all('## 外围市场' in call['source_text'] and '| 指标 |' not in call['source_text']
               and '一分钟速览' not in call['source_text'] for call in captured)
    assert part.read_text(encoding='utf-8') == summary
    assert (folder / 'P001_思维导图.png').read_bytes() == b'MARKMAP'
    assert (folder / '思维导图.png').read_bytes() == b'MARKMAP'


def test_strict_mindmap_rejects_scaffolding_and_missing_branches():
    def response(branches):
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
            'summary_md': '主播谈外围市场。',
            'mindmap': {'title': '外围市场', 'branches': branches},
        }, ensure_ascii=False)}}]}

    for branches in ([], [{'name': '关键数据卡片', 'children': []}],
                     [{'name': '观点与数据核准', 'children': []}],
                     [{'name': '| 指标 | 数值 |', 'children': []}]):
        with pytest.raises(SummaryResponseError):
            decode_summary_response(response(branches), '主题图提要', require_mindmap=True)
    _, _, branches = decode_summary_response(
        response([{'name': '外围市场', 'children': [{'name': '跌幅待核对'}]}]),
        '主题图提要', require_mindmap=True)
    assert branches[0]['name'] == '外围市场'


def test_summary_response_accepts_wrapping_text_and_code_fence():
    content = ('下面是结果：\n```json\n' + json.dumps({
        'summary_md': '主播谈外围市场。',
        'mindmap': {'title': '外围市场', 'branches': [{'name': '市场下跌'}]},
    }, ensure_ascii=False) + '\n```')
    payload = {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}

    summary, title, branches = decode_summary_response(payload, '主题提要')

    assert summary == '主播谈外围市场。'
    assert title == '外围市场'
    assert branches[0]['name'] == '市场下跌'


def test_project_mindmap_fallback_uses_topics_instead_of_report_sections():
    summary = ('# 内容总结\n\n## 一分钟速览\n- 外围下跌。\n'
               '## 主要内容\n### 外围市场\n主播谈市场下跌与避险【逐字稿 00:01:00】。\n'
               '### 投资纪律\n强调余钱和量力而为。\n'
               '## 关键数据卡片\n| 指标 | 数值 |\n|---|---|\n| 黄金 | 3644 |\n'
               '## 观点与数据核准\n| 对象 | 结论 |\n|---|---|\n| 黄金 | 待核 |\n')
    branches = _mindmap_from_summary(summary, '内容总结')
    assert [branch['name'] for branch in branches] == ['外围市场', '投资纪律']
    assert branches[0]['children'][0]['name'] == '主播谈市场下跌与避险'
    assert all('|' not in child['name'] and '【逐字稿' not in child['name']
               for branch in branches for child in branch['children'])


def test_map_material_uses_overview_when_saved_summary_has_no_topic_headings():
    summary = ('# 视频内容总结\n## 一分钟速览\n'
               '- 比特币跌破五万美元【逐字稿 P1 00:00:08】。\n'
               '## 关键数据卡片\n| 指标 | 数值 |\n|---|---|\n| 比特币 | 50000 |\n'
               '## 重点片段\n- 主播谈老鼠仓处罚【逐字稿 P1 00:03:53】。\n')
    material = regenerate_script._mindmap_material(summary)
    assert '比特币跌破五万美元' in material and '老鼠仓处罚' in material
    assert '【逐字稿' not in material and '| 指标 |' not in material


def test_strict_project_request_retries_missing_map_instead_of_using_heading_fallback(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            branches = [] if len(calls) == 1 else [{'name': '外围市场', 'children': [{'name': '避险情绪'}]}]
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                'summary_md': '主播谈市场和避险。',
                'mindmap': {'title': '市场波动与避险', 'branches': branches},
            }, ensure_ascii=False)}}]}

    monkeypatch.setattr('src.live_transcription.httpx.post',
                        lambda *args, **kwargs: calls.append(kwargs['json']) or Response())
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = 'censensr'
    helper.api_key = 'test'
    helper.api_base_url = 'https://example.invalid'
    helper.api_model = 'test'
    helper.errors = []
    _, title, branches = helper._request_summary_and_mindmap(
        '提炼市场观点', '导图主题提要', source_text='主播谈市场和避险。',
        _enrich=False, _require_mindmap=True)
    assert len(calls) == 2
    assert title == '市场波动与避险'
    assert branches[0]['name'] == '外围市场'
    assert helper.errors == []


def test_strict_project_request_uses_local_map_after_last_model_attempt(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                'summary_md': '## 外围市场\n主播谈市场下跌和避险。',
                'mindmap': {'title': '市场', 'branches': []},
            }, ensure_ascii=False)}}]}

    monkeypatch.setattr('src.live_transcription.httpx.post',
                        lambda *args, **kwargs: calls.append(kwargs['json']) or Response())
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = 'censensr'
    helper.api_key = 'test'
    helper.api_base_url = 'https://example.invalid'
    helper.api_model = 'test'
    helper.errors = []

    _, title, branches = helper._request_summary_and_mindmap(
        '提炼市场观点', '导图主题提要', source_text='主播谈市场下跌和避险。',
        _enrich=False, _require_mindmap=True)

    assert len(calls) == 2
    assert title == '导图主题提要'
    assert branches[0]['name'] == '外围市场'
    assert helper.errors == []


def test_recorded_regeneration_resumes_parts_after_merged_failure(tmp_path, monkeypatch):
    folder = tmp_path / 'censensr' / 'censensr_2026-12-05_11-45-07'
    folder.mkdir(parents=True)
    for page in (1, 2):
        (folder / f'P{page:03d}_视频逐字稿.md').write_text(
            f'# P{page}\n\n- 时间戳：本 P\n\n'
            f'- **00:00:01.000 → 00:00:02.000** 第{page}段原话', encoding='utf-8')
    (folder / '视频逐字稿.md').write_text('## P1：第一段\n\n## P2：第二段', encoding='utf-8')
    (folder / 'P001_内容总结.png').write_bytes(b'OLD')
    monkeypatch.setattr(regenerate_script, '_previous_video_summary', lambda *_: '')
    calls = []
    fail_merged = [True]

    def summarize(self, task, title, **kwargs):
        calls.append(title)
        if title == 'censensr 视频内容总结' and fail_merged[0]:
            raise SummaryGenerationError('整条视频总结未完成')
        return '观点', '市场主题', [{'name': '风险教育'}]

    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap', summarize)
    monkeypatch.setattr(regenerate_script, '_render_markdown_png',
                        lambda _source, destination: destination.write_bytes(b'MDIMG'))
    monkeypatch.setattr(regenerate_script, '_render_mindmap_png',
                        lambda destination, _title, _branches: destination.write_bytes(b'MARKMAP'))
    kwargs = dict(api_key='test', api_base_url='https://example.invalid', api_model='test')
    with pytest.raises(SummaryGenerationError):
        regenerate_script.regenerate(folder, **kwargs)
    assert (folder / 'P001_内容总结.png').read_bytes() == b'OLD'
    stage = folder / '.recorded-summary-regenerate-stage'
    assert (stage / 'P001.done').is_file() and (stage / 'P002.done').is_file()

    fail_merged[0] = False
    assert regenerate_script.regenerate(folder, **kwargs) == 3
    assert calls == ['censensr P1 内容总结', 'censensr P2 内容总结',
                     'censensr 视频内容总结', 'censensr 视频内容总结']
    assert (folder / 'P001_内容总结.png').read_bytes() == b'MDIMG'
    assert (folder / '思维导图.png').read_bytes() == b'MARKMAP'
    assert not stage.exists()


def test_merged_fallback_notes_keep_per_part_highlights_without_duplicate_tables(tmp_path):
    (tmp_path / 'P001_视频逐字稿.md').write_text('逐字稿', encoding='utf-8')
    (tmp_path / 'P001_内容总结.md').write_text(
        '# P1\n\n## 一分钟速览\n- 主播谈风险【逐字稿 P1 00:00:01】\n\n'
        '## 关键数据卡片\n| 指标 | 数值 |\n|---|---|\n| 股票 | 5 |\n\n'
        '## 重点片段\n- 风险教育【逐字稿 P1 00:00:01】【逐字稿 P1 00:00:03】\n\n'
        '## 字幕专有名词校对记录\n| 视频时间 | 词 |\n', encoding='utf-8')
    notes = regenerate_script._merged_fallback_notes(tmp_path)
    assert '第 1 段（P001）' in notes
    assert '## 重点片段' in notes and '【逐字稿 P1 00:00:03】' in notes
    assert '关键数据卡片' not in notes and '字幕专有名词校对记录' not in notes
