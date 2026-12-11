"""筛选录制产生的视频，避免把同目录的总结和图片交给转码器。"""
from pathlib import Path


def is_mp4_conversion_source(path: str | Path) -> bool:
    source = Path(path)
    return source.suffix.lower() in {'.ts', '.flv', '.mkv'} and source.is_file()


def recorded_ts_segments(output_template: str) -> list[str]:
    template = Path(output_template)
    prefix = template.name.split('%', 1)[0]
    return sorted(str(path) for path in template.parent.iterdir()
                  if path.is_file() and path.suffix.lower() == '.ts' and path.name.startswith(prefix))


def recording_retry_delay(return_code: int, loop_seconds: int) -> int:
    """Wait longer after a failed recorder exit before creating a new session."""
    if return_code == 0:
        return 0
    return min(max(int(loop_seconds) * 3, 60), 300)
