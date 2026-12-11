"""Discovery rules for forced recorded-video retranscription."""

from scripts.retranscribe_recorded_video import _parts


def test_video_part_discovery_maps_titles_and_audio(tmp_path):
    video = tmp_path / 'P001_投稿视频.mp4'
    audio = tmp_path / 'P001_音频.m4a'
    video.write_bytes(b'video')
    audio.write_bytes(b'audio')
    (tmp_path / '视频逐字稿.md').write_text(
        '## P1：标题一\n\n- **00:00:00.000 → 00:00:01.000** 原话\n',
        encoding='utf-8',
    )

    parts = _parts(tmp_path)

    assert parts == [{
        'page': 1,
        'title': '标题一',
        'video_path': video,
        'audio_path': audio,
    }]


def test_douyin_single_video_folder_is_discovered(tmp_path):
    video = tmp_path / '投稿视频.mp4'
    video.write_bytes(b'video')

    assert _parts(tmp_path) == [{
        'page': 1,
        'title': '投稿视频',
        'video_path': video,
    }]


def test_bilibili_multipart_folder_keeps_page_order_and_titles(tmp_path):
    videos = [tmp_path / f'P{page:03d}_投稿视频.mp4' for page in (2, 1)]
    for video in videos:
        video.write_bytes(b'video')
    (tmp_path / '视频逐字稿.md').write_text(
        '## P1：第一段\n\n## P2：第二段\n\n',
        encoding='utf-8',
    )

    parts = _parts(tmp_path)

    assert [part['page'] for part in parts] == [1, 2]
    assert [part['title'] for part in parts] == ['第一段', '第二段']
    assert [part['video_path'] for part in parts] == [videos[1], videos[0]]
