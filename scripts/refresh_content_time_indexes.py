"""Refresh generated content indexes from existing transcripts without calling a model."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.live_transcription import LiveTranscriber, _summary_with_video_guide


INDEX_HEADING = re.compile(
    r"(?m)^## (?:视频时间总结指引|内容时间索引)\n\n(?:- [^\n]*\n)+\n"
)


def _transcript_body(path: Path) -> str:
    sections = path.read_text(encoding="utf-8").split("\n\n", 2)
    if len(sections) != 3 or not sections[2].strip():
        raise ValueError(f"逐字稿正文为空：{path}")
    return sections[2].strip() + "\n"


def refresh_summary(path: Path, *, render: bool = False) -> bool:
    match = re.fullmatch(r"P(\d{3})_内容总结\.md", path.name)
    if not match:
        return False
    page = int(match.group(1))
    transcript_path = path.with_name(f"P{page:03d}_视频逐字稿.md")
    if not transcript_path.is_file():
        raise FileNotFoundError(f"缺少对应逐字稿：{transcript_path}")
    summary = path.read_text(encoding="utf-8")
    cleaned = INDEX_HEADING.sub("", summary, count=1).strip()
    title, separator, body = cleaned.partition("\n\n")
    if not separator or not title.startswith("# "):
        raise ValueError(f"总结标题格式无效：{path}")
    guide_and_body = (
        _summary_with_video_guide(
            body.strip(),
            _transcript_body(transcript_path),
            source_page=str(page),
        ).strip()
    )
    refreshed = f"{title}\n\n{guide_and_body}\n"
    if refreshed == summary:
        return False
    path.write_text(refreshed, encoding="utf-8")
    if render:
        errors: list[str] = []
        LiveTranscriber._write_markdown_image(path, errors)
        if errors:
            raise RuntimeError("；".join(errors))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path, help="包含分 P 总结的目录")
    parser.add_argument("--render", action="store_true", help="同步重新渲染总结 PNG")
    args = parser.parse_args(argv)
    changed = 0
    for path in sorted(args.root.rglob("P[0-9][0-9][0-9]_内容总结.md")):
        changed += int(refresh_summary(path, render=args.render))
    print(f"已刷新 {changed} 份内容时间索引")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
