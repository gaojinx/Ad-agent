"""Redis 流式会话测试：跨 worker 续传、取消、超时收口，以及多 worker 下的上下文缓存一致性。"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.core import shared_state, stream_sessions
from app.core.stream_sessions import RedisStreamSession, StreamRegistry


class FakeRedis:
    """内存假 Redis：覆盖流程 Redis 流式会话用到的 List/Hash/Set/String 命令。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.sets: dict[str, set[str]] = {}

    def ping(self) -> bool:
        return True

    # String
    def get(self, key: str):
        return self.kv.get(key)

    def set(self, key: str, value: str, ex=None, nx: bool = False, px=None):
        if nx and key in self.kv:
            return None
        self.kv[key] = str(value)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            for store in (self.kv, self.hashes, self.lists, self.sets):
                if key in store:
                    store.pop(key, None)
                    removed += 1
        return removed

    def exists(self, key: str) -> int:
        return int(
            key in self.kv or key in self.hashes or key in self.lists or key in self.sets
        )

    def incr(self, key: str) -> int:
        value = int(self.kv.get(key) or 0) + 1
        self.kv[key] = str(value)
        return value

    def expire(self, key: str, ttl: int) -> bool:
        return bool(self.exists(key))

    # Hash
    def hset(self, key: str, field_name: str | None = None, value=None, mapping=None):
        bucket = self.hashes.setdefault(key, {})
        if mapping:
            for k, v in mapping.items():
                bucket[str(k)] = str(v)
        elif field_name is not None:
            bucket[str(field_name)] = str(value)
        return 1

    def hget(self, key: str, field_name: str):
        return self.hashes.get(key, {}).get(field_name)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    # List
    def rpush(self, key: str, *values: str) -> int:
        bucket = self.lists.setdefault(key, [])
        bucket.extend(str(v) for v in values)
        return len(bucket)

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        bucket = self.lists.get(key, [])
        if end == -1:
            return bucket[start:]
        return bucket[start : end + 1]

    def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))

    # Set
    def sadd(self, key: str, *members: str) -> int:
        bucket = self.sets.setdefault(key, set())
        before = len(bucket)
        bucket.update(str(m) for m in members)
        return len(bucket) - before

    def srem(self, key: str, *members: str) -> int:
        bucket = self.sets.get(key, set())
        removed = 0
        for member in members:
            if str(member) in bucket:
                bucket.discard(str(member))
                removed += 1
        return removed

    def scard(self, key: str) -> int:
        return len(self.sets.get(key, set()))

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))


@pytest.fixture()
def fake_redis():
    client = FakeRedis()
    shared_state.reset_for_tests(client)
    yield client
    shared_state.reset_for_tests(None, initialized=True)


def _wait_done(session, timeout: float = 3.0) -> None:
    deadline = time.time() + timeout
    while not session.done and time.time() < deadline:
        session.wait_after(session.count, timeout=0.05)
    assert session.done


def test_redis_stream_replay_across_workers(fake_redis):
    calls = 0

    def producer(_session):
        nonlocal calls
        calls += 1
        yield {"type": "node", "node": "intent"}
        yield {"type": "node", "node": "gen_sql"}
        yield {"type": "done", "response": {"report": "ok"}}

    worker_a = StreamRegistry()
    worker_b = StreamRegistry()
    session = worker_a.get_or_start("rs-1", "fp-1", producer)
    assert isinstance(session, RedisStreamSession)
    _wait_done(session)

    batch, done = session.wait_after(0)
    assert done is True
    assert [seq for seq, _ in batch] == [1, 2, 3]

    # 另一个 worker 收到重连：只补发缺失事件，不重跑 producer
    resumed = worker_b.get_or_start("rs-1", "fp-1", producer)
    assert isinstance(resumed, RedisStreamSession)
    replay, done = resumed.wait_after(1)
    assert done is True
    assert [seq for seq, _ in replay] == [2, 3]
    assert calls == 1

    with pytest.raises(ValueError):
        worker_b.get_or_start("rs-1", "fp-other", producer)


def test_redis_stream_cancel_from_another_worker(fake_redis):
    def producer(_session):
        for index in range(200):
            time.sleep(0.01)
            yield {"type": "node", "node": f"n{index}"}

    worker_a = StreamRegistry()
    worker_b = StreamRegistry()
    session = worker_a.get_or_start("rs-2", "fp", producer)
    assert worker_b.cancel("rs-2") is True
    _wait_done(session)
    batch, _ = session.wait_after(0)
    assert batch[-1][1] == {"type": "error", "message": "已停止生成"}


def test_redis_stream_timeout_watchdog(fake_redis):
    def producer(_session):
        time.sleep(0.8)
        yield {"type": "done", "response": {"late": True}}

    registry = StreamRegistry()
    session = registry.get_or_start(
        "rs-3",
        "fp",
        producer,
        timeout_sec=0.3,
        on_timeout=lambda _s: {"type": "done", "response": {"timed_out": True}},
    )
    _wait_done(session, timeout=3.0)
    batch, _ = session.wait_after(0)
    assert batch[-1][1]["response"].get("timed_out") is True


def test_http_stream_uses_redis_and_replays(monkeypatch, fake_redis):
    calls = 0

    def fake_stream_agent(question, **kwargs):
        nonlocal calls
        calls += 1
        yield {"type": "node", "node": "intent", "status": "ok", "duration_ms": 1, "summary": ""}
        yield {"type": "done", "response": {"request_id": kwargs.get("request_id"), "report": "ok"}}

    monkeypatch.setattr(main, "stream_agent", fake_stream_agent)
    payload = {"question": "测试 Redis 断线续传", "request_id": "http-redis-replay-1"}
    with TestClient(main.app) as client:
        first = client.post("/chat/stream", json=payload)
        assert first.status_code == 200
        assert "id: 1" in first.text and "id: 2" in first.text
        assert "ad:stream:http-redis-replay-1" in fake_redis.hashes
        resumed = client.post("/chat/stream", json=payload, headers={"Last-Event-ID": "1"})
        assert resumed.status_code == 200
        assert "id: 1" not in resumed.text
        assert "id: 2" in resumed.text
    assert calls == 1
    stream_sessions._drop_cond("http-redis-replay-1")


def test_context_l1_cache_disabled_when_redis_enabled(fake_redis):
    from app.core import context as context_store
    from app.core.context import SessionContext

    context_store.clear_memory()
    item = SessionContext(session_id="s-l1", title="t")
    context_store._memory_put("s-l1", item)
    assert context_store._memory_get("s-l1") is None  # 开启 Redis（多 worker）时禁用 L1
    shared_state.reset_for_tests(None, initialized=True)
    context_store._memory_put("s-l1", item)
    assert context_store._memory_get("s-l1") is not None
