"""Download one specified Douyin video for offline transcription or review.

Usage: .venv/bin/python scripts/download_douyin_video.py URL -o downloads/指定视频
Optional: DOUYIN_COOKIE=... (kept out of command arguments and logs).
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.douyin_media import download_video_post, post_id_from_url  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="下载指定抖音视频")
    parser.add_argument("url", help="https://www.douyin.com/video/作品ID")
    parser.add_argument("-o", "--output", type=Path, default=Path("downloads/指定视频"))
    args = parser.parse_args()
    folder = args.output / post_id_from_url(args.url)
    saved = download_video_post(args.url, folder, cookie=os.environ.get("DOUYIN_COOKIE", ""),
                                proxy=os.environ.get("DOUYIN_PROXY"))
    print(saved.resolve())


if __name__ == "__main__":
    main()
