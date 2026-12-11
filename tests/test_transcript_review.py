import json

import httpx

from src.transcript_review import (_apply, _visual_near_batch, review_cache_valid,
                                   review_transcript)


SOURCE = ('## P1\n- **00:00:01.000 → 00:00:04.000** 科创五十涨了20点。\n'
          '- **00:00:05.000 → 00:00:08.000** 一会再说。\n')


def test_only_exact_timed_lines_and_unchanged_numbers_are_accepted():
    result, accepted = _apply(SOURCE, [
        {'line': 2, 'original': '科创五十涨了20点。', 'corrected': '科创50涨了20点。'},
        {'line': 3, 'original': '一会再说。', 'corrected': '一会儿再说。'},
    ])
    assert len(accepted) == 1
    assert '科创五十涨了20点。' in result
    assert '一会儿再说。' in result
    altered, accepted = _apply(SOURCE, [
        {'line': 2, 'original': '科创五十涨了20点。', 'corrected': '科创五十涨了30点。'},
        {'line': 3, 'original': '一会再说。', 'corrected': '一会儿再说。\n伪造时间戳'},
    ])
    assert altered == SOURCE and not accepted
    for revised in ('科创五十涨了20元。', '科创五十跌了20点。'):
        altered, accepted = _apply(SOURCE, [
            {'line': 2, 'original': '科创五十涨了20点。', 'corrected': revised},
        ])
        assert altered == SOURCE and not accepted


