"""Both Bilibili dynamic videos and Douyin videos use the reviewed source."""

import json

import pytest

from src.live_transcription import LiveTranscriber


@pytest.mark.parametrize('parts_only, expected', [
    (True, 'P001_视频逐字稿_校对稿.md'),  # B 站动态视频的分 P 总结
    (False, '视频逐字稿_校对稿.md'),   # 抖音动态视频的单 P 完整总结
])
def test_dynamic_video_summary_requests_proofread_copy(tmp_path, monkeypatch, parts_only, expected):
    (tmp_path / 'P001_视频逐字稿.md').write_text(
        '# UP P1 逐字稿\n\n- 视频文件：投稿视频.mp4\n\n'
        '- **00:00:01.000 → 00:00:04.000** 口播数据20点。\n', encoding='utf-8')
    called = []

    def summarize(self, task, title, **kwargs):
        called.append((kwargs['review_path'].name, kwargs.get('review_page', ''),
                       kwargs.get('review_media_names', {})))
        return '## 观点与数据核准\n\n未进行外部核准。', title, [{'name': '主题'}]

    def image(path, errors):
        path.with_suffix('.png').write_bytes(b'image')

    def mindmap(self, path, title, branches):
        path.write_bytes(b'image')

    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap', summarize)
    monkeypatch.setattr(LiveTranscriber, '_write_markdown_image', staticmethod(image))
    monkeypatch.setattr(LiveTranscriber, '_write_mindmap', mindmap)
    monkeypatch.setattr('src.live_transcription.recorded_video_evidence', lambda *a, **k: '')
    assert LiveTranscriber.process_recorded_video_parts(
        video_parts=[{'page': 1, 'title': '视频'}], output_dir=tmp_path,
        anchor_name='UP', model_name='small', language='zh', hotwords=[],
        api_key='test', api_base_url='https://example.invalid', api_model='test',
        transcripts_ready=True, parts_only=parts_only)
    assert called == [(expected, '1' if parts_only else '', {'1': 'P001_投稿视频'})]


def test_summary_model_receives_corrected_text_and_requires_fact_check(tmp_path, monkeypatch):
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = 'UP'
    helper.api_key = 'test'
    helper.api_base_url = 'https://example.invalid'
    helper.api_model = 'test'
    helper.errors = []
    captured = []
    original = '- **00:00:01.000 → 00:00:04.000** 一会再说。\n'
    corrected = original.replace('一会再说', '一会儿再说')

    def review(source, **kwargs):
        assert source == original
        assert kwargs['output'] == tmp_path / '校对稿.md'
        return corrected

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                'summary_md': '## 观点与数据核准\n\n未进行外部核准。',
                'mindmap': {'title': '主题', 'branches': [{'name': '内容'}]},
            }, ensure_ascii=False)}}]}

    monkeypatch.setattr('src.live_transcription.review_transcript', review)
    monkeypatch.setattr('src.live_transcription.collect_research', lambda source: '')
    monkeypatch.setattr('src.live_transcription.book_context', lambda *a: '')
    monkeypatch.setattr('src.live_transcription.httpx.post',
                        lambda *a, **kw: captured.append(kw['json']) or Response())
    summary, _, _ = helper._request_summary_and_mindmap(
        '整理口播', '短内容', source_text=original, review_path=tmp_path / '校对稿.md')
    assert '未进行外部核准' in summary
    assert '一会儿再说' in captured[0]['messages'][1]['content']
    assert '固定七列表格' in captured[0]['messages'][1]['content']


def test_bad_fact_row_becomes_pending_without_discarding_summary(tmp_path, monkeypatch):
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name, helper.api_key = 'UP', 'test'
    helper.api_base_url, helper.api_model, helper.errors = 'https://example.invalid', 'test', []
    source = '- **00:00:01.000 → 00:00:04.000** 科创50收盘1200点。\n'
    evidence = ('检索时间 UTC 2026-12-03T10:00:00+00:00。\n'
                '【资料1】 Tushare | 科创50 (000688.SH) | 交易日 20261202 收盘 1000 点 '
                '| https://tushare.pro/document/2')
    posts = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                'summary_md': ('## 市场回顾\n主播说科创50收盘1200点。【逐字稿 00:00:01】\n'
                               '## 观点与数据核准\n'
                               '| 口播主张 | 对象 | 指标 | 数值与单位 | 数据日期 | 核准结论 | 依据 |\n'
                               '|---|---|---|---|---|---|---|\n'
                               '| 科创50收盘1200点【逐字稿 00:00:01】 | 科创50 | 收盘 | '
                               '1200点 | 2026-12-02 | 资料支持 | 【资料1】 |'),
                'mindmap': {'title': '市场回顾', 'branches': [{'name': '市场回顾',
                                                       'children': [{'name': '科创50已核准收盘1200点'}]}]},
            }, ensure_ascii=False)}}]}

    monkeypatch.setattr('src.live_transcription.review_transcript', lambda source, **kw: source)
    monkeypatch.setattr('src.live_transcription.collect_research', lambda source: evidence)
    monkeypatch.setattr('src.live_transcription.book_context', lambda *args: '')
    monkeypatch.setattr('src.live_transcription.httpx.post',
                        lambda *args, **kw: posts.append(1) or Response())
    summary, _title, branches = helper._request_summary_and_mindmap(
        '整理口播', '短内容', source_text=source, review_path=tmp_path / '校对稿.md')
    assert len(posts) == 1
    assert '| 待核 | 【资料1】 （待核原因：对象、指标、数值、单位或日期不符） |' in summary
    assert '主播说科创50收盘1200点' in summary
    assert all('已核准' not in branch['name'] for branch in branches)
