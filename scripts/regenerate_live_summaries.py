"""Regenerate every saved live segment and the full-session summary.

The transcript and visual evidence are reused. Validated segment outputs are
checkpointed across failed runs; replacements are published only after the
complete session has been generated and checked.
Only the project's mdimg and Markmap renderers are used; rendering failures do
not replace the existing images with a different fallback style.
No notification is queued.
"""

from __future__ import annotations

import argparse
import configparser
import datetime
import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.live_transcription import (LiveTranscriber, _saved_part_summary_fallback,
                                    _render_markdown_png, _render_mindmap_png,
                                    _summary_with_video_guide)
from src.transcript_review import review_cache_valid
from src.video_visuals import visual_prompt_excerpt


def _checkpoint_fingerprint(folder: Path, transcripts: list[Path], whole_path: Path,
                            api_base_url: str, api_model: str) -> str:
    """Invalidate saved segments when inputs, prompts, or renderers change."""
    digest = hashlib.sha256()
    files = [whole_path, *transcripts,
             *(path for transcript in transcripts
               if (path := folder / f'{transcript.name.removesuffix("_逐段逐字稿.md")}_画面证据.md').is_file()),
             *(ROOT / path for path in (
                 'scripts/regenerate_live_summaries.py', 'src/live_transcription.py',
                 'src/summary_response.py', 'src/summary_research.py',
                 'src/transcript_review.py',
                 'src/book_pages.py', 'src/video_visuals.py',
                 'src/render_markdown.mjs', 'package.json'))]
    for value in (api_base_url, api_model):
        encoded = value.encode('utf-8')
        digest.update(len(encoded).to_bytes(8, 'big'))
        digest.update(encoded)
    for path in files:
        data = path.read_bytes() if path.is_file() else b''
        digest.update(path.name.encode('utf-8'))
        digest.update(len(data).to_bytes(8, 'big'))
        digest.update(data)
    return digest.hexdigest()


