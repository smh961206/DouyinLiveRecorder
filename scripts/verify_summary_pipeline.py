"""Run one real, local-only transcript review and summary acceptance check.

This calls the configured text model but never invokes Bilibili, WeChat, or any
other notification channel. Credentials and raw model responses are not printed.
"""

from __future__ import annotations

import argparse
import configparser
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.live_transcription import LiveTranscriber


CONFIG_PATH = ROOT / 'config' / 'config.ini'
SAMPLE = (
    '# 验收样本\n\n'
    '- **00:00:01.000 → 00:00:04.000** 科创50收盘一千点，比前一日上涨二十点。\n'
    '- **00:00:05.000 → 00:00:08.000** 这里只是验证总结流程，不是投资建议。\n'
)


def _settings() -> tuple[str, str, str]:
    parser = configparser.RawConfigParser()
    if not parser.read(CONFIG_PATH, encoding='utf-8-sig'):
        raise FileNotFoundError('缺少 config/config.ini，请先从 config.example.ini 复制')
    api_key = parser.get('DeepSeek', 'api_key', fallback='').strip()
    if not api_key:
        raise ValueError('config/config.ini 的 [DeepSeek] api_key 为空')
    base_url = parser.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com').strip()
    model = parser.get('DeepSeek', 'model', fallback='deepseek-flash').strip()
    return api_key, base_url.rstrip('/'), model


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path)
    parser.add_argument('--research', action='store_true',
                        help='同时调用已启用的外部资料检索来源')
    args = parser.parse_args()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    output = (args.output or ROOT / 'data' / 'system_checks' / f'summary-e2e-{stamp}').resolve()
    output.mkdir(parents=True, exist_ok=False)
    api_key, base_url, model = _settings()
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = '验收样本'
    helper.api_key = api_key
    helper.api_base_url = base_url
    helper.api_model = model
    helper.errors = []
    summary, title, branches = helper._request_summary_and_mindmap(
        '整理这段直播内容，保留真实口播时间和待核信息。',
        '验收样本总结',
        source_text=SAMPLE,
        summary_chars=800,
        _enrich=args.research,
        review_path=output / '直播逐字稿_校对稿.md',
    )
    summary_path = output / '整场直播总结.md'
    summary_path.write_text(f'# {title}\n\n{summary.strip()}\n', encoding='utf-8')
    image_errors: list[str] = []
    LiveTranscriber._write_markdown_image(summary_path, image_errors)
    if image_errors:
        raise RuntimeError(image_errors[-1])
    (output / 'mindmap.json').write_text(
        json.dumps(branches, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'验收完成：{output}')
    print('未调用任何外部推送渠道。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
