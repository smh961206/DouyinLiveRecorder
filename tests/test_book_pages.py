import json
import hashlib
import sys
from pathlib import Path

import pytest

from src.book_pages import book_context, mentioned_front_matter, mentioned_pages
from src.live_transcription import LiveTranscriber, _summary_user_prompt
from scripts.index_book import build_index, main


def _record(n, *, empty=()):
    lines = [] if n in empty else [f'PDF第{n}页原文']
    if n == 18:
        starts = [start for start in list(range(3, 25)) + list(range(30, 101)) + [234]
                  if start not in (33, 49, 93, 95)]
        lines += [line for start in starts for line in (f'测试文章{start}', f'/ {start:03d}')]
    return {'pdf_page': n, 'book_page': str(n - 22) if n >= 23 else 'front',
            'lines': lines}


def test_page_references_and_account_scope(tmp_path):
    index = tmp_path / 'pages'
    index.mkdir()
    (index / 'manifest.json').write_text('{}', encoding='utf-8')
    (index / '0024.md').write_text('第24页：价值投资', encoding='utf-8')
    (index / '0025.md').write_text('第25页：合理估值', encoding='utf-8')
    assert mentioned_pages('书的第二十四页、25页；第24到25页；视频 P24') == [24, 25]
    assert mentioned_pages('问哪一页、翻一页；今天看第一页') == [1]
    excerpt = book_context('censensr', '今天讲书的第24、25页', pages_dir=index)
    assert '价值投资' in excerpt and '合理估值' in excerpt
    assert not book_context('其他主播', '第24页', pages_dir=index)
    assert not book_context('李大霄', '《超越人性》第24页', pages_dir=index)
    prompt = _summary_user_prompt('总结', '第24页', book=excerpt)
    assert '<book_excerpt>' in prompt and '原书第 X—Y 页' in prompt


def test_index_rejects_missing_ocr_pages(tmp_path):
    extracted = tmp_path / 'pages.jsonl'
    extracted.write_text(json.dumps({'pdf_page': 23, 'book_page': '1', 'lines': ['第一章']}) + '\n')
    source = tmp_path / 'source.pdf'
    source.write_bytes(b'fixture')
    with pytest.raises(ValueError, match='识别页码不完整'):
        build_index(extracted, tmp_path / 'index', source)
    assert not (tmp_path / 'index').exists()


def test_index_and_model_request_include_printed_page(tmp_path, monkeypatch):
    source = tmp_path / 'source.pdf'
    source.write_bytes(b'fixture')
    extracted = tmp_path / 'pages.jsonl'
    extracted.write_text(''.join(json.dumps(_record(pdf_page), ensure_ascii=False) + '\n'
                                 for pdf_page in range(1, 258)), encoding='utf-8')
    index = tmp_path / 'pages'
    build_index(extracted, index, source)
    assert (index / 'manifest.json').is_file()
    assert 'PDF 第 46 页' in (index / '0024.md').read_text(encoding='utf-8')
    assert next(article for article in json.loads((index / 'manifest.json').read_text())['articles']
                if article['start'] == 24)['end'] == 29
    assert '推荐语' in (index / 'front/0004.md').read_text(encoding='utf-8')
    assert '自序（第三版）' in (index / 'front/0005.md').read_text(encoding='utf-8')
    assert '导读（第三版）' in (index / 'front/0009.md').read_text(encoding='utf-8')
    assert '序（第二版）' in (index / 'front/0014.md').read_text(encoding='utf-8')
    assert '目录' in (index / 'front/0018.md').read_text(encoding='utf-8')
    assert mentioned_front_matter('自序、导读，以及第二版的序') == ['自序（第三版）', '导读（第三版）', '序（第二版）']
    assert mentioned_front_matter('序') == ['序（第二版）']
    assert mentioned_front_matter('按顺序看自序') == ['自序（第三版）']
    front = book_context('censensr', '书的自序第2页和导读第3页', pages_dir=index)
    assert 'PDF第5页原文' in front and 'PDF第6页原文' in front
    assert 'PDF第8页原文' in front and 'PDF第9页原文' in front
    assert 'PDF第11页原文' in front and 'PDF第13页原文' in front
    assert 'PDF第23页原文' not in front and 'PDF第24页原文' not in front
    whole_section = book_context('李大霄', '推荐语和第二版的序', pages_dir=index)
    assert 'PDF第4页原文' in whole_section and 'PDF第17页原文' in whole_section
    assert not book_context('其他主播', '自序', pages_dir=index)

    captured = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                'summary_md': '按书页整理',
                'mindmap': {'title': '书页', 'branches': [{'name': '观点'}]},
            }, ensure_ascii=False)}}]}

    monkeypatch.setattr('src.live_transcription.collect_research', lambda source: '')
    monkeypatch.setattr('src.live_transcription.book_context',
                        lambda anchor, source: book_context(anchor, source, pages_dir=index))
    monkeypatch.setattr('src.live_transcription.httpx.post',
                        lambda *args, **kwargs: captured.append(kwargs['json']) or Response())
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = '李大霄'
    helper.api_key = 'test'
    helper.api_base_url = 'https://example.invalid'
    helper.api_model = 'test'
    helper._request_summary_and_mindmap('总结', '直播', source_text='看书第24页')
    prompt = captured[0]['messages'][1]['content']
    assert '<book_excerpt>' in prompt and 'PDF第46页原文' in prompt
    assert 'PDF第51页原文' in prompt and 'PDF第52页原文' not in prompt
    assert '测试文章24' in prompt


