"""请求限流：默认进程内滑动窗口；配置 REDIS_URL 后使用 Redis 固定窗口跨 worker 共享。"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque

logger = logging.getLogger("ad_agent.ratelimit")


class RateLimiter:
    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _hit_redis(self, client, key: str, limit: int, window_sec: int) -> tuple[bool, int] | None:
        """Redis 固定窗口计数；返回 None 表示 Redis 异常，由调用方回退内存。"""
        try:
            now = int(time.time())
            bucket = now // window_sec
            redis_key = f"ad:rl:{key}:{bucket}"
            ttl = int(window_sec) + 5
            # INCR + EXPIRE 用管道一次发出：避免 INCR 成功但进程中断、EXPIRE 未执行留下永不过期的键
            pipe_factory = getattr(client, "pipeline", None)
            if callable(pipe_factory):
                pipe = pipe_factory()
                pipe.incr(redis_key)
                pipe.expire(redis_key, ttl)
                results = pipe.execute()
                count = int(results[0])
            else:  # pragma: no cover - 兼容不支持 pipeline 的简易客户端/测试桩
                count = int(client.incr(redis_key))
                if count == 1:
                    client.expire(redis_key, ttl)
            if count > limit:
                retry_after = max(1, window_sec - (now % window_sec))
                return False, retry_after
            return True, 0
        except Exception as exc:  # noqa: BLE001 - Redis 抖动时降级，不阻断业务
            logger.warning("Redis 限流失败，回退进程内计数：%s", exc)
            return None

    def hit(self, key: str, limit: int, window_sec: int = 60) -> tuple[bool, int]:
        """记录一次请求；返回 (是否放行, 建议重试秒数)。"""
        if limit <= 0:
            return True, 0
        from app.core import shared_state

        client = shared_state.get_redis()
        if client is not None:
            result = self._hit_redis(client, key, limit, window_sec)
            if result is not None:
                return result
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
                # 清理陈旧 key：deque 最后一条也早于窗口起点的不会再被命中，必须一起清掉
                stale_keys = [
                    k for k, v in self._events.items() if not v or v[-1] < cutoff
                ]
                for stale_key in stale_keys[:1000]:
                    self._events.pop(stale_key, None)
            return True, 0

    def count(self, key: str, window_sec: int = 60) -> int:
        """只读查询当前窗口内已计数次数（不占额度），用于“仅成功才计数”的场景。"""
        from app.core import shared_state

        client = shared_state.get_redis()
        if client is not None:
            try:
                now = int(time.time())
                bucket = now // window_sec
                value = client.get(f"ad:rl:{key}:{bucket}")
                return int(value or 0)
            except Exception as exc:  # noqa: BLE001 - Redis 抖动时回退内存
                logger.warning("Redis 限流计数查询失败，回退进程内计数：%s", exc)
        now = time.monotonic()
        with self._lock:
            bucket = self._events.get(key)
            if not bucket:
                return 0
            cutoff = now - window_sec
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            return len(bucket)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


rate_limiter = RateLimiter()
