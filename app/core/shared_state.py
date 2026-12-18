"""可选 Redis 共享状态后端。

配置 ``REDIS_URL`` 后，限流计数、登录失败锁定、图形验证码、通知去重和 Agent 并发
槽位改存 Redis：Web 多 worker、Web 与独立调度进程之间共享同一份状态，进程重启也
不会把限流/锁定状态清零。未配置或 Redis 连接失败时，各模块自动回退到原有的进程
内实现（单进程部署零外部依赖）。
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger("ad_agent.shared_state")

_lock = threading.Lock()
_client: Any = None
_initialized = False


def get_redis() -> Any | None:
    """返回已连接的 Redis 客户端；未配置或不可用时返回 None（调用方回退内存）。"""
    global _client, _initialized
    if _initialized:
        return _client
    with _lock:
        if _initialized:
            return _client
        _initialized = True
        from app.config import get_settings

        url = str(get_settings().redis_url or "").strip()
        if not url:
            return None
        try:
            import redis  # type: ignore[import-not-found]

            client = redis.Redis.from_url(
                url,
                socket_connect_timeout=1,
                socket_timeout=2,
                decode_responses=True,
            )
            client.ping()
            _client = client
            logger.info("共享状态后端：Redis 已启用")
        except Exception as exc:  # noqa: BLE001 - 连不上就降级，不影响主流程
            logger.warning("Redis 不可用，回退进程内状态：%s", exc)
            _client = None
    return _client


def reset_for_tests(client: Any = None, initialized: bool = True) -> None:
    """测试辅助：注入假客户端，或重置探测状态（initialized=False 重新读取配置）。"""
    global _client, _initialized
    with _lock:
        _client = client
        _initialized = initialized
