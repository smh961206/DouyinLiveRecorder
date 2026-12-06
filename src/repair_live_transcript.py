"""Repair an interrupted live transcript using the saved recording files.

Usage: python -m src.repair_live_transcript SESSION_DIRECTORY [--summaries]
"""

from __future__ import annotations

import argparse
import configparser
import datetime
import re
import threading
from pathlib import Path

from src.live_transcription import LiveTranscriber, _contextual_hotwords
from src.speech_music_separation import SpeechMusicSeparator


LINE = re.compile(r'^- \*\*(\d\d):(\d\d):(\d\d)\.(\d{3}) → (\d\d):(\d\d):(\d\d)\.(\d{3})\*\* ')


def repair(folder: Path, segment_seconds: int = 600, summaries: bool = False,
           refresh_summaries_from: int | None = None,
           write_transcripts_from: int | None = None) -> bool:
    if segment_seconds <= 0:
        raise ValueError('分段秒数必须大于 0')
    if any(value is not None and value < 1 for value in
           (refresh_summaries_from, write_transcripts_from)):
        raise ValueError('分段编号必须从 1 开始')
    path = folder / '直播逐字稿.md'
    existing = path.read_text(encoding='utf-8')
    first_line = re.search(r'^- \*\*\d\d:\d\d:', existing, re.MULTILINE)
    header = existing[:first_line.start()] if first_line else existing
    started = re.search(r'开始时间：(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)', header)
    if not started:
        raise ValueError('逐字稿没有开始时间')

    worker = LiveTranscriber.__new__(LiveTranscriber)
    worker.output_dir = folder
    worker.anchor_name = header.splitlines()[0].removeprefix('# ').removesuffix(' 直播逐字稿')
    settings = configparser.ConfigParser()
    settings.read(Path(__file__).resolve().parent.parent / 'config' / 'config.ini', encoding='utf-8-sig')
    separation_model = settings.get(
            '直播转写总结', '语音/歌曲分离模型', fallback='mlx-community/Cocktail-Fork-MRX',
        ).strip() or 'mlx-community/Cocktail-Fork-MRX'
    separation_enabled = settings.get(
        '直播转写总结', '是否启用语音/歌曲分离模型(是/否)', fallback='是',
    ).strip()
    separation_enabled = {'是': True, '否': False}.get(separation_enabled, True)
    worker.speech_separator = SpeechMusicSeparator(separation_model) if separation_enabled else None
    worker.started_at = datetime.datetime.strptime(started.group(1), '%Y-%m-%d %H:%M:%S')
    worker.transcript_path = path
    worker.transcript_header = header
    worker.cache_dir = folder / '.transcription-cache'
    worker.segment_seconds = segment_seconds
    worker.sample_rate = 16_000
    worker.refine_model_name = (re.search(r'分段复核模型：([^\n]+)', header).group(1).strip())
    if worker.refine_model_name == '关闭':
        worker.refine_model_name = ''
    model_match = re.search(r'实时识别模型：[^/]+ / ([^\n]+)', header)
    worker.model_name = model_match.group(1).strip() if model_match else 'auto'
    worker.language = 'zh'
    worker.hotwords = _contextual_hotwords(worker.anchor_name, [])
    # Keep transcription independent of the online summary service. A model
    # timeout must not turn a successful recording backfill into a failed ASR run.
    worker.api_key = ''
    worker.errors = []
    worker.segment_lock = threading.Lock()
    worker.transcript_lock = threading.Lock()
    worker.notification_lock = threading.Lock()
    worker.segment_notification_count = 0
    worker.pending_segment_notification = None
    worker.final_segments = set()
    worker.on_segment_ready = None
    worker.on_session_completed = None
    worker.recording_coverage_ok = True
    worker.segment_lines = {}
    worker.captured_audio_seconds = 0.0
    for line in existing[first_line.start():].splitlines(keepends=True) if first_line else []:
        match = LINE.match(line)
        if not match:
            continue
        h, m, s, ms, eh, em, es, ems = map(int, match.groups())
        start = h * 3600 + m * 60 + s + ms / 1000
        end = eh * 3600 + em * 60 + es + ems / 1000
        worker.segment_lines.setdefault(int(start // segment_seconds), []).append(line)
        worker.captured_audio_seconds = max(worker.captured_audio_seconds, end)

    sources = worker._recorded_audio_sources()
    if not sources:
        raise FileNotFoundError('没有找到可用于补转写的录制文件')
    total = sources[-1][1] + sources[-1][2]
    first = int(max(0, worker.captured_audio_seconds - 2) // segment_seconds)
    print(f'录制 {total:.1f} 秒，逐字稿到 {worker.captured_audio_seconds:.1f} 秒；从第 {first + 1} 段补齐', flush=True)
    if refresh_summaries_from is None and write_transcripts_from is None:
        worker._recover_recorded_audio()
    if not worker.recording_coverage_ok:
        raise RuntimeError('补转写未完成，请查看转写状态.md')
    print('逐字稿已补齐', flush=True)

    last = int((total - 0.001) // segment_seconds)
    if total < (last + 1) * segment_seconds - 1:
        worker.final_segments.add(last)
    if write_transcripts_from is not None:
        for index in range(write_transcripts_from - 1, last + 1):
            lines = worker.segment_lines.get(index, [])
            if lines:
                worker._summarize_segment(index, ''.join(lines))
                print(f'已写入第 {index + 1} 段逐字稿', flush=True)

    if summaries:
        config = configparser.ConfigParser()
        config.read(Path(__file__).resolve().parent.parent / 'config' / 'config.ini', encoding='utf-8-sig')
        worker.api_key = config.get('DeepSeek', 'api_key', fallback='').strip()
        worker.api_base_url = config.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com').rstrip('/')
        worker.api_model = config.get('DeepSeek', 'model', fallback='deepseek-flash')
        worker.ended_at = worker.started_at + datetime.timedelta(seconds=total)
        if worker.api_key:
            failed = False
            errors_before_summary = len(worker.errors)
            summary_first = first if refresh_summaries_from is None else refresh_summaries_from - 1
            for index in range(summary_first, int((total - 0.001) // segment_seconds) + 1):
                lines = worker.segment_lines.get(index, [])
                segment_started = worker.started_at + datetime.timedelta(seconds=index * segment_seconds)
                summary_path = folder / f'{worker.anchor_name}_{segment_started:%Y-%m-%d_%H-%M-%S}_逐段总结.md'
                if lines and (refresh_summaries_from is not None or not summary_path.is_file()):
                    print(f'更新第 {index + 1} 段总结', flush=True)
                    try:
                        worker._summarize_segment(index, ''.join(lines))
                    except Exception as exc:
                        print(f'第 {index + 1} 段总结失败：{exc}', flush=True)
                        failed = True
            final_path = folder / '整场直播总结.md'
            if refresh_summaries_from is not None or not final_path.is_file():
                print('更新整场总结', flush=True)
                try:
                    worker._finish_summary()
                except Exception as exc:
                    worker.errors.append(f'整场总结未刷新：{exc}')
                    print(f'整场总结失败：{exc}', flush=True)
                    failed = True
            else:
                print('保留已有整场总结', flush=True)
            if len(worker.errors) > errors_before_summary:
                failed = True
            if failed:
                worker._save_transcription_errors()
                return False
        else:
            print('未配置总结密钥，逐字稿已补齐；总结尚未更新', flush=True)
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--segment-seconds', type=int, default=600)
    parser.add_argument('--summaries', action='store_true')
    parser.add_argument('--refresh-summaries-from', type=int, metavar='N',
                        help='逐字稿已补齐时，从第 N 段重新生成总结（从 1 开始）')
    parser.add_argument('--write-transcripts-from', type=int, metavar='N',
                        help='逐字稿已补齐时，从第 N 段重新写入分段逐字稿（从 1 开始）')
    arguments = parser.parse_args()
    if not repair(arguments.folder, arguments.segment_seconds, arguments.summaries,
                  arguments.refresh_summaries_from, arguments.write_transcripts_from):
        raise SystemExit(1)
