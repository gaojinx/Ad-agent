"""结构化会话上下文管理。

取代旧的 session.py 字符串拼接方案，提供四项能力：
1. 槽位继承 + 追问改写（"那快手呢"/"换成最近30天" -> 独立完整问题）；
2. 历史消息构建（最近 K 轮 user/assistant 对，字符预算内裁剪）；
3. MySQL 持久化（内存 L1 + 库表 L2 读穿透，重启/多 worker 不丢上下文）；
4. 长会话摘要（旧轮次后台线程 LLM 压缩为背景段）。

所有正则解析（时间/维度/异常词）仍以本轮原句为准（nodes._current_question），
本模块只负责"把上下文补全成模型好理解的形式"，不改写解析输入。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import text

from app.config import get_settings
from app.core import db, nodes
from app.core.llm import llm_client, render_prompt
from app.core.meta_store import load_metrics_config
from app.core.time_range import find_time_expression, resolve_date_range_detail

_TTL_SECONDS = 3600
_MAX_MEMORY_SESSIONS = 500

# 追问标记：开头命中或"短句且无指标词"时视为追问（沿用 session.py 口径）
FOLLOWUP_MARKERS = ("那", "呢", "这个", "它", "换成", "再看", "还有", "继续", "如果", "改看", "只看")
METRIC_HINTS = (
    "消耗", "花费", "成本", "线索", "曝光", "点击", "转化", "成交",
    "roi", "cpl", "ctr", "cvr", "cpm", "日报", "异常", "预算", "素材", "创意",
)

# 渠道中文 <-> 代码（与模板口径同源）
_CHANNEL_LABEL = {code: name for name, code in nodes.CHANNELS}

# 摘要触发：老化轮次每次至少积累这么多才调一次 LLM
_SUMMARY_BATCH = 4


@dataclass
class Turn:
    """一轮问答的最小记录。"""

    seq: int
    question: str  # 用户原句
    rewritten: str = ""  # 改写后的独立问题（standalone/swap 模式等于最终送入图的问题）
    answer: str = ""  # 报告文本（截断存储）
    sql: str = ""
    intent: str = ""
    mode: str = "standalone"  # standalone / swap / hint（DB 恢复时未知则为 ""）
    created_at: str = ""


@dataclass
class SessionContext:
    """一个会话的完整上下文（内存 L1，可由 MySQL 恢复）。"""

    session_id: str
    title: str = ""
    slots: dict[str, Any] = field(default_factory=dict)  # 当前生效槽位（继承链）
    turns: list[Turn] = field(default_factory=list)
    summary: str = ""
    summarized_seq: int = 0
    turn_count: int = 0


@dataclass
class ResolvedQuestion:
    """resolve_question 的产物。"""

    question: str  # 送入图的问题（standalone/hint=原句，swap=改写句）
    mode: str  # standalone / swap / hint
    hint: str  # hint 模式的结构化上下文提示（其余为空）
    slots: dict[str, Any]  # 本轮生效槽位（追问时为继承合并结果）


_memory: dict[str, tuple[float, SessionContext]] = {}
_lock = threading.RLock()


def _ro_engine():
    """读引擎间接层：测试里替换为假引擎/抛错，互不影响生产路径。"""
    return db.get_read_engine()


def _rw_engine():
    return db.get_rw_engine()


# ---------------------------------------------------------------- 槽位抽取
def extract_slots(question: str, base_date: date | None = None) -> dict[str, Any]:
    """从问句抽取显式槽位：渠道/维度/指标/时间/阈值。"""
    text = (question or "").strip()
    if not text:
        return {}
    slots: dict[str, Any] = {}

    codes = [code for name, code in nodes.CHANNELS if name in text]
    if codes:
        slots["channel"] = codes[-1]

    lowered = text.lower()
    hits: list[str] = []
    for key, meta in load_metrics_config().items():
        names = {key.lower(), str(meta.get("display_name", "")).lower()}
        names.update(str(alias).lower() for alias in (meta.get("aliases") or []))
        if any(name and name in lowered for name in names):
            hits.append(key)
    if hits:
        slots["metrics"] = hits

    if any(word in text for word in ("渠道", "抖音", "快手", "小红书")):
        slots["dimension"] = "channel"
    elif any(word in text for word in ("创意", "素材", "视频")):
        slots["dimension"] = "creative"
    elif "计划" in text:
        slots["dimension"] = "plan"

    start, end, matched = resolve_date_range_detail(text, base_date)
    expression = find_time_expression(text)
    if matched and expression:
        slots["time"] = {"expr": expression, "start": start.isoformat(), "end": end.isoformat()}

    thresholds = nodes._extract_user_thresholds(text)  # noqa: SLF001 - 同包复用
    if thresholds:
        slots["thresholds"] = thresholds
    return slots


def _is_followup(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped.startswith(FOLLOWUP_MARKERS):
        return True
    return len(stripped) <= 12 and not any(hint in stripped.lower() for hint in METRIC_HINTS)


def _swap_base(context: SessionContext) -> str | None:
    """最近一条可作为改写基底的问题（完整问句，跳过 hint 模式的短追问）。"""
    for turn in reversed(context.turns):
        if turn.mode == "hint":
            continue
        if len(turn.rewritten) >= 8:
            return turn.rewritten
    return None


def _try_slot_swap(original: str, context: SessionContext) -> str | None:
    """模式 A：本轮显式给出渠道/时间且与上一轮不同时，在基底上做文本替换。"""
    current = extract_slots(original)
    inherited = context.slots or {}
    diff = [
        key
        for key in ("channel", "time")
        if key in current and current[key] != inherited.get(key)
    ]
    if not diff:
        return None
    base = _swap_base(context)
    if not base:
        return None

    result = base
    if "channel" in diff:
        new_name = _CHANNEL_LABEL.get(str(current["channel"]), "")
        old_name = _CHANNEL_LABEL.get(str(inherited.get("channel")), "")
        if not new_name:
            return None
        if old_name and old_name in result:
            result = result.replace(old_name, new_name)
        elif "各渠道" in result:  # 上一轮是"各渠道"，本轮聚焦到具体渠道
            result = result.replace("各渠道", new_name)
        else:
            return None  # 找不到替换点，交给模式 B 兜底
    if "time" in diff:
        old_expr = str((inherited.get("time") or {}).get("expr") or "")
        new_expr = str((current["time"] or {}).get("expr") or "")
        if not (old_expr and new_expr and old_expr in result):
            return None
        result = result.replace(old_expr, new_expr)
    return result if result != base else None


def _metric_labels(keys: list[str]) -> list[str]:
    metrics = load_metrics_config()
    return [str(metrics.get(key, {}).get("display_name", key)) for key in keys]


def _context_hint(context: SessionContext) -> str:
    """模式 B：把上一轮已知信息整理成结构化提示。"""
    slots = context.slots or {}
    parts: list[str] = []
    time_info = slots.get("time") or {}
    if time_info.get("expr"):
        parts.append(f"时间范围={time_info['expr']}")
    if slots.get("channel"):
        label = _CHANNEL_LABEL.get(str(slots["channel"]), str(slots["channel"]))
        parts.append(f"渠道={label}")
    if slots.get("dimension"):
        parts.append(f"分析维度={slots['dimension']}")
    if slots.get("metrics"):
        parts.append("关注指标=" + "、".join(_metric_labels(list(slots["metrics"])[:4])))
    if slots.get("thresholds"):
        parts.append("已指定阈值（沿用上轮口径）")
    return "；".join(parts)


def resolve_question(context: SessionContext | None, original: str) -> ResolvedQuestion:
    """追问补全入口：standalone 原样 / swap 槽位替换 / hint 结构化提示。"""
    explicit = extract_slots(original)
    if context is None or not get_settings().context_enabled or not context.turns:
        return ResolvedQuestion(original, "standalone", "", explicit)
    if not _is_followup(original):
        return ResolvedQuestion(original, "standalone", "", explicit)

    merged = {**(context.slots or {}), **explicit}
    swapped = _try_slot_swap(original, context) if explicit else None
    if swapped:
        return ResolvedQuestion(swapped, "swap", "", merged)
    return ResolvedQuestion(original, "hint", _context_hint(context), merged)


# ---------------------------------------------------------------- 历史构建
def build_history(
    context: SessionContext | None,
    *,
    max_turns: int | None = None,
    max_chars: int | None = None,
) -> tuple[list[dict[str, str]], str]:
    """最近 K 轮转 messages（字符预算内从旧到新裁剪）+ 旧轮次摘要。"""
    if context is None or not get_settings().context_enabled:
        return [], ""
    settings = get_settings()
    max_turns = max_turns or settings.context_history_turns
    max_chars = max_chars or settings.context_history_chars
    summary = (context.summary or "").strip()[:600]
    budget = max(max_chars - len(summary), 0)

    messages: list[dict[str, str]] = []
    used = 0
    for turn in reversed(context.turns[-max_turns:]):
        question = (turn.question or "").strip()[:200]
        answer = (turn.answer or turn.sql or turn.intent or "").strip()[:300]
        if not question or not answer:
            continue
        cost = len(question) + len(answer) + 24
        if used + cost > budget:
            break
        messages.insert(0, {"role": "assistant", "content": answer})
        messages.insert(0, {"role": "user", "content": question})
        used += cost
    return messages, summary


# ---------------------------------------------------------------- 内存 L1
def _memory_get(session_id: str) -> SessionContext | None:
    with _lock:
        item = _memory.get(session_id)
        if not item:
            return None
        stamp, context = item
        if time.time() - stamp > _TTL_SECONDS:
            _memory.pop(session_id, None)
            return None
        return context


def _memory_put(session_id: str, context: SessionContext) -> None:
    with _lock:
        now = time.time()
        expired = [key for key, (stamp, _) in _memory.items() if now - stamp > _TTL_SECONDS]
        for key in expired:
            _memory.pop(key, None)
        while len(_memory) >= _MAX_MEMORY_SESSIONS:
            _memory.pop(next(iter(_memory)))
        _memory[session_id] = (now, context)


def clear_memory() -> None:
    with _lock:
        _memory.clear()


# ---------------------------------------------------------------- MySQL L2
def _db_load(session_id: str, *, engine=None) -> SessionContext | None:
    settings = get_settings()
    try:
        # 引擎获取也纳入异常保护：DB 不可用时静默降级为无历史上下文
        conn_engine = engine or _ro_engine()
        with conn_engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT session_id, title, slots, summary, summarized_seq, turn_count "
                        "FROM chat_session WHERE session_id = :sid"
                    ),
                    {"sid": session_id},
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            turn_rows = (
                conn.execute(
                    text(
                        "SELECT seq, question, rewritten, answer, sql_text, intent, created_at "
                        "FROM chat_turn WHERE session_id = :sid ORDER BY seq DESC LIMIT :n"
                    ),
                    {"sid": session_id, "n": settings.context_memory_turns},
                )
                .mappings()
                .all()
            )
    except Exception:
        return None

    turns = [
        Turn(
            seq=int(item["seq"] or 0),
            question=str(item["question"] or ""),
            rewritten=str(item["rewritten"] or ""),
            answer=str(item["answer"] or ""),
            sql=str(item["sql_text"] or ""),
            intent=str(item["intent"] or ""),
            mode="",
            created_at=str(item["created_at"] or ""),
        )
        for item in reversed(turn_rows)
    ]
    try:
        slots = json.loads(row["slots"]) if row["slots"] else {}
    except (TypeError, ValueError):
        slots = {}
    return SessionContext(
        session_id=str(row["session_id"]),
        title=str(row["title"] or ""),
        slots=slots if isinstance(slots, dict) else {},
        turns=turns,
        summary=str(row["summary"] or ""),
        summarized_seq=int(row["summarized_seq"] or 0),
        turn_count=int(row["turn_count"] or len(turns)),
    )


def _db_upsert_session(context: SessionContext, *, engine=None) -> None:
    conn_engine = engine or _rw_engine()
    with conn_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO chat_session "
                "(session_id, title, slots, summary, summarized_seq, turn_count) "
                "VALUES (:session_id, :title, :slots, :summary, :summarized_seq, :turn_count) "
                "ON DUPLICATE KEY UPDATE title=VALUES(title), slots=VALUES(slots), "
                "summary=VALUES(summary), summarized_seq=VALUES(summarized_seq), "
                "turn_count=VALUES(turn_count)"
            ),
            {
                "session_id": context.session_id,
                "title": context.title[:128],
                "slots": json.dumps(context.slots, ensure_ascii=False),
                "summary": context.summary,
                "summarized_seq": context.summarized_seq,
                "turn_count": context.turn_count,
            },
        )


def _db_save_turn(session_id: str, turn: Turn, *, engine=None) -> None:
    conn_engine = engine or _rw_engine()
    with conn_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO chat_turn "
                "(session_id, seq, question, rewritten, answer, sql_text, intent, created_at) "
                "VALUES (:session_id, :seq, :question, :rewritten, :answer, :sql_text, "
                ":intent, :created_at)"
            ),
            {
                "session_id": session_id,
                "seq": turn.seq,
                "question": turn.question,
                "rewritten": turn.rewritten,
                "answer": turn.answer,
                "sql_text": turn.sql,
                "intent": turn.intent[:16],
                "created_at": turn.created_at or datetime.now().isoformat(timespec="seconds"),
            },
        )


def _db_update_summary(session_id: str, summary: str, summarized_seq: int, *, engine=None) -> None:
    conn_engine = engine or _rw_engine()
    with conn_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE chat_session SET summary = :summary, summarized_seq = :seq "
                "WHERE session_id = :sid"
            ),
            {"summary": summary, "seq": summarized_seq, "sid": session_id},
        )


def _db_turns_between(
    session_id: str, start_seq: int, end_seq: int, *, engine=None
) -> list[Turn]:
    conn_engine = engine or _ro_engine()
    with conn_engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT seq, question, answer FROM chat_turn "
                    "WHERE session_id = :sid AND seq >= :lo AND seq <= :hi ORDER BY seq"
                ),
                {"sid": session_id, "lo": start_seq, "hi": end_seq},
            )
            .mappings()
            .all()
        )
    return [
        Turn(seq=int(item["seq"]), question=str(item["question"] or ""), answer=str(item["answer"] or ""))
        for item in rows
    ]


def list_sessions(limit: int = 50) -> list[dict[str, Any]]:
    """会话列表（数据库失败时抛异常，由接口层转 503）。"""
    with _ro_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT session_id, title, turn_count, updated_at "
                    "FROM chat_session ORDER BY updated_at DESC LIMIT :n"
                ),
                {"n": limit},
            )
            .mappings()
            .all()
        )
    return [
        {
            "session_id": str(item["session_id"]),
            "title": str(item["title"] or ""),
            "turn_count": int(item["turn_count"] or 0),
            "updated_at": str(item["updated_at"] or ""),
        }
        for item in rows
    ]


def load_turns(session_id: str, limit: int = 50) -> list[dict[str, Any]] | None:
    """按会话取轮次（数据库为准）；会话不存在返回 None。"""
    with _ro_engine().connect() as conn:
        exists = (
            conn.execute(
                text("SELECT 1 FROM chat_session WHERE session_id = :sid"), {"sid": session_id}
            ).scalar()
        )
        if not exists:
            return None
        rows = (
            conn.execute(
                text(
                    "SELECT seq, question, rewritten, answer, sql_text, intent, created_at "
                    "FROM chat_turn WHERE session_id = :sid ORDER BY seq DESC LIMIT :n"
                ),
                {"sid": session_id, "n": limit},
            )
            .mappings()
            .all()
        )
    return [
        {
            "seq": int(item["seq"]),
            "question": str(item["question"] or ""),
            "rewritten": str(item["rewritten"] or ""),
            "answer": str(item["answer"] or ""),
            "sql": str(item["sql_text"] or ""),
            "intent": str(item["intent"] or ""),
            "created_at": str(item["created_at"] or ""),
        }
        for item in reversed(rows)
    ]


# ---------------------------------------------------------------- 对外入口
def load(session_id: str | None) -> SessionContext | None:
    """读穿透：内存优先，未命中从 MySQL 恢复。"""
    if not session_id or not get_settings().context_enabled:
        return None
    context = _memory_get(session_id)
    if context is not None:
        return context
    context = _db_load(session_id)
    if context is not None:
        _memory_put(session_id, context)
    return context


def record_turn(
    session_id: str | None,
    *,
    question: str,
    rewritten: str = "",
    answer: str = "",
    sql: str = "",
    intent: str = "",
    slots: dict[str, Any] | None = None,
    mode: str = "standalone",
) -> None:
    """请求结束后记录一轮；DB 不可用时降级纯内存，不阻断主流程。"""
    if not session_id or not get_settings().context_enabled:
        return
    with _lock:
        context = _memory_get(session_id) or _db_load(session_id)
        if context is None:
            context = SessionContext(session_id=session_id, title=(question or "")[:28])
        seq = context.turn_count + 1
        turn = Turn(
            seq=seq,
            question=(question or "")[:500],
            rewritten=(rewritten or question or "")[:500],
            answer=(answer or "")[:600],
            sql=(sql or "")[:2000],
            intent=intent or "",
            mode=mode or "standalone",
            created_at=datetime.now().isoformat(timespec="seconds"),
        )
        context.turns.append(turn)
        context.turns = context.turns[-get_settings().context_memory_turns:]
        context.slots = slots or {}
        context.turn_count = seq
        try:
            _db_upsert_session(context)
            _db_save_turn(session_id, turn)
        except Exception:  # 数据库不可用：降级为纯内存，下次请求仍可续上下文
            pass
        _summarize_maybe(context)
        _memory_put(session_id, context)


# ---------------------------------------------------------------- 摘要
def _summarize_maybe(context: SessionContext) -> None:
    settings = get_settings()
    if context.turn_count <= settings.context_summary_turns:
        return
    threshold_seq = context.turn_count - settings.context_summary_turns
    if threshold_seq - context.summarized_seq < _SUMMARY_BATCH:
        return
    if not llm_client.available:
        return
    thread = threading.Thread(
        target=_summarize_worker,
        args=(context.session_id,),
        daemon=True,
        name=f"ctx-summary-{context.session_id[:8]}",
    )
    thread.start()


def _summarize_worker(session_id: str) -> None:
    """后台压缩旧轮次；失败静默跳过，下次达到阈值自动重试。"""
    try:
        settings = get_settings()
        context = load(session_id)
        if context is None:
            return
        threshold_seq = context.turn_count - settings.context_summary_turns
        if threshold_seq <= context.summarized_seq:
            return
        aged = _db_turns_between(session_id, context.summarized_seq + 1, threshold_seq)
        if not aged and not context.summary:
            return
        turns_text = "\n".join(
            f"问:{turn.question[:120]} 答:{(turn.answer or '')[:160]}" for turn in aged
        )
        raw = llm_client.chat(
            "你是会话摘要助手，只输出纯文本摘要。",
            render_prompt(
                "summarize_session",
                old_summary=context.summary or "无",
                turns=turns_text or "无",
            ),
            temperature=0.1,
            max_tokens=600,
        )
        summary = (raw or "").strip()[:600]
        if not summary:
            return
        with _lock:
            context.summary = summary
            context.summarized_seq = threshold_seq
            try:
                _db_update_summary(session_id, summary, threshold_seq)
            except Exception:
                return  # 落库失败则不推进 summarized_seq，下次重试
            _memory_put(session_id, context)
    except Exception:
        pass
