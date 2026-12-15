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

_PREVIEW_NOISE = ("**", "#", "---", "```", "|")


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
                        "owner_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "question VARCHAR(500) NOT NULL DEFAULT '', "
                        "answer TEXT NULL, "
                        "suggestions JSON NULL, "
                        "rating VARCHAR(8) NOT NULL, "
                        "reason VARCHAR(200) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "INDEX idx_rating_created (rating, created_at))"
                    )
                )
                # 老库补 owner_id：撤回答反馈时按账号隔离，避免越权删除他人记录
                exists = conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = DATABASE() AND table_name = :table "
                        "AND column_name = 'owner_id'"
                    ),
                    {"table": _TABLE},
                ).fetchall()
                if not exists:
                    conn.execute(
                        text(
                            f"ALTER TABLE {_TABLE} "
                            "ADD COLUMN owner_id VARCHAR(64) NOT NULL DEFAULT '' AFTER request_id"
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
    owner_id: str = "",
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
                    "(request_id, owner_id, question, answer, suggestions, rating, reason) "
                    "VALUES (:request_id, :owner_id, :question, :answer, :suggestions, "
                    ":rating, :reason)"
                ),
                {
                    "request_id": (request_id or "")[:64],
                    "owner_id": (owner_id or "")[:64],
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


def _clean_preview(answer: str, limit: int = 120) -> str:
    """把 Markdown 回答压成一行纯文本摘要，供设置页列表展示。"""
    lines: list[str] = []
    for raw in (answer or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(_PREVIEW_NOISE):
            continue
        line = line.replace("**", "").replace("|", " ").strip()
        if line:
            lines.append(line)
        if sum(len(item) for item in lines) >= limit:
            break
    text_out = " ".join(lines)
    return text_out[:limit]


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


def list_records(
    rating: str = "", limit: int = 20, offset: int = 0, keyword: str = ""
) -> dict[str, Any]:
    """分页读取反馈明细，供设置页「回答反馈」查看。

    rating 只接受 good/bad，其余按全部处理；keyword 支持粘贴追踪码或问题片段
    检索（追踪码精确匹配优先）；统计值始终是全量，不受筛选影响。
    """
    empty: dict[str, Any] = {
        "enabled": False,
        "total": 0,
        "good": 0,
        "bad": 0,
        "items": [],
        "has_more": False,
    }
    if not _ensure_table():
        return empty
    rating = rating if rating in {"good", "bad"} else ""
    limit = max(1, min(int(limit or 20), 100))
    offset = max(0, int(offset or 0))
    conditions: list[str] = []
    params: dict[str, Any] = {"limit": limit + 1, "offset": offset}
    if rating:
        conditions.append("rating = :rating")
        params["rating"] = rating
    key = (keyword or "").strip()[:120]
    if key:
        conditions.append("(request_id = :exact OR request_id LIKE :like OR question LIKE :like)")
        params["exact"] = key
        params["like"] = f"%{key}%"
    where = f"WHERE {' AND '.join(conditions)} " if conditions else ""
    totals = stats()
    matched = 0
    try:
        with db.get_read_engine().connect() as conn:
            if key:
                # 检索时返回命中条数，页面上的「共 N 条」才不会跟列表对不上
                matched = int(
                    conn.execute(
                        text(f"SELECT COUNT(*) FROM {_TABLE} {where}"),
                        {k: v for k, v in params.items() if k in {"exact", "like", "rating"}},
                    ).scalar()
                    or 0
                )
            rows = (
                conn.execute(
                    text(  # noqa: S608 - 常量表名，rating 走白名单
                        "SELECT id, request_id, question, answer, suggestions, rating, "
                        f"reason, created_at FROM {_TABLE} {where}"
                        "ORDER BY id DESC LIMIT :limit OFFSET :offset"
                    ),
                    params,
                )
                .mappings()
                .all()
            )
    except Exception:
        return {**empty, **totals, "items": []}
    items: list[dict[str, Any]] = []
    # 多取一条用于判断是否还有下一页，避免额外 count 查询
    for row in rows[:limit]:
        try:
            suggestions = json.loads(row["suggestions"] or "[]")
        except (TypeError, ValueError):
            suggestions = []
        created = row["created_at"]
        items.append(
            {
                "id": int(row["id"]),
                "request_id": str(row["request_id"] or ""),
                "question": str(row["question"] or ""),
                "answer": _clean_preview(str(row["answer"] or "")),
                "suggestions": [str(item) for item in suggestions if str(item).strip()][:4],
                "rating": str(row["rating"] or ""),
                "reason": str(row["reason"] or ""),
                "created_at": created.strftime("%Y-%m-%d %H:%M:%S")
                if hasattr(created, "strftime")
                else str(created or ""),
            }
        )
    return {
        **totals,
        "total": matched if key else int(totals.get("good", 0)) + int(totals.get("bad", 0)),
        "items": items,
        "has_more": len(rows) > limit,
    }


def delete_record(record_id: int) -> bool:
    """删除单条反馈，返回是否真的删到了记录。

    删除会同时移除该条的回流作用：好评不再作为正例、点踩不再进负例。
    """
    if not _ensure_table():
        return False
    try:
        with db.get_rw_engine().begin() as conn:
            result = conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE id = :id"), {"id": int(record_id)}
            )
            return int(result.rowcount or 0) > 0
    except Exception:
        logger.warning("删除反馈失败 id=%s", record_id, exc_info=True)
        return False


def delete_by_request(request_id: str, owner_id: str = "") -> int:
    """撤回答反馈：按 request_id（可限定账号）删除，返回删除条数。

    用户取消点赞/点踩时调用，保证服务端旧评分不会残留。
    """
    key = (request_id or "").strip()
    if not key or not _ensure_table():
        return 0
    try:
        sql = f"DELETE FROM {_TABLE} WHERE request_id = :rid"
        params: dict[str, Any] = {"rid": key}
        if owner_id:
            sql += " AND owner_id = :owner"
            params["owner"] = owner_id
        with db.get_rw_engine().begin() as conn:
            result = conn.execute(text(sql), params)
            return int(result.rowcount or 0)
    except Exception:
        logger.warning("撤回答反馈失败 request_id=%s", key, exc_info=True)
        return 0


def clear_records(rating: str) -> int:
    """按评分清空反馈记录，返回删除条数；rating 仅接受 good/bad。"""
    if rating not in {"good", "bad"} or not _ensure_table():
        return 0
    try:
        with db.get_rw_engine().begin() as conn:
            result = conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE rating = :rating"), {"rating": rating}
            )
            return int(result.rowcount or 0)
    except Exception:
        logger.warning("清空反馈失败 rating=%s", rating, exc_info=True)
        return 0

