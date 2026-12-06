"""Queue with a monotonic timestamp for the oldest waiting item."""

from __future__ import annotations

import queue
import time
from collections import deque


class TimedQueue(queue.Queue):
    def __init__(self, maxsize: int = 0):
        super().__init__(maxsize)
        self._arrival = deque()

    def _put(self, item):
        super()._put(item)
        self._arrival.append(time.monotonic())

    def _get(self):
        item = super()._get()
        self._arrival.popleft()
        return item

    def oldest_wait_seconds(self) -> int:
        with self.mutex:
            return max(0, int(time.monotonic() - self._arrival[0])) if self._arrival else 0
