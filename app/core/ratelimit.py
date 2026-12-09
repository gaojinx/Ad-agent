"""进程内滑动窗口限流：按客户端 + 口令摘要计数，避免单实例被刷爆。"""

from __future__ import annotations

import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_sec: int = 60) -> tuple[bool, int]:
        """记录一次请求；返回 (是否放行, 建议重试秒数)。"""
        if limit <= 0:
            return True, 0
        now = time.monotonic()
        with self._lock:
            bucket = self._events.setdefault(key, deque())
            cutoff = now - window_sec
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(int(window_sec - (now - bucket[0])) + 1, 1)
                return False, retry_after
            bucket.append(now)
            if len(self._events) > 5000:  # 防止随机 key 撑爆内存
                for stale_key in [k for k, v in self._events.items() if not v][:1000]:
                    self._events.pop(stale_key, None)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


rate_limiter = RateLimiter()
