"""请求级流式事件总线。

Agent 节点在模型吐 token 时，通过本模块把 thinking / content / tool 事件
直接投递给正在消费 SSE 的会话，不需要节点感知 HTTP 层。

只有 /chat/stream 的 producer 会 bind 一个 sink；普通 /chat、定时任务、
测试等入口没有绑定，所有 emit 都是空操作，节点行为与原先完全一致。
"""

from __future__ import annotations

import contextvars
import re
from typing import Any, Callable

Sink = Callable[[dict[str, Any]], None]

_sink: contextvars.ContextVar[Sink | None] = contextvars.ContextVar(
    "ad_stream_sink", default=None
)


def bind(sink: Sink):
    """绑定本轮事件的接收方；返回 token，用于 finally 里 unbind。"""
    return _sink.set(sink)


def unbind(token: Any) -> None:
    try:
        _sink.reset(token)
    except (ValueError, LookupError):  # pragma: no cover - 跨上下文重置时兜底
        _sink.set(None)


def active() -> bool:
    """当前是否有流式消费方；节点用它决定走流式还是普通调用。"""
    return _sink.get() is not None


def emit(event: dict[str, Any]) -> None:
    sink = _sink.get()
    if sink is None:
        return
    try:
        sink(event)
    except Exception:  # 消费端（HTTP 连接）已断开：不能影响节点继续执行
        pass


def thinking(text: str) -> None:
    if text:
        emit({"type": "thinking", "text": text})


def content(text: str) -> None:
    if text:
        emit({"type": "content", "text": text})


def reset() -> None:
    """重试/降级时要求前端丢弃已渲染的流式正文。"""
    emit({"type": "reset"})


def tool(
    name: str,
    *,
    call_id: str = "",
    args: str = "",
    status: str = "running",
    summary: str = "",
) -> None:
    emit(
        {
            "type": "tool",
            "id": call_id or name,
            "name": name,
            "args": args[:300],
            "status": status,
            "summary": summary[:300],
        }
    )


_ANSWER_KEY = re.compile(r'"answer"\s*:\s*"')
_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    '"': '"',
    "\\": "\\",
    "/": "/",
}


class JsonAnswerStreamer:
    """从流式 JSON 里增量抽取 answer 字段，边收边吐正文。

    报告生成节点用 JSON 模式（answer/suggestions 两个字段），不能直接把
    token 当正文渲染；这里只把 answer 字符串的内容解出来，括号、键名和
    转义都在内部消化，前端拿到的仍是干净的 Markdown 片段。
    """

    def __init__(self) -> None:
        self.buffer = ""
        self.answer = ""
        self._start = -1
        self._pos = 0
        self._closed = False

    def feed(self, chunk: str) -> str:
        """喂入一段原始 token，返回本次新增的可展示正文（无新增为空串）。"""
        if not chunk:
            return ""
        self.buffer += chunk
        if self._start < 0:
            found = _ANSWER_KEY.search(self.buffer)
            if not found:
                return ""
            self._start = self._pos = found.end()
        if self._closed:
            return ""
        out: list[str] = []
        raw = self.buffer
        index = self._pos
        while index < len(raw):
            char = raw[index]
            if char == "\\":
                # 转义序列可能被 token 边界切断：等到齐了再解析
                if index + 1 >= len(raw):
                    break
                nxt = raw[index + 1]
                if nxt == "u":
                    if index + 6 > len(raw):
                        break
                    try:
                        out.append(chr(int(raw[index + 2 : index + 6], 16)))
                    except ValueError:
                        pass
                    index += 6
                    continue
                out.append(_ESCAPES.get(nxt, nxt))
                index += 2
                continue
            if char == '"':
                index += 1
                self._closed = True
                break
            out.append(char)
            index += 1
        self._pos = index
        text = "".join(out)
        if text:
            self.answer += text
        return text
