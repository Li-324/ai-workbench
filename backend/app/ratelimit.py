"""进程内滑动窗口限流器（登录防爆破 / 聊天防刷）。

单实例足够；多副本部署时替换为 Redis 计数器即可（见部署文档）。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: float) -> tuple[bool, int]:
        """返回 (是否放行, 建议重试秒数)。"""
        now = time.monotonic()
        with self._lock:
            q = self._events[key]
            cutoff = now - window_seconds
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(window_seconds - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


limiter = SlidingWindowLimiter()

LOGIN_LIMIT = 10
LOGIN_WINDOW_SECONDS = 300
CHAT_LIMIT = 30
CHAT_WINDOW_SECONDS = 60
