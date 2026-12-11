"""A restart must resume saved work even when the post predates the new cutoff."""

import datetime as dt
import queue
import threading
import time
from zoneinfo import ZoneInfo

from src.bilibili_updates import BilibiliUpdateMonitor


def test_parallel_audio_passes_video_task_to_summary(tmp_path):
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.transcription_queue = queue.Queue()
    monitor._download_audio_parts = lambda *args: [{'page': 1, 'audio_path': tmp_path / 'audio.m4a'}]
    task = {'kind': 'video_download', 'item_id': 'post', 'creator': 'UP',
            'bvid': 'BV1', 'folder': tmp_path}

    monitor._download_audio_then_enqueue_transcription(task, [{'page': 1}], {'error': None})

    queued = monitor.transcription_queue.get_nowait()
    assert queued['kind'] == 'video'
    assert queued['video_parts'][0]['page'] == 1


def test_restart_with_complete_transcript_resumes_at_summary(tmp_path):
    (tmp_path / 'P001_投稿视频.mp4').write_bytes(b'video')
    (tmp_path / 'P001_视频逐字稿.md').write_text(
        '# UP P1 逐字稿\n\n- 视频文件：P001_投稿视频.mp4\n\n[00:00] 讲话。\n',
        encoding='utf-8')
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.download_queue = queue.Queue()
    monitor.processing_queue = queue.Queue()
    monitor._video_pages = lambda bvid: [{'page': 1, 'title': '回放'}]
    monitor._stage_event = lambda *args: None
    monitor._record_task_failure = lambda *args: (_ for _ in ()).throw(AssertionError(args))
    monitor._download_audio_parts = lambda *args: (_ for _ in ()).throw(AssertionError('audio download'))
    monitor._download_video_parts = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('video download'))
    monitor.download_queue.put({'kind': 'video_download', 'item_id': 'post',
                                'creator': 'UP', 'bvid': 'BV1', 'folder': tmp_path})
    monitor.download_queue.put(None)

    monitor._download_queue_worker()

    queued = monitor.processing_queue.get_nowait()
    assert queued['kind'] == 'video'
    assert queued['video_parts'][0]['video_path'] == tmp_path / 'P001_投稿视频.mp4'


def test_restart_retries_saved_pre_cutoff_video(tmp_path):
    item_id = '1278362613008302088'
    mid = '1982628373'
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.output_root = tmp_path
    monitor.new_content_after = dt.datetime(2026, 12, 5, 22, 23, tzinfo=ZoneInfo('Asia/Shanghai'))
    monitor.state_lock = threading.RLock()
    monitor.retry_item_lock = threading.Lock()
    monitor.retry_item_ids = {item_id}
    monitor.state = {mid: {
        'cutoff': '2026-12-05T22:19:00+08:00', 'seen': [item_id],
        'folders': {item_id: 'censensr_2026-12-05_22-19-50'},
        'pipeline_pending': [item_id], 'download_pending': [item_id],
    }}
    item = {'id_str': item_id, 'modules': {'module_author': {'pub_ts': 1796480390}}}
    monitor._fetch_items = lambda *args, **kwargs: [item]
    monitor._creator_name = lambda *args: 'censensr'
    monitor._save_state = lambda: None
    monitor._processed_ids_from_folders = lambda creator: {item_id}
    monitor._published_at = lambda item: dt.datetime(2026, 12, 5, 22, 19, 50,
                                                     tzinfo=ZoneInfo('Asia/Shanghai'))
    queued = []
    monitor._process_item = lambda mid, creator, item: queued.append(item_id) or True

    monitor._poll_creator(mid)

    assert queued == [item_id]
    assert item_id in monitor.state[mid]['pipeline_pending']


def test_old_post_without_saved_pending_state_is_not_replayed(tmp_path):
    item_id = 'older-post'
    mid = '1982628373'
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.output_root = tmp_path
    monitor.new_content_after = dt.datetime(2026, 12, 5, 22, 23, tzinfo=ZoneInfo('Asia/Shanghai'))
    monitor.state_lock = threading.RLock()
    monitor.retry_item_lock = threading.Lock()
    monitor.retry_item_ids = set()
    monitor.state = {mid: {'cutoff': 'previous', 'seen': [], 'folders': {}}}
    item = {'id_str': item_id}
    monitor._fetch_items = lambda *args, **kwargs: [item]
    monitor._creator_name = lambda *args: 'censensr'
    monitor._save_state = lambda: None
    monitor._processed_ids_from_folders = lambda creator: set()
    monitor._published_at = lambda item: dt.datetime(2026, 12, 5, 12, 19, 50,
                                                     tzinfo=ZoneInfo('Asia/Shanghai'))
    queued = []
    monitor._process_item = lambda mid, creator, item: queued.append(item_id) or True

    monitor._poll_creator(mid)

    assert queued == []


def test_restart_redownloads_recent_post_whose_folder_was_removed(tmp_path):
    item_id = '1278362613008302088'
    mid = '1982628373'
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.output_root = tmp_path
    monitor.new_content_after = dt.datetime(2026, 12, 5, 23, 26,
                                             tzinfo=ZoneInfo('Asia/Shanghai'))
    monitor.state_lock = threading.RLock()
    monitor.retry_item_lock = threading.Lock()
    monitor.retry_item_ids = set()
    monitor.state = {mid: {
        'cutoff': '2026-12-05T22:23:00+08:00', 'seen': [item_id],
        'folders': {}, 'pipeline_pending': [], 'download_pending': [],
    }}
    item = {'id_str': item_id}
    monitor._fetch_items = lambda *args, **kwargs: [item]
    monitor._creator_name = lambda *args: 'censensr'
    monitor._save_state = lambda: None
    monitor._processed_ids_from_folders = lambda creator: set()
    monitor._published_at = lambda item: dt.datetime(2026, 12, 5, 22, 19, 50,
                                                     tzinfo=ZoneInfo('Asia/Shanghai'))
    queued = []
    monitor._process_item = lambda mid, creator, item: queued.append(item_id) or True

    monitor._poll_creator(mid)

    assert queued == [item_id]


