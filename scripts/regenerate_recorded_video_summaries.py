"""Regenerate saved multipart video summaries with the project's configured model.

Usage:
  .venv/bin/python scripts/regenerate_recorded_video_summaries.py \
    downloads/B站动态/censensr/censensr_2026-12-04_18-49-20 \
    downloads/B站动态/censensr/censensr_2026-12-05_11-45-07

To fix only the maps using the saved summaries, add --mindmaps-only.

Transcripts and videos are not retranscribed. Validated parts are checkpointed
across failed runs; outputs change only after the merged summary succeeds.
Images use the project's mdimg and Markmap renderers; a renderer failure leaves
the existing outputs untouched instead of publishing a different fallback style.
This command does not queue any external notification.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.live_transcription import (LiveTranscriber, _previous_video_summary,
                                    _render_markdown_png, _render_mindmap_png,
                                    _saved_part_summary_fallback, _summary_with_video_guide)
from src.transcript_review import review_cache_valid
from src.video_visuals import visual_prompt_excerpt, visual_windows


def _mindmap_material(markdown: str) -> str:
    """Feed thematic summary text, not report scaffolding, to the project model."""
    skip_sections = ('视频时间总结指引', '内容时间索引', '一分钟速览', '关键数据卡片', '观点与数据核准',
                     '观点变化追踪', '重点片段', '疑问与待验证清单',
                     '字幕专有名词校对记录', '外部资料来源', '主要内容')
    sections: list[list[str]] = []
    active: list[str] | None = None
    for line in markdown.splitlines():
        heading = re.match(r'^(#{1,4})\s+(.+)', line)
        if heading:
            name = heading.group(2).strip()
            active = None
            if len(heading.group(1)) >= 2 and not any(term in name for term in skip_sections):
                active = [f'## {name}']
                sections.append(active)
            continue
        if active is None or not line.strip() or line.lstrip().startswith('|'):
            continue
        clean = re.sub(r'【(?:逐字稿|画面|资料)[^】]*】', '', line).strip()
        if clean and sum(map(len, active)) < 900:
            active.append(clean[:500])
    material = '\n'.join('\n'.join(section) for section in sections)
    if not material.strip():
        # Some saved part summaries have the required report columns but no
        # thematic headings. Their overview and verified highlights still
        # describe the actual subjects; keep the tables out of the model input.
        selected = False
        points = []
        for line in markdown.splitlines():
            heading = re.match(r'^#{1,4}\s+(.+)', line)
            if heading:
                selected = any(term in heading.group(1) for term in ('一分钟速览', '重点片段'))
                continue
            if selected and line.lstrip().startswith(('-', '*')):
                clean = re.sub(r'【(?:逐字稿|画面|资料)[^】]*】', '', line).strip()
                points.append(clean[:500])
        material = '\n'.join(points[:12])
    if not material.strip():
        raise ValueError('总结缺少可用于思维导图的内容主题')
    return material


def regenerate_mindmaps(folder: Path, *, api_key: str, api_base_url: str,
                        api_model: str) -> int:
    """Rebuild only maps from saved summaries using the configured model and Markmap."""
    folder = folder.resolve()
    paths = [*sorted(folder.glob('P???_内容总结.md')), folder / '内容总结.md']
    if len(paths) < 2 or any(not path.is_file() for path in paths):
        raise FileNotFoundError(f'{folder} 缺少分 P 或整条视频总结')
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = folder.parent.name
    helper.api_key = api_key
    helper.api_base_url = api_base_url.rstrip('/')
    helper.api_model = api_model
    helper.errors = []
    with tempfile.TemporaryDirectory(prefix='.mindmap-regenerate-', dir=folder) as temporary:
        stage = Path(temporary)
        outputs = []
        for path in paths:
            source = _mindmap_material(path.read_text(encoding='utf-8'))
            _, title, branches = helper._request_summary_and_mindmap(
                '只根据以下已完成的总结提炼思维导图：按实际讨论主题设一级分支，'
                '各主题列少量简短的核心事实或主播观点。不要把栏目、表格、'
                '时间引用或外部资料清单作为节点；summary_md 只写一句主题概览。',
                '主题图提要', source_text=source, summary_chars=450,
                _enrich=False, _json_retries=2, _require_mindmap=True,
            )
            output = stage / path.name.replace('内容总结.md', '思维导图.png')
            _render_mindmap_png(output, title, branches)
            if not output.is_file() or not output.stat().st_size:
                raise RuntimeError(f'{path.name} 思维导图未生成')
            outputs.append(output)
            print(f'{folder.name} {output.name} 已暂存', flush=True)
        for output in outputs:
            output.replace(folder / output.name)
    return len(outputs)


def _checkpoint_fingerprint(folder: Path, parts: list[Path], previous: str,
                            api_base_url: str, api_model: str) -> str:
    digest = hashlib.sha256()
    files = [folder / '视频逐字稿.md', *parts,
             *(path for part in parts
               if (path := folder / part.name.replace('视频逐字稿.md', '画面证据.md')).is_file()),
             *(ROOT / name for name in (
                 'scripts/regenerate_recorded_video_summaries.py',
                 'src/live_transcription.py', 'src/summary_response.py',
                 'src/summary_research.py', 'src/book_pages.py',
                 'src/transcript_review.py',
                 'src/video_visuals.py', 'src/render_markdown.mjs', 'package.json'))]
    for value in (previous, api_base_url, api_model):
        data = value.encode('utf-8')
        digest.update(len(data).to_bytes(8, 'big'))
        digest.update(data)
    for path in files:
        data = path.read_bytes() if path.is_file() else b''
        digest.update(path.name.encode('utf-8'))
        digest.update(len(data).to_bytes(8, 'big'))
        digest.update(data)
    return digest.hexdigest()


def _merged_fallback_notes(stage: Path) -> str:
    """Keep ordered themes and verified highlights; omit duplicated report tables."""
    notes = _saved_part_summary_fallback(
        stage, 'P*_视频逐字稿.md', '_视频逐字稿.md', '_内容总结.md')
    return re.sub(
        r'(?ms)^## (?:关键数据卡片|观点变化追踪|疑问与待验证清单|'
        r'字幕专有名词校对记录)[^\n]*\n.*?(?=^## |^第 \d+ 段（|\Z)',
        '', notes,
    )


def regenerate(folder: Path, *, api_key: str, api_base_url: str, api_model: str) -> int:
    folder = folder.resolve()
    part_paths = sorted(folder.glob('P???_视频逐字稿.md'))
    if not part_paths or not (folder / '视频逐字稿.md').is_file():
        raise FileNotFoundError(f'{folder} 缺少分 P 或合并逐字稿')
    previous = _previous_video_summary(folder)
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.anchor_name = folder.parent.name
    helper.api_key = api_key
    helper.api_base_url = api_base_url.rstrip('/')
    helper.api_model = api_model
    helper.errors = []

    fingerprint = _checkpoint_fingerprint(folder, part_paths, previous, api_base_url, api_model)
    stage = folder / '.recorded-summary-regenerate-stage'
    stamp = stage / 'fingerprint'
    if stage.exists() and (not stamp.is_file() or stamp.read_text(encoding='utf-8') != fingerprint):
        shutil.rmtree(stage)
    stage.mkdir(exist_ok=True)
    stamp.write_text(fingerprint, encoding='utf-8')
    try:
        transcript_sections: list[str] = []
        visual_sections: list[str] = []
        outputs: list[Path] = []
        for transcript in part_paths:
            page = int(transcript.name[1:4])
            prefix = f'P{page:03d}_'
            body_parts = transcript.read_text(encoding='utf-8').split('\n\n', 2)
            if len(body_parts) != 3 or not body_parts[2].strip():
                raise ValueError(f'{transcript} 没有可总结的正文')
            body = body_parts[2].strip() + '\n'
            merged_match = re.search(rf'^## P{page}(?:：([^\n]+))?',
                                     (folder / '视频逐字稿.md').read_text(encoding='utf-8'), re.M)
            part_title = merged_match.group(1) if merged_match and merged_match.group(1) else ''
            video_name = f'{prefix}投稿视频.mp4'
            heading = f'## P{page}' + (f'：{part_title}' if part_title else '')
            transcript_sections.append(f'{heading}\n\n- 视频文件：{video_name}\n\n{body}')
            shutil.copy2(transcript, stage / transcript.name)

            visual_path = folder / f'{prefix}画面证据.md'
            visual = visual_path.read_text(encoding='utf-8') if visual_path.is_file() else ''
            if visual:
                visual_sections.extend(visual_windows(visual, f'P{page}'))
            excerpt = visual_prompt_excerpt(visual_windows(visual, f'P{page}'), 3500)
            title = f'{helper.anchor_name} P{page} 内容总结'
            markdown = stage / f'{prefix}内容总结.md'
            mindmap = stage / f'{prefix}思维导图.png'
            part_outputs = (markdown, markdown.with_suffix('.png'), mindmap)
            done = stage / f'P{page:03d}.done'
            if (done.is_file() and done.read_text(encoding='utf-8') == fingerprint
                    and all(path.is_file() and path.stat().st_size for path in part_outputs)):
                outputs.extend(part_outputs)
                outputs.extend(stage.glob(f'{prefix}视频逐字稿_校对稿*.md'))
                print(f'{folder.name} P{page} 已复用暂存结果', flush=True)
                continue
            done.unlink(missing_ok=True)
            summary, map_title, branches = helper._request_summary_and_mindmap(
                f'仅总结视频 P{page} 的逐字稿，按主题整理主要内容、观点、人物和数据。'
                '只覆盖本 P，不引用其他 P 的信息。',
                title, source_text=body, summary_chars=1900,
                visual_text=excerpt, previous_video_text=previous,
                _require_mindmap=True,
                review_path=stage / f'{prefix}视频逐字稿_校对稿.md',
                review_page=str(page), review_media_names={str(page): video_name},
            )
            markdown.write_text(f'# {title}\n\n'
                                f'{_summary_with_video_guide(summary, body, source_page=str(page))}\n',
                                encoding='utf-8')
            _render_markdown_png(markdown, markdown.with_suffix('.png'))
            _render_mindmap_png(mindmap, map_title, branches)
            if any(not item.is_file() or not item.stat().st_size for item in part_outputs):
                raise RuntimeError(f'{folder.name} P{page} 生成不完整')
            done.write_text(fingerprint, encoding='utf-8')
            outputs.extend(part_outputs)
            outputs.extend(stage.glob(f'{prefix}视频逐字稿_校对稿*.md'))
            print(f'{folder.name} P{page} 已生成', flush=True)

        source = '\n\n'.join(transcript_sections)
        reviewed_sources = []
        video_names = {}
        for transcript in part_paths:
            page = int(transcript.name[1:4])
            prefix = f'P{page:03d}_'
            video_name = f'{prefix}投稿视频.mp4'
            video_names[str(page)] = video_name
            body = transcript.read_text(encoding='utf-8').split('\n\n', 2)[-1].strip() + '\n'
            visual_path = folder / f'{prefix}画面证据.md'
            visual = visual_path.read_text(encoding='utf-8') if visual_path.is_file() else ''
            excerpt = visual_prompt_excerpt(visual_windows(visual, f'P{page}'), 3500)
            corrected = stage / f'{prefix}视频逐字稿_校对稿.md'
            if review_cache_valid(body, output=corrected, visual=excerpt,
                                  base_url=api_base_url, model=api_model,
                                  default_page=str(page), media_names={str(page): video_name}):
                reviewed_sources.append((body, corrected.read_text(encoding='utf-8'), str(page)))
        title = f'{helper.anchor_name} 视频内容总结'
        summary, map_title, branches = helper._request_summary_and_mindmap(
            '根据按 P 顺序合并的视频逐字稿总结整条投稿。覆盖每个有实质内容的 P，'
            '合并重复观点，保留关键人物、市场、数据和时间；注明属于哪一 P。',
            title, source_text=source, summary_chars=3200,
            fallback_source_text=_merged_fallback_notes(stage),
            visual_text=visual_prompt_excerpt(visual_sections), previous_video_text=previous,
            _require_mindmap=True,
            review_path=stage / '视频逐字稿_校对稿.md',
            review_media_names=video_names, reviewed_parts=reviewed_sources,
        )
        markdown = stage / '内容总结.md'
        markdown.write_text(f'# {title}\n\n{_summary_with_video_guide(summary, source)}\n',
                            encoding='utf-8')
        _render_markdown_png(markdown, markdown.with_suffix('.png'))
        mindmap = stage / '思维导图.png'
        _render_mindmap_png(mindmap, map_title, branches)
        outputs.extend((markdown, markdown.with_suffix('.png'), mindmap))
        outputs.extend(stage.glob('视频逐字稿_校对稿*.md'))
        if helper.errors or any(not item.is_file() or item.stat().st_size == 0 for item in outputs):
            raise RuntimeError(f'{folder.name} 生成不完整：{helper.errors}')
        for item in outputs:
            item.replace(folder / item.name)
    except Exception:
        print(f'暂存结果保留在 {stage}；重跑同一命令可复用已完成分 P', flush=True)
        raise
    shutil.rmtree(stage)
    return len(part_paths) + 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders', nargs='+', type=Path)
    parser.add_argument('--check-only', action='store_true', help='Only check required transcripts')
    parser.add_argument('--mindmaps-only', action='store_true', help='Rebuild only maps from saved summaries')
    args = parser.parse_args()
    config = configparser.RawConfigParser()
    config.read(ROOT / 'config/config.ini', encoding='utf-8-sig')
    key = config.get('DeepSeek', 'api_key', fallback='').strip()
    if not args.check_only and not key:
        parser.error('DeepSeek API_Key 未配置')
    for folder in args.folders:
        parts = sorted(folder.glob('P???_视频逐字稿.md'))
        if not parts or not (folder / '视频逐字稿.md').is_file():
            raise FileNotFoundError(f'{folder} 缺少逐字稿')
        if args.check_only:
            print(f'{folder}: {len(parts)} 个 P，待生成 {len(parts) + 1} 组')
            continue
        kwargs = dict(api_key=key,
                      api_base_url=config.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com'),
                      api_model=config.get('DeepSeek', 'model', fallback='deepseek-flash'))
        if args.mindmaps_only:
            count = regenerate_mindmaps(folder, **kwargs)
            print(f'{folder}: 已更新 {count} 张思维导图', flush=True)
        else:
            count = regenerate(folder, **kwargs)
            print(f'{folder}: 已更新 {count} 组总结、总结图片和思维导图', flush=True)


if __name__ == '__main__':
    main()
