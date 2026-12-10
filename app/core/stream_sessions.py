"""对话流式会话：后台执行 + 断线续传。

HTTP 连接只负责消费事件，真正的 Agent 执行跑在独立线程里。客户端断线后
用同一个 request_id 重连即可从 Last-Event-ID 继续，不会重新跑一遍模型。
会话保存在进程内，适合当前单进程部署；多 worker 需要换成 Redis/DB 存储。
"""

from __future__ import annotations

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


class StreamCancelled(Exception):
    """客户端主动停止生成。"""


@dataclass
class StreamSession:
    id: str
    fingerprint: str
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    error: str | None = None
    cancelled: bool = False
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    _condition: threading.Condition = field(default_factory=threading.Condition, repr=False)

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

    def cancel(self) -> None:
        with self._condition:
            self.cancelled = True
            self._condition.notify_all()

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
    ) -> StreamSession:
        """取得已有会话，或启动一个后台生产线程。

        相同 stream_id 但请求内容不同时拒绝，避免把上一次回答续到新问题。
        """
        stream_id = (stream_id or "").strip() or uuid.uuid4().hex
        with self._lock:
            self._cleanup_locked()
            existing = self._sessions.get(stream_id)
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise ValueError("request_id 已被其他请求占用，请换一个 request_id")
                return existing
            if len(self._sessions) >= self.max_sessions:
                raise RuntimeError("并发对话过多，请稍后重试")

            session = StreamSession(id=stream_id, fingerprint=fingerprint)
            self._sessions[stream_id] = session
            thread = threading.Thread(
                target=self._run,
                args=(session, producer),
                name=f"chat-stream-{stream_id[:8]}",
                daemon=True,
            )
            thread.start()
            return session

    @staticmethod
    def _run(
        session: StreamSession,
        producer: Callable[[StreamSession], Iterable[dict[str, Any]]],
    ) -> None:
        try:
            for event in producer(session):
                if session.cancelled:
                    break
                session.append(event)
            if session.cancelled:
                session.append({"type": "error", "message": "已停止生成"})
        except Exception as exc:  # pragma: no cover - 由具体请求路径覆盖
            logger.exception("chat stream failed request_id=%s", session.id)
            session.append({"type": "error", "message": f"Agent 执行失败：{exc}"})
        finally:
            session.finish()

    def get(self, stream_id: str) -> StreamSession | None:
        with self._lock:
            return self._sessions.get(stream_id)

    def cancel(self, stream_id: str) -> bool:
        session = self.get(stream_id)
        if session is None:
            return False
        session.cancel()
        return True


stream_registry = StreamRegistry()
