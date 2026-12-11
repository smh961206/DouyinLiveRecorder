from pathlib import Path

from scripts.refresh_content_time_indexes import refresh_summary


def test_refresh_preserves_title_and_keeps_focus_items_separate(tmp_path: Path):
    summary = tmp_path / "P001_内容总结.md"
    transcript = tmp_path / "P001_视频逐字稿.md"
    summary.write_text(
        "# UP P1 内容总结\n\n"
        "## 内容时间索引\n\n"
        "- P1 00:00:10–00:02:28 — 旧索引\n\n"
        "## 重点片段\n"
        "- 第一段【逐字稿 00:00:10】【逐字稿 00:00:12】\n"
        "- 第二段【逐字稿 00:01:10】【逐字稿 00:01:15】\n"
        "- 第三段【逐字稿 00:02:20】【逐字稿 00:02:28】\n",
        encoding="utf-8",
    )
    transcript.write_text(
        "# UP P1 逐字稿\n\n"
        "- 视频文件：P001.mp4\n\n"
        "- **00:00:10.000 → 00:00:12.000** 第一段\n"
        "- **00:01:10.000 → 00:01:15.000** 第二段\n"
        "- **00:02:20.000 → 00:02:28.000** 第三段\n",
        encoding="utf-8",
    )

    assert refresh_summary(summary) is True

    refreshed = summary.read_text(encoding="utf-8")
    assert refreshed.startswith("# UP P1 内容总结\n\n## 内容时间索引\n\n")
    assert refreshed.count("- P1 00:") == 3
    assert "- P1 00:00:10–00:00:12 — 第一段" in refreshed
    assert "- P1 00:01:10–00:01:15 — 第二段" in refreshed
    assert "- P1 00:02:20–00:02:28 — 第三段" in refreshed
