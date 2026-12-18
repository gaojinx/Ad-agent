"""共享状态 Redis 后端测试：用内存 FakeRedis 验证限流 / 锁定 / 验证码 / 通知去重 / 并发槽位的跨实例共享路径。"""

from __future__ import annotations

import json

import pytest

from app.config import get_settings
from app.core import auth, graph, notifier, shared_state
from app.core.ratelimit import RateLimiter


class FakeRedis:
    """只实现本仓库用到的几个命令，模拟跨 worker 共享的 Redis。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    def ping(self) -> bool:
        return True

    def get(self, key: str):
        return self.kv.get(key)

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
        if nx and key in self.kv:
            return None
        self.kv[key] = str(value)
        return True

    def delete(self, key: str) -> int:
        existed = key in self.kv
        self.kv.pop(key, None)
        return 1 if existed else 0

    def incr(self, key: str) -> int:
        value = int(self.kv.get(key) or 0) + 1
        self.kv[key] = str(value)
        return value

    def expire(self, key: str, ttl: int) -> bool:
        return key in self.kv

    def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self.zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if member not in bucket:
                added += 1
            bucket[member] = float(score)
        return added

    def zrem(self, key: str, member: str) -> int:
        bucket = self.zsets.setdefault(key, {})
        return 1 if bucket.pop(member, None) is not None else 0

    def zremrangebyscore(self, key: str, min_score, max_score) -> int:
        bucket = self.zsets.setdefault(key, {})
        low = float("-inf") if min_score == "-inf" else float(min_score)
        high = float("inf") if max_score == "+inf" else float(max_score)
        removed = [m for m, s in bucket.items() if low <= s <= high]
        for member in removed:
            bucket.pop(member, None)
        return len(removed)

    def zcard(self, key: str) -> int:
        return len(self.zsets.get(key, {}))


@pytest.fixture()
def fake_redis():
    client = FakeRedis()
    shared_state.reset_for_tests(client)
    yield client
    shared_state.reset_for_tests(None, initialized=True)


def test_rate_limit_shared_across_workers(fake_redis):
    worker_a = RateLimiter()
    worker_b = RateLimiter()  # 模拟另一个 worker：内存互不相通，只能靠 Redis
    assert worker_a.hit("ip:1.2.3.4", 2)[0] is True
    assert worker_b.hit("ip:1.2.3.4", 2)[0] is True
    allowed, retry_after = worker_a.hit("ip:1.2.3.4", 2)
    assert allowed is False and retry_after >= 1
    # 不同 key 互不影响
    assert worker_b.hit("ip:5.6.7.8", 2)[0] is True


def test_login_lockout_and_captcha_shared(fake_redis, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_max_login_fail", 5)
    monkeypatch.setattr(settings, "auth_lock_minutes", 5)
    monkeypatch.setattr(settings, "auth_lock_extra_minutes", 10)
    name = "redis_lock_user"
    for _ in range(4):
        auth.register_failure(name)
    assert auth.locked_remaining(name) == 0
    auth.register_failure(name)
    assert 280 <= auth.locked_remaining(name) <= 300
    assert any(key.endswith(name) for key in fake_redis.kv)
    auth.reset_failures(name)
    assert auth.locked_remaining(name) == 0

    captcha = auth.create_captcha()
    cid = captcha["captcha_id"]
    raw = fake_redis.get(f"ad:captcha:{cid}")
    assert raw is not None
    code = json.loads(raw)["code"]
    assert auth.verify_captcha(cid, code) is True
    assert auth.verify_captcha(cid, code) is False  # 一次性


def test_notifier_claim_shared(fake_redis):
    assert notifier._claim("notice:42") is True
    assert notifier._claim("notice:42") is False  # 另一个进程也不会重复外发
    assert notifier._claim("") is True


def test_agent_concurrency_slots_shared(monkeypatch, fake_redis):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_max_concurrency", 1)
    monkeypatch.setattr(graph, "get_settings", lambda: settings)
    slot = graph._acquire_agent_slot()
    assert isinstance(slot, str) and slot.startswith("redis:")
    assert graph.active_agent_runs() == 1
    with pytest.raises(graph.AgentBusyError):
        graph._acquire_agent_slot()
    graph._release_agent_slot(slot)
    assert graph.active_agent_runs() == 0


def test_redis_failure_falls_back_to_memory(monkeypatch):
    class BrokenRedis(FakeRedis):
        def incr(self, key: str) -> int:
            raise ConnectionError("redis down")

        def ping(self) -> bool:
            raise ConnectionError("redis down")

    client = BrokenRedis()
    shared_state.reset_for_tests(client)
    limiter = RateLimiter()
    assert limiter.hit("ip:9.9.9.9", 1)[0] is True
    assert limiter.hit("ip:9.9.9.9", 1)[0] is False  # 降级到进程内窗口仍然限流


def test_user_cache_shared_and_invalidated_across_workers(fake_redis, monkeypatch):
    auth._invalidate_cache()
    fake_redis.kv.clear()
    monkeypatch.setattr(auth, "_ensure_table", lambda: False)
    state = {"role": "user"}

    def fake_by_id(uid: str):
        if uid != "u-cache":
            return None
        return {
            "id": "u-cache",
            "username": "alice",
            "role": state["role"],
            "status": "active",
            "token_version": 1,
        }

    monkeypatch.setattr(auth, "_fallback_by_id", fake_by_id)
    auth._user_cache.clear()

    user_a = auth.get_user("u-cache")
    assert user_a is not None and user_a.role == "user"
    assert "ad:auth:user:u-cache" in fake_redis.kv

    # 模拟另一个 worker：本地缓存为空、库中角色已变化；未收到失效前命中 Redis 缓存
    auth._user_cache.clear()
    state["role"] = "admin"
    assert auth.get_user("u-cache").role == "user"

    # 修改账号的 worker 清理缓存后，另一个 worker 立刻读到新值（无需等 30 秒）
    auth._invalidate_cache("u-cache")
    auth._user_cache.clear()
    assert auth.get_user("u-cache").role == "admin"
    assert "ad:auth:user:u-cache" in fake_redis.kv
    auth._invalidate_cache()
    auth._user_cache.clear()


def test_web_can_disable_in_process_scheduler(monkeypatch):
    from fastapi.testclient import TestClient

    from app.core import scheduler
    from app.main import app

    settings = get_settings()
    monkeypatch.setattr(settings, "scheduler_in_web", False)

    def _should_not_start() -> None:
        raise AssertionError("SCHEDULER_IN_WEB=false 时 Web 不应启动调度")

    monkeypatch.setattr(scheduler, "start", _should_not_start)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
