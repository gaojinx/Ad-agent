"""轻量多轮会话上下文。

只保留最近几轮问题，用于把“那快手呢”这类追问补全成可分析的问题；
不保存完整结果，避免内存无限增长。
"""

from __future__ import annotations

import threading
import time
from typing import Any

_TTL_SECONDS = 3600
_MAX_TURNS = 5
_MAX_SESSIONS = 1000

# 追问标记：出现这些开头或没有指标词时，拼上上一轮问题
_FOLLOWUP_MARKERS = ("那", "呢", "这个", "它", "换成", "再看", "还有", "继续", "如果")
_METRIC_HINTS = (
    "消耗", "花费", "成本", "线索", "曝光", "点击", "转化", "成交",
    "roi", "cpl", "ctr", "cvr", "cpm", "日报", "异常", "预算", "素材", "创意",
)

_store: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()


def _cleanup(now: float) -> None:
    expired = [key for key, (ts, _) in _store.items() if now - ts > _TTL_SECONDS]
    for key in expired:
        _store.pop(key, None)
    while len(_store) > _MAX_SESSIONS:
        _store.pop(next(iter(_store)))


def get_history(session_id: str | None) -> list[dict[str, Any]]:
    if not session_id:
        return []
    with _lock:
        now = time.time()
        item = _store.get(session_id)
        if not item:
            return []
        ts, turns = item
        if now - ts > _TTL_SECONDS:
            _store.pop(session_id, None)
            return []
        return list(turns)


def append_turn(
    session_id: str | None,
    question: str,
    sql: str = "",
    columns: list[str] | None = None,
) -> None:
    if not session_id:
        return
    with _lock:
        now = time.time()
        _, turns = _store.get(session_id, (now, []))
        # 记录上一轮 SQL 与结果维度列，供追问改写参考
        turn = {
            "question": question,
            "sql": sql,
            "columns": [str(column) for column in (columns or [])][:20],
        }
        turns = [*turns, turn][-_MAX_TURNS:]
        _store[session_id] = (now, turns)
        _cleanup(now)


def compose_question(session_id: str | None, question: str) -> str:
    history = get_history(session_id)
    if not history:
        return question

    text = question.strip()
    is_followup = text.startswith(_FOLLOWUP_MARKERS) or (
        len(text) <= 12 and not any(hint in text.lower() for hint in _METRIC_HINTS)
    )
    if not is_followup:
        return question
    return f"上一轮问题：{history[-1]['question']}；本轮追问：{text}"


def clear() -> None:
    with _lock:
        _store.clear()
