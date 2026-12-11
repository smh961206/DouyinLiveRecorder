"""Force transcription and summary regeneration for one saved video folder.

Usage:
  .venv/bin/python scripts/retranscribe_recorded_video.py VIDEO_FOLDER

The command replaces the transcript only after every part succeeds. Summary
outputs are then regenerated through the existing staged summary pipeline.
No external notification is queued.
"""

from __future__ import annotations

import argparse
import configparser
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.regenerate_recorded_video_summaries import regenerate
from src.asr_backend import configure_vad_settings, resolve_asr_models
from src.live_transcription import LiveTranscriber


VIDEO_SUFFIXES = {'.mp4', '.mkv', '.flv', '.webm', '.mov'}
AUDIO_SUFFIXES = {'.m4a', '.mp3', '.wav', '.aac', '.flac'}


def _parts(folder: Path) -> list[dict[str, object]]:
    videos: dict[int, Path] = {}
    audio: dict[int, Path] = {}
    for path in folder.iterdir():
        if not path.is_file():
            continue
        match = re.search(r'(?:^|_)P(\d+)[_-]', path.name)
        page = int(match.group(1)) if match else 1
        suffix = path.suffix.lower()
        if suffix in VIDEO_SUFFIXES and page not in videos:
            videos[page] = path
        elif suffix in AUDIO_SUFFIXES and page not in audio:
            audio[page] = path
    if not videos and not audio:
        raise FileNotFoundError(f'{folder} 没有找到可转写视频或音频')

    titles: dict[int, str] = {}
    merged = folder / '视频逐字稿.md'
    if merged.is_file():
        for page, title in re.findall(
            r'^## P(\d+)(?:：([^\n]+))?$',
            merged.read_text(encoding='utf-8'),
            re.MULTILINE,
        ):
            if title:
                titles[int(page)] = title.strip()
    parts = []
    for page in sorted(set(videos) | set(audio)):
        video = videos.get(page) or audio[page]
        part = {
            'page': page,
            'title': titles.get(page, video.stem),
            'video_path': video,
        }
        if page in audio:
            part['audio_path'] = audio[page]
        parts.append(part)
    return parts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    if not folder.is_dir():
        parser.error(f'目录不存在：{folder}')

    config = configparser.ConfigParser()
    config.read(ROOT / 'config/config.ini', encoding='utf-8-sig')
    configure_vad_settings(
        threshold=float(config.get(
            '直播转写总结', '语音活动检测阈值', fallback='0.5')),
        min_speech_duration_ms=int(config.get(
            '直播转写总结', '最短语音片段毫秒', fallback='250')),
        max_speech_duration_s=float(config.get(
            '直播转写总结', '最长语音片段秒', fallback='30')),
        min_silence_duration_ms=int(config.get(
            '直播转写总结', '语音最小静音间隔毫秒', fallback='1000')),
        speech_pad_ms=int(config.get(
            '直播转写总结', '语音片段前后补白毫秒', fallback='200')),
    )
    api_key = config.get('DeepSeek', 'api_key', fallback='').strip()
    if not api_key:
        parser.error('刷新总结需要 DeepSeek API Key')
    model, _ = resolve_asr_models(
        config.get('直播转写总结', '语音识别模型', fallback='auto'),
        config.get('直播转写总结', '分段复核模型', fallback='auto'),
    )
    language = config.get(
        '直播转写总结', '语音识别语言(zh留空自动)', fallback='zh',
    ).strip()
    hotwords = [
        item.strip() for item in config.get(
            '直播转写总结', '识别热词', fallback='',
        ).replace('，', ',').split(',') if item.strip()
    ]
    separation = config.get(
        '直播转写总结', '是否启用语音/歌曲分离模型(是/否)', fallback='是',
    ).strip() == '是'
    separation_model = config.get(
        '直播转写总结', '语音/歌曲分离模型',
        fallback='mlx-community/Cocktail-Fork-MRX',
    ).strip() or 'mlx-community/Cocktail-Fork-MRX'

    marker = folder / '总结已过期.md'
    marker.write_text(
        '# 总结已过期\n\n逐字稿已进入强制重转写；总结更新完成前请勿使用旧总结。\n',
        encoding='utf-8',
    )
    try:
        LiveTranscriber.transcribe_recorded_video_parts(
            video_parts=_parts(folder),
            output_dir=folder,
            anchor_name=folder.parent.name,
            model_name=model,
            language=language,
            hotwords=hotwords,
            speech_music_separation=separation,
            speech_music_model=separation_model,
            force_retranscribe=True,
        )
    except Exception:
        marker.unlink(missing_ok=True)
        raise
    count = regenerate(
        folder,
        api_key=api_key,
        api_base_url=config.get('DeepSeek', 'base_url', fallback='https://api.deepseek.com'),
        api_model=config.get('DeepSeek', 'model', fallback='deepseek-flash'),
    )
    marker.unlink(missing_ok=True)
    print(f'已强制重转写并更新 {count} 个分 P 总结：{folder}', flush=True)


if __name__ == '__main__':
    main()