def regenerate(folder: Path, *, api_key: str, api_base_url: str, api_model: str) -> int:
    folder = folder.resolve()
    transcripts = sorted(folder.glob('*_逐段逐字稿.md'))
    whole_path = folder / '直播逐字稿.md'
    if not transcripts or not whole_path.is_file():
        raise FileNotFoundError(f'{folder} 缺少逐段或整场逐字稿')
    source = whole_path.read_text(encoding='utf-8').split('\n\n', 2)[-1].strip()
    if not source or source == '（未识别到语音内容）':
        raise ValueError('整场逐字稿没有可总结的正文')

    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = folder.parent.name
    helper.api_key = api_key
    helper.api_base_url = api_base_url.rstrip('/')
    helper.api_model = api_model
    helper.errors = []
    outputs: list[Path] = []
    fingerprint = _checkpoint_fingerprint(folder, transcripts, whole_path, api_base_url, api_model)
    stage = folder / '.live-summary-regenerate-stage'
    stamp = stage / 'fingerprint'
    if stage.exists() and (not stamp.is_file() or stamp.read_text(encoding='utf-8') != fingerprint):
        shutil.rmtree(stage)
    stage.mkdir(exist_ok=True)
    stamp.write_text(fingerprint, encoding='utf-8')
    try:
        for index, transcript in enumerate(transcripts, 1):
            raw = transcript.read_text(encoding='utf-8')
            body = raw.split('\n\n', 2)[-1].strip()
            if not body or body == '（未识别到语音内容）':
                raise ValueError(f'第 {index} 段逐字稿没有可总结的正文')
            time_range = next((line.removeprefix('- 时间范围：') for line in raw.splitlines()
                               if line.startswith('- 时间范围：')), '时间范围待核对')
            stem = transcript.name.removesuffix('_逐段逐字稿.md')
            visual_path = folder / f'{stem}_画面证据.md'
            visual = visual_path.read_text(encoding='utf-8') if visual_path.is_file() else ''
            title = f'第 {index} 段直播总结'
            markdown = stage / f'{stem}_逐段总结.md'
            mindmap = stage / f'{stem}_逐段思维导图.png'
            part_outputs = (markdown, markdown.with_suffix('.png'), mindmap)
            done = stage / f'{stem}.done'
            if (done.is_file() and done.read_text(encoding='utf-8') == fingerprint
                    and (stage / transcript.name).is_file()
                    and all(path.is_file() and path.stat().st_size for path in part_outputs)):
                outputs.extend(part_outputs)
                outputs.extend(stage.glob(f'{stem}_逐段逐字稿_校对稿*.md'))
                print(f'第 {index}/{len(transcripts)} 段已复用暂存结果', flush=True)
                continue
            done.unlink(missing_ok=True)
            summary, map_title, branches = helper._request_summary_and_mindmap(
                f'总结{title}（{time_range}）。按主题整理本段主要内容、关键观点与数据，'
                '保留重要时间点；只覆盖这一段，不引用其他分段。',
                title, source_text=body, summary_chars=1400,
                visual_text=visual_prompt_excerpt([visual], 3500) if visual else '',
                _json_retries=2, _require_mindmap=True,
                review_path=stage / f'{stem}_逐段逐字稿_校对稿.md',
            )
            markdown.write_text(f'# {title}\n\n- 时间范围：{time_range}\n\n'
                                f'{_summary_with_video_guide(summary, body)}\n', encoding='utf-8')
            _render_markdown_png(markdown, markdown.with_suffix('.png'))
            _render_mindmap_png(mindmap, map_title, branches)
            shutil.copy2(transcript, stage / transcript.name)
            if helper.errors or any(not path.is_file() or not path.stat().st_size
                                    for path in part_outputs):
                raise RuntimeError(f'第 {index} 段生成不完整：{helper.errors}')
            done.write_text(fingerprint, encoding='utf-8')
            outputs.extend(part_outputs)
            outputs.extend(path for path in stage.glob(f'{stem}_逐段逐字稿_校对稿*.md'))
            print(f'第 {index}/{len(transcripts)} 段已暂存', flush=True)

        notes = _saved_part_summary_fallback(stage, '*_逐段逐字稿.md',
                                             '_逐段逐字稿.md', '_逐段总结.md')
        visuals = [f'第 {i} 段\n{path.read_text(encoding="utf-8")}'
                   for i, path in enumerate(sorted(folder.glob('*_画面证据.md')), 1)]
        reviewed_sources = []
        for transcript in transcripts:
            body = transcript.read_text(encoding='utf-8').split('\n\n', 2)[-1].strip()
            stem = transcript.name.removesuffix('_逐段逐字稿.md')
            visual_path = folder / f'{stem}_画面证据.md'
            visual = visual_path.read_text(encoding='utf-8') if visual_path.is_file() else ''
            excerpt = visual_prompt_excerpt([visual], 3500) if visual else ''
            corrected = stage / f'{stem}_逐段逐字稿_校对稿.md'
            if review_cache_valid(body, output=corrected, visual=excerpt,
                                  base_url=api_base_url, model=api_model):
                reviewed_sources.append((body, corrected.read_text(encoding='utf-8'), ''))
        title = f'{helper.anchor_name} 整场直播总结'
        summary, map_title, branches = helper._request_summary_and_mindmap(
            '总结整场直播，按主题与时间脉络覆盖每个有实质内容的分段。'
            '合并重复观点，保留关键市场、人物、数据和时间；不要仅总结开头或最后一段。',
            title, source_text=source, summary_chars=3000,
            fallback_source_text=notes, visual_text=visual_prompt_excerpt(visuals),
            _require_mindmap=True,
            review_path=stage / '直播逐字稿_校对稿.md',
            reviewed_parts=reviewed_sources,
        )
        old_summary = folder / '整场直播总结.md'
        old_header = old_summary.read_text(encoding='utf-8') if old_summary.is_file() else ''
        timing = '\n'.join(re.findall(r'^- (?:开始|结束)时间：[^\n]+', old_header, re.M))
        markdown = stage / '整场直播总结.md'
        markdown.write_text(f'# {title}\n\n{timing}\n\n'
                            f'{_summary_with_video_guide(summary, source)}\n', encoding='utf-8')
        _render_markdown_png(markdown, markdown.with_suffix('.png'))
        mindmap = stage / '整场直播思维导图.png'
        _render_mindmap_png(mindmap, map_title, branches)
        outputs.extend((markdown, markdown.with_suffix('.png'), mindmap))
        outputs.extend(stage.glob('直播逐字稿_校对稿*.md'))
        if helper.errors or any(not path.is_file() or not path.stat().st_size for path in outputs):
            raise RuntimeError(f'整场总结生成不完整：{helper.errors}')
        for path in outputs:
            path.replace(folder / path.name)
    except Exception:
        print(f'暂存结果保留在 {stage}；重跑同一命令可从未完成的分段继续', flush=True)
        raise
    status = folder / '转写状态.md'
    if status.is_file():
        original = status.read_text(encoding='utf-8').splitlines()
        resolved = [line for line in original if line.startswith('- ') and
                    ('段直播总结' in line or '整场直播总结' in line)]
        if resolved:
            with (folder / '转写状态历史.txt').open('a', encoding='utf-8') as history:
                history.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} 总结重新生成后归档：\n')
                history.write('\n'.join(resolved) + '\n')
            retained = [line for line in original if line not in resolved]
            retained.append(f'- {datetime.datetime.now():%Y-%m-%d %H:%M:%S}：'
                            '所有逐段总结和整场总结已重新生成；未自动推送')
            status.write_text('\n'.join(retained).rstrip() + '\n', encoding='utf-8')
    shutil.rmtree(stage)
    return len(transcripts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--proxy', help='HTTP(S) proxy for model requests')
    args = parser.parse_args()
    config = configparser.RawConfigParser()
    config.read(ROOT / 'config/config.ini', encoding='utf-8-sig')
    key = config.get('DeepSeek', 'api_key', fallback='').strip()
    if not key:
        parser.error('DeepSeek API key 未配置')
    if args.proxy:
        os.environ['HTTP_PROXY'] = os.environ['HTTPS_PROXY'] = args.proxy
    count = regenerate(args.folder, api_key=key,
                       api_base_url=config.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com'),
                       api_model=config.get('DeepSeek', 'model', fallback='deepseek-flash'))
    print(f'已更新 {count} 段和整场总结、图片及思维导图：{args.folder}', flush=True)


if __name__ == '__main__':
    main()
