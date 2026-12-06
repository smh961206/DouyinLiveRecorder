"""Asynchronously publish text and image notifications as Bilibili dynamics."""

from __future__ import annotations

from src.timed_queue import TimedQueue

import queue
import heapq
import itertools
import random
import threading
import time
import shutil
import tempfile
from pathlib import Path
from typing import Iterable

import requests

from src.bilibili_network import create_bilibili_session

from src.utils import logger


class BilibiliRateLimited(Exception):
    """服务端明确拒绝当前发布，可延后重试。"""


class BilibiliRejected(Exception):
    """接口明确拒绝发布，数字错误码可安全用于诊断。"""

    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f'接口 code={code}')


class BilibiliUploadFailed(Exception):
    def __init__(self, category: str) -> None:
        self.category = category
        super().__init__(category)


class BilibiliHTTPRejected(Exception):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f'HTTP {status}')


def failure_category(error: Exception) -> str:
    """不把可能含 Cookie、URL 或响应正文的原始异常写进日志。"""
    if isinstance(error, BilibiliRejected):
        return f'接口 code={error.code}'
    if isinstance(error, BilibiliUploadFailed):
        return error.category
    if isinstance(error, BilibiliHTTPRejected):
        return f'HTTP {error.status}'
    if isinstance(error, requests.exceptions.HTTPError):
        status = error.response.status_code if error.response is not None else None
        return f'HTTP {status}' if isinstance(status, int) else 'HTTP 请求失败'
    if isinstance(error, requests.exceptions.ProxyError):
        return '代理连接失败'
    if isinstance(error, requests.exceptions.Timeout):
        return '请求超时'
    if isinstance(error, requests.exceptions.ConnectionError):
        return '连接失败'
    if isinstance(error, (requests.exceptions.JSONDecodeError, ValueError)):
        return '接口返回无效 JSON 或数据'
    if isinstance(error, OSError):
        return '本地文件读取失败'
    return f'处理异常（{type(error).__name__}）'