def test_restart_resumes_downloaded_video_without_transcript(tmp_path):
    item_id = '1278362613008302088'
    mid = '1982628373'
    folder = tmp_path / 'censensr' / 'censensr_2026-12-05_22-19-50'
    folder.mkdir(parents=True)
    (folder / '动态原文.md').write_text(
        f'- 动态链接：https://t.bilibili.com/{item_id}\n', encoding='utf-8')
    (folder / 'P001_投稿视频.mp4').write_bytes(b'video')
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.output_root = tmp_path
    monitor.new_content_after = dt.datetime(2026, 12, 5, 23, 26,
                                             tzinfo=ZoneInfo('Asia/Shanghai'))
    monitor.state_lock = threading.RLock()
    monitor.retry_item_lock = threading.Lock()
    monitor.retry_item_ids = set()
    monitor.state = {mid: {
        'cutoff': '2026-12-05T22:23:00+08:00', 'seen': [item_id],
        'folders': {}, 'pipeline_pending': [], 'download_pending': [],
    }}
    item = {'id_str': item_id}
    monitor._fetch_items = lambda *args, **kwargs: [item]
    monitor._creator_name = lambda *args: 'censensr'
    monitor._save_state = lambda: None
    monitor._published_at = lambda item: dt.datetime(2026, 12, 5, 22, 19, 50,
                                                     tzinfo=ZoneInfo('Asia/Shanghai'))
    queued = []
    monitor._process_item = lambda mid, creator, item: queued.append(item_id) or True

    monitor._poll_creator(mid)

    assert monitor._incomplete_video_ids_from_folders('censensr') == {item_id}
    assert queued == [item_id]


def test_existing_completed_parts_are_marked_as_already_notified(tmp_path):
    item_id = 'post'
    folder = tmp_path / 'UP' / 'UP_2026-12-07_20-00-00'
    folder.mkdir(parents=True)
    for page in (1, 2):
        (folder / f'P{page:03d}_内容总结.png').write_bytes(b'png')
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.output_root = tmp_path
    monitor.state_lock = threading.RLock()
    monitor.state = {
        'mid': {
            'pipeline_pending': [item_id],
            'download_pending': [item_id],
            'folders': {item_id: folder.name},
        }
    }

    assert monitor._recover_part_notifications() is True
    assert monitor._published_part_pages('mid', item_id) == {1, 2}
    assert monitor._recover_part_notifications() is False


def test_part_notification_is_published_at_most_once(tmp_path):
    published = []
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.state_path = tmp_path / 'state.json'
    monitor.state_lock = threading.RLock()
    monitor.state = {'mid': {'part_notifications': {}}}
    monitor.publish_dynamic = lambda *args, **kwargs: published.append((args, kwargs)) or 1
    task = {
        'mid': 'mid',
        'item_id': 'post',
        'creator': 'UP',
        'original_title': '标题',
        'published_at_text': '2026-12-07 20:00:00',
    }
    result = {'page': 1, 'images': ['summary.png', 'mindmap.png'], 'files': ['transcript.md']}

    assert monitor._publish_part_once(task, result) is True
    assert monitor._publish_part_once(task, result) is False

    assert len(published) == 1
    assert published[0][1]['idempotency_key'] == 'bilibili:part:post:1'
    assert monitor.state['mid']['part_notifications']['post']['pages']['1']['status'] == 'queued'


def test_task_failure_stops_after_three_attempts_and_clears_pending(tmp_path):
    item_id = 'post'
    mid = 'mid'
    folder = tmp_path / 'UP'
    folder.mkdir()
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.state_path = tmp_path / 'state.json'
    monitor.state_lock = threading.RLock()
    monitor.state = {
        mid: {
            'pipeline_pending': [item_id],
            'download_pending': [item_id],
            'task_retries': {},
        }
    }
    monitor.retry_item_lock = threading.Lock()
    monitor.retry_item_ids = {item_id}
    monitor.active_lock = threading.Lock()
    monitor.active_items = {(mid, item_id)}
    monitor.on_stage_event = None
    task = {
        'kind': 'video',
        'mid': mid,
        'item_id': item_id,
        'creator': 'UP',
        'folder': folder,
    }

    for _ in range(3):
        monitor._record_task_failure(task, RuntimeError('summarizer unavailable'), '后台转写/总结')

    retry = monitor.state[mid]['task_retries'][item_id]
    assert retry['attempts'] == 3
    assert retry['status'] == 'terminal'
    assert monitor.state[mid]['pipeline_pending'] == []
    assert monitor.state[mid]['download_pending'] == []
    assert item_id not in monitor.retry_item_ids
    assert (mid, item_id) not in monitor.active_items
    assert '自动重试已停止' in (folder / '处理状态.md').read_text(encoding='utf-8')


def test_due_bilibili_retry_is_activated_only_after_its_delay():
    monitor = BilibiliUpdateMonitor.__new__(BilibiliUpdateMonitor)
    monitor.state_lock = threading.RLock()
    monitor.retry_item_lock = threading.Lock()
    monitor.retry_item_ids = set()
    monitor.state = {
        'mid': {
            'pipeline_pending': ['post'],
            'download_pending': ['post'],
            'task_retries': {
                'post': {'status': 'waiting', 'next_retry_at': time.time() - 1},
            },
        }
    }

    monitor._activate_due_retries('mid')

    assert monitor.retry_item_ids == {'post'}
