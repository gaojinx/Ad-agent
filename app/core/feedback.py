"""建议反馈闭环：点赞/点踩落库，回流到报告生成。

好评建议作为 few-shot 正例注入（按指标/关键词检索最相关的历史好评），
点踩的表述进负例，提示词明确"不要给出雷同表述"。数据库不可用时静默
降级为无回流，不影响主链路。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from sqlalchemy import text

from app.core import db
from app.core.anomalies import to_float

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

# prompt_sections 短期缓存（30 秒）：同问句短时间内重复生成报告不重复查库；任何写操作立即失效
_PROMPT_TTL_SEC = 30.0
_prompt_cache: dict[str, tuple[float, tuple[str, str]]] = {}
_prompt_lock = threading.Lock()


def _invalidate_prompt_cache() -> None:
    with _prompt_lock:
        _prompt_cache.clear()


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
                        "advice_quality VARCHAR(16) NOT NULL DEFAULT '', "
                        "adopted VARCHAR(16) NOT NULL DEFAULT '', "
                        "outcome VARCHAR(16) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "INDEX idx_rating_created (rating, created_at))"
                    )
                )
                # 老库补列：owner_id（账号隔离）、建议评价/采纳/效果回填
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
                for column, ddl in (
                    ("advice_quality", "VARCHAR(16) NOT NULL DEFAULT '' AFTER reason"),
                    ("adopted", "VARCHAR(16) NOT NULL DEFAULT '' AFTER advice_quality"),
                    ("outcome", "VARCHAR(16) NOT NULL DEFAULT '' AFTER adopted"),
                ):
                    found = conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = DATABASE() AND table_name = :table "
                            "AND column_name = :column"
                        ),
                        {"table": _TABLE, "column": column},
                    ).fetchall()
                    if not found:
                        conn.execute(
                            text(f"ALTER TABLE {_TABLE} ADD COLUMN {column} {ddl}")
                        )
                # 老库/迁移脚本里 rating 曾是 TINYINT(1=好 0=差)，本模块按 good/bad 存，统一成字符串
                rating_type = conn.execute(
                    text(
                        "SELECT data_type FROM information_schema.columns "
                        "WHERE table_schema = DATABASE() AND table_name = :table "
                        "AND column_name = 'rating'"
                    ),
                    {"table": _TABLE},
                ).scalar()
                if rating_type and str(rating_type).lower() not in {"varchar", "char"}:
                    conn.execute(
                        text(
                            f"ALTER TABLE {_TABLE} "
                            "MODIFY COLUMN rating VARCHAR(8) NOT NULL DEFAULT 'good'"
                        )
                    )
                    conn.execute(
                        text(
                            f"UPDATE {_TABLE} SET rating = CASE rating "
                            "WHEN '1' THEN 'good' WHEN '0' THEN 'bad' ELSE 'good' END"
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
        _invalidate_prompt_cache()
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
                        f"SELECT question, suggestions, reason, advice_quality, adopted, outcome FROM {_TABLE} "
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
                "advice_quality": str(row["advice_quality"] or ""),
                "adopted": str(row["adopted"] or ""),
                "outcome": str(row["outcome"] or ""),
            }
        )
    return out


def _overlap(question: str, entry: dict[str, Any]) -> int:
    """历史反馈与当前问题的字符重合度（粗粒度即可，语料小）。"""
    text = (question or "") + "".join(entry.get("suggestions", []))
    chars = {char for char in entry.get("question", "") if "\u4e00" <= char <= "\u9fff"}
    return sum(1 for char in chars if char in text)


def select_examples(question: str) -> list[str]:
    """挑与当前问题最相关的历史好评建议，作为生成 few-shot。

    「已照做且效果变好」的优先，「照做后变差」的直接不进正例（避免把坏建议当范本）；
    被标注「太空泛/不适用」的也降权，保证 few-shot 越用越准。
    """
    entries = [
        e
        for e in _fetch("good", MAX_EXAMPLES)
        if e["suggestions"] and e.get("outcome") != "worse"
    ]
    def _score(entry: dict[str, Any]) -> int:
        score = _overlap(question, entry)
        if entry.get("adopted") == "yes" and entry.get("outcome") == "better":
            score += 50
        if entry.get("advice_quality") in {"vague", "irrelevant"}:
            score -= 30
        return score

    entries.sort(key=_score, reverse=True)
    picked: list[str] = []
    for entry in entries:
        for suggestion in entry["suggestions"]:
            if suggestion not in picked:
                picked.append(suggestion)
            if len(picked) >= MAX_EXAMPLES:
                return picked
    return picked


def recent_negatives() -> list[str]:
    """最近的点踩建议原文（去重）；被标注「太空泛/不适用」的优先当负例。"""
    picked: list[str] = []
    entries = _fetch("bad", MAX_NEGATIVES)
    entries.sort(key=lambda entry: 0 if entry.get("advice_quality") in {"vague", "irrelevant"} else 1)
    for entry in entries:
        for suggestion in entry["suggestions"]:
            if suggestion not in picked:
                picked.append(suggestion)
            if len(picked) >= MAX_NEGATIVES:
                return picked
    return picked


def prompt_sections(question: str) -> tuple[str, str]:
    """返回 (好评示例段, 负例段)；30 秒内相同问句直接复用上次结果。"""
    key = (question or "").strip()[:200]
    now = time.time()
    with _prompt_lock:
        hit = _prompt_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    value = _prompt_sections_uncached(question)
    with _prompt_lock:
        if len(_prompt_cache) > 256:
            _prompt_cache.clear()
        _prompt_cache[key] = (now + _PROMPT_TTL_SEC, value)
    return value


def _prompt_sections_uncached(question: str) -> tuple[str, str]:
    examples = select_examples(question)
    negatives = recent_negatives()
    # 照做后效果变差的建议：不是"表述雷同"问题，而是方向错了，单独提示不要重复
    harmful = [
        suggestion
        for entry in _fetch("good", MAX_NEGATIVES)
        if entry.get("outcome") == "worse"
        for suggestion in entry["suggestions"]
        if suggestion and suggestion not in negatives
    ][:MAX_NEGATIVES]
    good = (
        "用户好评的历史建议（风格参考，不要照抄）：\n"
        + "\n".join(f"- {item}" for item in examples)
        if examples
        else ""
    )
    bad_lines = [f"- {item}" for item in negatives]
    bad_lines += [f"- {item}" for item in harmful]
    bad = ""
    if bad_lines:
        bad = "以下表述曾被用户点踩或执行后效果变差，不要给出雷同建议：\n" + "\n".join(bad_lines)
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


ADVICE_QUALITIES = ("actionable", "vague", "irrelevant")
ADOPTED_VALUES = ("yes", "no")
OUTCOME_VALUES = ("better", "flat", "worse")


def stats() -> dict[str, Any]:
    """反馈统计（设置页/看板可用）：好评率 + 建议可执行率。"""
    empty = {
        "enabled": False,
        "good": 0,
        "bad": 0,
        "advice_total": 0,
        "actionable": 0,
        "vague": 0,
        "irrelevant": 0,
        "actionable_rate": None,
        "adopted": 0,
        "better": 0,
    }
    if not _ensure_table():
        return empty
    try:
        with db.get_read_engine().connect() as conn:
            row = (
                conn.execute(
                    text(
                        f"SELECT SUM(rating = 'good') AS good, SUM(rating = 'bad') AS bad, "
                        "SUM(advice_quality = 'actionable') AS actionable, "
                        "SUM(advice_quality = 'vague') AS vague, "
                        "SUM(advice_quality = 'irrelevant') AS irrelevant, "
                        "SUM(advice_quality <> '') AS advice_total, "
                        "SUM(adopted = 'yes') AS adopted, "
                        "SUM(outcome = 'better') AS better "
                        f"FROM {_TABLE}"
                    )
                )
                .mappings()
                .first()
            )
    except Exception:
        return empty
    if not row:
        return {**empty, "enabled": True}
    def _n(key: str) -> int:
        return int(to_float(row[key]) or 0)

    advice_total = _n("advice_total")
    actionable = _n("actionable")
    return {
        "enabled": True,
        "good": _n("good"),
        "bad": _n("bad"),
        "advice_total": advice_total,
        "actionable": actionable,
        "vague": _n("vague"),
        "irrelevant": _n("irrelevant"),
        "actionable_rate": round(actionable / advice_total, 4) if advice_total else None,
        "adopted": _n("adopted"),
        "better": _n("better"),
    }


def update_record(
    record_id: int,
    advice_quality: str | None = None,
    adopted: str | None = None,
    outcome: str | None = None,
) -> bool:
    """回填单条反馈的「建议评价 / 是否照做 / 实际效果」，空串表示清除。"""
    if not _ensure_table():
        return False
    fields: dict[str, str] = {}
    for name, value, allowed in (
        ("advice_quality", advice_quality, ADVICE_QUALITIES),
        ("adopted", adopted, ADOPTED_VALUES),
        ("outcome", outcome, OUTCOME_VALUES),
    ):
        if value is None:
            continue
        clean = str(value).strip()
        if clean and clean not in allowed:
            raise ValueError(f"{name} 取值非法：{clean}")
        fields[name] = clean
    if not fields:
        return False
    assignments = ", ".join(f"{name} = :{name}" for name in fields)
    try:
        with db.get_rw_engine().begin() as conn:
            result = conn.execute(
                text(f"UPDATE {_TABLE} SET {assignments} WHERE id = :record_id"),
                {**fields, "record_id": int(record_id)},
            )
            _invalidate_prompt_cache()
            return bool(result.rowcount)
    except Exception as exc:
        logger.warning("反馈回填失败：%s", exc)
        return False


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
                        "SELECT id, request_id, owner_id, question, answer, suggestions, rating, "
                        "reason, advice_quality, adopted, outcome, created_at "
                        f"FROM {_TABLE} {where}"
                        "ORDER BY id DESC LIMIT :limit OFFSET :offset"
                    ),
                    params,
                )
                .mappings()
                .all()
            )
    except Exception:
        return {**empty, **totals, "items": []}
    # 把提交反馈的账号 ID 翻成用户名，设置页直接展示「谁点的踩」
    users: dict[str, Any] = {}
    try:
        from app.core import auth as auth_store

        users = {str(user.id): user for user in auth_store.list_users()}
    except Exception:
        users = {}
    items: list[dict[str, Any]] = []
    # 多取一条用于判断是否还有下一页，避免额外 count 查询
    for row in rows[:limit]:
        try:
            suggestions = json.loads(row["suggestions"] or "[]")
        except (TypeError, ValueError):
            suggestions = []
        created = row["created_at"]
        owner_id = str(row.get("owner_id") or "")
        owner = users.get(owner_id)
        if owner_id == "local":
            owner_name = "本地用户"
            owner_role = ""
        elif owner is not None:
            owner_name = str(owner.username)
            owner_role = str(owner.role or "")
        elif owner_id:
            owner_name = "已删除账号"
            owner_role = ""
        else:
            owner_name = ""
            owner_role = ""
        items.append(
            {
                "id": int(row["id"]),
                "request_id": str(row["request_id"] or ""),
                "owner_id": owner_id,
                "owner_name": owner_name,
                "owner_role": owner_role,
                "question": str(row["question"] or ""),
                "answer": _clean_preview(str(row["answer"] or "")),
                "suggestions": [str(item) for item in suggestions if str(item).strip()][:4],
                "rating": str(row["rating"] or ""),
                "reason": str(row["reason"] or ""),
                "advice_quality": str(row["advice_quality"] or ""),
                "adopted": str(row["adopted"] or ""),
                "outcome": str(row["outcome"] or ""),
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
            _invalidate_prompt_cache()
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
            _invalidate_prompt_cache()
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
            _invalidate_prompt_cache()
            return int(result.rowcount or 0)
    except Exception:
        logger.warning("清空反馈失败 rating=%s", rating, exc_info=True)
        return 0