class BilibiliDynamicPublisher:
    """Upload local images and publish text/image dynamics using an account cookie."""

    upload_api = "https://api.bilibili.com/x/dynamic/feed/draw/upload_bfs"
    publish_api = "https://api.bilibili.com/x/dynamic/feed/create/dyn"
    max_images_per_dynamic = 9
    max_dynamic_text_length = 900
    min_publish_interval_seconds = 60
    max_rate_limit_retries = 5
    supports_result_callback = True
    channel_name = 'B站'

    def __init__(self, cookie: str, proxy_address: str | None = None) -> None:
        self.cookie = cookie.strip()
        self.csrf = self._cookie_value("bili_jct")
        self.queue: queue.Queue[dict | None] = TimedQueue()
        self.preparation_queue: queue.Queue[dict | None] = TimedQueue()
        self.preparation_threads = [threading.Thread(target=self._prepare_worker,
            name=f'bilibili-media-upload-{i + 1}', daemon=True) for i in range(2)]
        self.next_publish_at = 0.0
        self.retry_tasks: list[tuple[float, int, dict]] = []
        self.retry_sequence = itertools.count()
        self.session = create_bilibili_session(proxy_address)
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Referer": "https://t.bilibili.com/",
            "Origin": "https://t.bilibili.com",
        })
        for pair in self.cookie.split(";"):
            name, separator, value = pair.strip().partition("=")
            if separator and name:
                self.session.cookies.set(name, value, domain=".bilibili.com")
        # The create-dynamic endpoint publishes normally; it has no supported
        # visibility field. The user's selected behavior is to publish directly.
        self.enabled = bool(self.cookie and self.csrf)
        self.thread = threading.Thread(target=self._worker, name="bilibili-dynamic-publisher", daemon=True)

    def start(self) -> None:
        for worker in self.preparation_threads:
            worker.start()
        self.thread.start()
        if not self.cookie or not self.csrf:
            logger.warning("B站动态发布未启用：请在 config.ini 的 [Cookie] 中配置含 bili_jct 的 B站cookie")

    def enqueue(self, title: str, text: str = "", images: Iterable[str | Path] = (), *, on_result=None) -> bool:
        """Queue a body-only dynamic. Images are split at the nine-image limit."""
        if not self.enabled:
            return False
        image_paths = [str(path) for path in images if path]
        chunks = [image_paths[i:i + self.max_images_per_dynamic]
                  for i in range(0, len(image_paths), self.max_images_per_dynamic)] or [[]]
        accepted = False
        for image_chunk in chunks:
            task = {"text": text.strip(), "images": image_chunk, "on_result": on_result}
            if image_chunk:
                # 上传可能延后；独立副本避免总结更新、转码清理影响已经入队的通知。
                snapshot = tempfile.TemporaryDirectory(prefix='dlr-bilibili-images-')
                try:
                    task['images'] = []
                    for index, source in enumerate(image_chunk):
                        destination = Path(snapshot.name) / f'{index}{Path(source).suffix}'
                        shutil.copyfile(source, destination)
                        task['images'].append(str(destination))
                    task['snapshot'] = snapshot
                except Exception:
                    snapshot.cleanup()
                    logger.warning('B站通知附件无法保存副本，本条未入队，其他任务继续')
                    continue
                self.preparation_queue.put_nowait(task)
                accepted = True
            else:
                self.queue.put_nowait(task)
                accepted = True
        if accepted:
            logger.info("B站正文和图片已加入动态发布队列")
        return accepted

    def stop(self) -> None:
        self.preparation_queue.join()
        for _ in self.preparation_threads:
            self.preparation_queue.put_nowait(None)
        self.queue.join()
        self.queue.put(None)
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=10)

    def _cookie_value(self, key: str) -> str:
        for pair in self.cookie.split(";"):
            name, separator, value = pair.strip().partition("=")
            if separator and name == key:
                return value
        return ""

    def _prepare_worker(self) -> None:
        # 每个上传线程独享 HTTP 会话，避免 Session 的 Cookie 状态跨线程写入。
        session = create_bilibili_session(self.session.proxies.get('https'))
        session.headers.update(self.session.headers)
        session.cookies.update(self.session.cookies)
        try:
            while True:
                task = self.preparation_queue.get()
                try:
                    if task is None:
                        return
                    task['pics'] = [self._upload_image(path, session=session) for path in task['images']]
                    self.queue.put_nowait(task)
                except Exception as error:
                    reason = failure_category(error)
                    logger.warning('B站当前通知图片上传失败（{}），其他通知继续', reason)
                    if task is not None:
                        self._report_result(task, '失败', f'B站图片上传失败（{reason}），当前通知未发布')
                finally:
                    if task is not None and task.get('snapshot'):
                        try:
                            task.pop('snapshot').cleanup()
                        except OSError:
                            logger.warning('B站上传临时副本清理失败，其他任务继续')
                    self.preparation_queue.task_done()
        finally:
            session.close()

    def _next_task(self) -> dict | None:
        while True:
            # 新任务优先，避免到期失败任务在队首连续占用发送机会。
            try:
                return self.queue.get_nowait()
            except queue.Empty:
                pass
            now = time.monotonic()
            if self.retry_tasks and self.retry_tasks[0][0] <= now:
                return heapq.heappop(self.retry_tasks)[2]
            timeout = max(0, self.retry_tasks[0][0] - now) if self.retry_tasks else None
            try:
                return self.queue.get(timeout=timeout)
            except queue.Empty:
                continue

    def _worker(self) -> None:
        while True:
            task = self._next_task()
            deferred = False
            try:
                if task is None:
                    return
                wait_seconds = self.next_publish_at - time.monotonic()
                if wait_seconds > 0:
                    time.sleep(wait_seconds)
                # 无论结果如何，一次提交尝试之后都保持账号级发送间隔。
                self.next_publish_at = time.monotonic() + self.min_publish_interval_seconds
                self._publish(task['text'], task['images'], task=task)
                self._report_result(task, '完成', 'B站接口已确认动态发布；不代表客户端已查看')
            except BilibiliRateLimited:
                attempts = task.get('rate_limit_retries', 0)
                # 保留账号级最小发布间隔；单个任务的长退避不占用队首。
                self.next_publish_at = time.monotonic() + self.min_publish_interval_seconds
                if attempts < self.max_rate_limit_retries:
                    delay = min(60 * 2 ** attempts, 15 * 60)
                    task['rate_limit_retries'] = attempts + 1
                    heapq.heappush(self.retry_tasks, (time.monotonic() + delay, next(self.retry_sequence), task))
                    deferred = True
                    logger.warning(f"B站动态触发限流，当前任务延后 {delay} 秒重试，后续任务继续排队")
                else:
                    logger.warning('B站动态发布限流重试已达上限，跳过该任务，继续后续任务')
                    self._report_result(task, '失败', 'B站限流重试已达上限，请在平台核对')
            except (BilibiliRejected, BilibiliHTTPRejected) as error:
                reason = failure_category(error)
                logger.warning('B站动态发布被明确拒绝（{}），跳过该任务', reason)
                self._report_result(task, '失败', f'B站接口明确拒绝（{reason}）')
            except Exception as error:
                reason = failure_category(error)
                logger.warning('B站动态发布结果无法确认（{}），跳过该任务；请在平台核对', reason)
                self._report_result(task, '待核对', f'B站发送结果无法确认（{reason}），请先在平台核对')
            finally:
                if not deferred:
                    self.queue.task_done()

    @staticmethod
    def _report_result(task: dict, status: str, message: str) -> None:
        callback = task.get('on_result')
        if callback:
            try:
                callback(status, message)
            except Exception:
                logger.warning('B站发布回执无法写入工作台')

    def _upload_image(self, image_path: str, *, session=None) -> dict:
        path = Path(image_path)
        session = self.session if session is None else session
        last_reason = '未知错误'
        for attempt in range(3):
            try:
                with path.open("rb") as image_file:
                    response = session.post(
                        self.upload_api,
                        data={"category": "daily", "biz": "new_dyn", "csrf": self.csrf},
                        files={"file_up": (path.name, image_file)},
                        timeout=(15, 90),
                    )
                response.raise_for_status()
                payload = response.json()
                if payload.get("code") != 0:
                    code = payload.get('code')
                    raise BilibiliRejected(code if type(code) is int else 0)
                data = payload.get("data") or {}
                image_url = data.get("image_url")
                if not image_url:
                    raise ValueError('上传响应缺少图片地址')
                return {
                    "img_src": str(image_url).replace("http://", "https://", 1),
                    "img_width": int(data.get("image_width") or 0),
                    "img_height": int(data.get("image_height") or 0),
                    "img_size": float(data.get("img_size") or path.stat().st_size / 1024),
                }
            except Exception as exc:
                last_reason = failure_category(exc)
                retryable = isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError))
                if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
                    retryable = exc.response.status_code == 429 or exc.response.status_code >= 500
                if not retryable or attempt == 2:
                    break
                time.sleep(2 ** attempt)
        raise BilibiliUploadFailed(last_reason)

    def _publish(self, text: str, image_paths: list[str], *, task: dict | None = None) -> None:
        if not self.enabled:
            return
        task = task if task is not None else {}
        if 'pics' not in task:
            task['pics'] = [self._upload_image(path) for path in image_paths]
        pics = task['pics']
        body = text.strip()
        if len(body) > self.max_dynamic_text_length:
            suffix = "\n\n（完整内容请查看配图）"
            body = body[:self.max_dynamic_text_length - len(suffix)].rstrip() + suffix
            logger.warning(
                f"B站动态正文超过 {self.max_dynamic_text_length} 字，已截短文字；完整总结仍保留在配图中"
            )
        contents = [{"raw_text": body, "type": 1, "biz_id": ""}]
        payload = {
            "dyn_req": {
                "content": {"contents": contents},
                "scene": 2 if pics else 1,
                "pics": pics,
                "upload_id": task.setdefault(
                    "upload_id", f"{self._cookie_value('DedeUserID')}_{int(time.time())}_{random.randint(1000, 9999)}",
                ),
            }
        }
        response = self.session.post(
            self.publish_api, params={"csrf": self.csrf}, json=payload, timeout=(15, 60),
        )
        if response.status_code == 429:
            raise BilibiliRateLimited()
        if 400 <= response.status_code < 500:
            raise BilibiliHTTPRejected(response.status_code)
        response.raise_for_status()
        result = response.json()
        code = result.get('code')
        if code == 4128002:
            raise BilibiliRateLimited()
        if code != 0:
            raise BilibiliRejected(code if type(code) is int else 0)
        data = result.get("data") or {}
        dynamic_id = data.get("dyn_id_str") or data.get("dyn_id")
        if not dynamic_id:
            raise ValueError('动态发布响应中缺少动态 ID')
        logger.info(f"B站动态发布成功：https://t.bilibili.com/{dynamic_id}")
