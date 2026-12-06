"""Re-summarize a saved live transcript with full printed-page articles.

Example:
  .venv/bin/python scripts/retry_book_summary.py 'downloads/抖音直播/李大霄/李大霄_2026-12-02_20-56-12'
Use --proxy http://127.0.0.1:7890 only when that proxy is running.
The saved transcript is reused; existing summaries and mind maps are untouched.
"""

from __future__ import annotations

import argparse
import configparser
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import live_transcription
from src.book_pages import book_context, mentioned_pages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--proxy', help='HTTP(S) proxy URL for the model API, if needed')
    parser.add_argument('--check-only', action='store_true', help='Check article mapping without contacting the API')
    parser.add_argument('--with-research', action='store_true',
                        help='Also include enabled external research in the trial summaries')
    args = parser.parse_args()
    folder = args.folder.resolve()
    files = [
        ('首段', folder / '李大霄_2026-12-02_20-56-12_逐段逐字稿.md', 1400),
        ('整场', folder / '直播逐字稿.md', 3000),
    ]
    sources = []
    for label, path, limit in files:
        source = path.read_text(encoding='utf-8')
        excerpt = book_context('李大霄', source)
        if not excerpt:
            raise ValueError(f'{label}没有匹配到原书文章；未发送模型请求')
        print(f'{label}：印刷页码 {mentioned_pages(source)}；原书摘录 {len(excerpt)} 字符')
        for line in excerpt.splitlines():
            if line.startswith('原书文章：'):
                print('  ' + line)
        sources.append((label, source, limit))
    if args.check_only:
        return

    config = configparser.ConfigParser()
    config.read(Path(__file__).resolve().parent.parent / 'config/config.ini', encoding='utf-8-sig')
    key = config.get('DeepSeek', 'api_key', fallback='').strip()
    if not key:
        raise ValueError('DeepSeek API key 未配置')
    if args.proxy:
        os.environ['HTTPS_PROXY'] = args.proxy
        os.environ['HTTP_PROXY'] = args.proxy
    output = folder / ('书页与外部检索试跑' if args.with_research else '书页整篇试跑_2026-12-03')
    output.mkdir(exist_ok=True)
    helper = live_transcription.LiveTranscriber.__new__(live_transcription.LiveTranscriber)
    helper.anchor_name = '李大霄'
    helper.api_key = key
    helper.api_base_url = config.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com').rstrip('/')
    helper.api_model = config.get('DeepSeek', 'model', fallback='deepseek-flash')
    helper.errors = []
    if not args.with_research:
        # By default, isolate the book integration from optional external research.
        live_transcription.collect_research = lambda _: ''
    for label, source, limit in sources:
        summary, title, branches = helper._request_summary_and_mindmap(
            f'总结这场录播的{label}逐字稿；核对提到的原书文章，区分主播原话和书中内容。'
            '为同一组主题生成思维导图。',
            f'李大霄录播{label}试跑', source_text=source, summary_chars=limit,
        )
        if not summary.strip() or not branches:
            raise RuntimeError(f'{label}没有得到有效总结和思维导图')
        target = output / f'真实模型_{label}总结.md'
        target.write_text(f'# 李大霄录播{label}总结\n\n{summary.strip()}\n', encoding='utf-8')
        helper._write_mindmap(output / f'真实模型_{label}思维导图.png', title, branches)
        print(f'{label}完成：{target}')


if __name__ == '__main__':
    main()
