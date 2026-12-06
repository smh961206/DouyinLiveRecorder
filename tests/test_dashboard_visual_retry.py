from src.live_transcription import LiveTranscriber
from ui import server
from ui.catalog import _failure_reason


def test_dashboard_retry_uses_transcript_part_notes_and_visuals(tmp_path, monkeypatch):
    folder = tmp_path / 'session'
    folder.mkdir()
    (folder / '直播逐字稿.md').write_text(
        '# 主播 直播逐字稿\n\n开始时间\n\n- **00:00:01 → 00:00:02** 看这张图', encoding='utf-8')
    (folder / '主播_2026-12-04_10-00-00_逐段逐字稿.md').write_text(
        '# 逐段\n\n正文\n\n逐段原话', encoding='utf-8')
    (folder / '主播_2026-12-04_10-00-00_逐段总结.md').write_text('逐段观点', encoding='utf-8')
    (folder / '主播_2026-12-04_10-00-00_画面证据.md').write_text(
        '# 视频画面证据\n- [00:00:02] 画面：frame.jpg；可见文字：科创50行情图', encoding='utf-8')
    (folder / '转写状态.md').write_text(
        '# 转写状态\n\n- 主播 整场直播总结：模型输出达到长度上限，本次未生成\n', encoding='utf-8')
    config = tmp_path / 'config.ini'
    config.write_text('[DeepSeek]\napi_key = test\nbase_url = https://example.invalid\nmodel = test\n',
                      encoding='utf-8')
    monkeypatch.setattr(server, 'CONFIG', config)
    monkeypatch.setattr(server, 'EVENT_FILE', tmp_path / 'events.jsonl')
    events = []
    monkeypatch.setattr('src.dashboard_state.publish_dashboard_event',
                        lambda *args, **kwargs: events.append(kwargs))
    captured = []

    def summarize(self, task, title, **kwargs):
        captured.append((self.anchor_name, task, kwargs))
        return '完整总结', '主题', [{'name': '行情'}]

    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap', summarize)
    monkeypatch.setattr(LiveTranscriber, '_write_markdown_image',
                        staticmethod(lambda path, errors: path.with_suffix('.png').write_bytes(b'PNG')))
    monkeypatch.setattr(LiveTranscriber, '_write_mindmap',
                        lambda self, path, title, branches: path.write_bytes(b'PNG'))
    server._retry_live_summary({'id': 'test-session', 'folder': str(folder), 'creator': '主播'})
    assert captured[0][0] == '主播'
    assert captured[0][2]['source_text'].endswith('看这张图')
    assert '逐段观点' in captured[0][2]['fallback_source_text']
    assert '科创50行情图' in captured[0][2]['visual_text']
    assert '逐字稿：' not in captured[0][1]
    assert (folder / '整场直播总结.md').is_file()
    assert (folder / '整场直播总结.png').is_file()
    assert (folder / '整场直播思维导图.png').is_file()
    assert _failure_reason(folder / '转写状态.md') == ''
    assert '长度上限' in (folder / '转写状态历史.txt').read_text(encoding='utf-8')
    assert events[-1]['status'] == '完成'


def test_dashboard_retry_does_not_mark_missing_images_complete(tmp_path, monkeypatch):
    folder = tmp_path / 'session'
    folder.mkdir()
    (folder / '直播逐字稿.md').write_text('# 主播 直播逐字稿\n\n说明\n\n内容', encoding='utf-8')
    config = tmp_path / 'config.ini'
    config.write_text('[DeepSeek]\napi_key = test\n', encoding='utf-8')
    monkeypatch.setattr(server, 'CONFIG', config)
    events = []
    monkeypatch.setattr('src.dashboard_state.publish_dashboard_event',
                        lambda *args, **kwargs: events.append(kwargs))
    monkeypatch.setattr(LiveTranscriber, '_request_summary_and_mindmap',
                        lambda *args, **kwargs: ('摘要', '主题', [{'name': '观点'}]))
    monkeypatch.setattr(LiveTranscriber, '_write_markdown_image', staticmethod(lambda *args: None))
    monkeypatch.setattr(LiveTranscriber, '_write_mindmap',
                        lambda self, path, title, branches: path.write_bytes(b'PNG'))
    server._retry_live_summary({'id': 'test-session', 'folder': str(folder), 'creator': '主播'})
    assert events[-1]['status'] == '失败'
    assert not (folder / '整场直播总结.md').exists()
    assert not list(folder.glob('summary-retry-*'))


def test_summary_recovery_keeps_unrelated_transcription_error(tmp_path):
    from src.live_transcription import mark_final_summary_recovered

    status = tmp_path / '转写状态.md'
    status.write_text('# 转写状态\n\n- 整场直播总结：模型输出截断，未生成\n'
                      '- 第 7 段转写失败：录制音频不可读\n', encoding='utf-8')
    mark_final_summary_recovered(tmp_path)
    saved = status.read_text(encoding='utf-8')
    assert '整场直播总结：模型输出截断' not in saved
    assert '第 7 段转写失败' in saved
    assert _failure_reason(status)