def test_index_does_not_drop_front_matter(tmp_path):
    source = tmp_path / 'source.pdf'
    source.write_bytes(b'fixture')
    extracted = tmp_path / 'pages.jsonl'
    extracted.write_text(''.join(json.dumps(_record(n), ensure_ascii=False) + '\n'
                                 for n in range(2, 258)), encoding='utf-8')
    with pytest.raises(ValueError, match='识别页码不完整'):
        build_index(extracted, tmp_path / 'pages', source)


def test_empty_ocr_pages_are_reported_and_not_used_as_original_text(tmp_path):
    source = tmp_path / 'source.pdf'
    source.write_bytes(b'fixture')
    extracted = tmp_path / 'ocr.jsonl'
    extracted.write_text(''.join(json.dumps(_record(n, empty=(4, 46)), ensure_ascii=False) + '\n'
                                 for n in range(1, 258)), encoding='utf-8')
    index = tmp_path / 'pages'
    assert build_index(extracted, index, source) == [4, 46]
    manifest = json.loads((index / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['missing_ocr_pdf_pages'] == [4, 46]
    assert manifest['complete'] is False
    assert not (index / 'front/0004.md').exists()
    assert not (index / '0024.md').exists()
    excerpt = book_context('李大霄', '第24页', pages_dir=index)
    assert 'PDF第47页原文' in excerpt and 'PDF第46页原文' not in excerpt
    assert 'PDF第5页原文' in book_context('李大霄', '自序', pages_dir=index)


def test_retry_empty_only_replaces_missing_page_in_persistent_cache(tmp_path, monkeypatch):
    source = tmp_path / 'source.pdf'
    source.write_bytes(b'fixture')
    extracted = tmp_path / 'ocr.jsonl'
    extracted.write_text(''.join(json.dumps(_record(n, empty=(4,)), ensure_ascii=False) + '\n'
                                 for n in range(1, 258)), encoding='utf-8')
    extracted.with_suffix('.meta.json').write_text(json.dumps({
        'pdf_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
    }), encoding='utf-8')
    called = []

    def fake_ocr(command, *, check, env):
        called.append(int(command[-2]))
        assert command[-2:] == ['4', '4']
        Path(command[3]).write_text(json.dumps({
            'pdf_page': 4, 'book_page': 'D', 'lines': ['推荐语原文'],
        }, ensure_ascii=False) + '\n', encoding='utf-8')

    monkeypatch.setattr('scripts.index_book.DEFAULT_OCR', extracted)
    monkeypatch.setattr('scripts.index_book.subprocess.run', fake_ocr)
    monkeypatch.setattr(sys, 'argv', ['index_book.py', '--pdf', str(source),
                                    '--output', str(tmp_path / 'pages'), '--retry-empty'])
    main()
    assert called == [4]
    assert '推荐语原文' in (tmp_path / 'pages/front/0004.md').read_text(encoding='utf-8')
    assert json.loads((tmp_path / 'pages/manifest.json').read_text(encoding='utf-8'))['complete']
