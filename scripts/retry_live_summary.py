"""Retry missing segment and live-session summaries without re-transcription.

Example:
  .venv/bin/python scripts/retry_live_summary.py \
    'downloads/抖音直播/李大霄/李大霄_2026-12-04_09-54-40' \
    --proxy http://127.0.0.1:7890

Existing summaries are left alone unless --force is passed. External research
still uses the proxy configured under [总结检索] in config/config.ini.
"""

from __future__ import annotations

import argparse
import configparser
import datetime
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.live_transcription import (LiveTranscriber, _saved_part_summary_fallback,
                                    _summary_with_video_guide, mark_final_summary_recovered)
from src.transcript_review import review_cache_valid
from src.video_visuals import visual_cue_times, visual_prompt_excerpt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, help='Folder containing 直播逐字稿.md')
    parser.add_argument('--proxy', help='HTTP(S) proxy for the summary model')
    parser.add_argument('--check-only', action='store_true', help='Check the saved transcript and segments only')
    parser.add_argument('--force', action='store_true', help='Replace an existing final summary')
    parser.add_argument('--refresh-segment', type=int, metavar='N',
                        help='Explicitly regenerate saved segment N from its transcript')
    args = parser.parse_args()

    folder = args.folder.resolve()
    transcript_path = folder / '直播逐字稿.md'
    source = transcript_path.read_text(encoding='utf-8').split('\n\n', 2)[-1].strip()
    if not source or source == '（未识别到语音内容）':
        raise ValueError('整场逐字稿没有可总结的正文')
    notes = _saved_part_summary_fallback(folder, '*_逐段逐字稿.md',
                                         '_逐段逐字稿.md', '_逐段总结.md')
    transcripts = sorted(folder.glob('*_逐段逐字稿.md'))
    missing = [item for item in transcripts if not item.with_name(
        item.name.removesuffix('_逐段逐字稿.md') + '_逐段总结.md').is_file()]
    if args.refresh_segment is not None:
        if not 1 <= args.refresh_segment <= len(transcripts):
            parser.error(f'--refresh-segment must be between 1 and {len(transcripts)}')
        chosen = transcripts[args.refresh_segment - 1]
        if chosen not in missing:
            missing.append(chosen)
    print(f'整场逐字稿 {len(source)} 字符；顺序逐段提要 {len(notes)} 字符；'
          f'分段 {len(transcripts)} 段，待补或刷新总结 {len(missing)} 段')
    if args.check_only:
        return
    target = folder / '整场直播总结.md'
    if target.exists() and not args.force and not missing:
        raise FileExistsError(f'{target} 已存在且分段总结齐全；如需重新生成，显式传入 --force')

    config = configparser.RawConfigParser()
    config.read(ROOT / 'config/config.ini', encoding='utf-8-sig')
    key = config.get('DeepSeek', 'api_key', fallback='').strip()
    if not key:
        raise ValueError('DeepSeek API key 未配置')
    if args.proxy:
        os.environ['HTTPS_PROXY'] = args.proxy
        os.environ['HTTP_PROXY'] = args.proxy
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = folder.parent.name
    helper.api_key = key
    helper.api_base_url = config.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com').rstrip('/')
    helper.api_model = config.get('DeepSeek', 'model', fallback='deepseek-flash')
    helper.errors = []
    helper.output_dir = folder
    helper.segment_seconds = 600
    started = re.search(r'_(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)$', folder.name)
    helper.started_at = (datetime.datetime.strptime(started.group(1), '%Y-%m-%d_%H-%M-%S')
                         if started else datetime.datetime.now())
    segment_images = []
    for index, transcript_path in enumerate(transcripts):
        if transcript_path not in missing:
            continue
        stem = transcript_path.name.removesuffix('_逐段逐字稿.md')
        raw = transcript_path.read_text(encoding='utf-8')
        body = raw.split('\n\n', 2)[-1].strip()
        time_range = next((line.removeprefix('- 时间范围：') for line in raw.splitlines()
                           if line.startswith('- 时间范围：')), '时间范围待核对')
        visual = helper._live_segment_visuals(
            index, stem, cue_times=visual_cue_times(body), transcript=body)
        summary, segment_title, branches = helper._request_summary_and_mindmap(
            f'总结第 {index + 1} 段直播（{time_range}），只覆盖这一段，保留关键事实与时间。',
            f'第 {index + 1} 段直播总结', source_text=body, summary_chars=1400,
            visual_text=visual,
            review_path=folder / f'{stem}_逐段逐字稿_校对稿.md',
        )
        segment_summary = folder / f'{stem}_逐段总结.md'
        segment_summary.write_text(
            f'# 第 {index + 1} 段直播总结\n\n- 时间范围：{time_range}\n\n'
            f'{_summary_with_video_guide(summary, body)}\n',
            encoding='utf-8',
        )
        helper._write_markdown_image(segment_summary, helper.errors)
        segment_mindmap = folder / f'{stem}_逐段思维导图.png'
        helper._write_mindmap(segment_mindmap, segment_title, branches)
        segment_images.extend((segment_summary.with_suffix('.png'), segment_mindmap))
        print(f'已补第 {index + 1} 段总结：{segment_summary}')
    if target.exists() and not args.force:
        if helper.errors or any(not image.is_file() for image in segment_images):
            raise RuntimeError('分段总结正文已保存，但部分图片或思维导图生成失败，请检查程序日志')
        print(f'保留已有整场总结：{target}')
        return
    notes = _saved_part_summary_fallback(folder, '*_逐段逐字稿.md',
                                         '_逐段逐字稿.md', '_逐段总结.md')
    visuals = []
    for index, visual_path in enumerate(sorted(folder.glob('*_画面证据.md')), 1):
        visuals.append(f'第 {index} 段\n{visual_path.read_text(encoding="utf-8")}')
    reviewed_sources = []
    for transcript in transcripts:
        body = transcript.read_text(encoding='utf-8').split('\n\n', 2)[-1].strip()
        stem = transcript.name.removesuffix('_逐段逐字稿.md')
        visual_path = folder / f'{stem}_画面证据.md'
        visual = visual_path.read_text(encoding='utf-8') if visual_path.is_file() else ''
        corrected = folder / f'{stem}_逐段逐字稿_校对稿.md'
        if review_cache_valid(body, output=corrected, visual=visual,
                              base_url=helper.api_base_url, model=helper.api_model):
            reviewed_sources.append((body, corrected.read_text(encoding='utf-8'), ''))
    summary, title, branches = helper._request_summary_and_mindmap(
        '总结整场直播，按主题和时间脉络覆盖每个有实质内容的分段。'
        '合并重复观点，保留关键市场、人物、数据和时间；不要只总结开头或结尾。',
        f'{helper.anchor_name} 整场直播总结',
        source_text=source, summary_chars=3000, fallback_source_text=notes,
        review_path=folder / '直播逐字稿_校对稿.md',
        reviewed_parts=reviewed_sources,
        visual_text=visual_prompt_excerpt(visuals),
    )
    target.write_text(
        f'# {helper.anchor_name} 整场直播总结\n\n{_summary_with_video_guide(summary, source)}\n',
        encoding='utf-8')
    helper._write_markdown_image(target, helper.errors)
    mindmap_path = folder / '整场直播思维导图.png'
    helper._write_mindmap(mindmap_path, title, branches)
    print(f'整场总结：{target}')
    if (helper.errors or any(not image.is_file() for image in segment_images)
            or not target.with_suffix('.png').is_file() or not mindmap_path.is_file()):
        raise RuntimeError('总结正文已保存，但图片或思维导图生成失败，请检查程序日志')
    status_path = folder / '转写状态.md'
    if status_path.is_file():
        mark_final_summary_recovered(folder)
        with status_path.open('a', encoding='utf-8') as status:
            status.write(f'\n- {datetime.datetime.now():%Y-%m-%d %H:%M:%S}：在线模型已重新生成整场总结'
                         f'{"及第 " + str(args.refresh_segment) + " 段总结" if args.refresh_segment else ""}；'
                         '历史记录详见转写状态历史.txt；未自动推送。\n')
    print(f'总结图片：{target.with_suffix(".png")}；思维导图：{mindmap_path}')


if __name__ == '__main__':
    main()
