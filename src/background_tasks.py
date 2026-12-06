"""固定并发的后台任务：提交不等待执行，慢任务不占用调用线程。"""
from __future__ import annotations

from src.timed_queue import TimedQueue

import queue
import threading
import time
from collections.abc import Callable

from loguru import logger


class BackgroundPool:
    def __init__(self, name: str, workers: int = 2, max_pending: int = 0):
        self.name = name
        self.queue = TimedQueue(maxsize=max_pending)
        self.condition = threading.Condition()
        self.keys = set()
        self.closed = False
        self.threads = [threading.Thread(target=self._run, name=f'{name}-{i + 1}', daemon=True)
                        for i in range(workers)]
        self.started = False

    def submit(self, key, callback: Callable, *args, **kwargs) -> bool:
        with self.condition:
            if self.closed or key in self.keys:
                return False
            try:
                self.queue.put_nowait((key, callback, args, kwargs))
            except queue.Full:
                return False
            self.keys.add(key)
            if not self.started:
                self.started = True
                for thread in self.threads:
                    thread.start()
            return True

    def _run(self):
        while True:
            try:
                key, callback, args, kwargs = self.queue.get(timeout=0.2)
            except queue.Empty:
                if self.closed:
                    return
                continue
            try:
                callback(*args, **kwargs)
            except Exception:
                logger.warning('{}：单个任务失败，继续处理后续任务', self.name)
            finally:
                with self.condition:
                    self.keys.discard(key)
                    self.condition.notify_all()
                self.queue.task_done()

    def wait_idle(self, timeout: float) -> bool:
        with self.condition:
            return self.condition.wait_for(lambda: not self.keys, timeout=timeout)

    def close(self):
        # 不等待正在执行的网络、模型或渲染调用。
        with self.condition:
            self.closed = True


class DeferredFinalizers:
    """等待上游就绪时不占用工作线程，仅就绪的收尾任务进入执行池。"""
    def __init__(self):
        self.pending = {}
        self.condition = threading.Condition()
        self.pool = BackgroundPool('live-final-summary', workers=2)
        self.thread = None

    def submit(self, key, ready: Callable[[], bool], finish: Callable[[], None]):
        with self.condition:
            self.pending.setdefault(key, (ready, finish))
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name='live-finalizer-watch', daemon=True)
                self.thread.start()
            self.condition.notify_all()

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: bool(self.pending))
                snapshot = list(self.pending.items())
            for key, (ready, finish) in snapshot:
                try:
                    if ready() and self.pool.submit(key, finish):
                        with self.condition:
                            self.pending.pop(key, None)
                except Exception:
                    logger.warning('直播收尾状态检查失败，稍后重试；其他场次继续')
            time.sleep(0.2)


live_finalizers = DeferredFinalizers()
