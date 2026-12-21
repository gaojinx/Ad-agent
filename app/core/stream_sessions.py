"""对话流式会话：后台执行 + 断线续传。

HTTP 连接只负责消费事件，真正的 Agent 执行跑在独立线程里。客户端断线后
用同一个 request_id 重连即可从 Last-Event-ID 继续，不会重新跑一遍模型。

两种存储后端：
- 未配置 REDIS_URL：会话保存在进程内（单 worker 部署，零外部依赖）；
- 配置 REDIS_URL：事件与状态写入 Redis（List + Hash），producer 线程仍固定在创建
  会话的 worker，任何 worker 都能消费/续传/取消，支持多 worker 横向扩展。
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

# 完成后保留一段时间的会话，容忍客户端在网络抖动后重连
DEFAULT_TTL_SEC = 15 * 60
DEFAULT_MAX_SESSIONS = 128
# Redis 模式下运行中会话的键过期时间上限（远大于单轮硬超时，防孤儿键常驻）
_ACTIVE_TTL_SEC = 2 * 3600
_ACTIVE_SET = "ad:streams:active"
# 同进程内 producer 与消费端之间的即时唤醒条件变量（跨 worker 消费端走短轮询）
_LOCAL_CONDS: dict[str, threading.Condition] = {}
_LOCAL_CONDS_LOCK = threading.Lock()


def _local_cond(stream_id: str) -> threading.Condition | None:
    with _LOCAL_CONDS_LOCK:
        return _LOCAL_CONDS.get(stream_id)


def _register_cond(stream_id: str) -> threading.Condition:
    cond = threading.Condition()
    with _LOCAL_CONDS_LOCK:
        _LOCAL_CONDS[stream_id] = cond
    return cond


def _drop_cond(stream_id: str) -> None:
    with _LOCAL_CONDS_LOCK:
        _LOCAL_CONDS.pop(stream_id, None)


def _notify_local(stream_id: str) -> None:
    cond = _local_cond(stream_id)
    if cond is not None:
        with cond:
            cond.notify_all()


class StreamCancelled(Exception):
    """客户端主动停止生成。"""


@dataclass
class StreamSession:
    id: str
    fingerprint: str
    # 会话归属主体（认证用户 ID / 单机设备 ID）：取消、状态查询与重连时校验，防越权
    owner_id: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    error: str | None = None
    cancelled: bool = False
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # 单轮回复的硬截止时间戳（秒）；None 表示不限时
    deadline: float | None = None
    timed_out: bool = False
    # 超时收尾回调（由入口传入，只允许执行一次）
    timeout_handler: Callable[[StreamSession], dict[str, Any]] | None = field(
        default=None, repr=False
    )
    _closing: bool = field(default=False, repr=False)
    # 超时看门狗线程；会话正常结束/超时收口后必须 cancel，避免 Timer 线程常驻到 deadline
    _timer: threading.Timer | None = field(default=None, repr=False, compare=False)
    _condition: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def _stop_timer(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001 - 取消失败不影响会话收尾
                pass

    @property
    def count(self) -> int:
        with self._condition:
            return len(self.events)

    def append(self, event: dict[str, Any]) -> None:
        with self._condition:
            if self.done:
                return
            self.events.append(event)
            self.updated_at = time.time()
            self._condition.notify_all()

    def finish(self, error: str | None = None) -> None:
        with self._condition:
            self.done = True
            if error:
                self.error = error
            self.updated_at = time.time()
            self._condition.notify_all()
        self._stop_timer()

    def cancel(self) -> None:
        with self._condition:
            self.cancelled = True
            self._condition.notify_all()

    def begin_timeout_close(self) -> bool:
        """占位触发超时收口：看门狗与 producer 收尾线程之间只允许一个执行回调。"""
        with self._condition:
            if self.done or self._closing:
                return False
            self._closing = True
            return True

    def expire_timeout(self, event: dict[str, Any]) -> bool:
        """超时收口：只生效一次；producer 之后产生的事件与收尾一律丢弃。"""
        with self._condition:
            if self.done:
                return False
            self.timed_out = True
            self.cancelled = True
            self.events.append(event)
            self.done = True
            self.updated_at = time.time()
            self._condition.notify_all()
        self._stop_timer()
        return True

    def wait_after(self, after: int, timeout: float = 15.0) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
        """返回 (seq, event) 列表和是否已完成；seq 从 1 开始。"""
        with self._condition:
            if len(self.events) <= after and not self.done:
                self._condition.wait(timeout)
            batch = [
                (index + 1, event)
                for index, event in enumerate(self.events)
                if index >= after
            ]
            return batch, self.done


class RedisStreamSession:
    """Redis 共享的流式会话，接口与 StreamSession 对齐。

    数据布局：
    - ``ad:stream:{id}``          Hash：fingerprint/done/cancelled/timed_out/error/deadline/...
    - ``ad:stream:{id}:events``   List：事件 JSON（seq = 列表下标 + 1）
    - ``ad:stream:{id}:close``    超时收口互斥标记（SET NX）
    - ``ad:streams:active``       Set：运行中的 stream_id，用于并发会话数上限

    producer 线程只在创建会话的 worker 上运行；其它 worker 的消费端通过短轮询
    读取事件（同进程内由本地 Condition 即时唤醒，延迟与进程内实现一致）。
    """

    _POLL_SEC = 0.15
    _CANCEL_CACHE_SEC = 0.2

    def __init__(
        self,
        client: Any,
        stream_id: str,
        fingerprint: str,
        ttl_sec: float = DEFAULT_TTL_SEC,
        *,
        deadline: float | None = None,
        timeout_handler: Callable[["RedisStreamSession"], dict[str, Any]] | None = None,
        local_producer: bool = False,
        owner_id: str = "",
    ) -> None:
        self._client = client
        self.id = stream_id
        self.fingerprint = fingerprint
        self.owner_id = owner_id
        self._ttl_sec = ttl_sec
        self.deadline = deadline
        self.timeout_handler = timeout_handler
        self._meta_key = f"ad:stream:{stream_id}"
        self._events_key = f"ad:stream:{stream_id}:events"
        self._close_key = f"ad:stream:{stream_id}:close"
        self._local_producer = local_producer
        self._cancel_cache: bool | None = None
        self._cancel_cache_at = 0.0
        self._timer: threading.Timer | None = None

    def _stop_timer(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass

    # ---------- 内部工具 ----------
    def _meta(self) -> dict[str, str]:
        raw = self._client.hgetall(self._meta_key) or {}
        return {str(key): value for key, value in raw.items()}

    def _flag(self, meta: dict[str, str], name: str) -> bool:
        return str(meta.get(name) or "0") == "1"

    def _active_ttl(self) -> int:
        if self.deadline:
            return max(_ACTIVE_TTL_SEC, int(self.deadline - time.time()) + 600)
        return _ACTIVE_TTL_SEC

    @staticmethod
    def _dumps(event: dict[str, Any]) -> str:
        return json.dumps(event, ensure_ascii=False, default=str)

    def _touch(self, ttl: int | None = None) -> None:
        ttl_value = int(ttl if ttl is not None else self._active_ttl())
        self._client.expire(self._meta_key, ttl_value)
        self._client.expire(self._events_key, ttl_value)

    def _notify(self) -> None:
        _notify_local(self.id)

    # ---------- 与 StreamSession 对齐的接口 ----------
    @property
    def count(self) -> int:
        return int(self._client.llen(self._events_key) or 0)

    @property
    def done(self) -> bool:
        return self._flag(self._meta(), "done")

    @property
    def timed_out(self) -> bool:
        return self._flag(self._meta(), "timed_out")

    @property
    def error(self) -> str | None:
        value = self._meta().get("error")
        return str(value) if value else None

    @property
    def cancelled(self) -> bool:
        now = time.monotonic()
        if self._cancel_cache is not None and now - self._cancel_cache_at < self._CANCEL_CACHE_SEC:
            return self._cancel_cache
        value = self._flag(self._meta(), "cancelled")
        self._cancel_cache = value
        self._cancel_cache_at = now
        return value

    def append(self, event: dict[str, Any]) -> None:
        if self.done:
            return
        self._client.rpush(self._events_key, self._dumps(event))
        self._client.hset(self._meta_key, "updated_at", str(time.time()))
        self._touch()
        self._notify()

    def cancel(self) -> None:
        self._client.hset(self._meta_key, "cancelled", "1")
        self._cancel_cache = True
        self._cancel_cache_at = time.monotonic()
        self._notify()

    def finish(self, error: str | None = None) -> None:
        if self.done:
            self._touch(int(self._ttl_sec))
            _drop_cond(self.id)
            self._stop_timer()
            return
        mapping = {"done": "1", "updated_at": str(time.time())}
        if error:
            mapping["error"] = error
        self._client.hset(self._meta_key, mapping=mapping)
        self._client.srem(_ACTIVE_SET, self.id)
        self._touch(int(self._ttl_sec))
        self._notify()
        _drop_cond(self.id)
        self._stop_timer()

    def begin_timeout_close(self) -> bool:
        """超时收口占位：看门狗 / producer / 消费端兜底之间只允许一个执行收尾。"""
        if self.done:
            return False
        claimed = self._client.set(self._close_key, "1", nx=True, ex=max(60, int(self._ttl_sec)))
        return bool(claimed)

    def expire_timeout(self, event: dict[str, Any]) -> bool:
        if self.done:
            return False
        self._client.rpush(self._events_key, self._dumps(event))
        self._client.hset(
            self._meta_key,
            mapping={
                "done": "1",
                "timed_out": "1",
                "cancelled": "1",
                "updated_at": str(time.time()),
            },
        )
        self._client.srem(_ACTIVE_SET, self.id)
        self._touch(int(self._ttl_sec))
        self._notify()
        _drop_cond(self.id)
        self._stop_timer()
        return True

    def _read(self, after: int) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
        raw_events = self._client.lrange(self._events_key, after, after + 99) or []
        meta = self._meta()
        done = self._flag(meta, "done")
        if not done and not meta:
            # 会话已过期被清理：按完成处理，避免消费端无限等待
            return [], True
        if not done:
            # 创建者进程崩溃兜底：过了 deadline 仍没有 done，由消费端补齐超时收口
            try:
                deadline = float(meta.get("deadline") or 0)
            except (TypeError, ValueError):
                deadline = 0.0
            if deadline and time.time() > deadline + 3.0:
                if self.begin_timeout_close():
                    self.expire_timeout(
                        {"type": "error", "message": "本轮处理超时，请回复「继续」重试"}
                    )
                    raw_events = self._client.lrange(self._events_key, after, after + 99) or []
                    done = True
        batch: list[tuple[int, dict[str, Any]]] = []
        for offset, raw in enumerate(raw_events):
            try:
                event = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(event, dict):
                batch.append((after + offset + 1, event))
        return batch, done

    def wait_after(self, after: int, timeout: float = 15.0) -> tuple[list[tuple[int, dict[str, Any]]], bool]:
        after = max(0, int(after or 0))
        deadline_at = time.time() + max(0.0, float(timeout))
        while True:
            batch, done = self._read(after)
            if batch or done:
                return batch, done
            remaining = deadline_at - time.time()
            if remaining <= 0:
                return [], False
            cond = _local_cond(self.id)
            if cond is not None:
                with cond:
                    cond.wait(min(0.25, remaining))
            else:
                time.sleep(min(self._POLL_SEC, remaining))


class StreamRegistry:
    def __init__(self, ttl_sec: float = DEFAULT_TTL_SEC, max_sessions: int = DEFAULT_MAX_SESSIONS):
        self.ttl_sec = ttl_sec
        self.max_sessions = max_sessions
        self._sessions: dict[str, StreamSession] = {}
        self._lock = threading.Lock()

    def _cleanup_locked(self) -> None:
        now = time.time()
        expired = [
            key
            for key, session in self._sessions.items()
            if session.done and now - session.updated_at > self.ttl_sec
        ]
        for key in expired:
            self._sessions.pop(key, None)

        if len(self._sessions) < self.max_sessions:
            return
        finished = sorted(
            (item for item in self._sessions.items() if item[1].done),
            key=lambda item: item[1].updated_at,
        )
        for key, _ in finished:
            self._sessions.pop(key, None)
            if len(self._sessions) < self.max_sessions:
                break

    def get_or_start(
        self,
        stream_id: str,
        fingerprint: str,
        producer: Callable[[StreamSession], Iterable[dict[str, Any]]],
        *,
        timeout_sec: float = 0,
        on_timeout: Callable[[StreamSession], dict[str, Any]] | None = None,
        owner_id: str = "",
    ) -> StreamSession:
        """取得已有会话，或启动一个后台生产线程。

        相同 stream_id 但请求内容不同时拒绝，避免把上一次回答续到新问题。
        timeout_sec > 0 时给本轮加硬超时：到点由看门狗立即收口并追加
        on_timeout 生成的收尾事件（通常是带超时说明的 done 事件）。
        """
        stream_id = (stream_id or "").strip() or uuid.uuid4().hex
        from app.core import shared_state

        redis_client = shared_state.get_redis()
        if redis_client is not None:
            try:
                return self._get_or_start_redis(
                    redis_client,
                    stream_id,
                    fingerprint,
                    producer,
                    timeout_sec=timeout_sec,
                    on_timeout=on_timeout,
                    owner_id=owner_id,
                )
            except (ValueError, RuntimeError):
                raise
            except Exception as exc:  # noqa: BLE001 - Redis 故障时降级为进程内会话
                logger.warning("Redis 流式会话不可用，回退进程内：%s", exc)
        with self._lock:
            self._cleanup_locked()
            existing = self._sessions.get(stream_id)
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise ValueError("request_id 已被其他请求占用，请换一个 request_id")
                if existing.owner_id and owner_id and existing.owner_id != owner_id:
                    raise ValueError("request_id 已被其他请求占用，请换一个 request_id")
                return existing
            if len(self._sessions) >= self.max_sessions:
                raise RuntimeError("并发对话过多，请稍后重试")

            deadline = (
                time.time() + float(timeout_sec)
                if timeout_sec and float(timeout_sec) > 0
                else None
            )
            session = StreamSession(
                id=stream_id,
                fingerprint=fingerprint,
                owner_id=owner_id,
                deadline=deadline,
                timeout_handler=on_timeout,
            )
            self._sessions[stream_id] = session
            if deadline is not None:
                timer = threading.Timer(
                    max(0.0, deadline - time.time()),
                    self._expire,
                    args=(session, on_timeout),
                )
                timer.daemon = True
                session._timer = timer
                timer.start()
            thread = threading.Thread(
                target=self._run,
                args=(session, producer),
                name=f"chat-stream-{stream_id[:8]}",
                daemon=True,
            )
            thread.start()
            return session

    def _get_or_start_redis(
        self,
        client: Any,
        stream_id: str,
        fingerprint: str,
        producer: Callable[[Any], Iterable[dict[str, Any]]],
        *,
        timeout_sec: float = 0,
        on_timeout: Callable[[Any], dict[str, Any]] | None = None,
        owner_id: str = "",
    ) -> RedisStreamSession:
        """Redis 后端：跨 worker 原子地「取已有会话或新建并启动 producer」。"""
        meta_key = f"ad:stream:{stream_id}"
        events_key = f"ad:stream:{stream_id}:events"
        lock_key = f"ad:stream:{stream_id}:lock"
        token = uuid.uuid4().hex
        acquired = False
        for _ in range(40):
            if client.set(lock_key, token, nx=True, px=5000):
                acquired = True
                break
            time.sleep(0.05)
        if not acquired:
            raise RuntimeError("流式会话正在初始化，请稍后重试")
        try:
            meta = client.hgetall(meta_key) or {}
            if meta:
                if str(meta.get("fingerprint") or "") != fingerprint:
                    raise ValueError("request_id 已被其他请求占用，请换一个 request_id")
                stored_owner = str(meta.get("owner_id") or "")
                if stored_owner and owner_id and stored_owner != owner_id:
                    raise ValueError("request_id 已被其他请求占用，请换一个 request_id")
                # 已有会话：重连只取状态，不重跑 producer
                return RedisStreamSession(
                    client,
                    stream_id,
                    fingerprint,
                    ttl_sec=self.ttl_sec,
                    owner_id=stored_owner,
                )

            # 清理 active 集合里已过期（meta 键不存在）的残留 id 后再判断容量
            alive = 0
            for sid in client.smembers(_ACTIVE_SET) or set():
                if client.exists(f"ad:stream:{sid}"):
                    alive += 1
                else:
                    client.srem(_ACTIVE_SET, sid)
            if alive >= self.max_sessions:
                raise RuntimeError("并发对话过多，请稍后重试")

            now = time.time()
            deadline = (
                now + float(timeout_sec) if timeout_sec and float(timeout_sec) > 0 else None
            )
            client.hset(
                meta_key,
                mapping={
                    "fingerprint": fingerprint,
                    "done": "0",
                    "cancelled": "0",
                    "timed_out": "0",
                    "error": "",
                    "owner_id": owner_id,
                    "created_at": str(now),
                    "updated_at": str(now),
                    "deadline": str(deadline or ""),
                },
            )
            client.sadd(_ACTIVE_SET, stream_id)
            active_ttl = max(_ACTIVE_TTL_SEC, int(deadline - now) + 600 if deadline else 0)
            client.expire(meta_key, active_ttl)
            client.expire(events_key, active_ttl)
            session = RedisStreamSession(
                client,
                stream_id,
                fingerprint,
                ttl_sec=self.ttl_sec,
                deadline=deadline,
                timeout_handler=on_timeout,
                local_producer=True,
                owner_id=owner_id,
            )
        finally:
            try:
                if client.get(lock_key) == token:
                    client.delete(lock_key)
            except Exception:  # noqa: BLE001 - 锁 5 秒自动过期，释放失败无影响
                pass

        _register_cond(stream_id)
        if deadline is not None:
            timer = threading.Timer(
                max(0.0, deadline - time.time()),
                self._expire,
                args=(session, on_timeout),
            )
            timer.daemon = True
            session._timer = timer
            timer.start()
        thread = threading.Thread(
            target=self._run,
            args=(session, producer),
            name=f"chat-stream-{stream_id[:8]}",
            daemon=True,
        )
        thread.start()
        return session

    @staticmethod
    def _expire(
        session: StreamSession | RedisStreamSession,
        on_timeout: Callable[[Any], dict[str, Any]] | None,
    ) -> None:
        # 抢到收口权的线程才执行回调，避免看门狗与 producer 收尾各跑一遍
        if not session.begin_timeout_close():
            return
        try:
            event = (
                on_timeout(session)
                if on_timeout is not None
                else {"type": "error", "message": "本轮处理超时，请回复「继续」重试"}
            )
        except Exception as exc:  # pragma: no cover - 收口回调异常兜底
            logger.exception("chat stream timeout finalize failed request_id=%s", session.id)
            event = {
                "type": "error",
                "message": f"本轮处理超时，请回复「继续」重试（收尾失败：{exc}）",
            }
        session.expire_timeout(event)

    @staticmethod
    def _run(
        session: StreamSession,
        producer: Callable[[StreamSession], Iterable[dict[str, Any]]],
    ) -> None:
        gen = producer(session)
        try:
            for event in gen:
                if session.cancelled:
                    break
                session.append(event)
            if session.cancelled and not session.timed_out:
                session.append({"type": "error", "message": "已停止生成"})
        except Exception:  # pragma: no cover - 由具体请求路径覆盖
            logger.exception("chat stream failed request_id=%s", session.id)
            # 内部异常细节只进日志，不向前端回传（可能含 SQL/DSN 等实现信息）
            session.append({"type": "error", "message": "Agent 执行失败，请稍后重试"})
        finally:
            try:
                gen.close()
            except Exception:  # pragma: no cover - 关闭生成器失败不影响收尾
                pass
            # 已过截止时间但看门狗尚未触发（如节点边界止损先退出）：在这里补齐超时收口
            if (
                not session.done
                and not session.cancelled
                and session.deadline is not None
                and time.time() >= session.deadline
            ):
                StreamRegistry._expire(session, session.timeout_handler)
            session.finish()

    def get(self, stream_id: str) -> StreamSession | RedisStreamSession | None:
        from app.core import shared_state

        client = shared_state.get_redis()
        if client is not None:
            try:
                meta = client.hgetall(f"ad:stream:{stream_id}") or {}
                if not meta:
                    return None
                return RedisStreamSession(
                    client,
                    stream_id,
                    str(meta.get("fingerprint") or ""),
                    ttl_sec=self.ttl_sec,
                    owner_id=str(meta.get("owner_id") or ""),
                )
            except Exception as exc:  # noqa: BLE001 - Redis 异常回退进程内
                logger.warning("Redis 读取流式会话失败，回退进程内：%s", exc)
        with self._lock:
            return self._sessions.get(stream_id)

    def cancel(self, stream_id: str, owner_id: str = "") -> bool:
        session = self.get(stream_id)
        if session is None:
            return False
        session_owner = str(getattr(session, "owner_id", "") or "")
        if owner_id and session_owner and session_owner != owner_id:
            return False
        session.cancel()
        return True


stream_registry = StreamRegistry()
