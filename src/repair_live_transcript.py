"""Repair or rebuild a live transcript using the saved recording files.

Usage: python -m src.repair_live_transcript SESSION_DIRECTORY [--summaries]
       python -m src.repair_live_transcript SESSION_DIRECTORY --force-retranscribe --summaries
"""

from __future__ import annotations

import argparse
import configparser
import datetime
import re
import threading
from pathlib import Path

from src.asr_backend import configure_vad_settings, resolve_asr_models
from src.live_transcription import LiveTranscriber, _contextual_hotwords
from src.speech_music_separation import SpeechMusicSeparator


LINE = re.compile(r'^- \*\*(\d\d):(\d\d):(\d\d)\.(\d{3}) → (\d\d):(\d\d):(\d\d)\.(\d{3})\*\* ')


def repair(folder: Path, segment_seconds: int = 600, summaries: bool = False,
           refresh_summaries_from: int | None = None,
           write_transcripts_from: int | None = None,
           retranscribe_from: int | None = None) -> bool:
    if segment_seconds <= 0:
        raise ValueError('分段秒数必须大于 0')
    if any(value is not None and value < 1 for value in
           (refresh_summaries_from, write_transcripts_from, retranscribe_from)):
        raise ValueError('分段编号必须从 1 开始')
    if retranscribe_from is not None and not summaries:
        raise ValueError('强制重转写必须同时刷新总结；请加 --summaries')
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
    configure_vad_settings(
        threshold=float(settings.get(
            '直播转写总结', '语音活动检测阈值', fallback='0.5')),
        min_speech_duration_ms=int(settings.get(
            '直播转写总结', '最短语音片段毫秒', fallback='250')),
        max_speech_duration_s=float(settings.get(
            '直播转写总结', '最长语音片段秒', fallback='30')),
        min_silence_duration_ms=int(settings.get(
            '直播转写总结', '语音最小静音间隔毫秒', fallback='1000')),
        speech_pad_ms=int(settings.get(
            '直播转写总结', '语音片段前后补白毫秒', fallback='200')),
    )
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
    configured_model = settings.get(
        '直播转写总结', '语音识别模型', fallback='auto',
    ).strip() or 'auto'
    configured_refine = settings.get(
        '直播转写总结', '分段复核模型', fallback='auto',
    ).strip() or 'auto'
    if configured_refine.casefold() in {'关闭', '否', 'off', 'none'}:
        configured_refine = ''
    worker.model_name, worker.refine_model_name = resolve_asr_models(
        configured_model, configured_refine,
    )
    worker.language = settings.get(
        '直播转写总结', '语音识别语言(zh留空自动)', fallback='zh',
    ).strip()
    configured_hotwords = [
        item.strip() for item in settings.get(
            '直播转写总结', '识别热词', fallback='',
        ).replace('，', ',').split(',') if item.strip()
    ]
    worker.hotwords = _contextual_hotwords(worker.anchor_name, configured_hotwords)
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
    last = int((total - 0.001) // segment_seconds)
    if retranscribe_from is not None and retranscribe_from - 1 > last:
        raise ValueError(f'强制重转写起点超过最后一段：第 {last + 1} 段')
    first = (retranscribe_from - 1 if retranscribe_from is not None else
             int(max(0, worker.captured_audio_seconds - 2) // segment_seconds))
    stale_marker = folder / '总结已过期.md'
    print(f'录制 {total:.1f} 秒，逐字稿到 {worker.captured_audio_seconds:.1f} 秒；从第 {first + 1} 段补齐', flush=True)
    if retranscribe_from is not None:
        print(f'强制从第 {first + 1} 段重新识别本地录制音频', flush=True)
        worker._retranscribe_recorded_from(first)
    elif refresh_summaries_from is None and write_transcripts_from is None:
        worker._recover_recorded_audio()
    if not worker.recording_coverage_ok:
        raise RuntimeError('补转写未完成，请查看转写状态.md')
    if retranscribe_from is not None:
        stale_marker.write_text(
            '# 总结已过期\n\n逐字稿已强制重转写；总结刷新完成前请勿使用旧总结。\n',
            encoding='utf-8',
        )
    print('逐字稿已补齐', flush=True)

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
            if retranscribe_from is not None:
                summary_first = retranscribe_from - 1
            elif refresh_summaries_from is None:
                summary_first = first
            else:
                summary_first = refresh_summaries_from - 1
            for index in range(summary_first, int((total - 0.001) // segment_seconds) + 1):
                lines = worker.segment_lines.get(index, [])
                segment_started = worker.started_at + datetime.timedelta(seconds=index * segment_seconds)
                summary_path = folder / f'{worker.anchor_name}_{segment_started:%Y-%m-%d_%H-%M-%S}_逐段总结.md'
                if lines and (retranscribe_from is not None
                              or refresh_summaries_from is not None
                              or not summary_path.is_file()):
                    print(f'更新第 {index + 1} 段总结', flush=True)
                    try:
                        worker._summarize_segment(index, ''.join(lines))
                    except Exception as exc:
                        print(f'第 {index + 1} 段总结失败：{exc}', flush=True)
                        failed = True
            final_path = folder / '整场直播总结.md'
            if (retranscribe_from is not None or refresh_summaries_from is not None
                    or not final_path.is_file()):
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
            if retranscribe_from is not None:
                stale_marker.unlink(missing_ok=True)
        else:
            print('未配置总结密钥，逐字稿已补齐；总结尚未更新', flush=True)
            if retranscribe_from is not None:
                return False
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
    parser.add_argument('--retranscribe-from', type=int, metavar='N',
                        help='从第 N 段开始强制重新识别录制音频（从 1 开始）')
    parser.add_argument('--force-retranscribe', action='store_true',
                        help='强制重新识别整场录制；配合 --summaries 刷新全部总结')
    arguments = parser.parse_args()
    retranscribe_from = (1 if arguments.force_retranscribe
                         else arguments.retranscribe_from)
    if retranscribe_from is not None:
        config = configparser.ConfigParser()
        config.read(Path(__file__).resolve().parent.parent / 'config' / 'config.ini',
                    encoding='utf-8-sig')
        if not config.get('DeepSeek', 'api_key', fallback='').strip():
            parser.error('强制重转写需要 DeepSeek API Key 以同步刷新总结')
    if not repair(arguments.folder, arguments.segment_seconds, arguments.summaries,
                  arguments.refresh_summaries_from, arguments.write_transcripts_from,
                  retranscribe_from):
        raise SystemExit(1)
