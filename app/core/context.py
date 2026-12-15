"""结构化会话上下文管理。

取代旧的 session.py 字符串拼接方案，提供四项能力：
1. 槽位继承 + 追问改写（"那快手呢"/"换成最近30天" -> 独立完整问题）；
2. 历史消息构建（最近 K 轮 user/assistant 对，字符预算内裁剪）；
3. MySQL 持久化（内存 L1 + 库表 L2 读穿透，重启/多 worker 不丢上下文）；
4. 长会话摘要（按当前模型的 context_window 计算预算，旧轮次自动压缩为背景段）。

所有正则解析（时间/维度/异常词）仍以本轮原句为准（nodes._current_question），
本模块只负责"把上下文补全成模型好理解的形式"，不改写解析输入。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import text

from app.config import context_budget, get_settings
from app.core import db, nodes
from app.core.llm import llm_client, render_prompt
from app.core.meta_store import load_metrics_config
from app.core.time_range import (
    find_time_expression,
    is_calendar_question,
    resolve_date_range_detail,
)

logger = logging.getLogger(__name__)

_TTL_SECONDS = 3600
_MAX_MEMORY_SESSIONS = 500

# 追问标记：开头命中的短句通常是在上一轮基础上调整
FOLLOWUP_MARKERS = (
    "那", "呢", "这个", "它", "换成", "再看", "还有", "继续", "如果", "改看", "只看",
    "重新", "重来", "重算", "重判", "再判断", "再分析", "再算",
    "改成", "改为", "按",
    "按产品线", "按投放目标", "按地域", "按人群", "按渠道",
)
# 时间表达之外常见的口语交付/查看填充词：剥掉后不剩实词即视为追问
_TIME_DELIVERY_FILLERS = (
    "发一下", "发我", "给我发", "发一份", "来一份", "来一份", "看下", "看看",
    "看一下", "查下", "查一下", "调下", "调一下", "请", "帮我", "发", "给",
    "来", "下", "一下", "的", "了",
)
# 单独出现时明确是在接上一轮结论的极短句
_ANALYSIS_FOLLOWUPS = (
    "为什么", "为啥", "原因", "原因呢", "怎么回事", "怎么办", "然后呢",
    "看下", "看一下", "看看", "分析下", "分析一下", "详细说说", "展开说说",
    "对比一下", "总结一下", "建议呢", "重新判断", "重新分析", "重新算一下",
    "再判断", "再分析", "重新生成", "重算一下",
)
# 短句里出现这些分析动作，才视为投放追问
_ANALYSIS_HINTS = (
    "环比", "同比", "趋势", "走势", "异常", "排名", "对比", "占比", "差距",
    "优化", "诊断", "下降", "上升", "增长", "减少", "波动", "变化",
)

# 只表达“重来/纠正”的短句，没有新的业务对象；直接回放上一轮的独立问题。
_CORRECTION_ONLY = re.compile(
    r"^(?:请)?(?:重新|重来|重算|重判|再|从新)?"
    r"(?:判断|分析|算|看|回答|生成|处理|来)(?:一下|下|一遍|一次)?$"
)

# 渠道中文 <-> 代码（与模板口径同源）
_CHANNEL_LABEL = {code: name for name, code in nodes.CHANNELS}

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
    owner_id: str = ""  # 登录用户；空表示历史/共享会话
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
# 最近一次附件：同会话的“重新判断/按维度”应继续基于原表，而不是只看上一轮摘要
_attachment_memory: dict[str, tuple[float, list[str]]] = {}
# 与附件解析结果的有效期保持一致：会话在，附件追问就能续上，不再半小时失效
_ATTACHMENT_MEMORY_TTL = 7 * 24 * 3600
_lock = threading.RLock()


def _ro_engine():
    """读引擎间接层：测试里替换为假引擎/抛错，互不影响生产路径。"""
    return db.get_read_engine()


def _rw_engine():
    return db.get_rw_engine()


# chat_turn 是否已补上 request_id 列（历史追踪码需要落库才能回看）
_request_id_column_ready: bool | None = None


def ensure_turn_request_id_column() -> bool:
    """确保 chat_turn 有 request_id 列（老库自动 ALTER，失败则降级为不存追踪码）。"""
    global _request_id_column_ready
    if _request_id_column_ready is not None:
        return _request_id_column_ready
    try:
        with _rw_engine().begin() as conn:
            exists = conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'chat_turn' "
                    "AND COLUMN_NAME = 'request_id'"
                )
            ).scalar()
            if not exists:
                conn.execute(
                    text(
                        "ALTER TABLE chat_turn ADD COLUMN request_id VARCHAR(64) "
                        "NOT NULL DEFAULT '' AFTER intent"
                    )
                )
        _request_id_column_ready = True
    except Exception as exc:  # 数据库不可用/无 ALTER 权限：不影响主流程
        logger.warning("chat_turn 追踪码列检查失败，历史追踪码暂不可用：%s", exc)
        _request_id_column_ready = False
    return _request_id_column_ready


# chat_session 是否已补上 pinned / deleted_at 列（会话置顶、回收站需要服务端持久化）
_session_meta_ready: bool | None = None
# chat_session 是否已补上 owner_id 列（登录后按用户隔离会话）
_owner_column_ready: bool | None = None


def ensure_session_owner_column() -> bool:
    """确保 chat_session 有 owner_id 列，供登录后的用户级会话隔离。"""
    global _owner_column_ready
    if _owner_column_ready is not None:
        return _owner_column_ready
    try:
        with _rw_engine().begin() as conn:
            exists = conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'chat_session' "
                    "AND COLUMN_NAME = 'owner_id'"
                )
            ).scalar()
            if not exists:
                conn.execute(
                    text(
                        "ALTER TABLE chat_session ADD COLUMN owner_id VARCHAR(64) "
                        "NOT NULL DEFAULT '' AFTER session_id, "
                        "ADD KEY idx_chat_session_owner (owner_id, updated_at)"
                    )
                )
        _owner_column_ready = True
    except Exception as exc:
        logger.warning("chat_session 归属列检查失败，会话隔离降级：%s", exc)
        _owner_column_ready = False
    return _owner_column_ready


def ensure_session_meta_columns() -> bool:
    """确保 chat_session 有 pinned、deleted_at 列（老库自动 ALTER）。"""
    global _session_meta_ready
    if _session_meta_ready is not None:
        return _session_meta_ready
    try:
        with _rw_engine().begin() as conn:
            for column, ddl in (
                ("pinned", "TINYINT NOT NULL DEFAULT 0"),
                ("deleted_at", "DATETIME NULL DEFAULT NULL"),
            ):
                exists = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'chat_session' "
                        "AND COLUMN_NAME = :col"
                    ),
                    {"col": column},
                ).scalar()
                if not exists:
                    conn.execute(
                        text(f"ALTER TABLE chat_session ADD COLUMN {column} {ddl}")
                    )
        _session_meta_ready = True
    except Exception as exc:
        logger.warning("chat_session 会话元信息列检查失败：%s", exc)
        _session_meta_ready = False
    return _session_meta_ready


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
    """只有带明确投放锚点或分析动作的短句才继承上一轮槽位。

    旧规则是“长度 <= 12 且不含指标词就算追问”，会把“在吗 / 你几岁 /
    1+1 等于几 / 写一首诗 / 推荐个餐厅 / 北京怎么走”这类通用问题也
    改写成上一轮投放查询。这里改为按锚点判断，避免固定词表漏项。
    """
    stripped = (text or "").strip()
    if not stripped:
        return False
    # “重新算一下/再分析”是明确的纠正动作，优先于数学/通用问题判定
    if _CORRECTION_ONLY.fullmatch(stripped):
        return True
    # “今天几号 / 现在几点”是独立日历问题，不能继承上一轮投放数据槽位
    if is_calendar_question(stripped) or nodes.is_general_question(stripped):
        return False

    slots = extract_slots(stripped)
    # 时间 + 渠道/指标/维度都给全了，本身已是完整问句，不应继承旧槽位
    if slots.get("time") and any(slots.get(key) for key in ("channel", "metrics", "dimension")):
        return False

    if stripped.startswith(FOLLOWUP_MARKERS):
        return True

    # 纯时间/数字片段，如“昨天呢 / 最近7天呢 / 12/7 / 12”
    expression = find_time_expression(stripped)
    if expression:
        remainder = re.sub(
            r"[\s\W_]+", "", stripped.replace(expression, "", 1), flags=re.UNICODE
        )
        if remainder in ("", "呢", "啊", "呀", "吧"):
            return True
        # 时间 + 口语交付/查看动词，如“发一下前天的 / 给我发昨天的 / 看看上周的”——
        # 也是在接上一轮的对象（追踪码 ebcf8e96：交付动词不在分析词表，追问漏判）
        residue = remainder
        for filler in sorted(_TIME_DELIVERY_FILLERS, key=len, reverse=True):
            residue = residue.replace(filler, "")
        if not residue:
            return True
    if re.fullmatch(r"\d{1,2}", stripped):
        return True

    # 只给了渠道/指标/维度，没给时间，通常是在沿用上一轮时间范围
    if any(slots.get(key) for key in ("channel", "metrics", "dimension")):
        return True

    # 极短的“看下 / 为什么 / 分析一下”等，明确是在接着上一轮说
    if stripped in _ANALYSIS_FOLLOWUPS:
        return True
    return any(hint in stripped.lower() for hint in _ANALYSIS_HINTS)


def _correction_base(context: SessionContext, original: str) -> str | None:
    """“重新判断/再分析”这类纯纠正句没有业务对象，取最近一轮有效问题回放。"""
    if not _CORRECTION_ONLY.fullmatch((original or "").strip()):
        return None
    for turn in reversed(context.turns[-6:]):
        base = (turn.rewritten or turn.question or "").strip()
        if not base or base == original.strip() or _CORRECTION_ONLY.fullmatch(base):
            continue
        return base
    return None



def _swap_base(context: SessionContext) -> str | None:
    """最近一条可作为改写基底的问题（完整问句，跳过 hint 模式和通用问答）。"""
    for turn in reversed(context.turns):
        if turn.mode == "hint":
            continue
        if turn.intent and turn.intent != "in_scope":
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


def _context_hint(context: SessionContext, merged_slots: dict[str, Any] | None = None) -> str:
    """模式 B：把上一轮与本轮已知的槽位信息整理成结构化提示。

    merged_slots 优先（含本轮显式槽位如“前天”）；上一轮槽位为空
    （动作轮/通用轮）时也能把本轮时间带进提示。
    """
    slots = {**(context.slots or {}), **(merged_slots or {})}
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
    corrected = _correction_base(context, original)
    if corrected:
        return ResolvedQuestion(corrected, "swap", "", merged)
    swapped = _try_slot_swap(original, context) if explicit else None
    if swapped:
        return ResolvedQuestion(swapped, "swap", "", merged)
    return ResolvedQuestion(original, "hint", _context_hint(context, merged), merged)


# ---------------------------------------------------------------- 历史构建
def build_history(
    context: SessionContext | None,
    *,
    max_turns: int | None = None,
    max_chars: int | None = None,
    max_tokens: int | None = None,
) -> tuple[list[dict[str, str]], str]:
    """最近 K 轮转 messages（模型预算内从旧到新裁剪）+ 旧轮次摘要。

    默认预算来自当前模型的 context_window；显式传入参数时按调用方预算执行，
    便于测试和特殊链路覆写。
    """
    if context is None or not get_settings().context_enabled:
        return [], ""
    settings = get_settings()
    limits = context_budget(settings)
    explicit = max_turns is not None or max_chars is not None or max_tokens is not None
    max_turns = max_turns or settings.context_history_turns
    max_tokens = max_tokens or min(limits["history_tokens"], settings.context_history_chars)
    if max_chars is not None:
        # 兼容旧的字符预算参数：按 1 字≈1 token 参与同一套裁剪。
        max_tokens = min(max_tokens, max_chars)
    summary_limit = 600 if explicit and max_chars is not None else limits["summary_chars"]
    summary = (context.summary or "").strip()[:summary_limit]
    budget = max(max_tokens - estimate_tokens(summary), 0)

    messages: list[dict[str, str]] = []
    used = 0
    for turn in reversed(context.turns[-max_turns:]):
        question = (turn.question or "").strip()[:400]
        answer = (turn.answer or turn.sql or turn.intent or "").strip()[:800]
        if not question or not answer:
            continue
        cost = estimate_tokens(question) + estimate_tokens(answer) + 8
        if used + cost > budget and messages:
            break
        messages.insert(0, {"role": "assistant", "content": answer})
        messages.insert(0, {"role": "user", "content": question})
        used += cost
    return messages, summary


def estimate_tokens(text: str) -> int:
    """轻量 token 估算：中文按 1 字 1 token，其他字符按 3 字 1 token。"""
    value = str(text or "")
    if not value:
        return 0
    cjk = sum(1 for char in value if "\u4e00" <= char <= "\u9fff")
    other = len(value) - cjk
    return cjk + (other + 2) // 3


def _turn_tokens(turn: Turn) -> int:
    body = turn.answer or turn.sql or turn.intent or ""
    return estimate_tokens(turn.question) + estimate_tokens(body) + 8


def _context_meta(context: SessionContext | None, *, compressed: bool = False) -> dict[str, Any]:
    settings = get_settings()
    limits = context_budget(settings)
    turns = context.turns if context else []
    summary = (context.summary if context else "") or ""
    used = sum(_turn_tokens(turn) for turn in turns) + estimate_tokens(summary)
    return {
        "window": limits["window"],
        "used_tokens": used,
        "history_tokens": limits["history_tokens"],
        "summary_tokens": limits["summary_tokens"],
        "ratio": round(min(used / max(limits["window"], 1), 1.0), 4),
        "turns": len(turns),
        "compressed": compressed,
        "auto": True,
        "model": str(settings.llm_model or ""),
    }


def _context_usage(context: SessionContext) -> int:
    return sum(_turn_tokens(turn) for turn in context.turns) + estimate_tokens(context.summary)


def _needs_compaction(context: SessionContext | None) -> bool:
    if context is None or not context.turns:
        return False
    limits = context_budget()
    used = _context_usage(context)
    budget = limits["history_tokens"] + limits["summary_tokens"]
    # 在预算 75% 处提前压缩，等历史真正溢出时摘要已经就绪。
    return used > int(budget * 0.75)


def _over_budget(context: SessionContext | None) -> bool:
    if context is None or not context.turns:
        return False
    limits = context_budget()
    return _context_usage(context) > limits["history_tokens"] + limits["summary_tokens"]


def _aged_turns(context: SessionContext, keep: int) -> list[Turn]:
    if len(context.turns) <= keep:
        return []
    cutoff = context.turns[-keep].seq - 1
    return [
        turn
        for turn in context.turns
        if turn.seq <= cutoff and turn.seq > context.summarized_seq
    ]


def _summarize_turns(context: SessionContext, aged: list[Turn]) -> tuple[str, str]:
    """旧轮次压缩：优先当前模型，失败时用抽取式摘要兜底。"""
    limits = context_budget()
    max_chars = limits["summary_chars"]
    turns_text = "\n".join(
        f"问:{turn.question[:300]} 答:{(turn.answer or turn.sql or '')[:500]}"
        for turn in aged[-40:]
    )[:16000]
    if llm_client.available:
        try:
            raw = llm_client.chat(
                "你是会话摘要助手，只输出纯文本摘要。",
                render_prompt(
                    "summarize_session",
                    old_summary=(context.summary or "无")[:max_chars],
                    turns=turns_text or "无",
                    max_chars=str(max_chars),
                ),
                temperature=0.1,
                max_tokens=min(4000, max(300, max_chars)),
            )
            summary = (raw or "").strip()[:max_chars]
            if summary:
                return summary, "llm"
        except Exception:
            pass
    lines = [
        f"{turn.question[:80]} → {(turn.answer or turn.sql or '')[:120]}"
        for turn in aged[-12:]
        if turn.question
    ]
    fallback = "；".join(lines)
    if context.summary:
        fallback = f"{context.summary[: max_chars // 2]}；{fallback}"
    return fallback[:max_chars], "extractive"


def _apply_summary(context: SessionContext, summary: str, cutoff: int) -> None:
    context.summary = summary
    context.summarized_seq = max(context.summarized_seq, cutoff)
    try:
        _db_update_summary(context.session_id, summary, context.summarized_seq)
    except Exception:
        pass
    _memory_put(context.session_id, context)


def compact_context(session_id: str | None, *, keep: int = 4) -> bool:
    """同步压缩一个会话的旧轮次；返回是否产生了新摘要。"""
    context = load(session_id)
    if context is None:
        return False
    aged = _aged_turns(context, max(2, keep))
    if not aged:
        return False
    summary, _source = _summarize_turns(context, aged)
    if not summary:
        return False
    _apply_summary(context, summary, aged[-1].seq)
    return True


_compacting: set[str] = set()


def _compact_async(context: SessionContext) -> bool:
    """超过模型窗口预算时后台压缩；同一会话只允许一个压缩任务。"""
    if not _needs_compaction(context):
        return False
    aged = _aged_turns(context, 4)
    if not aged:
        return False
    session_id = context.session_id
    with _lock:
        if session_id in _compacting:
            return True
        _compacting.add(session_id)

    def worker() -> None:
        try:
            current = load(session_id)
            if current is None:
                return
            batch = _aged_turns(current, 4)
            if not batch:
                return
            summary, _source = _summarize_turns(current, batch)
            if summary:
                _apply_summary(current, summary, batch[-1].seq)
        finally:
            with _lock:
                _compacting.discard(session_id)

    thread = threading.Thread(
        target=worker,
        daemon=True,
        name=f"ctx-compact-{session_id[:8]}",
    )
    thread.start()
    return True


def prepare_for_prompt(
    session_id: str | None,
    owner_id: str | None = None,
) -> tuple[SessionContext | None, list[dict[str, str]], str, dict[str, Any]]:
    """加载并自动压缩上下文，返回当前模型预算下的历史与摘要。"""
    context = load(session_id, owner_id)
    compacted = False
    compacting = False
    if context is not None:
        if _over_budget(context) and _aged_turns(context, 4):
            # 已经硬溢出：先同步压缩，避免本轮直接丢掉旧轮次。
            compacted = compact_context(session_id, keep=4)
            context = load(session_id, owner_id) or context
        else:
            compacting = _compact_async(context)
    history, summary = build_history(context)
    meta = _context_meta(context, compressed=compacted)
    meta["compacting"] = compacting
    return context, history, summary, meta


def compact_messages(
    messages: list[dict[str, str]],
    *,
    task_name: str = "",
    max_chars: int | None = None,
) -> dict[str, Any]:
    """把任务对话的最近消息压成可续开的上下文摘要（模型优先）。"""
    settings = get_settings()
    limits = context_budget(settings)
    limit = max(400, min(max_chars or 1800, limits["summary_chars"], 2400))
    recent = [
        (str(item.get("role") or ""), str(item.get("text") or "").strip())
        for item in messages
        if str(item.get("text") or "").strip()
    ][-12:]
    if not recent:
        return {"summary": "", "count": 0, "model": settings.llm_model, "compressed": False}
    lines = [
        f"{'用户' if role == 'user' else '助手'}：{text[:1200]}"
        for role, text in recent
    ]
    prompt = render_prompt(
        "summarize_session",
        old_summary="无",
        turns=f"任务：{task_name or '定时任务'}\n" + "\n".join(lines),
        max_chars=str(limit),
    )
    if llm_client.available:
        try:
            raw = llm_client.chat(
                "你是会话摘要助手，只输出纯文本摘要。",
                prompt,
                temperature=0.1,
                max_tokens=min(4000, max(300, limit)),
            )
            summary = (raw or "").strip()[:limit]
            if summary:
                return {
                    "summary": summary,
                    "count": len(recent),
                    "model": settings.llm_model,
                    "compressed": True,
                }
        except Exception:
            pass
    fallback = "\n".join(
        f"- {'用户' if role == 'user' else '助手'}：{text[:280]}" for role, text in recent
    )
    return {
        "summary": fallback[:limit],
        "count": len(recent),
        "model": settings.llm_model,
        "compressed": False,
    }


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
def _db_load(
    session_id: str, *, engine=None, owner_id: str | None = None
) -> SessionContext | None:
    settings = get_settings()
    has_owner = ensure_session_owner_column()
    try:
        # 引擎获取也纳入异常保护：DB 不可用时静默降级为无历史上下文
        conn_engine = engine or _ro_engine()
        with conn_engine.connect() as conn:
            columns = "session_id, title, slots, summary, summarized_seq, turn_count"
            if has_owner:
                columns = f"{columns}, owner_id"
            sql = f"SELECT {columns} FROM chat_session WHERE session_id = :sid"
            if has_owner and owner_id:
                sql += " AND owner_id = :owner"
            params: dict[str, Any] = {"sid": session_id}
            if has_owner and owner_id:
                params["owner"] = owner_id
            row = conn.execute(text(sql), params).mappings().first()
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
        owner_id=str(row.get("owner_id") or "") if has_owner else "",
        slots=slots if isinstance(slots, dict) else {},
        turns=turns,
        summary=str(row["summary"] or ""),
        summarized_seq=int(row["summarized_seq"] or 0),
        turn_count=int(row["turn_count"] or len(turns)),
    )


def _db_upsert_session(context: SessionContext, *, engine=None) -> None:
    conn_engine = engine or _rw_engine()
    has_owner = ensure_session_owner_column()
    columns = "(session_id, title, slots, summary, summarized_seq, turn_count)"
    values = "(:session_id, :title, :slots, :summary, :summarized_seq, :turn_count)"
    params: dict[str, Any] = {
        "session_id": context.session_id,
        "title": context.title[:128],
        "slots": json.dumps(context.slots, ensure_ascii=False),
        "summary": context.summary,
        "summarized_seq": context.summarized_seq,
        "turn_count": context.turn_count,
    }
    if has_owner:
        columns = "(session_id, owner_id, title, slots, summary, summarized_seq, turn_count)"
        values = "(:session_id, :owner_id, :title, :slots, :summary, :summarized_seq, :turn_count)"
        params["owner_id"] = (context.owner_id or "")[:64]
    # 用户重命名过（标题非空）时保留，不被首轮问题覆盖
    update = (
        "title=IF(title = '' OR title IS NULL, VALUES(title), title), "
        + ("owner_id=IF(owner_id = '' OR owner_id IS NULL, VALUES(owner_id), owner_id), " if has_owner else "")
        + "slots=VALUES(slots), summary=VALUES(summary), "
        "summarized_seq=VALUES(summarized_seq), turn_count=VALUES(turn_count)"
    )
    with conn_engine.begin() as conn:
        conn.execute(
            text(
                f"INSERT INTO chat_session {columns} VALUES {values} "
                f"ON DUPLICATE KEY UPDATE {update}"
            ),
            params,
        )


def _db_save_turn(
    session_id: str,
    turn: Turn,
    *,
    engine=None,
    raw_answer: str | None = None,
    request_id: str = "",
) -> None:
    """落库一轮问答。

    ``turn.answer`` 是给上下文预算用的 600 字摘要；页面回看历史读的是数据库，
    因此用 ``raw_answer`` 存完整报告（上限 8000 字，避免超过 TEXT 字节上限）。
    ``request_id`` 一并落库，历史对话才能继续显示追踪码。
    """
    stored_answer = (raw_answer if raw_answer is not None else turn.answer) or ""
    has_request_id = _request_id_column_ready is True
    columns = "(session_id, seq, question, rewritten, answer, sql_text, intent, created_at)"
    values = (
        "(:session_id, :seq, :question, :rewritten, :answer, :sql_text, :intent, :created_at)"
    )
    params: dict[str, Any] = {
        "session_id": session_id,
        "seq": turn.seq,
        "question": turn.question,
        "rewritten": turn.rewritten,
        "answer": stored_answer[:8000],
        "sql_text": turn.sql,
        "intent": turn.intent[:16],
        "created_at": turn.created_at or datetime.now().isoformat(timespec="seconds"),
    }
    if has_request_id:
        columns = columns[:-1] + ", request_id)"
        values = values[:-1] + ", :request_id)"
        params["request_id"] = (request_id or "")[:64]
    conn_engine = engine or _rw_engine()
    with conn_engine.begin() as conn:
        conn.execute(
            text(f"INSERT INTO chat_turn {columns} VALUES {values}"),
            params,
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


def claim_legacy_sessions(owner_id: str) -> int:
    """把登录体系上线前的历史会话归属给指定账号（默认初始管理员）。"""
    owner = (owner_id or "").strip()[:64]
    if not owner or not ensure_session_owner_column():
        return 0
    with _rw_engine().begin() as conn:
        result = conn.execute(
            text(
                "UPDATE chat_session SET owner_id = :owner "
                "WHERE owner_id = '' OR owner_id IS NULL"
            ),
            {"owner": owner},
        )
        return int(result.rowcount or 0)


def list_sessions(limit: int = 50, owner_id: str | None = None) -> list[dict[str, Any]]:
    """会话列表（数据库失败时抛异常，由接口层转 503）；owner_id 非空只看自己的。"""
    has_meta = _session_meta_ready is True
    has_owner = ensure_session_owner_column()
    owner = (owner_id or "").strip()[:64]
    columns = "session_id, title, turn_count, updated_at"
    if has_meta:
        columns = f"{columns}, pinned"
    if has_owner:
        columns = f"{columns}, owner_id"
    sql = f"SELECT {columns} FROM chat_session"
    if has_meta:
        sql += " WHERE deleted_at IS NULL"
    params: dict[str, Any] = {"n": limit}
    if has_owner and owner:
        sql += (" AND" if has_meta else " WHERE") + " owner_id = :owner"
        params["owner"] = owner
    sql += " ORDER BY updated_at DESC LIMIT :n"
    with _ro_engine().connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [
        {
            "session_id": str(item["session_id"]),
            "title": str(item["title"] or ""),
            "turn_count": int(item["turn_count"] or 0),
            "updated_at": str(item["updated_at"] or ""),
            "pinned": bool(item["pinned"]) if has_meta else False,
            "owner_id": str(item.get("owner_id") or "") if has_owner else "",
        }
        for item in rows
    ]


def list_trash_sessions(
    limit: int = 100,
    retention_days: int = 30,
    owner_id: str | None = None,
) -> list[dict[str, Any]]:
    """回收站会话列表：只返回保留期内的已删除会话（不含消息正文）。"""
    if _session_meta_ready is not True:
        return []
    has_owner = ensure_session_owner_column()
    owner = (owner_id or "").strip()[:64]
    sql = (
        "SELECT session_id, title, turn_count, updated_at, deleted_at"
        + (", owner_id" if has_owner else "")
        + " FROM chat_session WHERE deleted_at IS NOT NULL "
        "AND deleted_at >= NOW() - INTERVAL :days DAY"
    )
    params: dict[str, Any] = {"days": retention_days, "n": limit}
    if has_owner and owner:
        sql += " AND owner_id = :owner"
        params["owner"] = owner
    sql += " ORDER BY deleted_at DESC LIMIT :n"
    with _ro_engine().connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [
        {
            "session_id": str(item["session_id"]),
            "title": str(item["title"] or ""),
            "turn_count": int(item["turn_count"] or 0),
            "updated_at": str(item["updated_at"] or ""),
            "deleted_at": str(item["deleted_at"] or ""),
            "owner_id": str(item.get("owner_id") or "") if has_owner else "",
        }
        for item in rows
    ]


def _owner_where(session_id: str, owner_id: str | None) -> tuple[str, dict[str, Any]]:
    """统一的归属校验条件；owner 为空表示不校验（内部调用 / 管理员）。"""
    owner = (owner_id or "").strip()[:64]
    if not owner or not ensure_session_owner_column():
        return "session_id = :sid", {"sid": session_id}
    return "session_id = :sid AND owner_id = :owner", {"sid": session_id, "owner": owner}


def update_session_meta(
    session_id: str,
    *,
    title: str | None = None,
    pinned: bool | None = None,
    owner_id: str | None = None,
) -> bool:
    """更新会话标题/置顶；标题和置顶都为空时直接返回。"""
    if _session_meta_ready is not True:
        return False
    sets: list[str] = []
    where, params = _owner_where(session_id, owner_id)
    owner = (owner_id or "").strip()[:64]
    if title is not None:
        clean = title.strip()[:128]
        if not clean:
            return False
        sets.append("title = :title")
        params["title"] = clean
    if pinned is not None:
        sets.append("pinned = :pinned")
        params["pinned"] = 1 if pinned else 0
    if not sets:
        return False
    with _rw_engine().begin() as conn:
        # 会话已存在但归属别的账号：直接拒绝，避免主键冲突被当成服务端错误
        if owner:
            existing_owner = conn.execute(
                text("SELECT owner_id FROM chat_session WHERE session_id = :sid"),
                {"sid": session_id},
            ).scalar()
            if existing_owner is not None:
                existing = str(existing_owner or "").strip()
                if existing and existing != owner:
                    logger.warning(
                        "会话 %s 归属 %s，拒绝 %s 的写入", session_id, existing, owner
                    )
                    return False
                if not existing:
                    # 历史无主会话：按首个写入者认领
                    params["owner"] = owner
                    where = "session_id = :sid AND (owner_id = '' OR owner_id IS NULL)"
                    sets.append("owner_id = :owner")
        result = conn.execute(
            text(f"UPDATE chat_session SET {', '.join(sets)} WHERE {where}"),
            params,
        )
        if result.rowcount:
            return True
        # 值没变化时 MySQL rowcount 也是 0：先确认会话是否已存在
        exists = conn.execute(
            text(f"SELECT 1 FROM chat_session WHERE {where}"), params
        ).scalar()
        if exists:
            return True
        # 新对话还没产生轮次：先落一条会话存标题/置顶，等首轮问答时沿用
        if title is None:
            return False
        has_owner = ensure_session_owner_column()
        insert_columns = "(session_id, title, pinned, turn_count)"
        insert_values = "(:sid, :title, :pinned, 0)"
        insert_params: dict[str, Any] = {
            "sid": session_id,
            "title": params["title"],
            "pinned": params.get("pinned", 0),
        }
        if has_owner:
            insert_columns = "(session_id, owner_id, title, pinned, turn_count)"
            insert_values = "(:sid, :owner_id, :title, :pinned, 0)"
            insert_params["owner_id"] = owner
        conn.execute(
            text(f"INSERT INTO chat_session {insert_columns} VALUES {insert_values}"),
            insert_params,
        )
        return True


def soft_delete_session(session_id: str, owner_id: str | None = None) -> bool:
    """移入回收站：只标记 deleted_at，消息仍保留，可恢复。"""
    if _session_meta_ready is not True:
        return False
    where, params = _owner_where(session_id, owner_id)
    with _rw_engine().begin() as conn:
        result = conn.execute(
            text(f"UPDATE chat_session SET deleted_at = NOW() WHERE {where} AND deleted_at IS NULL"),
            params,
        )
        return bool(result.rowcount)


def restore_session(session_id: str, owner_id: str | None = None) -> bool:
    """从回收站恢复。"""
    if _session_meta_ready is not True:
        return False
    where, params = _owner_where(session_id, owner_id)
    with _rw_engine().begin() as conn:
        result = conn.execute(
            text(f"UPDATE chat_session SET deleted_at = NULL WHERE {where} AND deleted_at IS NOT NULL"),
            params,
        )
        return bool(result.rowcount)


def purge_session(session_id: str, owner_id: str | None = None) -> bool:
    """彻底删除会话（消息 + 会话记录），不可恢复；owner 非空时校验归属。"""
    where, params = _owner_where(session_id, owner_id)
    with _rw_engine().begin() as conn:
        exists = conn.execute(
            text(f"SELECT 1 FROM chat_session WHERE {where}"), params
        ).scalar()
        if not exists:
            return False
        conn.execute(
            text("DELETE FROM chat_turn WHERE session_id = :sid"), {"sid": session_id}
        )
        result = conn.execute(
            text(f"DELETE FROM chat_session WHERE {where}"), params
        )
        return bool(result.rowcount)


def empty_trash_sessions(owner_id: str | None = None) -> int:
    """清空回收站：删除已标记删除的会话及其消息；owner 非空时只清自己的。"""
    if _session_meta_ready is not True:
        return 0
    condition = "deleted_at IS NOT NULL"
    params: dict[str, Any] = {}
    owner = (owner_id or "").strip()[:64]
    if owner and ensure_session_owner_column():
        condition += " AND owner_id = :owner"
        params["owner"] = owner
    with _rw_engine().begin() as conn:
        conn.execute(
            text(
                f"DELETE FROM chat_turn WHERE session_id IN "
                f"(SELECT session_id FROM chat_session WHERE {condition})"
            ),
            params,
        )
        result = conn.execute(
            text(f"DELETE FROM chat_session WHERE {condition}"), params
        )
        return int(result.rowcount or 0)


def load_turns(
    session_id: str, limit: int = 50, owner_id: str | None = None
) -> list[dict[str, Any]] | None:
    """按会话取轮次（数据库为准）；会话不存在或不属于当前用户返回 None。"""
    has_request_id = _request_id_column_ready is True
    columns = "seq, question, rewritten, answer, sql_text, intent, created_at"
    if has_request_id:
        columns = f"{columns}, request_id"
    where, params = _owner_where(session_id, owner_id)
    with _ro_engine().connect() as conn:
        exists = conn.execute(
            text(f"SELECT 1 FROM chat_session WHERE {where}"), params
        ).scalar()
        if not exists:
            return None
        rows = (
            conn.execute(
                text(
                    f"SELECT {columns} "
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
            "request_id": str(item["request_id"] or "") if has_request_id else "",
        }
        for item in reversed(rows)
    ]


# ---------------------------------------------------------------- 对外入口
def remember_attachments(session_id: str | None, attachment_ids: list[str] | None) -> None:
    """记住会话最近一次成功解析的附件，供后续短追问/维度切换复用。"""
    if not session_id or not attachment_ids:
        return
    clean = [str(item) for item in attachment_ids if item]
    if not clean:
        return
    now = time.time()
    with _lock:
        _attachment_memory[session_id] = (now, clean[-4:])
        if len(_attachment_memory) > _MAX_MEMORY_SESSIONS:
            for key in list(_attachment_memory)[: len(_attachment_memory) - _MAX_MEMORY_SESSIONS]:
                _attachment_memory.pop(key, None)


def last_attachments(session_id: str | None) -> list[str]:
    """取最近一次附件；内存过期后回退到会话 slots，重启后也能续上。"""
    if not session_id:
        return []
    now = time.time()
    with _lock:
        item = _attachment_memory.get(session_id)
        if item:
            created, ids = item
            if now - created <= _ATTACHMENT_MEMORY_TTL:
                return list(ids)
            _attachment_memory.pop(session_id, None)
    context = load(session_id)
    slot = (context.slots or {}).get("_attachments") if context else None
    if not isinstance(slot, dict):
        return []
    try:
        created = float(slot.get("ts") or 0)
        ids = [str(item) for item in slot.get("ids") or [] if item]
    except (TypeError, ValueError):
        return []
    if not ids or now - created > _ATTACHMENT_MEMORY_TTL:
        return []
    with _lock:
        _attachment_memory[session_id] = (created, ids)
    return ids


def load(session_id: str | None, owner_id: str | None = None) -> SessionContext | None:
    """读穿透：内存优先，未命中从 MySQL 恢复；owner_id 非空时校验归属。"""
    if not session_id or not get_settings().context_enabled:
        return None
    context = _memory_get(session_id)
    if context is not None:
        if owner_id and context.owner_id and context.owner_id != owner_id:
            return None
        return context
    context = _db_load(session_id, owner_id=owner_id)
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
    preserve_slots: bool = False,
    request_id: str = "",
    owner_id: str = "",
) -> None:
    """请求结束后记录一轮；DB 不可用时降级纯内存，不阻断主流程。"""
    if not session_id or not get_settings().context_enabled:
        return
    owner = (owner_id or "").strip()[:64]
    with _lock:
        context = _memory_get(session_id) or _db_load(session_id, owner_id=owner or None)
        if context is None:
            context = SessionContext(
                session_id=session_id,
                title=(question or "")[:28],
                owner_id=owner,
            )
        elif owner and context.owner_id and context.owner_id != owner:
            # 同一 session_id 被另一个账号复用：拒绝写入，避免串号
            logger.warning("会话归属冲突，拒绝写入 session_id=%s", session_id)
            return
        elif owner and not context.owner_id:
            context.owner_id = owner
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
        # 通用问答 / 闲聊不携带投放槽位，也不应清掉上一轮的投放上下文
        if not preserve_slots:
            context.slots = slots or {}
        remembered = _attachment_memory.get(session_id)
        if remembered and time.time() - remembered[0] <= _ATTACHMENT_MEMORY_TTL:
            context.slots = {
                **(context.slots or {}),
                "_attachments": {"ids": remembered[1], "ts": remembered[0]},
            }
        context.turn_count = seq
        try:
            _db_upsert_session(context)
            _db_save_turn(session_id, turn, raw_answer=answer, request_id=request_id)
        except Exception:  # 数据库不可用：降级为纯内存，下次请求仍可续上下文
            pass
        _summarize_maybe(context)
        _memory_put(session_id, context)


# ---------------------------------------------------------------- 摘要
def _summarize_maybe(context: SessionContext) -> None:
    """兼容旧入口：摘要已改为按当前模型窗口预算自动触发。"""
    _compact_async(context)


def search_turns(
    keyword: str, limit: int = 50, *, engine=None, owner_id: str | None = None
) -> list[dict[str, Any]]:
    """跨会话搜索历史问题/回答（LIKE 匹配，量级小可接受；量大再上 FULLTEXT）。"""
    keyword_clean = (keyword or "").strip()
    if not keyword_clean:
        return []
    conn_engine = engine or _ro_engine()
    pattern = f"%{keyword_clean}%"
    owner = (owner_id or "").strip()[:64]
    has_owner = ensure_session_owner_column()
    owner_sql = ""
    params: dict[str, Any] = {"kw": pattern, "n": limit}
    if has_owner and owner:
        owner_sql = " AND s.owner_id = :owner"
        params["owner"] = owner
    with conn_engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT t.session_id AS session_id, s.title AS title, t.seq AS seq, "
                    "t.question AS question, t.answer AS answer, t.created_at AS created_at "
                    "FROM chat_turn t JOIN chat_session s ON s.session_id = t.session_id "
                    "WHERE (t.question LIKE :kw OR t.answer LIKE :kw)"
                    f"{owner_sql} "
                    "ORDER BY t.created_at DESC LIMIT :n"
                ),
                params,
            )
            .mappings()
            .all()
        )
    return [
        {
            "session_id": str(item["session_id"]),
            "title": str(item["title"] or ""),
            "seq": int(item["seq"] or 0),
            "question": str(item["question"] or ""),
            "answer": (str(item["answer"] or ""))[:160],
            "created_at": str(item["created_at"] or ""),
        }
        for item in rows
    ]
