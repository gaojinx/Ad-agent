"""建议反馈闭环：点赞/点踩落库，回流到报告生成。

好评建议作为 few-shot 正例注入（按指标/关键词检索最相关的历史好评），
点踩的表述进负例，提示词明确"不要给出雷同表述"。数据库不可用时静默
降级为无回流，不影响主链路。
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

from sqlalchemy import text

from app.core import db

logger = logging.getLogger(__name__)

_TABLE = "suggestion_feedback"
# 回流规模上限：正例 3 条、负例 5 条，控制提示词体积
MAX_EXAMPLES = 3
MAX_NEGATIVES = 5
# 提示词段落字符上限
MAX_SECTION_CHARS = 500

_ensure_lock = threading.Lock()
_ensured = False


def _ensure_table() -> bool:
    """懒建表（本地/旧库无此表时自动补齐；失败则本进程内不再重试）。"""
    global _ensured
    if _ensured:
        return True
    with _ensure_lock:
        if _ensured:
            return True
        try:
            with db.get_rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                        "id BIGINT AUTO_INCREMENT PRIMARY KEY, "
                        "request_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "question VARCHAR(500) NOT NULL DEFAULT '', "
                        "answer TEXT NULL, "
                        "suggestions JSON NULL, "
                        "rating VARCHAR(8) NOT NULL, "
                        "reason VARCHAR(200) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "INDEX idx_rating_created (rating, created_at))"
                    )
                )
            _ensured = True
        except Exception as exc:
            logger.warning("反馈表初始化失败，反馈回流停用：%s", exc)
        return _ensured


def extract_suggestions(report: str) -> list[str]:
    """从报告 Markdown 里抽出建议条目（「**建议**」段下的 '- ' 列表）。"""
    text = str(report or "")
    if "**建议**" in text:
        text = text.split("**建议**", 1)[1]
    lines = [
        line.strip()[2:].strip()
        for line in text.splitlines()
        if line.strip().startswith("- ")
    ]
    return [line for line in lines if line][:4]


def save_feedback(
    *,
    request_id: str = "",
    question: str = "",
    answer: str = "",
    suggestions: list[str] | None = None,
    rating: str,
    reason: str = "",
) -> bool:
    """落一条反馈；rating 取 good/bad。失败静默（反馈不能影响主流程）。"""
    if rating not in {"good", "bad"}:
        return False
    if not _ensure_table():
        return False
    try:
        with db.get_rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} "
                    "(request_id, question, answer, suggestions, rating, reason) "
                    "VALUES (:request_id, :question, :answer, :suggestions, :rating, :reason)"
                ),
                {
                    "request_id": (request_id or "")[:64],
                    "question": (question or "")[:500],
                    "answer": (answer or "")[:2000],
                    "suggestions": json.dumps((suggestions or [])[:4], ensure_ascii=False),
                    "rating": rating,
                    "reason": (reason or "")[:200],
                },
            )
        return True
    except Exception as exc:
        logger.warning("反馈写入失败：%s", exc)
        return False


def _fetch(rating: str, limit: int) -> list[dict[str, Any]]:
    if not _ensure_table():
        return []
    try:
        with db.get_read_engine().connect() as conn:
            rows = (
                conn.execute(
                    text(  # noqa: S608 - 常量表名与白名单 rating
                        f"SELECT question, suggestions, reason FROM {_TABLE} "
                        "WHERE rating = :rating ORDER BY id DESC LIMIT :n"
                    ),
                    {"rating": rating, "n": limit * 4},
                )
                .mappings()
                .all()
            )
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            suggestions = json.loads(row["suggestions"] or "[]")
        except (TypeError, ValueError):
            suggestions = []
        out.append(
            {
                "question": str(row["question"] or ""),
                "suggestions": [str(item) for item in suggestions if str(item).strip()],
                "reason": str(row["reason"] or ""),
            }
        )
    return out


def _overlap(question: str, entry: dict[str, Any]) -> int:
    """历史反馈与当前问题的字符重合度（粗粒度即可，语料小）。"""
    text = (question or "") + "".join(entry.get("suggestions", []))
    chars = {char for char in entry.get("question", "") if "\u4e00" <= char <= "\u9fff"}
    return sum(1 for char in chars if char in text)


def select_examples(question: str) -> list[str]:
    """挑与当前问题最相关的历史好评建议，作为生成 few-shot。"""
    entries = [e for e in _fetch("good", MAX_EXAMPLES) if e["suggestions"]]
    entries.sort(key=lambda e: _overlap(question, e), reverse=True)
    picked: list[str] = []
    for entry in entries:
        for suggestion in entry["suggestions"]:
            if suggestion not in picked:
                picked.append(suggestion)
            if len(picked) >= MAX_EXAMPLES:
                return picked
    return picked


def recent_negatives() -> list[str]:
    """最近的点踩建议原文（去重），作为"避免雷同"负例。"""
    picked: list[str] = []
    for entry in _fetch("bad", MAX_NEGATIVES):
        for suggestion in entry["suggestions"]:
            if suggestion not in picked:
                picked.append(suggestion)
            if len(picked) >= MAX_NEGATIVES:
                return picked
    return picked


def prompt_sections(question: str) -> tuple[str, str]:
    """返回 (好评示例段, 负例段)，无内容时均为空字符串（不进提示词）。"""
    examples = select_examples(question)
    negatives = recent_negatives()
    good = (
        "用户好评的历史建议（风格参考，不要照抄）：\n"
        + "\n".join(f"- {item}" for item in examples)
        if examples
        else ""
    )
    bad = (
        "以下表述曾被用户点踩，不要给出雷同建议：\n"
        + "\n".join(f"- {item}" for item in negatives)
        if negatives
        else ""
    )
    if len(good) > MAX_SECTION_CHARS:
        good = good[:MAX_SECTION_CHARS]
    if len(bad) > MAX_SECTION_CHARS:
        bad = bad[:MAX_SECTION_CHARS]
    return good, bad


def stats() -> dict[str, Any]:
    """反馈统计（设置页/看板可用）。"""
    if not _ensure_table():
        return {"enabled": False, "good": 0, "bad": 0}
    try:
        with db.get_read_engine().connect() as conn:
            rows = conn.execute(
                text(f"SELECT rating, COUNT(*) AS n FROM {_TABLE} GROUP BY rating")
            ).mappings().all()
    except Exception:
        return {"enabled": False, "good": 0, "bad": 0}
    counts = {str(row["rating"]): int(row["n"]) for row in rows}
    return {
        "enabled": True,
        "good": counts.get("good", 0),
        "bad": counts.get("bad", 0),
    }