def test_review_writes_separate_copy_and_reuses_fingerprint(tmp_path, monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append(kwargs['json'])
        return httpx.Response(200, json={'choices': [{
            'finish_reason': 'stop',
            'message': {'content': json.dumps({'edits': [
                {'line': 3, 'original': '一会再说。', 'corrected': '一会儿再说。'}
            ]})}}]}, request=httpx.Request('POST', args[0]))

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '逐字稿_校对稿.md'
    corrected = review_transcript(SOURCE, api_key='test', base_url='https://example.invalid',
                                  model='test', output=output)
    assert corrected == output.read_text(encoding='utf-8')
    assert '一会儿再说。' in corrected and '00:00:05.000 → 00:00:08.000' in corrected
    assert '一会再说。 → 一会儿再说。' in (tmp_path / '逐字稿_校对稿_修改记录.md').read_text()
    assert review_transcript(SOURCE, api_key='test', base_url='https://example.invalid',
                             model='test', output=output) == corrected
    assert len(calls) == 1


def test_failed_model_keeps_original_and_can_retry(tmp_path, monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        raise httpx.ConnectError('unavailable')

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '校对稿.md'
    for _ in range(2):
        assert review_transcript(SOURCE, api_key='test', base_url='https://example.invalid',
                                 model='test', output=output) == SOURCE
    assert len(calls) == 2
    assert '部分批次校对失败' in (tmp_path / '校对稿_修改记录.md').read_text()


def test_cache_changes_when_provider_changes(tmp_path, monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append(args[0])
        return httpx.Response(200, json={'choices': [{
            'finish_reason': 'stop', 'message': {'content': '{"edits": []}'}}]},
            request=httpx.Request('POST', args[0]))

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '校对稿.md'
    for base in ('https://one.invalid', 'https://one.invalid', 'https://two.invalid'):
        review_transcript(SOURCE, api_key='test', base_url=base, model='test', output=output)
    assert len(calls) == 2


def test_ambiguous_proper_name_is_logged_for_replay_without_changing_source(tmp_path, monkeypatch):
    def post(*args, **kwargs):
        return httpx.Response(200, json={'choices': [{
            'finish_reason': 'stop', 'message': {'content': json.dumps({
                'edits': [], 'pending': [{
                    'line': 2, 'original': '科创五十', 'candidate': '科创50',
                    'reason': '名称与数字写法无法仅凭文本确定',
                }],
            }, ensure_ascii=False)}}]}, request=httpx.Request('POST', args[0]))

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '校对稿.md'
    assert review_transcript(SOURCE, api_key='test', base_url='https://example.invalid',
                             model='test', output=output) == SOURCE
    ledger = (tmp_path / '校对稿_修改记录.md').read_text()
    assert '待回听专有名词' in ledger
    assert '| 未标明 | P1 00:00:01.000 | 科创五十 | 科创50 |' in ledger


def test_full_video_reuses_only_completed_matching_part_review(tmp_path, monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append(kwargs['json']['messages'][1]['content'])
        edits = ([{'line': 1, 'original': '一会再说。', 'corrected': '一会儿再说。'}]
                 if '一会再说。' in calls[-1] else [])
        return httpx.Response(200, json={'choices': [{
            'finish_reason': 'stop', 'message': {'content': json.dumps({'edits': edits})}}]},
            request=httpx.Request('POST', args[0]))

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    first = '- **00:00:01.000 → 00:00:04.000** 一会再说。\n'
    second = '- **00:00:01.000 → 00:00:04.000** 科创50上涨。\n'
    part_output = tmp_path / 'P001_视频逐字稿_校对稿.md'
    corrected = review_transcript(first, api_key='test', base_url='https://example.invalid',
                                  model='test', output=part_output, default_page='1',
                                  media_names={'1': 'P001.mp4'})
    assert review_cache_valid(first, output=part_output, visual='',
                              base_url='https://example.invalid', model='test',
                              default_page='1', media_names={'1': 'P001.mp4'})
    source = f'## P1\n\n{first}\n## P2\n\n{second}'
    full = review_transcript(source, api_key='test', base_url='https://example.invalid',
                             model='test', output=tmp_path / '视频逐字稿_校对稿.md',
                             media_names={'1': 'P001.mp4', '2': 'P002.mp4'},
                             reviewed_parts=[(first, corrected, '1')])
    assert '一会儿再说' in full and '科创50上涨' in full
    assert len(calls) == 2
    assert '一会再说。' not in calls[1]


def test_visual_proofreading_uses_nearby_frame_and_correct_page():
    lines = [
        '## P1\n',
        '- **00:20:00.000 → 00:20:03.000** 晚些时候。\n',
    ]
    visual = ('P1 片段 1\n[00:00:03] 早段画面\n'
              'P1 片段 2\n[00:20:03] 同期画面\n'
              'P2 片段 1\n[00:20:03] 其他P画面')
    selected = _visual_near_batch(visual, lines, [2], {2: '1'})
    assert '同期画面' in selected
    assert '早段画面' not in selected and '其他P画面' not in selected


def test_retry_resumes_after_completed_batch_and_records_failed_range(tmp_path, monkeypatch):
    first = '一会再说。' + '甲' * 3500
    second = '随后再谈。' + '乙' * 3500
    source = (f'- **00:00:01.000 → 00:00:04.000** {first}\n'
              f'- **00:00:05.000 → 00:00:08.000** {second}\n')
    calls = []

    def post(*args, **kwargs):
        payload = json.loads(kwargs['json']['messages'][1]['content'].split('\n画面摘录')[0]
                             .split('没有项目返回空数组。\n')[1])
        calls.append(payload[0]['line'])
        if payload[0]['line'] == 2 and calls.count(2) == 1:
            raise httpx.ConnectError('unavailable')
        edits = ([{'line': 1, 'original': first, 'corrected': '一会儿再说。' + '甲' * 3500}]
                 if payload[0]['line'] == 1 else [])
        return httpx.Response(200, json={'choices': [{
            'finish_reason': 'stop', 'message': {'content': json.dumps({'edits': edits})}}]},
            request=httpx.Request('POST', args[0]))

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '校对稿.md'
    arguments = dict(api_key='test', base_url='https://example.invalid', model='test', output=output)
    first_run = review_transcript(source, **arguments)
    assert '一会儿再说。' in first_run
    ledger = (tmp_path / '校对稿_修改记录.md').read_text()
    assert '已完成 1/2 批' in ledger
    assert '第 2/2 批' in ledger
    assert '00:00:05.000–00:00:08.000（校对接口网络连接失败）' in ledger
    assert '续跑点：第 2/2 批' in ledger
    assert output.with_suffix('.review-progress.json').is_file()
    assert '一会儿再说。' in review_transcript(source, **arguments)
    assert calls == [1, 2, 2]
    assert not output.with_suffix('.review-progress.json').exists()


def test_review_total_budget_stops_before_next_batch(tmp_path, monkeypatch):
    source = ('- **00:00:01.000 → 00:00:04.000** ' + '甲' * 3500 + '\n'
              '- **00:00:05.000 → 00:00:08.000** ' + '乙' * 3500 + '\n')
    clock = [0.0]
    monkeypatch.setattr('src.transcript_review.time.monotonic', lambda: clock[0])

    def post(*args, **kwargs):
        clock[0] += 181
        return httpx.Response(200, json={'choices': [{
            'finish_reason': 'stop', 'message': {'content': '{"edits": []}'}}]},
            request=httpx.Request('POST', args[0]))

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '校对稿.md'
    review_transcript(source, api_key='test', base_url='https://example.invalid',
                      model='test', output=output)
    ledger = (tmp_path / '校对稿_修改记录.md').read_text()
    assert '总耗时预算已用完' in ledger
    assert '续跑点：第 2/2 批' in ledger


def test_review_http_failure_reports_status_without_response_body(tmp_path, monkeypatch):
    def post(*args, **kwargs):
        request = httpx.Request('POST', args[0])
        return httpx.Response(503, json={'error': 'upstream detail'},
                              request=request)

    monkeypatch.setattr('src.transcript_review.httpx.post', post)
    output = tmp_path / '校对稿.md'
    review_transcript(SOURCE, api_key='test', base_url='https://example.invalid',
                      model='test', output=output)
    ledger = (tmp_path / '校对稿_修改记录.md').read_text()
    assert '校对接口返回 HTTP 503' in ledger
    assert 'upstream detail' not in ledger
