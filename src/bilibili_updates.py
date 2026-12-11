"""Monitor Bilibili creator feeds and process new video and image-text posts."""

from __future__ import annotations

from src.timed_queue import TimedQueue

import datetime as dt
import json
import mimetypes
import os
import queue
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from json import JSONDecodeError
from src.background_tasks import BackgroundPool
from src.bilibili_network import create_bilibili_session
from src.live_transcription import LiveTranscriber
from src.utils import logger


class BilibiliAPIError(RuntimeError):
    def __init__(self, code: int):
        self.code = code
        super().__init__(f'B站接口 code={code}')


class BilibiliUpdateMonitor:
    """Poll configured UP spaces, download videos, and summarize creator posts."""

    feed_api = "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space"
    pagination_version = 1
    missing_post_recovery_seconds = 6 * 60 * 60
    video_part_watch_interval_seconds = 600
    video_part_watch_expire_seconds = 7 * 24 * 60 * 60
    video_final_quiet_seconds = 45 * 60
    task_max_attempts = 3
    task_retry_delays = (120, 600)

    @staticmethod
    def _failure_label(error: Exception) -> str:
        """只展示固定类别和数字状态，不记录 URL、Cookie 或响应正文。"""
        if isinstance(error, requests.exceptions.ProxyError):
            return '代理连接失败'
        if isinstance(error, requests.exceptions.Timeout):
            return '请求超时'
        if isinstance(error, requests.exceptions.HTTPError):
            status = error.response.status_code if error.response is not None else None
            return f'HTTP {status}' if isinstance(status, int) else 'HTTP 请求失败'
        if isinstance(error, requests.exceptions.ConnectionError):
            return '连接失败'
        if isinstance(error, requests.exceptions.RequestException):
            return '网络请求失败'
        if isinstance(error, (JSONDecodeError, requests.exceptions.JSONDecodeError)):
            return '接口返回无效 JSON'
        if isinstance(error, BilibiliAPIError):
            return f'接口 code={error.code}'
        if isinstance(error, OSError):
            return '本地文件或状态写入失败'
        return f'处理异常（{type(error).__name__}）'

    def __init__(
        self,
        *,
        url_config_path: str,
        output_root: str,
        interval_seconds: int,
        asr_model: str,
        language: str,
        hotwords: list[str],
        api_key: str,
        api_base_url: str,
        api_model: str,
        cookie: str = "",
        proxy_address: str | None = None,
        publish_dynamic: Callable[..., None] | None = None,
        on_stage_event: Callable[[str, str, str, str], None] | None = None,
        started_at: dt.datetime | None = None,
        speech_music_separation: bool = True,
        speech_music_model: str = 'mlx-community/Cocktail-Fork-MRX',
    ) -> None:
        shanghai_tz = ZoneInfo("Asia/Shanghai")
        startup_time = started_at or dt.datetime.now(shanghai_tz)
        if startup_time.tzinfo is None:
            startup_time = startup_time.replace(tzinfo=shanghai_tz)
        self.new_content_after = startup_time.astimezone(shanghai_tz)
        self.url_config_path = Path(url_config_path)
        self.output_root = Path(output_root)
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.interval_seconds = max(1, int(interval_seconds))
        self.asr_model = asr_model
        self.speech_music_separation = speech_music_separation
        self.speech_music_model = speech_music_model
        self.language = language
        self.hotwords = hotwords
        self.api_key = api_key
        self.api_base_url = api_base_url
        self.api_model = api_model
        self.cookie = cookie.strip()
        self.proxy_address = proxy_address
        self.publish_dynamic = publish_dynamic
        self.on_stage_event = on_stage_event

        self.state_path = self.output_root / ".bilibili_monitor_state.json"
        self.state_lock = threading.RLock()
        self.state = self._load_state()
        # Queue state is process-local. Recover watches left pending by a crash
        # so the next polling cycle can enqueue the refresh again.
        recovered_watches = False
        for creator_state in self.state.values():
            if not isinstance(creator_state, dict):
                continue
            watches = creator_state.get("video_part_watches", {})
            if not isinstance(watches, dict):
                continue
            finals = creator_state.setdefault('final_notifications', {})
            for item_id, watch in watches.items():
                if isinstance(watch, dict) and 'final_policy' not in watch:
                    # 旧版可能已经提交过完整总结；升级时不自动补发历史事件。
                    finals.setdefault(item_id, {'status': 'legacy'})
                    watch['final_policy'] = 1
                    recovered_watches = True
                if isinstance(watch, dict) and watch.get("pending"):
                    watch["pending"] = False
                    watch["next_check"] = 0
                    recovered_watches = True
            for record in finals.values():
                if record.get('status') == 'queued':
                    record['status'] = 'waiting'
                    recovered_watches = True
                elif record.get('status') == 'dispatching':
                    record['status'] = 'uncertain'
                    recovered_watches = True
        if self._recover_part_notifications():
            recovered_watches = True
        if recovered_watches:
            self._save_state()
        self.session_lock = threading.Lock()
        self.session_local = threading.local()
        self.worker_sessions = []
        self.active_lock = threading.Lock()
        self.active_items: set[tuple[str, str]] = set()
        self.poll_pool = BackgroundPool('bilibili-feed', workers=4, max_pending=256)
        self.watch_pool = BackgroundPool('bilibili-parts', workers=2, max_pending=256)
        self.final_pool = BackgroundPool('bilibili-final-summary', workers=2)
        self.audio_download_pool = BackgroundPool('bilibili-audio-download', workers=2, max_pending=16)
        self.retry_after: dict[str, float] = {}
        self.retry_delay: dict[str, int] = {}
        self.retry_item_ids: set[str] = set()
        self.retry_item_lock = threading.Lock()
        for creator_state in self.state.values():
            if isinstance(creator_state, dict):
                pending = {
                    str(item_id) for item_id in [
                        *creator_state.get("download_pending", []),
                        *creator_state.get("pipeline_pending", []),
                    ]
                }
                retries = creator_state.get("task_retries", {})
                if not isinstance(retries, dict):
                    retries = {}
                for item_id in pending:
                    record = retries.get(item_id)
                    if not isinstance(record, dict):
                        self.retry_item_ids.add(item_id)
                    elif (record.get("status") != "terminal"
                          and float(record.get("next_retry_at") or 0) <= time.time()):
                        self.retry_item_ids.add(item_id)
        self.stop_event = threading.Event()
        self.download_queue: queue.Queue[dict[str, Any] | None] = TimedQueue()
        self.download_threads = [
            threading.Thread(
                target=self._download_queue_worker,
                name=f"bilibili-video-download-{index + 1}",
                daemon=True,
            )
            for index in range(2)
        ]
        self.processing_queue: queue.Queue[dict[str, Any] | None] = TimedQueue()
        self.transcription_queue: queue.Queue[dict[str, Any] | None] = TimedQueue()
        self.post_download_queue: queue.Queue[dict[str, Any] | None] = TimedQueue()
        self.post_summary_queue: queue.Queue[dict[str, Any] | None] = TimedQueue()
        self.processing_threads = [threading.Thread(target=self._process_queue,
            name=f'bilibili-video-summary-{i + 1}', daemon=True) for i in range(2)]
        self.transcription_threads = [threading.Thread(target=self._transcription_worker,
            name=f'bilibili-transcription-{i + 1}', daemon=True) for i in range(2)]
        self.post_download_threads = [threading.Thread(target=self._post_download_worker,
            name=f'bilibili-post-download-{i + 1}', daemon=True) for i in range(2)]
        self.post_summary_threads = [threading.Thread(target=self._process_queue, args=(self.post_summary_queue,),
            name=f'bilibili-post-summary-{i + 1}', daemon=True) for i in range(2)]
        self.thread = threading.Thread(target=self._run, name="bilibili-update-monitor", daemon=True)
        self.session = create_bilibili_session(proxy_address)
        # 原图下载使用独立会话，避免把 API Cookie 带到 CDN。
        self.image_session = create_bilibili_session(proxy_address)
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
        })
        if self.cookie:
            self.session.headers["Cookie"] = self.cookie

    def _stage_event(self, task: dict, stage: str, status: str, message: str) -> None:
        if self.on_stage_event and task.get('folder'):
            try:
                self.on_stage_event(str(task['folder']), stage, status, message)
            except Exception:
                logger.warning('B站阶段事件无法写入工作台')

    def start(self) -> None:
        for worker in [*self.download_threads, *self.transcription_threads, *self.processing_threads,
                       *self.post_download_threads, *self.post_summary_threads]:
            worker.start()
        self.thread.start()
        logger.info("B站后台任务连接方式：{}；监听、下载、转写和总结使用独立并发队列",
                    "配置代理" if self.proxy_address else "直连")

    def stop(self) -> None:
        self.stop_event.set()
        self.poll_pool.close()
        self.watch_pool.close()
        self.final_pool.close()
        self.audio_download_pool.close()
        # 不在监听线程等待所有下载、ASR 或总结。未完成 ID 已保存，重启后可重试。
        for work_queue, workers in [(self.download_queue, self.download_threads),
                (self.transcription_queue, self.transcription_threads),
                (self.processing_queue, self.processing_threads),
                (self.post_download_queue, self.post_download_threads),
                (self.post_summary_queue, self.post_summary_threads)]:
            for _ in workers:
                work_queue.put_nowait(None)

    def _request_session(self):
        session = getattr(self.session_local, 'session', None)
        if session is None:
            session = create_bilibili_session(self.proxy_address)
            session.headers.update(self.session.headers)
            self.session_local.session = session
            with self.session_lock:
                self.worker_sessions.append(session)
        return session

    def _complete_task(self, task: dict) -> None:
        mid, item_id = task['mid'], task['item_id']
        with self.state_lock:
            state = self.state.get(mid, {})
            state['pipeline_pending'] = [value for value in state.get('pipeline_pending', []) if value != item_id]
            state['download_pending'] = [value for value in state.get('download_pending', []) if value != item_id]
            state.setdefault('folders', {}).pop(item_id, None)
            state.setdefault('task_retries', {}).pop(item_id, None)
            self._save_state()
        with self.retry_item_lock:
            self.retry_item_ids.discard(item_id)
        with self.active_lock:
            self.active_items.discard((mid, item_id))
        logger.info('B站任务处理完成（{}，{}）', task.get('creator'), item_id)

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        with self.state_lock:
            temp_path = self.state_path.with_suffix(".tmp")
            temp_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
            temp_path.replace(self.state_path)

    def _recover_part_notifications(self) -> bool:
        """Legacy retries already published completed parts; keep those pages at most-once."""
        changed = False
        for creator_state in self.state.values():
            if not isinstance(creator_state, dict):
                continue
            pending = {
                str(item_id) for item_id in [
                    *creator_state.get("pipeline_pending", []),
                    *creator_state.get("download_pending", []),
                ]
            }
            folders = creator_state.get("folders", {})
            if not pending or not isinstance(folders, dict):
                continue
            notifications = creator_state.setdefault("part_notifications", {})
            if not isinstance(notifications, dict):
                notifications = creator_state["part_notifications"] = {}
            for item_id in pending:
                folder_name = folders.get(item_id)
                if not folder_name:
                    continue
                folder = next((
                    creator_dir / folder_name
                    for creator_dir in self.output_root.iterdir()
                    if creator_dir.is_dir() and (creator_dir / folder_name).is_dir()
                ), None)
                if folder is None:
                    continue
                pages = {
                    int(match.group(1))
                    for path in folder.glob("P[0-9][0-9][0-9]_内容总结.png")
                    if path.is_file() and (match := re.fullmatch(r"P(\d{3})_内容总结\.png", path.name))
                }
                if not pages:
                    continue
                record = notifications.setdefault(item_id, {})
                if not isinstance(record, dict):
                    record = notifications[item_id] = {}
                published = record.setdefault("pages", {})
                if not isinstance(published, dict):
                    published = record["pages"] = {}
                for page in pages:
                    if str(page) not in published:
                        published[str(page)] = {
                            "status": "legacy",
                            "migrated_at": time.time(),
                        }
                        changed = True
        return changed

    def _published_part_pages(self, mid: str, item_id: str) -> set[int]:
        with self.state_lock:
            creator_state = self.state.get(mid, {})
            notifications = creator_state.get("part_notifications", {})
            record = notifications.get(item_id, {}) if isinstance(notifications, dict) else {}
            pages = record.get("pages", {}) if isinstance(record, dict) else {}
            if not isinstance(pages, dict):
                return set()
            published = set()
            for page, state in pages.items():
                if isinstance(state, dict) and state.get("status") in ("queued", "submitted", "legacy"):
                    try:
                        published.add(int(page))
                    except (TypeError, ValueError):
                        continue
            return published

    def _part_pages_to_notify(self, mid: str, item_id: str, pages: set[int]) -> set[int]:
        return set(pages) - self._published_part_pages(mid, item_id)

    def _publish_part_once(self, task: dict, result: dict[str, Any]) -> bool:
        if not self.publish_dynamic:
            return False
        page = int(result["page"])
        mid, item_id = str(task["mid"]), str(task["item_id"])
        with self.state_lock:
            creator_state = self.state.get(mid, {})
            notifications = creator_state.setdefault("part_notifications", {})
            record = notifications.setdefault(item_id, {})
            pages = record.setdefault("pages", {})
            current = pages.get(str(page))
            if isinstance(current, dict) and current.get("status") in ("queued", "submitted", "legacy"):
                return False
            pages[str(page)] = {"status": "queued", "updated_at": time.time()}
            self._save_state()
        try:
            accepted = self.publish_dynamic(
                "",
                f"{task.get('original_title') or '视频投稿'}_分段总结_{page}P\n"
                f"UP主：{task['creator']}\n类型：视频投稿\n"
                f"发布时间：{task.get('published_at_text') or '未知'}\n"
                f"原动态：https://t.bilibili.com/{item_id}",
                result["images"],
                files=result.get("files", ()),
                idempotency_key=f"bilibili:part:{item_id}:{page}",
            )
        except Exception:
            with self.state_lock:
                pages.pop(str(page), None)
                self._save_state()
            raise
        if accepted in (False, 0, None):
            with self.state_lock:
                pages.pop(str(page), None)
                self._save_state()
            return False
        with self.state_lock:
            pages[str(page)] = {"status": "queued", "updated_at": time.time()}
            self._save_state()
        return True

    def _clear_download_pending(self, mid: str, item_id: str) -> None:
        with self.state_lock:
            creator_state = self.state.get(mid)
            if not isinstance(creator_state, dict):
                return
            pending = set(str(value) for value in creator_state.get("download_pending", []))
            pending.discard(item_id)
            creator_state["download_pending"] = sorted(pending)
            self._save_state()

    def _save_video_part_watch(
        self,
        mid: str,
        item_id: str,
        *,
        bvid: str,
        creator: str,
        folder: Path,
        page_numbers: list[int],
        pending: bool,
        original_title: str = "",
        published_at_text: str = "",
        reset_expiry: bool = False,
    ) -> None:
        now = time.time()
        with self.state_lock:
            creator_state = self.state.setdefault(mid, {"seen": [], "folders": {}})
            watches = creator_state.setdefault("video_part_watches", {})
            previous = watches.get(item_id, {})
            last_change = now if reset_expiry or not previous else float(previous.get("last_change", now))
            stable_checks = 0 if reset_expiry or not previous else int(previous.get("stable_checks", 0))
            watches[item_id] = {
                "final_policy": 1,
                "bvid": bvid,
                "creator": creator,
                "folder": folder.name,
                "original_title": original_title or previous.get("original_title", ""),
                "published_at_text": published_at_text or previous.get("published_at_text", ""),
                "pages": sorted(set(int(page) for page in page_numbers)),
                "pending": pending,
                "last_change": last_change,
                "expires_at": last_change + self.video_part_watch_expire_seconds,
                "stable_checks": stable_checks,
                "next_check": now + self._video_part_watch_delay(stable_checks),
            }
            if reset_expiry:
                record = creator_state.setdefault('final_notifications', {}).get(item_id)
                if record and record.get('status') in ('waiting', 'failed'):
                    record.update(status='waiting', attempts=0)
            self._save_state()

    def _video_part_watch_delay(self, stable_checks: int) -> int:
        return min(self.video_part_watch_interval_seconds * (2 ** min(stable_checks, 5)), 6 * 60 * 60)

    def _set_video_part_watch_pending(self, mid: str, item_id: str, pending: bool) -> None:
        with self.state_lock:
            creator_state = self.state.get(mid, {})
            watch = creator_state.get("video_part_watches", {}).get(item_id)
            if isinstance(watch, dict):
                watch["pending"] = pending
                watch["next_check"] = time.time() + self.video_part_watch_interval_seconds
                self._save_state()

    def _poll_video_part_watches(self, mid: str) -> None:
        now = time.time()
        with self.state_lock:
            creator_state = self.state.get(mid, {})
            watches = creator_state.get("video_part_watches", {})
            download_pending = set(str(value) for value in creator_state.get("download_pending", []))
            snapshot = [(item_id, dict(watch)) for item_id, watch in watches.items() if isinstance(watch, dict)]
        expired_ids = []
        for item_id, watch in snapshot:
            reserved = False
            with self.active_lock:
                if (mid, item_id) in self.active_items:
                    continue
            if watch.get("pending") or item_id in download_pending:
                continue
            if now >= float(watch.get("expires_at", 0)):
                expired_ids.append(item_id)
                continue
            if now < float(watch.get("next_check", 0)):
                continue
            try:
                all_parts = self._video_pages(str(watch["bvid"]))
                known_pages = set(int(page) for page in watch.get("pages", []))
                new_parts = [part for part in all_parts if int(part["page"]) not in known_pages]
                if new_parts:
                    # 与动态重试共用任务占用标记，避免同时改写同一投稿目录。
                    with self.active_lock:
                        if (mid, item_id) in self.active_items:
                            continue
                        self.active_items.add((mid, item_id))
                        reserved = True
                    with self.state_lock:
                        current = self.state.get(mid, {}).get("video_part_watches", {}).get(item_id)
                        if not isinstance(current, dict) or current.get("pending"):
                            with self.active_lock:
                                self.active_items.discard((mid, item_id))
                            continue
                        current["pending"] = True
                        current["stable_checks"] = 0
                        current["next_check"] = now + self.video_part_watch_interval_seconds
                        self._save_state()
                    folder = self.output_root / self._safe_name(str(watch["creator"])) / str(watch["folder"])
                    saved_title, saved_published_at = self._read_saved_post_metadata(folder)
                    self.download_queue.put({
                        "kind": "video_parts_refresh",
                        "item_id": item_id,
                        "mid": mid,
                        "bvid": str(watch["bvid"]),
                        "folder": folder,
                        "creator": str(watch["creator"]),
                        "original_title": str(watch.get("original_title") or saved_title or "视频投稿"),
                        "published_at_text": str(watch.get("published_at_text") or saved_published_at or ""),
                        "all_parts": all_parts,
                        "new_pages": sorted(int(part["page"]) for part in new_parts),
                    })
                    logger.info(f"发现 B 站投稿新增分 P，已加入下载队列（{watch['creator']}，新增 {len(new_parts)} P）")
                else:
                    with self.state_lock:
                        current = self.state.get(mid, {}).get("video_part_watches", {}).get(item_id)
                        if isinstance(current, dict) and not current.get("pending"):
                            current["stable_checks"] = int(current.get("stable_checks", 0)) + 1
                            current["next_check"] = now + self._video_part_watch_delay(current["stable_checks"])
                            self._save_state()
                    self._schedule_final_summary(mid, item_id, all_parts)
            except Exception as exc:
                logger.warning('检查 B 站投稿后续分 P 失败（{}，{}），继续其他投稿', watch.get('creator'), item_id)
                if reserved:
                    with self.active_lock:
                        self.active_items.discard((mid, item_id))
                try:
                    with self.state_lock:
                        current = self.state.get(mid, {}).get("video_part_watches", {}).get(item_id)
                        if not isinstance(current, dict):
                            continue
                        if reserved:
                            current['pending'] = False
                        current["next_check"] = now + self.video_part_watch_interval_seconds
                        self._save_state()
                except Exception:
                    logger.warning('B站后续分 P 重试状态保存失败，继续其他投稿')
        if expired_ids:
            with self.state_lock:
                current_watches = self.state.get(mid, {}).get("video_part_watches", {})
                for item_id in expired_ids:
                    current_watches.pop(item_id, None)
                self._save_state()

    def _schedule_final_summary(self, mid: str, item_id: str, parts: list[dict]) -> None:
        key = (mid, item_id)
        with self.active_lock:
            if key in self.active_items:
                return
            self.active_items.add(key)
        accepted = False
        try:
            with self.state_lock:
                state = self.state[mid]
                watch = state['video_part_watches'][item_id]
                # 单 P 的分段总结已覆盖全部内容；继续扫描新增 P，但不重复生成完整总结。
                if len(set(watch.get('pages', []))) <= 1:
                    return
                record = state.setdefault('final_notifications', {}).setdefault(item_id, {'status': 'waiting'})
                if (watch.get('pending') or record['status'] != 'waiting'
                        or watch.get('stable_checks', 0) < 2
                        or time.time() - watch['last_change'] < self.video_final_quiet_seconds
                        or set(watch['pages']) != {int(part['page']) for part in parts}):
                    return
                record['status'] = 'queued'
                record['pages'] = list(watch['pages'])
                self._save_state()
            accepted = self.final_pool.submit(key, self._run_final_summary, mid, item_id, parts)
            if not accepted:
                with self.state_lock:
                    record['status'] = 'waiting'
                    self._save_state()
        finally:
            if not accepted:
                with self.active_lock:
                    self.active_items.discard(key)

    def _run_final_summary(self, mid: str, item_id: str, parts: list[dict]) -> None:
        """稳定期后只提交一次；生成期间又有新增 P 则取消本次提交。"""
        try:
            with self.state_lock:
                watch = dict(self.state[mid]['video_part_watches'][item_id])
                record = self.state[mid]['final_notifications'][item_id]
                if record['status'] != 'queued':
                    return
                expected = set(record['pages'])
                if len(expected) <= 1:
                    return
            if {int(part['page']) for part in self._video_pages(watch['bvid'])} != expected:
                return
            folder = self.output_root / self._safe_name(watch['creator']) / watch['folder']
            results = []
            processed = LiveTranscriber.process_recorded_video_parts(
                video_parts=parts, output_dir=folder, anchor_name=watch['creator'],
                model_name=self.asr_model, language=self.language, hotwords=self.hotwords,
                api_key=self.api_key, api_base_url=self.api_base_url, api_model=self.api_model,
                speech_music_separation=self.speech_music_separation,
                speech_music_model=self.speech_music_model,
                transcripts_ready=True, notify_part_pages=set(), on_final_ready=results.append,
            )
            if not processed or len(results) != 1:
                raise RuntimeError('合并总结附件尚未就绪')
            if {int(part['page']) for part in self._video_pages(watch['bvid'])} != expected:
                return
            # 先记录提交意图。跨文件状态与外部渠道不能原子提交，崩溃时不自动重发。
            with self.state_lock:
                record['status'] = 'dispatching'
                self._save_state()
            result = results[0]
            if self.publish_dynamic:
                self.publish_dynamic(
                    '', f"{watch.get('original_title') or '视频投稿'}_完整总结\n"
                    f"UP主：{watch['creator']}\n类型：视频投稿\n"
                    f"发布时间：{watch.get('published_at_text') or '未知'}\n"
                    f"原动态：https://t.bilibili.com/{item_id}",
                    result['images'], files=result.get('files', ()),
                )
            with self.state_lock:
                record['status'] = 'submitted'
                self._save_state()
            logger.info('B站分 P 已稳定，完整总结已提交一次（{}，{}）', watch['creator'], item_id)
        except Exception:
            with self.state_lock:
                record = self.state[mid]['final_notifications'][item_id]
                if record['status'] in ('dispatching', 'submitted'):
                    record['status'] = 'uncertain'
                else:
                    record['attempts'] = record.get('attempts', 0) + 1
                    record['status'] = 'failed' if record['attempts'] >= 3 else 'waiting'
                self._save_state()
            logger.warning('B站完整总结处理未完成，已保存状态，其他任务继续（{}）', item_id)
        finally:
            try:
                with self.state_lock:
                    record = self.state[mid]['final_notifications'][item_id]
                    if record['status'] == 'queued':
                        record['status'] = 'waiting'
                        self.state[mid]['video_part_watches'][item_id]['next_check'] = 0
                        self._save_state()
            finally:
                with self.active_lock:
                    self.active_items.discard((mid, item_id))

    def _creator_ids(self) -> list[str]:
        try:
            content = self.url_config_path.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError as exc:
            logger.warning(f"读取 URL_config.ini 失败：{exc}")
            return []
        ids = []
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.search(r"space\.bilibili\.com/(\d+)", line)
            if match and match.group(1) not in ids:
                ids.append(match.group(1))
        return ids

    def _session_get(self, url: str, **kwargs: Any) -> requests.Response:
        for attempt in range(3):
            try:
                return self._request_session().get(url, **kwargs)
            except requests.exceptions.ProxyError:
                # 代理故障交给 UP 主级退避；不在这里阻塞后续 UP 主。
                raise
            except requests.exceptions.RequestException:
                if attempt == 2:
                    raise
                delay = 2 ** attempt
                logger.warning(f"B站网络请求失败，{delay} 秒后重试（第 {attempt + 1}/3 次）")
                if self.stop_event.wait(delay):
                    raise
        raise RuntimeError("B站请求重试失败")

    def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        response = self._session_get(url, params=params, timeout=(10, 30))
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            code = payload.get('code')
            raise BilibiliAPIError(code if isinstance(code, int) else 0)
        return payload.get("data") or {}

    def _creator_name(self, mid: str, items: list[dict[str, Any]]) -> str:
        try:
            content = self.url_config_path.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            content = ""
        for line in content.splitlines():
            match = re.search(
                rf"space\.bilibili\.com/{re.escape(mid)}\s*[,，]\s*([^,，]+)", line
            )
            if not match or line.lstrip().startswith("#"):
                continue
            alias = re.sub(r"^\s*(?:UP主|主播)\s*[:：]\s*", "", match.group(1)).strip()
            if alias:
                return alias
        for item in items:
            author, _ = self._modules(item)
            name = author.get("name")
            if name:
                return str(name)
        return mid

    def _fetch_items(
        self,
        mid: str,
        *,
        include_history: bool = False,
        stop_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        offset = ""
        for _ in range(100):
            data = self._get_json(self.feed_api, {
                "host_mid": mid,
                "offset": offset,
                "timezone_offset": "-480",
                "features": "itemOpusStyle",
            })
            batch = [item for item in (data.get("items") or []) if isinstance(item, dict)]
            if not batch:
                break
            items.extend(batch)
            if not data.get("has_more"):
                break
            if include_history and not self._is_new_content(batch[-1]):
                break
            # During routine polling, continue through pages until we reach a
            # post already seen (or already stored for retry). This catches
            # bursts of updates that no longer fit on the first feed page.
            if not include_history and stop_ids and any(
                self._item_id(item) in stop_ids for item in batch
            ):
                break
            next_offset = str(data.get("offset") or self._item_id(batch[-1]))
            if not next_offset or next_offset == offset:
                break
            offset = next_offset
        unique_items = {}
        for item in items:
            item_id = self._item_id(item)
            if item_id:
                unique_items[item_id] = item
        return list(unique_items.values())

    @staticmethod
    def _item_id(item: dict[str, Any]) -> str:
        return str(item.get("id_str") or item.get("id") or "")

    @staticmethod
    def _modules(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        modules = item.get("modules") or {}
        return modules.get("module_author") or {}, modules.get("module_dynamic") or {}

    @classmethod
    def _classify(cls, item: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        dynamic = item.get("type") or item.get("dynamic_type") or ""
        _, module_dynamic = cls._modules(item)
        major = module_dynamic.get("major") or {}
        archive = major.get("archive")
        if archive or "AV" in str(dynamic) or "VIDEO" in str(dynamic):
            return "video", archive if isinstance(archive, dict) else {}
        if major.get("opus") or major.get("draw") or "DRAW" in str(dynamic) or "OPUS" in str(dynamic):
            return "image", major.get("opus") or major.get("draw") or {}
        return None, None

    @classmethod
    def _post_text(cls, item: dict[str, Any], payload: dict[str, Any]) -> str:
        _, dynamic = cls._modules(item)
        pieces = []
        desc = dynamic.get("desc") or {}
        desc_text = desc.get("text") if isinstance(desc, dict) else desc
        if desc_text:
            pieces.append(str(desc_text))
        for key in ("summary", "title", "description"):
            value = payload.get(key)
            if isinstance(value, dict):
                value = value.get("text")
            if value and str(value) not in pieces:
                pieces.append(str(value))
        return "\n\n".join(pieces).strip()

    @classmethod
    def _image_urls(cls, payload: dict[str, Any]) -> list[str]:
        urls = []
        pictures = payload.get("pics") or payload.get("items") or []
        for picture in pictures:
            if isinstance(picture, str):
                url = picture
            elif isinstance(picture, dict):
                url = picture.get("url") or picture.get("src") or picture.get("origin_url") or picture.get("img_src")
            else:
                continue
            if url:
                normalized = str(url)
                if normalized.startswith("//"):
                    normalized = f"https:{normalized}"
                elif normalized.startswith("http://"):
                    normalized = "https://" + normalized[len("http://"):]
                urls.append(normalized)
        return list(dict.fromkeys(urls))

    def _download_images(self, folder: Path, image_urls: list[str]) -> tuple[list[Path], list[str]]:
        image_dir = folder / "图片"
        saved_images: list[Path] = []
        errors: list[str] = []
        allowed_suffixes = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
        content_type_suffixes = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
            "image/avif": ".avif",
        }
        for index, image_url in enumerate(image_urls, start=1):
            temp_path: Path | None = None
            try:
                parsed = urlparse(image_url)
                host = (parsed.hostname or "").lower()
                is_bilibili_host = (
                    host == "hdslb.com" or host.endswith(".hdslb.com")
                    or host == "bilibili.com" or host.endswith(".bilibili.com")
                    or host == "bilivideo.com" or host.endswith(".bilivideo.com")
                )
                if parsed.scheme != "https" or not is_bilibili_host:
                    raise ValueError("图片地址不是受支持的 B 站 HTTPS 图片地址")
                with create_bilibili_session(self.proxy_address) as image_session, image_session.get(
                    image_url,
                    headers={"User-Agent": self.session.headers["User-Agent"], "Referer": "https://www.bilibili.com/"},
                    timeout=(10, 45),
                    stream=True,
                ) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    suffix = content_type_suffixes.get(content_type)
                    if not suffix:
                        suffix = Path(parsed.path).suffix.lower()
                        if suffix not in allowed_suffixes:
                            guessed_suffix = mimetypes.guess_extension(content_type) if content_type.startswith("image/") else None
                            suffix = guessed_suffix if guessed_suffix in allowed_suffixes else ""
                    if suffix not in allowed_suffixes:
                        raise ValueError(f"响应不是支持的图片格式（{content_type or '未知类型'}）")

                    image_dir.mkdir(parents=True, exist_ok=True)
                    image_path = image_dir / f"图片_{index:03d}{suffix}"
                    temp_path = image_path.with_suffix(image_path.suffix + ".tmp")
                    total_bytes = 0
                    with temp_path.open("wb") as image_file:
                        for chunk in response.iter_content(chunk_size=256 * 1024):
                            if not chunk:
                                continue
                            total_bytes += len(chunk)
                            if total_bytes > 32 * 1024 * 1024:
                                raise ValueError("单张图片超过 32 MB，已跳过")
                            image_file.write(chunk)
                if total_bytes == 0:
                    raise ValueError("下载到的图片内容为空")
                temp_path.replace(image_path)
                saved_images.append(image_path)
            except Exception as exc:
                if temp_path:
                    temp_path.unlink(missing_ok=True)
                errors.append(f"图片 {index} 下载失败：{exc}")
                logger.warning(f"B站动态图片下载失败（{folder.name}，第 {index} 张）：{exc}")
        return saved_images, errors

    @staticmethod
    def _write_post_image_manifest(
        folder: Path, creator: str, title: str, text: str, item_id: str,
        published_at: dt.datetime, saved_images: list[Path], image_errors: list[str],
    ) -> None:
        image_section = ""
        if saved_images:
            image_links = [
                f"![图片 {index}]({image_path.relative_to(folder).as_posix()})"
                for index, image_path in enumerate(saved_images, start=1)
            ]
            image_section = "\n\n## 图片\n\n" + "\n\n".join(image_links)
        if image_errors:
            image_section += "\n\n## 图片下载状态\n\n" + "\n".join(f"- {error}" for error in image_errors)
        (folder / "动态原文.md").write_text(
            f"# {title or '图文动态'}\n\n"
            f"- UP主：{creator}\n- 发布时间：{published_at:%Y-%m-%d %H:%M:%S}\n"
            f"- 动态链接：https://t.bilibili.com/{item_id}\n\n"
            f"{text or '（无文字内容）'}{image_section}\n",
            encoding="utf-8",
        )

    @staticmethod
    def _read_saved_post_metadata(folder: Path) -> tuple[str, str]:
        manifest = folder / "动态原文.md"
        try:
            lines = manifest.read_text(encoding="utf-8").splitlines()
        except OSError:
            return "", ""
        title = lines[0].removeprefix("# ").strip() if lines and lines[0].startswith("# ") else ""
        published_at = next(
            (line.removeprefix("- 发布时间：").strip() for line in lines if line.startswith("- 发布时间：")),
            "",
        )
        return title, published_at

    @classmethod
    def _published_at(cls, item: dict[str, Any]) -> dt.datetime:
        author, _ = cls._modules(item)
        raw = author.get("pub_ts") or author.get("ctime") or item.get("pub_ts") or item.get("ctime")
        try:
            stamp = float(raw)
            if stamp > 10_000_000_000:
                stamp /= 1000
            return dt.datetime.fromtimestamp(stamp, tz=ZoneInfo("Asia/Shanghai"))
        except (TypeError, ValueError, OSError):
            return dt.datetime.now(ZoneInfo("Asia/Shanghai"))

    def _is_new_content(self, item: dict[str, Any]) -> bool:
        return self._published_at(item) > self.new_content_after

    def _processed_ids_from_folders(self, creator: str) -> set[str]:
        creator_dir = self.output_root / self._safe_name(creator)
        processed = set()
        if not creator_dir.is_dir():
            return processed
        for original_path in creator_dir.glob("*/动态原文.md"):
            try:
                content = original_path.read_text(encoding="utf-8")
                match = re.search(r"t\.bilibili\.com/(\d+)", content)
                if match:
                    processed.add(match.group(1))
            except OSError:
                continue
        return processed

    def _incomplete_video_ids_from_folders(self, creator: str) -> set[str]:
        """Find downloaded videos whose saved transcript never completed."""
        creator_dir = self.output_root / self._safe_name(creator)
        incomplete = set()
        for original_path in creator_dir.glob('*/动态原文.md'):
            folder = original_path.parent
            videos = sorted(folder.glob('P[0-9][0-9][0-9]_投稿视频.*'))
            if not videos:
                continue
            if not any(not (folder / f'{video.name[:4]}_视频逐字稿.md').is_file()
                       or (folder / f'{video.name[:4]}_视频逐字稿.md.inprogress').exists()
                       for video in videos):
                continue
            try:
                match = re.search(r't\.bilibili\.com/(\d+)', original_path.read_text(encoding='utf-8'))
                if match:
                    incomplete.add(match.group(1))
            except OSError:
                continue
        return incomplete

    @staticmethod
    def _safe_name(name: str) -> str:
        cleaned = re.sub(r'[\\/:*?"<>|]', "_", name).strip(" .")
        return cleaned or "未知UP主"

    def _new_folder(self, creator: str, item: dict[str, Any], mid: str, item_id: str) -> Path:
        published = self._published_at(item)
        creator_dir = self.output_root / self._safe_name(creator)
        creator_dir.mkdir(parents=True, exist_ok=True)
        base_name = f"{self._safe_name(creator)}_{published:%Y-%m-%d_%H-%M-%S}"
        with self.state_lock:
            creator_state = self.state.setdefault(mid, {"seen": [], "folders": {}})
            folders = creator_state.setdefault("folders", {})
            previous_folder = folders.get(item_id)
        if previous_folder:
            existing = creator_dir / previous_folder
            if existing.is_dir():
                return existing
        for original_path in creator_dir.glob("*/动态原文.md"):
            try:
                if f"t.bilibili.com/{item_id}" in original_path.read_text(encoding="utf-8"):
                    with self.state_lock:
                        self.state.setdefault(mid, {"seen": [], "folders": {}}).setdefault(
                            "folders", {}
                        )[item_id] = original_path.parent.name
                        self._save_state()
                    return original_path.parent
            except OSError:
                continue
        counter = 0
        while True:
            suffix = "" if counter == 0 else f"_{counter:03d}"
            folder = creator_dir / f"{base_name}{suffix}"
            try:
                folder.mkdir()
                with self.state_lock:
                    self.state.setdefault(mid, {"seen": [], "folders": {}}).setdefault(
                        "folders", {}
                    )[item_id] = folder.name
                    self._save_state()
                return folder
            except FileExistsError:
                counter += 1

    def _process_item(self, mid: str, creator: str, item: dict[str, Any]) -> bool:
        item_id = self._item_id(item)
        kind, payload = self._classify(item)
        if not item_id or kind is None or payload is None:
            return True
        with self.active_lock:
            if (mid, item_id) in self.active_items:
                return True
            self.active_items.add((mid, item_id))
        try:
            with self.state_lock:
                state = self.state.setdefault(mid, {'seen': [], 'folders': {}})
                pending = set(state.get('pipeline_pending', []))
                pending.add(item_id)
                state['pipeline_pending'] = sorted(pending)
                self._save_state()
            accepted = self._queue_item(mid, creator, item)
            if accepted:
                return True
        except Exception:
            logger.warning('B站任务入队失败，后续动态继续（{}，{}）', creator, item_id)
        with self.active_lock:
            self.active_items.discard((mid, item_id))
        with self.retry_item_lock:
            self.retry_item_ids.add(item_id)
        return False

    def _queue_item(self, mid: str, creator: str, item: dict[str, Any]) -> bool:
        item_id = self._item_id(item)
        kind, payload = self._classify(item)
        if not item_id or kind is None or payload is None:
            return True
        author, dynamic = self._modules(item)
        title = str(payload.get("title") or dynamic.get("title") or "").strip()
        folder = self._new_folder(creator, item, mid, item_id)
        text = self._post_text(item, payload)
        published_at = self._published_at(item)
        image_urls = self._image_urls(payload) if kind == "image" else []
        try:
            (folder / "动态原文.md").write_text(
                f"# {title or ('视频投稿' if kind == 'video' else '图文动态')}\n\n"
                f"- UP主：{creator}\n- 发布时间：{published_at:%Y-%m-%d %H:%M:%S}\n"
                f"- 动态链接：https://t.bilibili.com/{item_id}\n\n{text or '（无文字内容）'}\n",
                encoding="utf-8",
            )
            if kind == "video":
                bvid = str(payload.get("bvid") or "")
                if not bvid:
                    raise RuntimeError("投稿动态缺少 BV 号")
                task = {
                    "kind": "video_download", "item_id": item_id, "folder": folder,
                    "creator": creator, "mid": mid, "bvid": bvid,
                    "original_title": title or "视频投稿",
                    "published_at_text": published_at.strftime("%Y-%m-%d %H:%M:%S"),
                }
            else:
                task = {
                    "kind": "image", "item_id": item_id, "folder": folder,
                    "creator": creator, "mid": mid, "title": title, "text": text,
                    "published_at": published_at, "image_urls": image_urls,
                }
            if kind == "video":
                with self.state_lock:
                    creator_state = self.state.setdefault(mid, {"seen": [], "folders": {}})
                    pending = set(str(value) for value in creator_state.get("download_pending", []))
                    pending.add(item_id)
                    creator_state["download_pending"] = sorted(pending)
                    self._save_state()
                self.download_queue.put(task)
                pending_count = self.download_queue.qsize()
                queue_name = "下载"
            else:
                self.post_download_queue.put(task)
                pending_count = self.post_download_queue.qsize()
                queue_name = "图文下载"
            logger.info(
                f"B站动态已加入{queue_name}队列（{creator}，{item_id}），当前排队 {pending_count} 条"
            )
            return True
        except Exception as exc:
            logger.exception(f"处理 B 站更新失败（{creator}，{item_id}）")
            (folder / "处理状态.md").write_text(f"# 处理状态\n\n- 处理失败：{exc}\n", encoding="utf-8")
            return False

    def _record_task_failure(self, task: dict | None, error: Exception, phase: str) -> None:
        """失败上报也必须隔离，防止状态写入异常终止整个工作线程。"""
        if not isinstance(task, dict):
            logger.warning(f"B站{phase}任务格式错误，已跳过，继续后续任务")
            return
        item_id = str(task.get('item_id') or '')
        mid = str(task.get('mid') or '')
        reason = self._failure_label(error)
        attempts = 1
        terminal = False
        delay = 0
        if item_id and mid:
            try:
                with self.state_lock:
                    creator_state = self.state.setdefault(mid, {})
                    retries = creator_state.setdefault("task_retries", {})
                    if not isinstance(retries, dict):
                        retries = creator_state["task_retries"] = {}
                    previous = retries.get(item_id)
                    attempts = int(previous.get("attempts", 0)) + 1 if isinstance(previous, dict) else 1
                    terminal = attempts >= self.task_max_attempts
                    delay = 0 if terminal else self.task_retry_delays[
                        min(attempts - 1, len(self.task_retry_delays) - 1)
                    ]
                    retries[item_id] = {
                        "attempts": attempts,
                        "status": "terminal" if terminal else "waiting",
                        "last_error": reason,
                        "next_retry_at": None if terminal else time.time() + delay,
                        "phase": phase,
                        "updated_at": time.time(),
                    }
                    if terminal:
                        creator_state["pipeline_pending"] = [
                            value for value in creator_state.get("pipeline_pending", [])
                            if str(value) != item_id
                        ]
                        creator_state["download_pending"] = [
                            value for value in creator_state.get("download_pending", [])
                            if str(value) != item_id
                        ]
                    self._save_state()
            except Exception:
                logger.warning('B站失败重试状态保存失败，其他任务继续')
        retry_note = (
            f'自动重试已停止（共 {attempts}/{self.task_max_attempts} 次），请人工核对'
            if terminal else
            f'第 {attempts}/{self.task_max_attempts} 次失败，{delay} 秒后有限重试'
        )
        logger.warning("B站{}失败（{}，{}）：{}；{}",
                       phase, task.get('creator'), item_id or '未知', reason, retry_note)
        stage = '下载' if '下载' in phase else '总结' if '总结' in phase else '转写'
        self._stage_event(task, stage, '失败', f'{phase}失败：{reason}；{retry_note}')
        if item_id:
            with self.active_lock:
                self.active_items.discard((mid, item_id))
            with self.retry_item_lock:
                self.retry_item_ids.discard(item_id)
        if task.get('kind') in ('video', 'video_download', 'video_parts_refresh'):
            try:
                self._set_video_part_watch_pending(task['mid'], task['item_id'], False)
            except Exception:
                logger.warning('B站失败任务的重试状态写入失败，其他任务继续')
        try:
            error_text = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
            status_path = Path(task['folder']) / '处理状态.md'
            previous = status_path.read_text(encoding='utf-8') if status_path.is_file() else '# 处理状态\n'
            status_path.write_text(
                previous.rstrip() + f"\n\n- {phase}失败：{error_text}\n- 状态：{retry_note}\n",
                encoding='utf-8')
        except Exception:
            logger.warning('B站失败任务的状态文件写入失败，其他任务继续')

    def _download_audio_then_enqueue_transcription(
        self,
        task: dict[str, Any],
        pages: list[dict[str, Any]],
        video_context: dict[str, Any],
    ) -> None:
        try:
            audio_parts = self._download_audio_parts(task["bvid"], Path(task["folder"]), pages)
            logger.info("B站音频轨已就绪，提前进入转写（{}，{}）", task["creator"], task["item_id"])
        except Exception as exc:
            audio_parts = None
            logger.warning("B站音频轨并行下载不可用，等待完整视频后回退转写（{}，{}，{}）",
                           task["creator"], task["item_id"], self._failure_label(exc))
        if video_context.get("error"):
            return
        self.transcription_queue.put({
            **task,
            "kind": "video",
            "video_parts": audio_parts or [],
            "audio_parts": audio_parts if audio_parts else None,
            "video_context": video_context,
        })

    def _download_queue_worker(self) -> None:
        while True:
            task = self.download_queue.get()
            video_context = None
            try:
                if task is None:
                    return
                is_parts_refresh = task["kind"] == "video_parts_refresh"
                pages = task.get("all_parts") if is_parts_refresh else None
                if not pages:
                    pages = self._video_pages(task["bvid"])
                if not is_parts_refresh:
                    saved_parts = []
                    for part in pages:
                        video = self._downloaded_video_part(Path(task["folder"]), part["page"])
                        transcript = Path(task["folder"]) / f"P{part['page']:03d}_视频逐字稿.md"
                        if (video is None or not transcript.is_file()
                                or transcript.with_suffix('.md.inprogress').exists()):
                            break
                        sections = transcript.read_text(encoding='utf-8').split('\n\n', 2)
                        if len(sections) != 3 or not sections[2].strip():
                            break
                        saved_parts.append({**part, "video_path": video})
                    if len(saved_parts) == len(pages) and saved_parts:
                        self.processing_queue.put({**task, "kind": "video", "video_parts": saved_parts})
                        logger.info("B站视频与逐字稿已就绪，直接恢复总结（{}，{}）",
                                    task["creator"], task["item_id"])
                        self._stage_event(task, '下载', '完成', '复用已保存视频与逐字稿')
                        continue
                self._stage_event(task, '下载', '开始', 'B站视频下载开始')
                video_context = {"ready": threading.Event(), "video_parts": None, "error": None}
                parallel_audio = self.audio_download_pool.submit(
                    (task["mid"], task["item_id"]),
                    self._download_audio_then_enqueue_transcription,
                    task, pages, video_context,
                )
                if parallel_audio:
                    logger.info("B站视频与音频轨并行下载已启动（{}，{}）",
                                task["creator"], task["item_id"])
                video_parts = self._download_video_parts(
                    task["bvid"],
                    Path(task["folder"]),
                    pages=pages,
                )
                video_context["video_parts"] = video_parts
                if not is_parts_refresh:
                    self._save_video_part_watch(
                        task["mid"], task["item_id"], bvid=task["bvid"],
                        creator=task["creator"], folder=Path(task["folder"]),
                        page_numbers=[part["page"] for part in video_parts], pending=True,
                        original_title=task.get("original_title", ""),
                        published_at_text=task.get("published_at_text", ""),
                    )
                with self.retry_item_lock:
                    self.retry_item_ids.discard(task["item_id"])
                if parallel_audio:
                    video_context["ready"].set()
                    logger.info("B站视频文件下载完成；音频轨已独立进入转写队列（{}，{}）",
                                task["creator"], task["item_id"])
                else:
                    video_context["ready"].set()
                    self.transcription_queue.put({
                        "kind": "video", "item_id": task["item_id"],
                        "folder": task["folder"], "creator": task["creator"], "mid": task["mid"],
                        "bvid": task["bvid"], "video_parts": video_parts,
                        "original_title": task.get("original_title") or "视频投稿",
                        "published_at_text": task.get("published_at_text") or "",
                        "new_pages": task.get("new_pages"),
                        "video_context": video_context,
                    })
                    logger.info(f"B站视频下载完成并加入转写队列（{task['creator']}，{task['item_id']}）")
                self._stage_event(task, '下载', '完成', '视频分段已保存')
            except Exception as exc:
                if video_context is not None:
                    video_context["error"] = exc
                    video_context["ready"].set()
                self._record_task_failure(task, exc, '视频下载')
            finally:
                self.download_queue.task_done()

    def _transcription_worker(self) -> None:
        while True:
            task = self.transcription_queue.get()
            try:
                if task is None:
                    return
                logger.info('B站视频转写开始（{}，{}）', task['creator'], task['item_id'])
                self._stage_event(task, '转写', '开始', 'B站视频转写开始')
                video_context = task.get("video_context")
                audio_parts = task.get("audio_parts")
                if audio_parts is None and video_context:
                    video_context["ready"].wait()
                    if video_context.get("error"):
                        raise RuntimeError("视频文件下载失败，无法启动回退转写") from video_context["error"]
                    audio_parts = video_context.get("video_parts")
                parts_to_transcribe = audio_parts or task["video_parts"]
                LiveTranscriber.transcribe_recorded_video_parts(
                    video_parts=parts_to_transcribe, output_dir=task['folder'], anchor_name=task['creator'],
                    model_name=self.asr_model, language=self.language, hotwords=self.hotwords,
                    speech_music_separation=self.speech_music_separation,
                    speech_music_model=self.speech_music_model,
                )
                if video_context:
                    video_context["ready"].wait()
                    if video_context.get("error"):
                        raise RuntimeError("视频文件下载失败，无法进入总结阶段") from video_context["error"]
                    task["video_parts"] = video_context.get("video_parts") or task["video_parts"]
                self.processing_queue.put(task)
                logger.info('B站视频转写完成，已加入独立总结队列（{}，{}）', task['creator'], task['item_id'])
                self._stage_event(task, '转写', '完成', '视频逐字稿已保存')
            except Exception as exc:
                self._record_task_failure(task, exc, '视频转写')
            finally:
                self.transcription_queue.task_done()

    def _post_download_worker(self) -> None:
        while True:
            task = self.post_download_queue.get()
            try:
                if task is None:
                    return
                self._stage_event(task, '下载', '开始', '图文内容下载开始')
                saved_images, errors = self._download_images(Path(task['folder']), task['image_urls'])
                self._write_post_image_manifest(Path(task['folder']), task['creator'], task['title'], task['text'],
                                               task['item_id'], task['published_at'], saved_images, errors)
                self.post_summary_queue.put(task)
                logger.info('B站图文下载完成，已加入独立总结队列（{}，{}）', task['creator'], task['item_id'])
                self._stage_event(task, '下载', '完成', '图文原始内容已保存')
            except Exception as exc:
                self._record_task_failure(task, exc, '图文下载')
            finally:
                self.post_download_queue.task_done()

    def _process_queue(self, work_queue=None) -> None:
        work_queue = self.processing_queue if work_queue is None else work_queue
        while True:
            task = work_queue.get()
            try:
                if task is None:
                    return
                logger.info('B站总结开始（{}，{}）', task['creator'], task['item_id'])
                self._stage_event(task, '总结', '开始', 'B站内容总结开始')
                if task["kind"] == "video":
                    page_numbers = {
                        int(part["page"]) for part in task.get("video_parts", [])
                    }
                    requested_pages = (
                        {int(page) for page in task["new_pages"]}
                        if task.get("new_pages") is not None else page_numbers
                    )
                    notify_pages = self._part_pages_to_notify(
                        str(task["mid"]), str(task["item_id"]), requested_pages,
                    )
                    processed = LiveTranscriber.process_recorded_video_parts(
                        video_parts=task["video_parts"],
                        transcripts_ready=True,
                        output_dir=task["folder"],
                        anchor_name=task["creator"],
                        model_name=self.asr_model,
                        language=self.language,
                        hotwords=self.hotwords,
                        api_key=self.api_key,
                        api_base_url=self.api_base_url,
                        api_model=self.api_model,
                        speech_music_separation=self.speech_music_separation,
                        speech_music_model=self.speech_music_model,
                        on_part_ready=lambda result: self._publish_part_once(task, result),
                        parts_only=True,
                        notify_part_pages=notify_pages,
                    )
                    if not processed:
                        raise RuntimeError("视频分 P 转写未完整完成，将在后续轮询重试")
                    self._clear_download_pending(task["mid"], task["item_id"])
                    page_numbers = [part["page"] for part in task["video_parts"]]
                    with self.state_lock:
                        current_watch = self.state.get(task["mid"], {}).get(
                            "video_part_watches", {}
                        ).get(task["item_id"], {})
                        reset_expiry = set(current_watch.get("pages", [])) != set(page_numbers)
                    self._save_video_part_watch(
                        task["mid"], task["item_id"], bvid=task["bvid"],
                        creator=task["creator"], folder=Path(task["folder"]),
                        page_numbers=page_numbers, pending=False, reset_expiry=reset_expiry,
                        original_title=task.get("original_title", ""),
                        published_at_text=task.get("published_at_text", ""),
                    )
                    with self.retry_item_lock:
                        self.retry_item_ids.discard(task["item_id"])
                else:
                    LiveTranscriber.summarize_post(
                        output_dir=task["folder"],
                        anchor_name=task["creator"],
                        title=task["title"],
                        text=task["text"],
                        image_urls=task["image_urls"],
                        api_key=self.api_key,
                        api_base_url=self.api_base_url,
                        api_model=self.api_model,
                    )
                    if self.publish_dynamic:
                        summary_image = Path(task["folder"]) / "内容总结.png"
                        mindmap_image = Path(task["folder"]) / "思维导图.png"
                        if summary_image.is_file() and mindmap_image.is_file():
                            published_at = task["published_at"]
                            notice_text = (
                                f"{task['title'] or '图文动态'}_完整总结\n"
                                f"UP主：{task['creator']}\n类型：图文动态\n"
                                f"发布时间：{published_at:%Y-%m-%d %H:%M:%S}\n"
                                f"原动态：https://t.bilibili.com/{task['item_id']}"
                            )
                            self.publish_dynamic(
                                "",
                                notice_text,
                                [str(summary_image), str(mindmap_image)],
                            )
                self._complete_task(task)
                self._stage_event(task, '总结', '完成', 'B站内容总结已处理')
            except Exception as exc:
                self._record_task_failure(task, exc, '后台转写/总结')
            finally:
                work_queue.task_done()

    def _video_pages(self, bvid: str) -> list[dict[str, Any]]:
        response = self._session_get(
            "https://api.bilibili.com/x/player/pagelist",
            params={"bvid": bvid, "jsonp": "jsonp"},
            timeout=(10, 30),
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"获取 B 站视频分 P 失败（{bvid}）：{payload.get('message', '')}"
            )
        pages = payload.get("data") or []
        if not isinstance(pages, list):
            raise RuntimeError(f"B 站视频分 P 数据格式异常：{bvid}")
        normalized = []
        for part in pages:
            if not isinstance(part, dict):
                continue
            try:
                page_number = int(part.get("page") or 0)
                duration = float(part.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if page_number > 0:
                normalized.append({
                    "page": page_number,
                    "title": str(part.get("part") or "").strip(),
                    "duration": duration,
                })
        if not normalized:
            return [{"page": 1, "title": "", "duration": 0.0}]
        return sorted(normalized, key=lambda part: part["page"])

    @staticmethod
    def _downloaded_video_part(folder: Path, page_number: int) -> Path | None:
        candidates = sorted(
            path for path in folder.glob(f"P{page_number:03d}_投稿视频.*")
            if path.is_file() and not path.name.endswith((".part", ".ytdl"))
        )
        return candidates[0] if candidates else None

    @staticmethod
    def _downloaded_audio_part(folder: Path, page_number: int) -> Path | None:
        candidates = sorted(
            path for path in folder.glob(f"P{page_number:03d}_投稿音频.*")
            if path.is_file() and not path.name.endswith((".part", ".ytdl"))
        )
        return candidates[0] if candidates else None

    def _download_audio_parts(
        self,
        bvid: str,
        folder: Path,
        pages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Download audio tracks independently so ASR can start before video muxing ends."""
        try:
            from yt_dlp import YoutubeDL
        except ImportError as exc:
            raise RuntimeError("未安装 yt-dlp，请执行 pip install -r requirements.txt") from exc
        audio_parts = []
        cookie_path: Path | None = None
        try:
            if self.cookie:
                descriptor, cookie_filename = tempfile.mkstemp(prefix="bilibili-audio-", suffix=".cookies.txt")
                cookie_path = Path(cookie_filename)
                try:
                    os.chmod(cookie_filename, 0o600)
                except OSError:
                    pass
                with os.fdopen(descriptor, "w", encoding="utf-8") as cookie_file:
                    cookie_file.write("# Netscape HTTP Cookie File\n")
                    for pair in self.cookie.split(";"):
                        name, separator, value = pair.strip().partition("=")
                        if not separator or not name or any(char in name + value for char in "\r\n\t"):
                            continue
                        cookie_file.write(f".bilibili.com\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n")
            for part in pages:
                page_number = part["page"]
                transcript_path = folder / f"P{page_number:03d}_视频逐字稿.md"
                incomplete_path = transcript_path.with_suffix(".md.inprogress")
                if transcript_path.is_file() and not incomplete_path.exists():
                    saved = transcript_path.read_text(encoding="utf-8").split("\n\n", 2)
                    if len(saved) == 3 and saved[2].strip():
                        audio_parts.append({**part, "audio_path": None})
                        continue
                audio_path = self._downloaded_audio_part(folder, page_number)
                if not audio_path:
                    options: dict[str, Any] = {
                        "format": "ba",
                        "proxy": self.proxy_address or "",
                        "outtmpl": str(folder / f"P{page_number:03d}_投稿音频.%(ext)s"),
                        "noplaylist": True,
                        "quiet": True,
                        "no_warnings": True,
                        "socket_timeout": 120,
                        "retries": 15,
                        "fragment_retries": 15,
                        "extractor_retries": 5,
                        "file_access_retries": 5,
                        "continuedl": True,
                        "nopart": False,
                        "overwrites": False,
                        "retry_sleep_functions": {
                            retry_type: lambda n: min(30.0, 2.0 ** max(0, n - 1))
                            for retry_type in ("http", "fragment", "file_access", "extractor")
                        },
                        "http_headers": {
                            "Referer": "https://www.bilibili.com/",
                            "User-Agent": self.session.headers["User-Agent"],
                        },
                    }
                    if cookie_path:
                        options["cookiefile"] = str(cookie_path)
                    with YoutubeDL(options) as downloader:
                        downloader.download([f"https://www.bilibili.com/video/{bvid}?p={page_number}"])
                    audio_path = self._downloaded_audio_part(folder, page_number)
                if not audio_path:
                    raise RuntimeError(f"yt-dlp 未生成第 {page_number} P 音频文件：{bvid}")
                audio_parts.append({**part, "audio_path": audio_path})
        finally:
            if cookie_path:
                cookie_path.unlink(missing_ok=True)
        return audio_parts

    def _download_video_parts(
        self,
        bvid: str,
        folder: Path,
        *,
        pages: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        try:
            from yt_dlp import YoutubeDL
        except ImportError as exc:
            raise RuntimeError("未安装 yt-dlp，请执行 pip install -r requirements.txt") from exc
        page_list = pages if pages is not None else self._video_pages(bvid)
        video_parts = []
        cookie_path: Path | None = None
        try:
            if self.cookie:
                descriptor, cookie_filename = tempfile.mkstemp(prefix="bilibili-", suffix=".cookies.txt")
                cookie_path = Path(cookie_filename)
                try:
                    os.chmod(cookie_filename, 0o600)
                except OSError:
                    pass
                with os.fdopen(descriptor, "w", encoding="utf-8") as cookie_file:
                    cookie_file.write("# Netscape HTTP Cookie File\n")
                    for pair in self.cookie.split(";"):
                        name, separator, value = pair.strip().partition("=")
                        if not separator or not name or any(char in name + value for char in "\r\n\t"):
                            continue
                        cookie_file.write(f".bilibili.com\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n")
            for part in page_list:
                page_number = part["page"]
                existing_video = self._downloaded_video_part(folder, page_number)
                if existing_video:
                    video_parts.append({**part, "video_path": existing_video})
                    continue
                options: dict[str, Any] = {
                    "format": "bv*+ba/b",
                    # 空字符串明确直连，阻止 yt-dlp 继承环境代理。
                    "proxy": self.proxy_address or "",
                    "outtmpl": str(folder / f"P{page_number:03d}_投稿视频.%(ext)s"),
                    "merge_output_format": "mp4",
                    "noplaylist": True,
                    "quiet": True,
                    "no_warnings": True,
                    "socket_timeout": 120,
                    "retries": 15,
                    "fragment_retries": 15,
                    "extractor_retries": 5,
                    "file_access_retries": 5,
                    "continuedl": True,
                    "nopart": False,
                    "overwrites": False,
                    "retry_sleep_functions": {
                        retry_type: lambda n: min(30.0, 2.0 ** max(0, n - 1))
                        for retry_type in ("http", "fragment", "file_access", "extractor")
                    },
                    "http_headers": {
                        "Referer": "https://www.bilibili.com/",
                        "User-Agent": self.session.headers["User-Agent"],
                    },
                }
                if cookie_path:
                    options["cookiefile"] = str(cookie_path)
                with YoutubeDL(options) as downloader:
                    downloader.download([f"https://www.bilibili.com/video/{bvid}?p={page_number}"])
                video_path = self._downloaded_video_part(folder, page_number)
                if not video_path:
                    raise RuntimeError(f"yt-dlp 未生成第 {page_number} P 视频文件：{bvid}")
                video_parts.append({**part, "video_path": video_path})
        finally:
            if cookie_path:
                cookie_path.unlink(missing_ok=True)
        return video_parts

    def _activate_due_retries(self, mid: str) -> None:
        now = time.time()
        with self.state_lock:
            creator_state = self.state.get(mid, {})
            retries = creator_state.get("task_retries", {})
            pending = {
                str(item_id) for item_id in [
                    *creator_state.get("download_pending", []),
                    *creator_state.get("pipeline_pending", []),
                ]
            }
            due = {
                str(item_id) for item_id, record in retries.items()
                if str(item_id) in pending
                and isinstance(record, dict)
                and record.get("status") == "waiting"
                and float(record.get("next_retry_at") or 0) <= now
            } if isinstance(retries, dict) else set()
        if due:
            with self.retry_item_lock:
                self.retry_item_ids.update(due)

    def _poll_creator(self, mid: str) -> None:
        creator_state = self.state.get(mid)
        cutoff_marker = self.new_content_after.isoformat()
        cutoff_changed = not isinstance(creator_state, dict) or creator_state.get("cutoff") != cutoff_marker
        self._activate_due_retries(mid)
        with self.retry_item_lock:
            retries_pending = bool(self.retry_item_ids)
        # Do one catch-up scan after upgrading the poller so posts missed by
        # the former first-page-only polling behavior are recovered.
        include_history = (
            cutoff_changed
            or creator_state.get("pagination_version") != self.pagination_version
            or retries_pending
        )
        known_ids: set[str] = set()
        if isinstance(creator_state, dict):
            known_ids.update(str(item_id) for item_id in creator_state.get("seen", []))
            known_ids.update(str(item_id) for item_id in creator_state.get("folders", {}))
        items = self._fetch_items(
            mid,
            include_history=include_history,
            stop_ids=None if retries_pending else known_ids,
        )
        creator = self._creator_name(mid, items)
        recent_missing_ids: set[str] = set()
        if cutoff_changed:
            # Preserve completed work from an older state format, but don't
            # suppress any post newer than the configured historical cutoff.
            prior_seen = set(creator_state.get("seen", [])) if isinstance(creator_state, dict) else set()
            stored_ids = self._processed_ids_from_folders(creator)
            incomplete_ids = self._incomplete_video_ids_from_folders(creator)
            prior_seen &= stored_ids
            if isinstance(creator_state, dict):
                # A user may remove an incomplete download before restarting.
                # Recover recent feed entries missing on disk even if their
                # publish time precedes this process's new-content cutoff.
                for item in items:
                    item_id = self._item_id(item)
                    age = (self.new_content_after - self._published_at(item)).total_seconds()
                    if (item_id and (item_id not in stored_ids or item_id in incomplete_ids)
                            and 0 <= age <= self.missing_post_recovery_seconds):
                        recent_missing_ids.add(item_id)
            prior_seen -= recent_missing_ids
            with self.retry_item_lock:
                pending_ids = set(self.retry_item_ids)
            prior_seen.update(
                self._item_id(item) for item in items
                if (self._item_id(item) and self._item_id(item) not in pending_ids
                    and self._item_id(item) not in recent_missing_ids
                    and not self._is_new_content(item))
            )
            with self.state_lock:
                folders = creator_state.get("folders", {}) if isinstance(creator_state, dict) else {}
                self.state[mid] = {
                    "cutoff": cutoff_marker,
                    "seen": list(prior_seen)[-500:],
                    "folders": folders,
                    "pipeline_pending": creator_state.get("pipeline_pending", []) if isinstance(creator_state, dict) else [],
                    "final_notifications": creator_state.get("final_notifications", {}) if isinstance(creator_state, dict) else {},
                    "download_pending": creator_state.get("download_pending", [])
                    if isinstance(creator_state, dict) else [],
                    "task_retries": creator_state.get("task_retries", {})
                    if isinstance(creator_state, dict) else {},
                    "part_notifications": creator_state.get("part_notifications", {})
                    if isinstance(creator_state, dict) else {},
                    "video_part_watches": creator_state.get("video_part_watches", {})
                    if isinstance(creator_state, dict) else {},
                }
                self._save_state()
                creator_state = self.state[mid]
        seen = set(creator_state.get("seen", []))
        with self.retry_item_lock:
            retry_item_ids = set(self.retry_item_ids)
        unseen = [
            item for item in items
            if self._item_id(item)
            and (self._item_id(item) not in seen or self._item_id(item) in retry_item_ids)
            and (self._is_new_content(item) or self._item_id(item) in retry_item_ids
                 or self._item_id(item) in recent_missing_ids)
        ]
        for item in reversed(unseen):
            item_id = self._item_id(item)
            try:
                processed = self._process_item(mid, creator, item)
            except Exception:
                with self.retry_item_lock:
                    self.retry_item_ids.add(item_id)
                logger.warning(f"B站动态处理失败（{mid}，{item_id}），保留待重试，继续后续动态")
                continue
            if processed:
                with self.state_lock:
                    seen.add(item_id)
                    self.state[mid].setdefault("seen", [])
                    self.state[mid]["seen"] = list(seen)[-500:]
                    self._save_state()
        with self.state_lock:
            self.state[mid]["pagination_version"] = self.pagination_version
            self._save_state()

    def _poll_creator_once(self, mid: str) -> None:
        if self.stop_event.is_set():
            return
        try:
            self._poll_creator(mid)
            self.retry_after.pop(mid, None)
            self.retry_delay.pop(mid, None)
        except Exception as exc:
            # 接口拒绝和本地状态故障也需退避，避免每轮向所有 UP 主重放失败请求。
            delay = min(max(self.interval_seconds, self.retry_delay.get(mid, self.interval_seconds) * 2), 1800)
            self.retry_delay[mid] = delay
            self.retry_after[mid] = time.monotonic() + delay
            logger.warning('B站 UP 主本轮监听失败（{}，{}），至少 {} 秒后重试；其他 UP 主继续',
                           mid, self._failure_label(exc), delay)

    def _run(self) -> None:
        logger.info(
            f"B站动态监听已启动，起始时间 {self.new_content_after:%Y-%m-%d %H:%M:%S}，"
            f"轮询间隔 {self.interval_seconds} 秒"
        )
        while not self.stop_event.is_set():
            for mid in self._creator_ids():
                if self.stop_event.is_set():
                    break
                if self.retry_after.get(mid, 0) <= time.monotonic():
                    self.poll_pool.submit(mid, self._poll_creator_once, mid)
                # 后续分 P 检查不占用动态监听的网络线程。
                self.watch_pool.submit(mid, self._poll_video_part_watches, mid)
            self.stop_event.wait(self.interval_seconds)
