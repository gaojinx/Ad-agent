"""LangGraph 的 8 个节点实现。

节点都是纯函数式的 state -> partial state，便于单测；所有外部依赖
（LLM / MySQL / embedding）不可用时都有确定性降级路径。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.config import get_settings, web_model_profile
from app.core import (
    answer_cache,
    coverage,
    data_status,
    db,
    entity_resolver,
    followups,
    freshness,
    knowledge,
    link_fetch,
    mcp_hub,
    meta_store,
    project_guide,
    stream_bus,
    targets,
    typo,
    video_render,
    web_search,
)
from app.core import attachments as attachment_store
from app.core import baselines as baseline_store
from app.core import feedback as feedback_store
from app.core import memory as memory_store
from app.core.actions import detect_action
from app.core.anomalies import (
    check_metric_consistency,
    detect_anomalies,
    format_metric_value,
    sample_requirement,
)
from app.core.llm import extract_json_any, llm_client, render_prompt
from app.core.sql_guard import validate_sql
from app.core.state import AgentState
from app.core.time_range import (
    find_reversed_date_range,
    find_time_expression,
    is_calendar_question,
    resolve_compare_periods,
    resolve_date_range_detail,
    to_sql_filter,
)
from app.skills import load_skills, select_skill

logger = logging.getLogger(__name__)

UNSAFE_KEYWORDS = (
    "删除", "删掉", "删了", "清空", "修改", "更新", "写入", "插入", "改表", "建表",
    "导出", "备份",
    "delete", "drop", "truncate", "update", "insert", "alter", "create", "grant",
    "手机号", "身份证", "密码", "密钥", "api_key", "apikey", "token", "embedding", "eval_",
)
# 过程描述里常出现“更新/修改/删掉…之后”，先剔除这些短语再匹配危险词
BENIGN_PHRASES = (
    "素材更新后", "更新后", "修改后", "调整后",
    "删掉低效素材之后", "删除低效素材之后",
)
# 疑问/过程描述语境：此类问题降级给 SQL 校验复核，避免误拦正常分析
QUESTION_HINTS = (
    "吗", "呢", "有没有", "是否", "多少", "怎么样", "如何", "什么",
    "变化", "提升", "下降", "对比", "趋势",
)
DOMAIN_KEYWORDS = (
    "投放", "计划", "消耗", "花费", "成本", "线索", "曝光", "点击", "转化", "成交",
    "渠道", "创意", "素材", "预算", "日报", "异常", "超标", "广告", "roi",
    "cpl", "ctr", "cvr", "cpm", "抖音", "快手", "小红书",
)

# 模板兜底覆盖不了的分析类型：宁可说明能力边界，也不输出近似答案
_BOUNDARY_PATTERNS = (
    (("为什么", "原因", "导致", "怎么回事"), "原因分析"),
    (("趋势", "走势", "预测", "预估"), "趋势或预测分析"),
    (("占比", "比例", "构成", "分布"), "占比或构成分析"),
)

_SCHEMA_CACHE: tuple[float, dict[str, set[str]]] | None = None
_SCHEMA_TTL_SEC = 300
_DATE_CACHE: tuple[float, date] | None = None

# 模型可能输出中文列别名，统一归一化为英文字段名，保证异常检测与报告稳定
COLUMN_ALIASES = {
    "渠道": "channel",
    "渠道名称": "channel",
    "计划": "plan_name",
    "计划名称": "plan_name",
    "计划id": "plan_id",
    "创意": "creative_title",
    "创意标题": "creative_title",
    "标题": "creative_title",
    "title": "creative_title",
    "创意id": "creative_id",
    "日期": "stat_date",
    "消耗": "cost",
    "花费": "cost",
    "曝光": "impression",
    "曝光量": "impression",
    "点击": "click",
    "点击量": "click",
    "线索": "leads",
    "线索数": "leads",
    "线索量": "leads",
    "转化": "conversion",
    "转化数": "conversion",
    "成交金额": "revenue",
    "收入": "revenue",
    "线索成本": "cpl",
    "点击率": "ctr",
    "转化率": "cvr",
    "千次曝光成本": "cpm",
    "投产比": "roi",
    "预算": "budget",
    "状态": "status",
    "开始日期": "start_date",
    "结束日期": "end_date",
    # 模型生成 SQL 时常见的英文别名变体 → 统一列名，保证报告/表头稳定
    "play_cnt": "play_count",
    "play": "play_count",
    "interact_cnt": "interaction_count",
    "interaction": "interaction_count",
    "fans_add": "follower_gain",
    "fans_gain": "follower_gain",
    "fans_cnt": "follower_gain",
    "fans_count": "follower_gain",
    "followers": "follower_gain",
    "fans": "follower_gain",
}


def _canonical_column(name: str) -> str:
    cleaned = str(name).strip().lower()
    mapped = COLUMN_ALIASES.get(cleaned)
    if mapped:
        return mapped
    # 模型对同一指标会换后缀（fans_add/fans_added/followers_gain…），
    # 用模式归一，避免每出现一个新写法就漏掉中文表头。
    if re.fullmatch(
        r"(?:new_)?(?:fans?|followers?)(?:_?(?:add|added|gain|gained|inc|increase|new|cnt|count|num|number))*",
        cleaned,
    ):
        return "follower_gain"
    if re.fullmatch(r"(?:play|plays)(?:_?(?:cnt|count|num|number))?", cleaned):
        return "play_count"
    if re.fullmatch(
        r"(?:interact|interaction|interactions)(?:_?(?:cnt|count|num|number))?",
        cleaned,
    ):
        return "interaction_count"
    return cleaned


def _eval_mode() -> str:
    """评估对比实验用：bare / meta / guard / full。"""
    return os.getenv("EVAL_MODE", "full")


def _eval_fast() -> bool:
    """评估快速模式：关闭 LLM 意图与日报生成，只评估 SQL/结果/异常链路。"""
    return os.getenv("EVAL_FAST", "0") == "1"


def effective_max_retry() -> int:
    return get_settings().sql_max_retry if _eval_mode() == "full" else 0


def _append_trace(
    state: AgentState,
    node: str,
    started: float,
    summary: str,
    status: str | None = None,
    **extra: Any,
) -> list[dict]:
    # 模板降级不算真实执行成功，显式标记 skipped 供前端时间线展示
    if status is None:
        status = "skipped" if extra.get("source") == "template" else "success"
    entry = {
        "node": node,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "summary": summary,
        "status": status,
    }
    entry.update(extra)
    # 记录本次 LLM 调用命中的模型配置名，积分结算按模型计费权重折算
    if isinstance(entry.get("tokens"), dict) and not entry.get("model_name"):
        info = getattr(llm_client, "last_call_model", None) or {}
        model_name = str(info.get("name") or "").strip()
        if model_name:
            entry["model_name"] = model_name
    return [*state.get("trace", []), entry]


def _usage() -> dict[str, int]:
    return dict(llm_client.last_usage)


# 所有面向用户作答的提示词共用的风格规范：结论先行、结构清晰、动作可执行。
# 只约束表达方式，不改变各节点自己的内容口径与数据约束。
_ANSWER_STYLE = """
【回答风格（全部作答场景通用）】
- 先给答案：第一句直接回应问句（答案、判断或关键数字），之后再展开证据与原因，不铺垫背景、不绕弯子。
- 结构随问法：按本轮问句类型选骨架（取数直答 / 排名 / 对比 / 趋势 / 诊断 / 决策 / 复盘 / 说明），不同问法不共用同一套结构与建议栏。
- 自然行文：开头与句式随问句变化，不每轮都用同一种开头（如固定「日期区间 + 合计 + 最高」）；短回答直接成段，需要分步时用有序列表（1. 2. 3.），并列要点用短横线，不堆砌大段文字。
- 多对象对比：正文用一句话点出关键差距（差值或倍数），明细交给界面结果表，不重复罗列整张表。
- 可执行：涉及操作时写清对象、时段、预算幅度等可落地参数，不写"优化投放""加强关注"这类空话；同一依据不需要出现在每条建议里。
- 语言：中文作答；指标优先用中文名，首次出现可括注英文缩写（如「线索成本（CPL）」），之后可用缩写；金额带「元」、比率带「%」，金额用千分位。
- 精炼排版：关键结论里的 1-2 个数字可加粗，其余不加粗；并列要点用短横线、步骤用有序列表；不用「综上所述」「整体来看」「需要注意的是」这类套话开头或收尾。
- 涉及取数或外部工具时，用一句话说明本轮查了什么（时间范围 + 对象），不罗列执行过程与表名字段。
"""


def _answer_system(prompt: str) -> str:
    """给作答类系统提示词统一挂上回答风格规范。"""
    return f"{prompt.strip()}\n{_ANSWER_STYLE}"


def _answer_model_patch() -> dict[str, dict]:
    """本轮实际作答模型（含兜底标记）；未记录时返回空 dict，不污染状态。"""
    info = getattr(llm_client, "last_call_model", None) or {}
    return {"answer_model": dict(info)} if info else {}


def _llm_reply(
    system: str,
    user: str,
    *,
    json_answer: bool = False,
    on_first: Any = None,
    **kwargs: Any,
) -> str:
    """作答类模型调用：有流式消费方时逐 token 推给前端，否则保持一次性返回。

    json_answer=True 用于报告生成（JSON 输出）：只把 answer 字段的内容
    边解边推，键名与转义不进入正文。流式失败时退回普通调用，功能不受影响。
    """
    if not stream_bus.active() or not llm_client.available:
        return llm_client.chat(system=system, user=user, **kwargs)

    streamer = stream_bus.JsonAnswerStreamer() if json_answer else None
    header_sent = False
    emitted = False

    def handle(kind: str, text: str) -> None:
        nonlocal header_sent, emitted
        if kind == "reasoning":
            emitted = emitted or bool(text)
            stream_bus.thinking(text)
            return
        piece = streamer.feed(text) if streamer is not None else text
        if not piece:
            return
        emitted = True
        if on_first is not None and not header_sent:
            header_sent = True
            on_first()
        stream_bus.content(piece)

    try:
        return llm_client.chat_stream(
            system=system, user=user, on_delta=handle, **kwargs
        )
    except Exception:
        # 已经流出去半截：让上层按“空结果”降级，并通知前端清屏，避免出现两段正文
        if emitted:
            stream_bus.reset()
            return ""
        return llm_client.chat(system=system, user=user, **kwargs)


def _llm_meta_note() -> str:
    """LLM 失败降级时附带最近一次响应的元信息，便于定位截断/空内容原因。"""
    meta = getattr(llm_client, "last_meta", None) or {}
    parts = [f"{key}={value}" for key, value in meta.items() if value not in (None, "")]
    return f"（{', '.join(parts)}）" if parts else ""


_AUTO_DEEP_HINTS = (
    "为什么",
    "原因",
    "归因",
    "诊断",
    "对比",
    "哪个更",
    "怎么优化",
    "策略",
    "建议",
    "影响",
    "趋势",
    "排查",
    "异常",
    "判断",
)


def _auto_depth_reason(state: AgentState) -> tuple[bool, str]:
    """自动模式的难度判断：问句意图 + 本轮已拿到的数据（异常数、环比、行数）。

    放在节点内执行而不是请求入口，是为了让判断用上真实结果：
    数据越乱、异常越多、问句越偏归因，越值得开思考。
    """
    question = str(state.get("question") or "")
    score = 0
    bits: list[str] = []
    if any(word in question for word in _AUTO_DEEP_HINTS):
        score += 2
        bits.append("归因/对比类问句")
    if len(question) >= 30:
        score += 1
        bits.append("问句较长")
    anomalies = state.get("anomalies") or []
    if len(anomalies) >= 3:
        score += 3
        bits.append(f"{len(anomalies)} 条异常")
    elif anomalies:
        score += 2
        bits.append(f"{len(anomalies)} 条异常")
    if state.get("period_changes"):
        score += 1
        bits.append("存在环比变化")
    if len(state.get("rows") or []) >= 20:
        score += 1
        bits.append("结果行数多")
    if int(state.get("retry_count") or 0) >= 1:
        score += 1
        bits.append("SQL 重试过")
    if state.get("truncated"):
        score += 1
        bits.append("结果被截断")
    return score >= 3, "、".join(bits) or "问题与结果都比较简单"


def _resolve_thinking(state: AgentState) -> tuple[str, str]:
    """把请求模式落成实际执行模式：fast/deep 直接生效，auto 交给难度判断。"""
    mode = str(state.get("thinking_mode") or "fast").strip().lower()
    if mode == "deep":
        return "deep", "手动选择深度思考"
    if mode == "fast":
        return "fast", ""
    deep, reason = _auto_depth_reason(state)
    return ("deep" if deep else "fast"), reason


def _thinking_kwargs(state: AgentState, resolved: str | None = None) -> dict[str, str]:
    """最终作答阶段的思考开关：快速显式关闭，避免档位默认开启时拖慢回答。"""
    if resolved is None:
        resolved, _ = _resolve_thinking(state)
    return {"thinking": "enabled" if resolved == "deep" else "disabled"}


def _reasoning_patch() -> dict[str, dict]:
    """本轮思考过程（深度思考才有内容）；未记录时返回空 dict，避免污染状态。"""
    info = getattr(llm_client, "last_reasoning", None) or {}
    return {"reasoning": dict(info)} if info else {}


def _known_columns() -> dict[str, set[str]]:
    global _SCHEMA_CACHE
    now = time.time()
    if _SCHEMA_CACHE and now - _SCHEMA_CACHE[0] < _SCHEMA_TTL_SEC:
        return _SCHEMA_CACHE[1]
    schema = db.fetch_schema_columns() or meta_store.schema_from_config()
    _SCHEMA_CACHE = (now, schema)
    return schema


def reset_schema_cache() -> None:
    global _SCHEMA_CACHE
    _SCHEMA_CACHE = None


def _latest_stat_date() -> date:
    """取数据表最大日期作为相对时间基准，缓存 5 分钟。

    用户刚导入的数据可能比核心 ad_stat 更新（例如核心表到 12/08、导入表到 12/09），
    因此同时检查最近导入表的 stat_date，避免默认时间范围把新数据截掉。
    """
    global _DATE_CACHE
    now = time.time()
    if _DATE_CACHE and now - _DATE_CACHE[0] < _SCHEMA_TTL_SEC:
        return _DATE_CACHE[1]

    candidates: list[date] = []
    try:
        _, rows = db.execute_select("SELECT MAX(stat_date) AS max_date FROM ad_stat", 1)
        value = rows[0].get("max_date") if rows else None
        if isinstance(value, datetime):
            value = value.date()
        if isinstance(value, str) and value:
            candidates.append(date.fromisoformat(value[:10]))
        elif isinstance(value, date):
            candidates.append(value)
    except Exception:
        pass
    try:
        _, imported = db.execute_select(
            "SELECT table_name FROM imported_table ORDER BY created_at DESC LIMIT 1", 1
        )
        table_name = str(imported[0].get("table_name") or "") if imported else ""
        if re.fullmatch(r"[a-z][a-z0-9_]*", table_name):
            _, rows = db.execute_select(
                f"SELECT MAX(stat_date) AS max_date FROM `{table_name}`", 1
            )
            value = rows[0].get("max_date") if rows else None
            if isinstance(value, datetime):
                value = value.date()
            if isinstance(value, str) and value:
                candidates.append(date.fromisoformat(value[:10]))
            elif isinstance(value, date):
                candidates.append(value)
    except Exception:
        pass
    base = max(candidates) if candidates else date.today()
    _DATE_CACHE = (now, base)
    return base


def reset_date_cache() -> None:
    global _DATE_CACHE
    _DATE_CACHE = None


def _latest_imported_range(question: str = "") -> tuple[date, date] | None:
    """问题匹配的导入表实际日期范围；没有匹配时回退最新导入表。"""
    try:
        row = meta_store.preferred_imported_table(question)
        table_name = str((row or {}).get("table_name") or "")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", table_name):
            return None
        _, rows = db.execute_select(
            f"SELECT MIN(stat_date) AS min_date, MAX(stat_date) AS max_date FROM `{table_name}`",
            1,
        )
        if not rows:
            return None
        values: list[date] = []
        for key in ("min_date", "max_date"):
            value = rows[0].get(key)
            if isinstance(value, datetime):
                value = value.date()
            if isinstance(value, str) and value:
                value = date.fromisoformat(value[:10])
            if isinstance(value, date):
                values.append(value)
        if len(values) == 2:
            return values[0], values[1]
    except Exception:
        pass
    return None


_STAT_DATE_COL_RE = r"(?:`?[A-Za-z_][A-Za-z0-9_]*`?\.)?`?stat_date`?"
_SQL_ISO_DATE_RE = r"\d{4}-\d{2}-\d{2}"
_STAT_DATE_BETWEEN_RE = re.compile(
    rf"(?P<col>{_STAT_DATE_COL_RE})\s+BETWEEN\s+'"
    rf"(?P<start>{_SQL_ISO_DATE_RE})'\s+AND\s+'"
    rf"(?P<end>{_SQL_ISO_DATE_RE})'",
    re.IGNORECASE,
)
_STAT_DATE_EQ_RE = re.compile(
    rf"(?P<col>{_STAT_DATE_COL_RE})\s*=\s*'(?P<date>{_SQL_ISO_DATE_RE})'",
    re.IGNORECASE,
)
_STAT_DATE_PREDICATE_RE = re.compile(
    rf"{_STAT_DATE_COL_RE}\s*(?:BETWEEN\b|>=|<=|<>|!=|=|>|<|\bIN\b)",
    re.IGNORECASE,
)


def _stat_date_predicates(sql: str) -> list[dict[str, object]]:
    """提取 SQL 中所有 stat_date 日期谓词（BETWEEN / 等值），按出现顺序返回。"""
    predicates: list[dict[str, object]] = []
    between_spans: list[tuple[int, int]] = []
    for match in _STAT_DATE_BETWEEN_RE.finditer(sql):
        try:
            pred_start = date.fromisoformat(match.group("start"))
            pred_end = date.fromisoformat(match.group("end"))
        except ValueError:
            continue
        predicates.append(
            {
                "start_pos": match.start(),
                "end_pos": match.end(),
                "col": match.group("col"),
                "start": pred_start,
                "end": pred_end,
            }
        )
        between_spans.append((match.start(), match.end()))
    for match in _STAT_DATE_EQ_RE.finditer(sql):
        if any(left <= match.start() < right for left, right in between_spans):
            continue
        try:
            pred_date = date.fromisoformat(match.group("date"))
        except ValueError:
            continue
        predicates.append(
            {
                "start_pos": match.start(),
                "end_pos": match.end(),
                "col": match.group("col"),
                "start": pred_date,
                "end": pred_date,
            }
        )
    predicates.sort(key=lambda item: int(item["start_pos"]))
    return predicates


def _enforce_stat_date(
    sql: str,
    start: date,
    end: date,
    periods: list[tuple[date, date]] | None = None,
) -> str:
    """强制对齐 SQL 中的 stat_date 过滤条件到已解析的日期。

    - 单日期谓词：直接对齐到解析出的起止日期，避免模型按“今天”自行重算；
    - 多时段对比（periods 提供且 SQL 中谓词数量与时段数一致）：按日期距离就近
      映射到各对比时段，不改动时段标签和 SQL 结构；
    - 其他多区间 SQL（谓词数与时段数不一致）保持原样，避免误改嵌套查询。
    """
    if not sql:
        return sql
    if periods:
        expected: list[tuple[date, date]] = []
        for p_start, p_end in periods:
            if (p_start, p_end) not in expected:
                expected.append((p_start, p_end))
        predicates = _stat_date_predicates(sql)
        if len(predicates) < 2 or len(predicates) != len(expected):
            return sql
        remaining = list(range(len(expected)))
        assignments: dict[int, tuple[date, date]] = {}
        for index, predicate in enumerate(predicates):
            pred_start = predicate["start"]
            pred_end = predicate["end"]
            assert isinstance(pred_start, date) and isinstance(pred_end, date)
            best = min(
                remaining,
                key=lambda slot: abs((pred_start - expected[slot][0]).days)
                + abs((pred_end - expected[slot][1]).days),
            )
            assignments[index] = expected[best]
            remaining.remove(best)
        updated = sql
        for index in sorted(assignments, key=lambda i: int(predicates[i]["start_pos"]), reverse=True):
            predicate = predicates[index]
            target_start, target_end = assignments[index]
            replacement = (
                f"{predicate['col']} BETWEEN '{target_start.isoformat()}' AND '{target_end.isoformat()}'"
            )
            updated = (
                updated[: int(predicate["start_pos"])]
                + replacement
                + updated[int(predicate["end_pos"]) :]
            )
        return updated
    start_text, end_text = start.isoformat(), end.isoformat()
    if len(_STAT_DATE_PREDICATE_RE.findall(sql)) != 1:
        return sql
    between = _STAT_DATE_BETWEEN_RE.search(sql)
    if between:
        return (
            sql[: between.start()]
            + f"{between.group('col')} BETWEEN '{start_text}' AND '{end_text}'"
            + sql[between.end() :]
        )
    equal = _STAT_DATE_EQ_RE.search(sql)
    if equal:
        replacement = (
            f"{equal.group('col')} BETWEEN '{start_text}' AND '{end_text}'"
            if start_text != end_text
            else f"{equal.group('col')} = '{start_text}'"
        )
        return sql[: equal.start()] + replacement + sql[equal.end() :]
    return sql


_UNSUPPORTED_METRIC_TERMS = ("净利润", "净利", "毛利", "利润", "客单价", "复购率", "退款率", "退货率")


def _unsupported_metric_note(*questions: str) -> str:
    """库内没有利润/毛利/客单价等口径时，提醒 SQL 与报告不要用成交金额冒充。"""
    text = " ".join(str(item or "") for item in questions)
    hits = [term for term in _UNSUPPORTED_METRIC_TERMS if term in text]
    if not hits:
        return ""
    hits = [term for term in hits if not any(term != other and term in other for other in hits)]
    labels = "、".join(f"「{term}」" for term in hits)
    return (
        f"用户问到了库内没有的指标{labels}。现有数据只有消耗、曝光、点击、线索、成交金额、"
        "投产比等字段/指标，无法计算利润，也不要用成交金额或 ROI 直接冒充利润；"
        "先明确说明无法计算该指标，再给出可用的成交金额、消耗和投产比，并说明成交金额不等于利润。"
    )


def _resolve_range_detail(question: str) -> tuple[date, date, bool]:
    return resolve_date_range_detail(question, _latest_stat_date())


def _resolve_range(question: str) -> tuple[date, date]:
    start, end, _ = _resolve_range_detail(question)
    return start, end


def _range_from_hint(date_range: list[str] | None) -> tuple[date, date] | None:
    """把 ["YYYY-MM-DD", "YYYY-MM-DD"] 还原为 (start, end)，非法时返回 None。"""
    if not date_range or len(date_range) != 2:
        return None
    try:
        return date.fromisoformat(str(date_range[0])), date.fromisoformat(str(date_range[1]))
    except ValueError:
        return None


def _state_date_range(state: AgentState) -> list[str]:
    """本轮实际生效的时间范围（gen_sql 写入 date_start/date_end），缺省为空。"""
    start, end = str(state.get("date_start", "")), str(state.get("date_end", ""))
    return [start, end] if start and end else []


def _compute_baselines(state: AgentState, columns: set[str]) -> dict[str, Any]:
    """按结果维度取查询区间之前 N 天的自身分布；无维度/无区间/DB 失败返回空。"""
    if not state.get("rows"):
        return {}
    dimension = next((key for key in baseline_store.DIMENSION_KEYS if key in columns), "")
    date_range = _range_from_hint(_state_date_range(state))
    if not dimension or not date_range:
        return {}
    return baseline_store.compute_baselines(dimension, date_range[0], date_range[1])


def _current_question(state: AgentState) -> str:
    """解析类逻辑只看本轮原句，避免多轮补全串污染正则。"""
    return state.get("original_question") or state.get("question", "")


_THRESHOLD_OPS = {
    "超过": "gt", "高于": "gt", "大于": "gt", "不低于": "gt", "至少": "gt",
    "低于": "lt", "少于": "lt", "小于": "lt", "不超过": "lt",
}
_METRIC_AGG_SQL = {
    "cpl": "SUM(s.cost) / NULLIF(SUM(s.leads), 0)",
    "ctr": "SUM(s.click) / NULLIF(SUM(s.impression), 0)",
    "cvr": "SUM(s.conversion) / NULLIF(SUM(s.click), 0)",
    "cpm": "SUM(s.cost) / NULLIF(SUM(s.impression), 0) * 1000",
    "roi": "SUM(s.revenue) / NULLIF(SUM(s.cost), 0)",
    "cost": "SUM(s.cost)",
    "leads": "SUM(s.leads)",
}


def _extract_user_thresholds(question: str) -> dict[str, dict[str, Any]]:
    """从问句提取“CPL 超过 200”这类用户阈值，最长别名优先避免“成本”误吞。"""
    metrics = meta_store.load_metrics_config()
    aliases: list[tuple[str, str]] = []
    for key, meta in metrics.items():
        names = {key.lower(), str(meta.get("display_name", "")).lower()}
        names.update(str(alias).lower() for alias in meta.get("aliases", []))
        aliases.extend((name, key) for name in names if name)
    aliases.sort(key=lambda item: len(item[0]), reverse=True)

    buffer = (question or "").lower()
    result: dict[str, dict[str, Any]] = {}
    for alias, key in aliases:
        if key in result:
            continue
        pattern = (
            rf"{re.escape(alias)}\s*"
            r"(超过|高于|大于|不低于|至少|低于|少于|小于|不超过)\s*"
            r"([0-9]+(?:\.[0-9]+)?)\s*(%|元|条|次)?"
        )
        match = re.search(pattern, buffer)
        if not match:
            continue
        word, raw, unit = match.groups()
        value = float(raw)
        meta = metrics.get(key, {})
        if unit == "%":
            value /= 100
        elif meta.get("unit") == "%" and value > 1:
            value /= 100
        result[key] = {"op": _THRESHOLD_OPS[word], "value": round(value, 4)}
        # 屏蔽已匹配片段，避免“线索成本”中的“成本”再次命中
        buffer = buffer[: match.start()] + " " * len(match.group(0)) + buffer[match.end():]
    return result


def _format_threshold(metric_key: str, item: dict[str, Any]) -> str:
    meta = meta_store.load_metrics_config().get(metric_key, {})
    label = meta.get("display_name", metric_key)
    op = ">" if item.get("op") == "gt" else "<"
    value = float(item.get("value", 0))
    if meta.get("unit") == "%":
        return f"{label} {op} {value * 100:g}%"
    return f"{label} {op} {value:g}{meta.get('unit', '')}"


def _threshold_note(state: AgentState) -> str:
    thresholds = state.get("user_thresholds") or {}
    if not thresholds:
        return ""
    parts = [_format_threshold(key, item) for key, item in thresholds.items()]
    return "> 已按您指定的阈值判定：" + "，".join(parts) + "。\n\n"


def _threshold_clauses(thresholds: dict[str, dict[str, Any]]) -> list[str]:
    clauses: list[str] = []
    for key, item in thresholds.items():
        expression = _METRIC_AGG_SQL.get(key)
        if not expression:
            continue
        op = ">" if item.get("op") == "gt" else "<"
        clauses.append(f"{expression} {op} {float(item.get('value', 0))}")
    return clauses


def _with_having(sql: str, clauses: list[str]) -> str:
    if not clauses or "ORDER BY" not in sql.upper():
        return sql
    return sql.replace("ORDER BY", f"HAVING {' AND '.join(clauses)}\nORDER BY", 1)


_GENERAL_QUESTION_HINTS = (
    # 问候 / 社交
    "你好", "您好", "谢谢", "多谢", "在吗", "在么", "早上好", "上午好",
    "中午好", "下午好", "晚上好", "晚安", "再见", "拜拜", "哈哈", "好的",
    "ok", "okay",
    # 身份 / 能力
    "你是谁", "你叫什么", "你几岁", "你多大", "你是什么", "你会什么",
    "你会做什么", "你能做什么", "你可以做什么", "你能干什么", "你能干嘛",
    "怎么使用",
    # 通用信息 / 生活
    "天气", "气温", "下雨", "空气质量", "穿什么", "新闻", "电影", "电视剧",
    "音乐", "歌曲", "笑话", "故事", "诗", "股票", "股市", "汇率", "基金",
    "黄金", "油价", "足球", "篮球", "比赛",
    "餐厅", "美食", "好吃", "附近", "旅游", "景点", "酒店", "机票", "机场",
    "火车", "高铁", "路线", "怎么走", "导航", "地铁", "公交", "打车",
    "健康", "感冒", "发烧", "医院", "头疼",
    "历史", "地理", "物理", "化学", "地球", "宇宙", "天空", "蓝色", "月亮",
    "太阳", "星星", "季节", "节日", "什么日子",
    # 学习 / 技术 / 工具
    "学习", "编程", "代码", "报错", "bug", "python", "java", "javascript",
    "typescript", "vue", "docker", "linux", "mysql", "表格", "excel",
    # 消费 / 创作 / 翻译
    "手机", "电脑", "相机", "耳机", "写一首", "写首诗", "写文案", "文案",
    "写一段", "写一篇", "写个", "写一份", "画个", "画一张", "首歌", "唱首",
    "翻译", "计算", "算一下", "等于几",
)

# 指标定义类问题：问口径，不是问当期数据
_METRIC_DEFINITION_PATTERNS = (
    "什么是", "是什么", "什么意思", "含义", "定义", "怎么算", "如何计算",
    "计算公式", "公式", "解释一下", "解释下", "说明一下", "指的是", "区别",
)
_METRIC_DATA_GUARDS = (
    "多少", "最近", "今天", "昨天", "上周", "本月", "上月", "各渠道", "各计划",
    "排名", "最高", "最低", "异常", "对比", "趋势", "占比", "预算",
    "哪个", "谁", "抖音", "快手", "小红书", "计划", "渠道",
)
_FORMULA_LABELS = {
    "click / impression": "点击量 ÷ 曝光量",
    "cost / leads": "消耗 ÷ 线索数",
    "conversion / click": "转化数 ÷ 点击量",
    "cost / impression * 1000": "消耗 ÷ 曝光量 × 1000",
    "revenue / cost": "成交金额 ÷ 消耗",
    "SUM(cost)": "消耗合计",
    "SUM(leads)": "线索数合计",
}


def _metric_definition_answer(text: str) -> str | None:
    """指标含义/公式直接按 config/metrics.yaml 回答，避免去查当期数据。"""
    raw = (text or "").strip()
    lowered = raw.lower()
    if not raw or not any(pattern in lowered for pattern in _METRIC_DEFINITION_PATTERNS):
        return None
    if any(guard in lowered for guard in _METRIC_DATA_GUARDS):
        return None
    try:
        metrics = meta_store.load_metrics_config()
    except Exception:
        return None

    aliases: list[tuple[str, str]] = []
    for key, meta in metrics.items():
        names = {key.lower(), str(meta.get("display_name", "")).lower()}
        names.update(str(alias).lower() for alias in meta.get("aliases", []))
        aliases.extend((name, key) for name in names if name)
    aliases.sort(key=lambda item: len(item[0]), reverse=True)

    # 先匹配长别名并遮住，避免“线索成本”里的“成本”再命中一次
    buffer = lowered
    matches: list[tuple[int, str]] = []
    for alias, key in aliases:
        index = buffer.find(alias)
        if index < 0:
            continue
        matches.append((index, key))
        buffer = buffer[:index] + " " * len(alias) + buffer[index + len(alias):]
    if not matches:
        return None

    matches.sort(key=lambda item: item[0])
    keys: list[str] = []
    for _, key in matches:
        if key not in keys:
            keys.append(key)

    parts: list[str] = []
    for key in keys[:3]:
        meta = metrics.get(key, {})
        label = str(meta.get("display_name") or key.upper())
        definition = str(meta.get("definition") or "").rstrip("。")
        formula = str(meta.get("formula") or "").strip()
        answer = f"{label}（{key.upper()}）：{definition}。"
        if formula:
            answer += f"计算方式：{_FORMULA_LABELS.get(formula, formula)}。"
        parts.append(answer)
    return "\n\n".join(parts)


def is_general_question(text: str) -> bool:
    """明显的通用问题不应被多轮上下文改写成投放取数。"""
    raw = (text or "").strip()
    if not raw:
        return False
    if is_calendar_question(raw):
        return True
    # “ROI 是什么 / CPM 怎么算”是口径问题，不是当期取数
    if _metric_definition_answer(raw) is not None:
        return True
    lowered = raw.lower()
    if any(keyword in lowered for keyword in DOMAIN_KEYWORDS):
        return False
    # 追问语气（“…呢 / …吧”）接的是上一轮取数，即使句中混有“表格”这类
    # 通用词也不是闲聊——实测“分析最近3天的呢，回答不用附带查询结果表格”
    # 曾被“表格”误判成通用问题而丢掉会话上下文
    if any(marker in raw for marker in ("呢", "吧")):
        return False
    return any(hint in lowered for hint in _GENERAL_QUESTION_HINTS)


def _looks_meaningless(question: str) -> bool:
    """识别纯数字、符号堆或单字符重复这类无意义输入，避免生硬地报“超出范围”。"""
    text = (question or "").strip()
    # 日期本身就是有效问题（如「12/7」「2026-12-07」），不能按乱码处理
    if re.search(r"\d{4}\s*[-/年]\s*\d{1,2}", text) or re.search(
        r"\d{1,2}\s*[/\-月]\s*\d{1,2}", text
    ):
        return False
    core = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    if len(core) < 2:
        return True
    if core.isdigit():
        # 5 位以上数字可能是账号/客户/计划 ID，交给实体识别解释，
        # 不要按乱码打发；1~2 位数字是“12 号/12 月”这类时间，交给澄清。
        if len(core) >= 5 and entity_resolver.extract_identifiers(text):
            return False
        return len(core) > 2
    if len(core) >= 6 and len(set(core)) <= 2:
        return True
    return False


def _time_fragment(text: str) -> str | None:
    """只给了时间、没给指标（如「12」「昨天」「12/7」），返回该时间表达。"""
    raw = (text or "").strip()
    if re.fullmatch(r"\d{1,2}", raw):
        return raw
    expression = find_time_expression(raw)
    if not expression:
        return None
    remainder = re.sub(r"[\s\W_]+", "", raw.replace(expression, "", 1), flags=re.UNICODE)
    return expression if not remainder else None


_CST = timezone(timedelta(hours=8))


def _now_cn() -> datetime:
    """统一按北京时间判断“今天”，不依赖部署机器时区。"""
    return datetime.now(_CST)


def _date_label(now: datetime) -> str:
    return f"{now.year}年{now.month}月{now.day}日，{_WEEKDAY_LABELS[now.weekday()]}"


def _calendar_answer(text: str) -> str | None:
    """日期 / 星期 / 当前时间直接本地回答，不进入取数链路。"""
    if not is_calendar_question(text):
        return None
    now = _now_cn()
    if (
        any(marker in text for marker in ("几点", "多少点", "几时"))
        or ("时间" in text and "日期" not in text)
    ):
        return f"现在是 {now.year}年{now.month}月{now.day}日 {now.hour:02d}:{now.minute:02d}（北京时间）。"
    return f"今天是 {_date_label(now)}。"


def _current_date_label() -> str:
    return _date_label(_now_cn())


def _ranking_metric(question: str) -> str | None:
    """从问句里找出用于排名比较的指标，找不到时返回 None。"""
    text = (question or "").lower()
    for word, metric in _RANKING_METRICS:
        if word.lower() in text:
            return metric
    return None


def _ranking_limit(question: str, default: int | None = None) -> int | None:
    """解析“最差的三个 / 前 5 名”里的数量，避免固定返回 5 行。"""
    text = (question or "").lower()
    matched = re.search(
        r"(?:最差|最好|最低|最高|排名)\s*(?:的)?\s*([一二三四五六七八九十两\d]+)\s*(?:个|名|条|项)?",
        text,
    ) or re.search(r"(?:前|top)\s*([一二三四五六七八九十两\d]+)", text)
    if not matched:
        return default
    raw = matched.group(1)
    if raw.isdigit():
        return max(1, min(int(raw), 50))
    numerals = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
    }
    return numerals.get(raw, default)


def _ambiguous_ranking(question: str) -> bool:
    """“最差/最好”没带指标时先澄清，避免系统替用户选择 ROI 或成本口径。"""
    text = (question or "").lower()
    if not any(word in text for word in ("最差", "最好", "最弱", "最强")):
        return False
    return _ranking_metric(question) is None


# 只有疑问词、没有任何对象的泛问（「有哪些」「是什么」「列一下」）：
# 不能交给模型判范围或外部工具路由硬猜，先反问要查什么（追踪码 67f82892 曾把「有哪些」套成会议室列表）
_VAGUE_QUESTION_RE = re.compile(
    r"^(?:请问|那|这|都|还有|你)?(?:有|是|能|可以)?"
    r"(?:哪些|哪几个|什么东西|什么内容|有什么|什么|啥)(?:呢|啊|呀|吗)?$"
)
_VAGUE_LIST_ONLY_RE = re.compile(r"^(?:列(?:出|举|一下|出来)?|列表|清单|说说|说下)(?:一下)?$")


def _vague_question(question: str) -> bool:
    """没有点名对象的泛问：如「有哪些」「有什么」「是什么」「列一下」。"""
    text = re.sub(r"[\s，,。.？?！!~～、]+", "", question or "")
    if not text or len(text) > 12:
        return False
    return bool(_VAGUE_QUESTION_RE.fullmatch(text) or _VAGUE_LIST_ONLY_RE.fullmatch(text))


# ---------------------------------------------------------------- understand
_UNDERSTANDING_QUOTE_MARKER = "【用户引用的上一条问答】"
_UNDERSTANDING_SHORT_START = re.compile(
    r"^(?:再来|再讲|再给|继续|接着|还有|然后|这个|那个|它|换一个|换个|"
    r"按这个|按上面|同样|再分析|再看|第[一二三四五六七八九十\d]+个|"
    r"重新|重来|重算|重判|按(?:产品线|投放目标|地域|人群|渠道))"
)
_UNDERSTANDING_REFERENCE = re.compile(
    r"(这个|那个|它|上述|刚才|前面|该|其|这条|那条)"
    r"(任务|计划|表|问题|回答|数据|渠道|报告|技能|知识|分析|结果)?"
)
_UNDERSTANDING_ELLIPSIS = re.compile(
    r"^(?:那|这|它|换成|改为|再看|换到|上面|刚才|前面).{0,18}呢[？?]?$"
)
_UNDERSTANDING_EXPLICIT = re.compile(
    r"(我的意思|我是说|换句话说|重新理解|重新判断|重新分析|重新算|"
    r"再判断|再分析|按我说的|你理解错|不是这个意思)"
)
# 「鱼跃这个品牌」「小米这家公司」里的“这个/这家”是同位语限定，不是承接上文的指代词
_NAMED_APPOSITIVE = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9·\-]{2,}(?:这个|那个|这家|那家|该)"
    r"(?:品牌|牌子|客户|公司|企业|厂商|产品|商品|账号|账户|渠道|计划|表|文件|店铺|门店|商家|广告主)"
)


def _referenced_metric_definition_question(state: AgentState, question: str) -> str:
    """把显式引用的指标补进短口径问句，例如「指标:线索成本」+「是什么」。"""
    raw = (question or "").strip()
    if not raw:
        return ""
    lowered = raw.lower()
    if not any(pattern in lowered for pattern in _METRIC_DEFINITION_PATTERNS):
        return ""
    if any(guard in lowered for guard in _METRIC_DATA_GUARDS):
        return ""
    labels: list[str] = []
    for item in state.get("user_references") or []:
        if not isinstance(item, dict) or item.get("type") != "metric":
            continue
        label = str(item.get("label") or "").strip() or str(item.get("value") or "").strip().upper()
        if label and label not in labels:
            labels.append(label)
    if not labels:
        return ""
    if any(label.lower() in lowered for label in labels):
        return raw
    return f"{'、'.join(labels)}{raw}"


_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _task_reference_detail(value: str, user_id: str) -> str:
    """把引用的定时任务展开成模型能用来判断意图的真实上下文。"""
    task_id = (value or "").strip()
    if not task_id:
        return ""
    try:
        from app.core import scheduler

        task = scheduler.get_task(task_id, owner_id=user_id or None)
        if task is None:
            return ""
        code = scheduler.task_code(task)
    except Exception:  # noqa: BLE001 - 引用详情是辅助上下文，失败不阻塞主流程
        return ""
    if not isinstance(task, dict):
        return ""
    name = str(task.get("name") or "").strip()
    question = re.sub(r"\s+", " ", str(task.get("question") or "")).strip()
    mode = str(task.get("execution_mode") or "agent").strip()
    mode_text = "脚本取数+AI分析" if mode == "script" else "智能分析"
    frequency = str(task.get("frequency") or "daily").strip()
    time_text = str(task.get("time") or "").strip()
    if frequency == "weekly":
        try:
            weekday = _WEEKDAY_NAMES[int(task.get("weekday") or 0) % 7]
        except (TypeError, ValueError):
            weekday = ""
        schedule = f"每周{weekday} {time_text}".strip()
    elif frequency == "weekdays":
        schedule = f"工作日 {time_text}".strip()
    elif frequency == "monthly":
        schedule = f"每月 {time_text}".strip()
    else:
        schedule = f"每天 {time_text}".strip()
    status_map = {"success": "成功", "failed": "失败", "running": "运行中"}
    last_status = status_map.get(str(task.get("last_status") or ""), "暂无记录")
    last_run_at = str(task.get("last_run_at") or "").strip()
    date_start = str(task.get("last_date_start") or "").strip()
    date_end = str(task.get("last_date_end") or "").strip()
    date_text = f"{date_start}~{date_end}" if date_start or date_end else ""
    parts = [f"任务{code}「{name}」", f"任务问题：{question or '无'}", f"执行方式：{mode_text}"]
    if schedule:
        parts.append(f"执行计划：{schedule}")
    parts.append(f"最近执行：{last_status}{(' ' + last_run_at) if last_run_at else ''}")
    if date_text:
        parts.append(f"最近数据日期：{date_text}")
    return "；".join(parts)[:520]


def _metric_reference_detail(value: str, label: str) -> str:
    try:
        metrics = meta_store.load_metrics_config()
    except Exception:  # noqa: BLE001
        return ""
    key = (value or "").strip()
    hit = metrics.get(key) or metrics.get(key.lower())
    if hit is None and label:
        for metric_key, metric in metrics.items():
            names = [metric_key, str(metric.get("display_name") or "")]
            names.extend(str(alias) for alias in (metric.get("aliases") or []))
            if label in names:
                key, hit = metric_key, metric
                break
    if not isinstance(hit, dict):
        return ""
    display = str(hit.get("display_name") or label or key).strip()
    definition = str(hit.get("definition") or "").strip()
    formula = str(hit.get("formula") or "").strip()
    unit = str(hit.get("unit") or "").strip()
    table = str(hit.get("table_name") or "").strip()
    parts = [f"指标「{display}」({key})"]
    if definition:
        parts.append(f"口径：{definition}")
    if formula:
        parts.append(f"公式：{formula}")
    if unit:
        parts.append(f"单位：{unit}")
    if table:
        parts.append(f"关联表：{table}")
    return "；".join(parts)[:320]


def _table_reference_detail(value: str, label: str) -> str:
    try:
        tables = meta_store.load_tables_config()
    except Exception:  # noqa: BLE001
        return ""
    key = (value or "").strip()
    hit = tables.get(key)
    if hit is None and label:
        for table_key, table in tables.items():
            if label in {table_key, str(table.get("display_name") or "")}:
                key, hit = table_key, table
                break
    if not isinstance(hit, dict):
        return f"数据表「{label or key}」" if (label or key) else ""
    display = str(hit.get("display_name") or label or key).strip()
    description = str(hit.get("description") or "").strip()
    columns = hit.get("columns") or {}
    column_names = list(columns.keys()) if isinstance(columns, dict) else []
    parts = [f"数据表「{display}」({key})"]
    if description:
        parts.append(f"说明：{description}")
    if column_names:
        parts.append(f"字段：{', '.join(str(name) for name in column_names[:12])}")
    return "；".join(parts)[:360]


def _skill_reference_detail(value: str, label: str) -> str:
    try:
        skills = load_skills()
    except Exception:  # noqa: BLE001
        return ""
    target_name = (value or "").strip()
    for skill in skills:
        if target_name and skill.name == target_name:
            text = f"技能「{skill.title}」({skill.name})：{skill.description}"
            return text[:320]
        if label and label in {skill.title, skill.name}:
            text = f"技能「{skill.title}」({skill.name})：{skill.description}"
            return text[:320]
    return f"技能「{label or target_name}」" if (label or target_name) else ""


def _knowledge_reference_detail(value: str, label: str) -> str:
    try:
        docs = knowledge.load_knowledge()
    except Exception:  # noqa: BLE001
        return ""
    target_name = (value or "").strip()
    for doc in docs:
        if (target_name and doc.name == target_name) or (label and label in {doc.title, doc.name}):
            body = re.sub(r"\s+", " ", doc.body or "").strip()
            text = f"知识「{doc.title}」({doc.name})"
            if doc.keywords:
                text += f"；关键词：{'、'.join(doc.keywords[:8])}"
            if body:
                text += f"；摘要：{body[:160]}"
            return text[:320]
    return f"知识「{label or target_name}」" if (label or target_name) else ""


def _understanding_tool_context() -> str:
    """系统可用的指标词表，供理解节点结合投放常识纠正错别字与补全省略。"""
    lines: list[str] = []
    try:
        metrics = meta_store.load_metrics_config()
        names: list[str] = []
        for key, metric in metrics.items():
            display = str(metric.get("display_name") or key).strip()
            aliases = [str(alias).strip() for alias in (metric.get("aliases") or []) if str(alias).strip()]
            extra = "/".join(
                alias for alias in dict.fromkeys(aliases)
                if alias.lower() not in {display.lower(), str(key).lower()}
            )
            names.append(f"{display}({key}{('/' + extra) if extra else ''})")
        if names:
            lines.append("可用指标：" + "；".join(names))
    except Exception:  # noqa: BLE001
        pass
    try:
        tables = meta_store.load_tables_config()
        table_names = [
            f"{metric.get('display_name') or key}({key})"
            for key, metric in tables.items()
            if str(key).startswith(("ad_", "imp_"))
        ]
        if table_names:
            lines.append("核心数据表：" + "、".join(table_names[:8]))
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)[:900]


def _understanding_references(state: AgentState) -> str:
    """把显式引用展开成真实工具/业务上下文（任务问题、指标口径、表字段等）。"""
    parts = []
    user_id = str(state.get("user_id") or "").strip()
    for item in state.get("user_references") or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        kind = str(item.get("type") or "").strip()
        value = str(item.get("value") or "").strip()
        if not label and not value:
            continue
        detail = ""
        if kind == "task":
            detail = _task_reference_detail(value, user_id)
        elif kind == "metric":
            detail = _metric_reference_detail(value, label)
        elif kind == "table":
            detail = _table_reference_detail(value, label)
        elif kind == "skill":
            detail = _skill_reference_detail(value, label)
        elif kind == "knowledge":
            detail = _knowledge_reference_detail(value, label)
        if detail:
            parts.append(detail)
        else:
            parts.append(f"{kind}:{label}" if kind else label)
    # 用户显式指定/引用的技能也作为工具上下文，避免只看到技能名不知道适用范围
    skill_override = str(state.get("skill_override") or "").strip()
    if skill_override and not any(
        isinstance(item, dict)
        and item.get("type") == "skill"
        and str(item.get("value") or "").strip() == skill_override
        for item in (state.get("user_references") or [])
    ):
        detail = _skill_reference_detail(skill_override, "")
        parts.append(detail or f"skill:{skill_override}")
    return "；".join(parts)


def _understanding_recent_dialogue(state: AgentState) -> str:
    """把最近几轮真实问答交给理解节点，避免“再来一个”只看到摘要而失忆。"""
    history = state.get("history") or []
    lines: list[str] = []
    for item in history[-14:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = re.sub(r"\s+", " ", str(item.get("content") or "")).strip()
        if role not in {"user", "assistant"} or not content:
            continue
        lines.append(f"{'用户' if role == 'user' else '助手'}：{content[:420]}")
    return "\n".join(lines)[-4400:]


def _video_render_requested(state: AgentState, question: str, original: str) -> bool:
    """本轮是否走视频渲染技能：显式引用 / 关键词路由 / 渲染指令 / 分镜 JSON 附件。

    技能被管理员停用时不做关键词路由与渲染节点接管，保持既有停用语义。
    """
    try:
        disabled = set(get_settings().disabled_skills or [])
    except Exception:  # noqa: BLE001
        disabled = set()
    if "video_render" in disabled:
        return False
    override = str(state.get("skill_override") or "").strip()
    if override:
        return override == "video_render"
    for text in (original, question):
        if not text:
            continue
        try:
            skill = select_skill(text)
        except Exception:  # noqa: BLE001 - 技能路由失败不影响后续关键词判断
            skill = None
        if skill is not None and skill.name == "video_render":
            return True
        if video_render.looks_like_render_request(text):
            return True
    if video_render.contains_storyboard_text(original) or video_render.contains_storyboard_text(question):
        return True
    for file_id in state.get("attachment_ids") or []:
        try:
            record = attachment_store.get_attachment(str(file_id))
        except Exception:  # noqa: BLE001
            continue
        if not record:
            continue
        filename = str(record.get("filename") or "").lower()
        if filename.endswith(".json") and '"scenes"' in str(record.get("text") or ""):
            return True
    return False


def _should_understand(state: AgentState, question: str) -> tuple[bool, str]:
    """按需触发理解节点：只处理引用、短句和指代，不为普通取数增加一次模型调用。"""
    if not get_settings().understanding_enabled:
        return False, "理解节点已关闭"
    original = (state.get("original_question") or question or "").strip()
    if not original:
        return False, "空问题"
    # 视频渲染请求要保留原始分镜 JSON / 文件名，不交给理解模型改写或反问
    if state.get("skill_override") == "video_render" or video_render.looks_like_render_request(
        original
    ) or video_render.contains_storyboard_text(original):
        return False, "视频渲染请求保留原句"
    if state.get("invalid_question") or is_calendar_question(original):
        return False, "日历/无效输入"
    # 配置/接入类问题要保留原始术语（API Key、.env、Base URL），改写只会丢信息
    if project_guide.is_project_config_question(original):
        return False, "配置/接入类问题按原句作答"
    lowered = original.lower()
    if any(keyword in lowered for keyword in UNSAFE_KEYWORDS):
        return False, "安全相关词不交给理解节点"

    # 附件本身就是问题对象，不需要再让理解模型追问“是哪个表格”
    if state.get("attachment_context"):
        return False, "携带附件，直接进入文件问答"
    # 链接内容分析需要保留原始 URL，不能让理解模型改写成不含链接的问句
    if link_fetch.extract_urls(original):
        return False, "消息包含链接，保留原始 URL 交给链接分析"

    # 定时任务引用已经能通过 task_id 定位；简单的查看/运行/改期不需要再理解
    has_task_ref = any(
        isinstance(item, dict) and item.get("type") == "task"
        for item in (state.get("user_references") or [])
    )
    if has_task_ref and re.match(
        r"^(查看|运行|执行|停用|启用|删除|改成|改为|看下|看一下|什么时候)", original
    ):
        return False, "任务引用已足够明确"

    # 显式引用 + 极短问句（如「数据表」+「有哪些字段」）需要把引用对象补进问句，
    # 但不能影响已经点明业务对象的数据问题，避免平白多一次理解调用。
    has_refs = any(
        isinstance(item, dict) and item.get("label")
        for item in (state.get("user_references") or [])
    )
    if has_refs and len(original) <= 16 and not any(
        keyword in original.lower() for keyword in DOMAIN_KEYWORDS
    ):
        return True, "显式引用短问"

    # 任意品牌/客户/商品等只要真实命中某张导入表的名称列，就说明用户已点明对象，
    # 直接进入取数链路，避免换个品牌又被理解模型追问“想看哪些指标”。
    try:
        if meta_store.extract_subject_terms(question) and meta_store.match_imported_table(question):
            return False, "命中导入表业务对象，直接取数"
    except Exception:  # noqa: BLE001 - 实体匹配失败不影响后续理解规则
        pass

    context = f"{state.get('context_summary', '')}\n{state.get('context_hint', '')}"
    if _UNDERSTANDING_QUOTE_MARKER in context:
        return True, "引用问答续问"
    if len(question) <= 32 and _UNDERSTANDING_SHORT_START.search(question):
        return True, "短句追问"
    reference_text = _NAMED_APPOSITIVE.sub("", question)
    if len(question) <= 40 and _UNDERSTANDING_REFERENCE.search(reference_text):
        return True, "指代承接"
    if len(question) <= 24 and _UNDERSTANDING_ELLIPSIS.search(question):
        return True, "省略追问"
    if _UNDERSTANDING_EXPLICIT.search(question):
        return True, "用户要求重新理解"
    return False, ""


_CONFIG_CONTEXT_HINTS = (
    "配置", "api", "接口", "接入", "密钥", "key", "模型", ".env", "环境变量",
    "部署", "token", "base url", "端口",
)


def _last_config_reference(state: AgentState) -> str:
    """从最近对话里取一条带配置语境的上文，供「这个系统」这类指代补全。"""
    for item in reversed(state.get("history") or []):
        if not isinstance(item, dict) or str(item.get("role")) != "user":
            continue
        text = re.sub(r"\s+", " ", str(item.get("content") or "")).strip()
        if not text:
            continue
        if any(word in text.lower() for word in _CONFIG_CONTEXT_HINTS):
            return text[:80]
    return ""


def understand_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = (state.get("question") or state.get("original_question") or "").strip()
    original = (state.get("original_question") or question).strip()
    # 错别字/同音字容错：先按投放词表做保守纠正（如「前台→前天」「销耗→消耗」），
    # 让后续关键词、动作、时间解析和模型理解都看到更可能的本意。
    typo_fixes: list[tuple[str, str]] = []
    typo_hint = ""
    if (
        not state.get("attachment_context")
        and not link_fetch.extract_urls(question)
        and not video_render.contains_storyboard_text(question)
    ):
        typo_fixed, typo_fixes = typo.correct(question)
        if typo_fixes and typo_fixed != question:
            question = typo_fixed
            hint_parts = "、".join(f"「{wrong}」纠正为「{right}」" for wrong, right in typo_fixes)
            typo_hint = f"已按投放常用词预处理：{hint_parts}。若引用对象或上下文更支持其他含义，以引用和上下文为准。"
    typo_payload = (
        {
            "question": question,
            "typo_fixes": [{"from": wrong, "to": right} for wrong, right in typo_fixes],
        }
        if typo_fixes
        else {}
    )
    # 显式引用指标 + 口径短问（「是什么 / 怎么算」）：直接补全问句，
    # 不调用理解模型、也不进入取数链路，避免“指标已引用却被反问要查什么”。
    metric_question = _referenced_metric_definition_question(state, question)
    if metric_question and _metric_definition_answer(metric_question):
        payload: dict[str, Any] = {
            "question": metric_question,
            "normalized_question": metric_question,
            "understanding_applied": True,
            "understanding_reason": "按显式引用指标补全口径问句",
            "needs_clarification": False,
            "trace": _append_trace(
                state,
                "understand",
                started,
                f"引用指标口径 → {metric_question[:42]}",
                source="rule",
            ),
        }
        if typo_fixes:
            payload["typo_fixes"] = typo_payload["typo_fixes"]
        return payload
    should, reason = _should_understand(state, question)
    if not should:
        if typo_fixes:
            return {
                **typo_payload,
                "normalized_question": question,
                "understanding_applied": True,
                "understanding_reason": "错别字纠正："
                + "、".join(f"{wrong}→{right}" for wrong, right in typo_fixes),
                "needs_clarification": False,
                "trace": _append_trace(
                    state,
                    "understand",
                    started,
                    f"错别字纠正 → {question[:42]}",
                    source="rule",
                ),
            }
        return {"normalized_question": question}

    # 「这个系统」是用户对本 Agent 的指代，不是巨量/腾讯等外部投放平台；
    # 不能再反问“哪个平台”。有配置语境时接回上一轮，否则按自我介绍处理。
    if project_guide.is_self_reference(question):
        last_config = _last_config_reference(state)
        normalized = (
            f"{last_config}（「{original}」指本系统，不是外部投放平台）"
            if last_config
            else "你是谁，这个系统能做什么"
        )
        return {
            "question": normalized,
            "normalized_question": normalized,
            "understanding_applied": True,
            "understanding_reason": "自我指代补全"
            + ("（接上一轮配置问题）" if last_config else "（按自我介绍）"),
            "needs_clarification": False,
            "trace": _append_trace(
                state,
                "understand",
                started,
                "自我指代 → " + normalized[:44],
                source="rule",
            ),
        }

    if not llm_client.available:
        return {
            **typo_payload,
            "normalized_question": question,
            "trace": _append_trace(
                state,
                "understand",
                started,
                "需要理解但模型不可用，沿用原问题",
                status="skipped",
                reason=reason + (f"；{typo_hint}" if typo_hint else ""),
            ),
        }

    context_summary = (state.get("context_summary") or "")[:2200]
    context_hint = (state.get("context_hint") or "")[:800]
    recent_dialogue = _understanding_recent_dialogue(state)
    references = _understanding_references(state)
    tool_context = _understanding_tool_context()
    try:
        raw = llm_client.chat(
            "你是对话问题理解器，只输出 JSON。",
            render_prompt(
                "understand",
                context_summary=context_summary or "无",
                context_hint=context_hint or "无",
                recent_dialogue=recent_dialogue or "无",
                references=references or "无",
                tool_context=tool_context or "无",
                today=date.today().isoformat(),
                typo_hint=typo_hint or "无",
                question=question,
                original_question=original,
            ),
            json_mode=True,
            temperature=0,
            max_tokens=500,
            history=None,
        )
        payload = extract_json_any(raw)
        normalized = re.sub(
            r"\s+", " ", str(payload.get("normalized_question") or "")
        ).strip()
        if not normalized or len(normalized) > 300:
            raise ValueError("normalized_question 为空或过长")
        if normalized.upper().startswith(("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "DROP ")):
            raise ValueError("理解结果不能是 SQL")
        normalized_fixed, normalized_fixes = typo.correct(normalized)
        if normalized_fixes and normalized_fixed != normalized:
            normalized = normalized_fixed

        needs_clarification = bool(payload.get("needs_clarification"))
        clarification = re.sub(
            r"\s+", " ", str(payload.get("clarification_question") or "")
        ).strip()
        if needs_clarification and not clarification:
            clarification = "我还需要确认一下：你想看哪个对象、哪个指标？"
        if needs_clarification:
            return {
                "normalized_question": normalized,
                "understanding_applied": True,
                "understanding_reason": str(payload.get("reason") or reason)[:120],
                "needs_clarification": True,
                "clarification_question": clarification,
                "intent": "out_of_scope",
                "clarify_question": True,
                "clarify_message": clarification,
                **({"typo_fixes": typo_payload["typo_fixes"]} if typo_fixes else {}),
                "trace": _append_trace(
                    state,
                    "understand",
                    started,
                    "需要澄清，先反问",
                    source="llm",
                    tokens=_usage(),
                    reason=str(payload.get("reason") or reason)[:80],
                ),
            }

        return {
            "question": normalized,
            "normalized_question": normalized,
            "understanding_applied": True,
            "understanding_reason": str(payload.get("reason") or reason)[:120],
            "needs_clarification": False,
            **({"typo_fixes": typo_payload["typo_fixes"]} if typo_fixes else {}),
            "trace": _append_trace(
                state,
                "understand",
                started,
                f"{reason} → {normalized[:42]}",
                source="llm",
                tokens=_usage(),
            ),
        }
    except Exception as exc:
        return {
            **typo_payload,
            "normalized_question": question,
            "trace": _append_trace(
                state,
                "understand",
                started,
                "理解失败，沿用原问题",
                status="skipped",
                reason=f"{reason}；{exc}"[:120],
            ),
        }


def clarify_node(state: AgentState) -> dict:
    started = time.perf_counter()
    message = str(
        state.get("clarification_question")
        or "我还需要确认一下：你想问的是哪个对象、哪个指标？"
    ).strip()
    return {
        "report": message,
        "intent": "out_of_scope",
        "clarify_question": True,
        "clarify_message": message,
        "trace": _append_trace(state, "clarify", started, "等待用户补充关键信息"),
    }


# ---------------------------------------------------------------- intent
def intent_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = state.get("question", "").strip()
    original_question = (state.get("original_question") or question).strip()
    # 兜底再做一次轻量错别字纠正（理解节点被关闭或跳过时仍能识别「销耗/点机率/前台」等）
    if (
        not state.get("attachment_context")
        and not link_fetch.extract_urls(question)
        and not video_render.contains_storyboard_text(question)
    ):
        typo_fixed, typo_fixes = typo.correct(question)
        if typo_fixes and typo_fixed != question:
            question = typo_fixed
    # 视频渲染技能：分镜 JSON → 渲染 → 校验，不进入投放 SQL 链
    if _video_render_requested(state, question, original_question):
        return {
            "intent": "in_scope",
            "video_render": True,
            "intent_reason": "命中视频渲染技能，进入分镜渲染与成片校验",
            "skill_name": "video_render",
            "trace": _append_trace(state, "intent", started, "video_render"),
        }
    lowered = question.lower()
    # 用户直接丢链接：本轮走链接内容抓取与通用回答，不进入投放 SQL 链。
    # 附件优先；URL 含 token/delete 等查询串时不参与安全关键词匹配。
    link_urls = link_fetch.extract_urls(original_question) or link_fetch.extract_urls(
        question
    )
    # 项目自身配置/接入类问题：必须先于危险词表放行——这里的「API Key / 密钥 / token」
    # 是在问填在哪、怎么接，不是要求读取密钥；交给 config_answer 按代码现状作答。
    if project_guide.is_project_config_question(
        question
    ) or project_guide.is_project_config_question(original_question):
        return {
            "intent": "out_of_scope",
            "project_help": True,
            "intent_reason": "项目配置/接入类问题，按代码现状给地址和步骤",
            "trace": _append_trace(state, "intent", started, "project-config"),
        }
    # 只对「这个系统 / 本系统」作指代时按系统介绍回答，不去生成 SQL
    if project_guide.is_self_reference(question):
        return {
            "intent": "out_of_scope",
            "intent_reason": "对系统本身的指代，按系统介绍回答",
            "trace": _append_trace(state, "intent", started, "self-reference"),
        }
    check_text = link_fetch.strip_urls(lowered)
    for phrase in BENIGN_PHRASES:
        check_text = check_text.replace(phrase, " ")

    if any(keyword in check_text for keyword in UNSAFE_KEYWORDS):
        # 关键词只是加速路径，不是安全边界：疑问/过程描述语境且含投放域关键词时
        # 降级交给 SQL 校验层复核；明显破坏性指令仍直接拦截
        downgrade = any(phrase in lowered for phrase in BENIGN_PHRASES) or any(
            hint in lowered for hint in QUESTION_HINTS
        )
        if downgrade and any(keyword in lowered for keyword in DOMAIN_KEYWORDS):
            return {
                "intent": "in_scope",
                "intent_reason": "命中危险词但包含投放域关键词，降级由 SQL 校验复核",
                "trace": _append_trace(state, "intent", started, "in_scope(degraded)"),
            }
        return {
            "intent": "unsafe",
            "intent_reason": "命中危险/敏感关键字",
            "trace": _append_trace(state, "intent", started, "unsafe"),
        }

    # 指标口径问题（「线索成本是什么」「指标引用 + 是什么」）：配置里有确定口径，
    # 直接交给通用回答走指标口径直答，不进入取数 SQL 或外部工具误路由。
    metric_question = _referenced_metric_definition_question(state, question)
    if _metric_definition_answer(question) or (
        metric_question and _metric_definition_answer(metric_question)
    ):
        return {
            "intent": "out_of_scope",
            "metric_definition": True,
            "intent_reason": "指标口径问题，直接按口径回答",
            "trace": _append_trace(state, "intent", started, "metric-definition"),
        }

    task_ref = next(
        (
            ref
            for ref in state.get("user_references", []) or []
            if isinstance(ref, dict) and ref.get("type") == "task"
        ),
        None,
    )
    task_ref_id = str((task_ref or {}).get("value") or "").strip()
    action = detect_action(question, task_id=task_ref_id)
    if action is not None:
        payload: dict[str, Any] = {
            "intent": "in_scope",
            "action_type": action.type,
            "action_question": action.question,
            "action_frequency": action.frequency,
            "action_time": action.time,
            "action_weekday": action.weekday,
            "action_task_id": action.task_id or task_ref_id,
            "action_task_code": action.task_code,
            "trace": _append_trace(state, "intent", started, f"action:{action.type}"),
        }
        if action.type in {"set_target", "delete_target", "create_alert_rule", "delete_alert_rule"}:
            payload["action_params"] = action.params()
        if action.type in {"create_playbook", "run_playbook", "delete_playbook"}:
            payload["action_playbook_name"] = action.playbook_name
            payload["action_playbook_steps"] = list(action.playbook_steps)
        return payload

    # 自动学习触发：问句命中已保存的自定义流程（且本轮不是流程内部步骤）时直接套用。
    # 显式指令（教学/点名执行）已在上面的 detect_action 优先处理，这里只兜「下次遇到同样的指令」。
    if not int(state.get("playbook_depth") or 0):
        try:
            from app.core import playbooks

            matched = playbooks.match_playbook(question, str(state.get("user_id") or ""))
            if matched is not None:
                return {
                    "intent": "in_scope",
                    "action_type": "run_playbook",
                    "action_playbook_id": matched["id"],
                    "action_question": matched["name"],
                    "intent_reason": f"命中自定义流程「{matched['name']}」",
                    "trace": _append_trace(
                        state, "intent", started, f"playbook:{matched['name']}"
                    ),
                }
        except Exception:  # noqa: BLE001 - 流程匹配失败不影响正常问答
            pass

    if link_urls and not state.get("attachment_context"):
        return {
            "intent": "out_of_scope",
            "link_urls": link_urls,
            "intent_reason": f"消息包含 {len(link_urls)} 个链接，进入链接内容分析",
            "trace": _append_trace(state, "intent", started, f"link:{len(link_urls)}"),
        }

    if is_calendar_question(question):
        return {
            "intent": "out_of_scope",
            "intent_reason": "日期 / 时间类通用问题，直接回答",
            "trace": _append_trace(state, "intent", started, "calendar"),
        }

    # 携带附件时优先进入文件问答：避免“分析这个表格”这类短问句被通用问题
    # 短路成 out_of_scope，导致附件已上传但模型拿不到表格内容。
    if state.get("attachment_context"):
        return {
            "intent": "in_scope",
            "intent_reason": "携带附件，进入文件问答",
            "trace": _append_trace(state, "intent", started, "attachment"),
        }

    # 「数据库最新数据是几号 / 有哪些数据源 / 缺哪几天」：查库直答，
    # 不再交给模型判范围（此前被判成域外，回一句“无法确认”）。追踪码 8a1f5e2b
    if data_status.is_status_question(question) or data_status.is_status_question(
        original_question
    ):
        return {
            "intent": "in_scope",
            "data_status": True,
            "intent_reason": "数据覆盖情况，直接查库作答",
            "trace": _append_trace(state, "intent", started, "data-status"),
        }

    # 任意品牌/客户/商品名命中导入表，且问句带取数/数据/表现等意图：
    # 直接确定 in_scope，不再交给模型判定域外或反问澄清。
    try:
        imported_match = meta_store.match_imported_table(question) or meta_store.match_imported_table(
            original_question
        )
    except Exception:  # noqa: BLE001
        imported_match = None
    if (
        imported_match
        and not is_general_question(original_question)
        and (
            meta_store._is_overview_question(question)
            or any(
                keyword in lowered
                for keyword in (*DOMAIN_KEYWORDS, "数据", "表现", "情况", "怎么样", "如何", "多少", "有哪些", "指标")
            )
        )
    ):
        table_name = imported_match.get("table_name") or ""
        return {
            "intent": "in_scope",
            "intent_reason": f"命中用户导入表 {table_name} 的业务对象，进入取数",
            "trace": _append_trace(state, "intent", started, f"in_scope(imported:{table_name})"),
        }

    # 多轮上下文可能把短问句改写成上一轮取数；明显通用问题以原句为准，
    # 否则“今天天气怎么样”会被带成“最近7天抖音消耗”。
    # 有会话历史时不做通用短路：追问句常混通用词（如“不用附带表格”），
    # 交给带历史的模型判定，避免丢上下文。
    has_context = bool(
        state.get("history") or state.get("context_hint") or state.get("context_summary")
    )
    if is_general_question(original_question) and not has_context:
        return {
            "intent": "out_of_scope",
            "intent_reason": "通用问题，不进入投放取数",
            "trace": _append_trace(state, "intent", started, "general"),
        }

    if _ambiguous_ranking(question):
        reply = (
            "“最差/最好”要先确定比较指标，否则 ROI、线索成本和消耗会得到完全不同的结论。"
            "你想按哪个指标看？"
        )
        return {
            "intent": "out_of_scope",
            "clarify_question": True,
            "reply_title": "还差一个比较指标",
            "intent_reason": reply,
            "clarify_message": (
                f"{reply}\n\n"
                "可以直接补一句，比如：\n"
                "- 上周投产比最低的三个计划\n"
                "- 最近7天线索成本最高的计划\n"
                "- 昨天消耗最高的渠道"
            ),
            "trace": _append_trace(state, "intent", started, "clarify-ranking"),
        }

    # 意图分类不再单独调 LLM：这里只做关键词快筛，范围判定与 SQL 生成合并为一次调用
    if any(keyword in lowered for keyword in DOMAIN_KEYWORDS):
        intent = "in_scope"
        reason = "命中投放域关键词，进入合并生成"
    elif _vague_question(question) and not has_context:
        # 没有对象的泛问（「有哪些」）：先反问要查什么，避免被模型判域外后
        # 交给 MCP 工具路由硬猜（追踪码 67f82892：「有哪些」被套成会议室列表）
        return {
            "intent": "out_of_scope",
            "clarify_question": True,
            "reply_title": "还差一个对象",
            "intent_reason": "没说明要问什么对象，先反问补充",
            "clarify_message": (
                "你想问「有哪些」什么？补上对象我就帮你查，比如：\n"
                "- 昨天有哪些计划在消耗\n"
                "- 最近 7 天线索成本偏高的渠道有哪些\n"
                "- 最近 7 天各计划的消耗和线索成本\n"
                "- 库里目前覆盖了哪些日期"
            ),
            "trace": _append_trace(state, "intent", started, "clarify-vague"),
        }
    elif _looks_meaningless(lowered):
        payload = followups.for_invalid(question)
        return {
            "intent": "out_of_scope",
            "invalid_question": True,
            "reply_title": "想确认一下你的意思",
            "intent_reason": "这段内容不太像一句完整的投放问题",
            "follow_up": payload["prompt"],
            "suggestions": payload["suggestions"],
            "trace": _append_trace(state, "intent", started, "invalid"),
        }
    elif (fragment := _time_fragment(question)) is not None:
        # 只给时间/数字，缺指标：先反问澄清，比直接说“超出范围”更像在对话
        if fragment.isdigit():
            reason = f"「{fragment}」是指 {fragment} 号，还是 {fragment} 月？想看消耗、线索还是成本？"
            example = f"{fragment} 月各渠道的消耗和线索成本"
        else:
            reason = f"「{fragment}」我理解是时间，想看消耗、线索还是成本？"
            example = f"{fragment}各渠道的消耗和线索成本"
        return {
            "intent": "out_of_scope",
            "clarify_question": True,
            "reply_title": "还差一个指标",
            "intent_reason": reason,
            "clarify_message": f"{reason}\n\n补一句指标就行，比如：\n- {example}\n- {fragment}线索成本最高的计划",
            "trace": _append_trace(state, "intent", started, "clarify"),
        }
    elif llm_client.available:
        # 没命中关键词但像正常中文提问：交给合并调用里的模型判范围，
        # 比本地关键词直接拒更像“听得懂人话”；模板兜底已被 gen_sql 禁用
        return {
            "intent": "in_scope",
            "intent_uncertain": True,
            "intent_reason": "交由模型判断是否属于投放问题",
            "trace": _append_trace(state, "intent", started, "in_scope(model-check)", source="deferred"),
        }
    else:
        intent = "out_of_scope"
        reason = "这个问题和投放数据无关"
    return {
        "intent": intent,
        "intent_reason": reason,
        "trace": _append_trace(state, "intent", started, intent, source="keyword"),
    }


def reject_node(state: AgentState) -> dict:
    started = time.perf_counter()
    intent = state.get("intent", "out_of_scope")
    invalid_payload: dict[str, Any] | None = None
    if intent == "unsafe":
        message = (
            "该请求涉及修改数据或敏感字段，已拦截。\n\n"
            "本 Agent 只执行只读 SELECT 查询，无法删除、更新数据或读取密钥/个人信息。"
        )
    elif state.get("clarify_message"):
        message = state["clarify_message"]
    elif state.get("invalid_question"):
        question = str(state.get("original_question") or state.get("question") or "")
        invalid_payload = followups.for_invalid(question)
        message = str(invalid_payload["prompt"])
    elif intent == "out_of_scope":
        message = (
            "这个问题不在短视频投放数据分析范围内。\n\n"
            "我主要看消耗、曝光、点击、线索、转化、成交这些投放指标，可以这样问：\n"
            "- 上周各计划的消耗和线索成本是多少\n"
            "- 最近 7 天有没有线索成本异常的计划\n"
            "- 生成昨日投放日报"
        )
    elif state.get("boundary_message"):
        message = (
            f"{state['boundary_message']}\n\n"
            "目前支持的问题类型：\n"
            "- 各渠道/计划/创意的消耗、线索与线索成本\n"
            "- 指标排名（最高/最低/前 N）\n"
            "- 指标异常（超标/偏低）\n"
            "- 指定阈值的筛选（如「线索成本超过 200 的计划」）"
        )
    elif not state.get("sql_valid", True):
        message = (
            "未能生成通过安全校验的查询。\n\n"
            "可选字段：ad_stat(stat_date, plan_id, creative_id, cost, impression, click, "
            "leads, conversion, revenue)、ad_plan(plan_id, plan_name, channel, budget, status)、"
            "ad_creative(creative_id, title, video_type)。\n\n"
            "你可以换一种问法，例如「上周各计划消耗和线索成本」。"
        )
    elif state.get("exec_error"):
        message = (
            "查询执行失败，已停止重试。\n\n"
            "建议增加时间范围或聚合条件后再试，例如「最近 7 天各计划线索成本」。"
        )
    else:
        message = (
            "这个问题不在短视频投放数据分析范围内。\n\n"
            "我主要看消耗、曝光、点击、线索、转化、成交这些投放指标，可以这样问：\n"
            "- 上周各计划的消耗和线索成本是多少\n"
            "- 最近 7 天有没有线索成本异常的计划\n"
            "- 生成昨日投放日报"
        )
    result = {
        "report": message,
        "sql_valid": state.get("sql_valid", False),
        "trace": _append_trace(state, "reject", started, intent, status="failed"),
    }
    if invalid_payload:
        result["follow_up"] = invalid_payload["prompt"]
        result["suggestions"] = invalid_payload["suggestions"]
    return result


GENERAL_GUIDANCE = "我平时主要做短视频投放数据分析，想看消耗、线索成本或异常诊断，直接问我就行。"

# 强投放域词：命中时通用回答不附引导语（平台名单独出现不算，“抖音明天天气”仍是域外）
_STRONG_DOMAIN_KEYWORDS = tuple(
    keyword for keyword in DOMAIN_KEYWORDS if keyword not in {"抖音", "快手", "小红书"}
)

# 自我介绍 / 能力询问：答案本身就会交代“我是谁、能做什么”，不再追加职责引导
_SELF_INTRO_PATTERNS = (
    r"你是谁",
    r"你叫什么",
    r"你是什么",
    r"自我介绍",
    r"介绍一下你(自己)?",
    r"你是(干嘛|干什么)的",
    r"你能(做|干|帮)(什么|啥|哪些)?",
    r"你可以(做|干|帮)(什么|啥|哪些)?",
    r"你会(做|干)(什么|啥)?",
    r"你有哪些(功能|能力|本事)",
    r"你的(功能|能力|作用)",
    r"^(?:这个|本)系统$",
)


def _is_self_intro_question(question: str) -> bool:
    text = re.sub(r"\s+", "", question or "")
    return any(re.search(pattern, text) for pattern in _SELF_INTRO_PATTERNS)

_FREQ_LABELS = {"daily": "每天", "weekdays": "工作日", "weekly": "每周"}
_WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _last_turn(session_id: str | None, require_sql: bool = True) -> dict[str, Any] | None:
    if not session_id:
        return None
    try:
        from app.core import context

        turns = context.load_turns(session_id, limit=10) or []
    except Exception:
        return None
    for turn in reversed(turns):
        if not require_sql or turn.get("sql"):
            return turn
    return None


def _action_result(
    state: AgentState,
    started: float,
    report: str,
    *,
    name: str = "",
    ok: bool = True,
    summary: str,
) -> dict:
    return {
        "report": report,
        "action_name": name,
        "sql": "",
        "time_matched": True,
        "trace": _append_trace(
            state, "action", started, summary, status="success" if ok else "failed"
        ),
    }


def _action_create_task(state: AgentState, started: float) -> dict:
    from app.core import scheduler
    from app.core.actions import task_name

    target = str(state.get("action_question") or "").strip()
    if not target:
        last = _last_turn(state.get("session_id"))
        target = str(last.get("question") or "").strip() if last else ""
    if not target:
        return _action_result(
            state,
            started,
            "要创建定时任务，还得知道查什么问题。比如「每天 9 点生成昨日投放日报」。",
            ok=False,
            summary="缺少任务问题",
        )

    frequency = str(state.get("action_frequency") or "daily")
    time_text = str(state.get("action_time") or "09:00")
    try:
        weekday = int(state.get("action_weekday") or 0)
    except (TypeError, ValueError):
        weekday = 0

    try:
        task = scheduler.upsert_task(
            {
                "name": task_name(target),
                "question": target,
                "frequency": frequency,
                "time": time_text,
                "weekday": weekday,
                "enabled": True,
                # 登录后任务必须归属当前账号，否则会变成所有人可见/可操作的“无主任务”
                "owner_id": str(state.get("user_id") or "").strip(),
            }
        )
    except Exception as exc:
        return _action_result(
            state, started, f"定时任务创建失败：{exc}", ok=False, summary="创建失败"
        )

    schedule = " ".join(
        item
        for item in (
            _FREQ_LABELS.get(frequency, "每天"),
            _WEEKDAY_LABELS[weekday] if frequency == "weekly" else "",
            task.get("time", time_text),
        )
        if item
    )
    report = (
        f"已创建定时任务「{task['name']}」。\n\n"
        f"- 执行时间：{schedule}\n"
        f"- 查询问题：{target}\n"
        f"- 下次运行：{task.get('next_run_at') or '待计算'}\n\n"
        "可在「定时任务」页修改、停用或删除。"
    )
    return _action_result(
        state, started, report, name=str(task.get("name") or ""), summary="定时任务已创建"
    )


def _actor_can_manage(state: AgentState) -> bool:
    """对话动作里的管理类操作（目标/巡检规则/全局技能）仅管理员可用。

    单机模式（未启用账号体系）视为本机管理员；开启账号体系后按 user_id 查角色。
    """
    from app.config import get_settings

    if not get_settings().auth_enabled:
        return True
    owner = str(state.get("user_id") or "").strip()
    if not owner:
        return False
    try:
        from app.core import auth as auth_store

        actor = auth_store.get_user(owner)
    except Exception:  # noqa: BLE001 - 查询失败按无权限处理
        return False
    return bool(actor is not None and auth_store.is_admin_role(actor.role))


def _action_create_skill(state: AgentState, started: float) -> dict:
    if not _actor_can_manage(state):
        return _action_result(
            state,
            started,
            "技能库是全局共享配置，仅管理员可用。",
            ok=False,
            summary="无权限创建技能",
        )
    from app.skills.creator import SkillCreateError, create_skill_from_turn

    question = str(state.get("action_question") or "").strip()
    sql = ""
    answer = ""
    last = _last_turn(state.get("session_id"))
    if last:
        question = question or str(last.get("question") or "")
        sql = str(last.get("sql") or "")
        answer = str(last.get("answer") or "")

    if not sql and question:
        # 用户直接点名一个问题：先跑一遍取到 SQL 与结论，再沉淀
        try:
            from app.core.graph import run_agent

            executed = run_agent(question, user_id=str(state.get("user_id") or ""))
            sql = str(executed.get("sql") or "")
            answer = str(executed.get("report") or "")
        except Exception:
            sql = ""

    if not sql:
        return _action_result(
            state,
            started,
            "这个问题还没生成可执行的 SQL。先正常问一次（比如「上周各渠道消耗」），再让我做成技能。",
            ok=False,
            summary="缺少可沉淀的 SQL",
        )

    try:
        owner = str(state.get("user_id") or "")
        created = (
            create_skill_from_turn(question, sql, answer, user_id=owner)
            if owner
            else create_skill_from_turn(question, sql, answer)
        )
    except SkillCreateError as exc:
        return _action_result(
            state, started, f"没有生成技能：{exc}", ok=False, summary="技能生成失败"
        )

    report = (
        f"已生成技能「{created['title']}」（{created['name']}）。\n\n"
        f"- 触发关键词：{'、'.join(created['keywords'])}\n"
        f"- 用途：{created['description']}\n\n"
        "以后问到类似问题会自动套用这套口径，可在「技能」页查看、停用或删除。"
    )
    return _action_result(
        state, started, report, name=str(created["name"]), summary="技能已生成"
    )


def _task_schedule_label(task: dict) -> str:
    frequency = str(task.get("frequency") or "daily")
    weekday = int(task.get("weekday") or 0)
    if frequency == "weekly":
        return f"每{_WEEKDAY_LABELS[weekday % 7]} {task.get('time', '09:00')}"
    if frequency == "weekdays":
        return f"工作日 {task.get('time', '09:00')}"
    return f"每天 {task.get('time', '09:00')}"


def _task_state_label(task: dict) -> str:
    status = str(task.get("last_status") or "")
    return {"success": "成功", "failed": "失败", "running": "运行中"}.get(status, "未运行")


def _task_for_state(state: AgentState, scheduler) -> dict | None:
    """对话动作里按账号归属解析任务：带 user_id 时只允许操作自己的任务。"""
    user_id = str(state.get("user_id") or "").strip()
    task_id = str(state.get("action_task_id") or "").strip()
    task_code = str(state.get("action_task_code") or "").strip()
    task = scheduler.get_task(task_id, owner_id=user_id or None) if task_id else None
    if task is None and task_code:
        task = scheduler.find_task_by_code(task_code, owner_id=user_id or None)
    if task is not None and user_id and scheduler.task_owner(task) != user_id:
        # 未归属的历史任务也不能通过对话动作被任意账号操作
        return None
    return task


def _action_task_command(state: AgentState, started: float) -> dict:
    """对话里通过任务标识执行运行 / 启停 / 查看 / 改期。"""
    from app.core import scheduler

    action_type = str(state.get("action_type") or "")
    task_id = str(state.get("action_task_id") or "").strip()
    task_code = str(state.get("action_task_code") or "").strip()
    task = _task_for_state(state, scheduler)
    if task is None:
        hint = task_code or task_id or "该任务"
        return _action_result(
            state,
            started,
            f"没找到任务「{hint}」。请确认标识是否正确，或到「定时任务」页复制任务标识。",
            ok=False,
            summary="任务不存在",
        )

    code = scheduler.task_code(task)
    name = str(task.get("name") or "未命名任务")
    title = f"{code}「{name}」"

    if action_type == "run_task":
        updated = scheduler.execute_task(str(task["id"]), "chat")
        if updated is None:
            return _action_result(
                state, started, f"{title}运行失败：任务不存在或已被删除。", ok=False, summary="运行失败"
            )
        if updated.get("last_status") == "running":
            return _action_result(
                state, started, f"{title}正在运行中，请稍后查看结果。", summary="任务运行中"
            )
        if updated.get("last_status") == "success":
            report = str(updated.get("last_report") or "任务已完成，但没有返回报告内容。")
            return _action_result(
                state,
                started,
                f"{title}已运行完成。\n\n---\n\n{report}",
                name=code,
                summary="任务已运行",
            )
        error = str(updated.get("last_error") or "执行失败")
        return _action_result(
            state,
            started,
            f"{title}运行失败：{error}",
            name=code,
            ok=False,
            summary="任务运行失败",
        )

    if action_type in {"enable_task", "disable_task"}:
        enabled = action_type == "enable_task"
        updated = scheduler.upsert_task({"enabled": enabled}, task_id=str(task["id"]))
        if enabled:
            report = (
                f"{title}已启用。\n\n"
                f"- 执行时间：{_task_schedule_label(updated)}\n"
                f"- 下次运行：{updated.get('next_run_at') or '待计算'}"
            )
        else:
            report = f"{title}已停用，之后不会再按计划自动运行。"
        return _action_result(
            state,
            started,
            report,
            name=code,
            summary="任务已启用" if enabled else "任务已停用",
        )

    if action_type == "update_task":
        frequency = str(state.get("action_frequency") or "daily")
        time_text = str(state.get("action_time") or "09:00")
        try:
            weekday = int(state.get("action_weekday") or 0)
        except (TypeError, ValueError):
            weekday = 0
        updated = scheduler.upsert_task(
            {"frequency": frequency, "time": time_text, "weekday": weekday},
            task_id=str(task["id"]),
        )
        report = (
            f"{title}的执行计划已更新。\n\n"
            f"- 执行时间：{_task_schedule_label(updated)}\n"
            f"- 下次运行：{updated.get('next_run_at') or '待计算'}"
        )
        return _action_result(state, started, report, name=code, summary="任务计划已更新")

    report_lines = [
        f"### {title}",
        "",
        f"- 状态：{'启用' if task.get('enabled') else '停用'} · 上次{_task_state_label(task)}",
        f"- 执行通道：{'脚本' if task.get('execution_mode') == 'script' else '智能'}",
        f"- 执行时间：{_task_schedule_label(task)}",
        f"- 上次运行：{task.get('last_run_at') or '暂无'}",
        f"- 下次运行：{task.get('next_run_at') or '暂无'}",
        f"- 查询问题：{task.get('question') or '暂无'}",
    ]
    if task.get("last_status") == "failed" and task.get("last_error"):
        report_lines += ["", f"> 最近一次失败原因：{task['last_error']}"]
    if task.get("last_report"):
        report_lines += ["", "#### 最近一次报告", "", str(task["last_report"])]
    else:
        report_lines += ["", "最近还没有运行报告，可以直接说「运行这个任务」。"]
    return _action_result(
        state,
        started,
        "\n".join(report_lines),
        name=code,
        summary="查看任务详情",
    )


def _action_scriptize_task(state: AgentState, started: float) -> dict:
    """把任务最近一次成功 SQL 固化成脚本草稿，等待人工在任务页确认启用。"""
    from app.config import get_settings
    from app.core import scheduler

    owner = str(state.get("user_id") or "").strip()
    if get_settings().auth_enabled:
        from app.core import auth as auth_store

        actor = auth_store.get_user(owner) if owner else None
        if actor is None or not auth_store.is_super_admin(actor.role):
            return _action_result(
                state,
                started,
                "任务脚本通道仅超级管理员可用，当前账号无权生成脚本草稿。",
                ok=False,
                summary="无权限脚本化",
            )

    task_id = str(state.get("action_task_id") or "").strip()
    task_code = str(state.get("action_task_code") or "").strip()
    task = _task_for_state(state, scheduler)
    if task is None:
        hint = task_code or task_id or "该任务"
        return _action_result(
            state,
            started,
            f"没找到任务「{hint}」。请到「定时任务」页复制任务标识后再试。",
            ok=False,
            summary="任务不存在",
        )

    try:
        updated = (
            scheduler.build_task_script(str(task["id"]), user_id=owner)
            if owner
            else scheduler.build_task_script(str(task["id"]))
        )
    except Exception as exc:  # noqa: BLE001 - 脚本化失败要回显原因
        return _action_result(
            state,
            started,
            f"脚本生成失败：{exc}\n\n"
            "可以先手动运行一次任务，确认能正常取数后再脚本化。",
            ok=False,
            summary="脚本生成失败",
        )

    script = updated.get("script") or {}
    code = scheduler.task_code(updated)
    columns = "、".join(str(item) for item in (script.get("columns") or [])[:8]) or "未记录"
    report = (
        f"已生成任务 {code}「{updated.get('name', '')}」的 Python 脚本草稿，并通过当前周期实跑校验。\n\n"
        f"- 脚本类型：Python `run(ctx)`\n"
        f"- 输出列：{columns}\n"
        f"- 本次验证行数：{script.get('sample_rows', 0)}\n"
        f"- 当前通道：智能模式（脚本尚未启用）\n\n"
        "**Python 脚本预览**\n\n"
        f"```python\n{script.get('code', '')}\n```\n\n"
        "确认脚本取数口径无误后，到「定时任务」页点击「脚本」查看详情，再点"
        "「切换为脚本通道」。启用后每次运行只执行脚本文件取数输出结果，AI 只根据脚本输出"
        "做分析判断生成报告；启用后才会执行这份 Python 脚本。"
    )
    return _action_result(
        state,
        started,
        report,
        name=code,
        summary="脚本草稿已生成",
    )


def _action_set_target(state: AgentState, started: float) -> dict:
    """对话设置 / 修改投放目标：同一指标 + 范围（+ 周期）已有目标时直接更新，避免重复。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "投放目标为全局配置，仅管理员可用。", ok=False, summary="无权限设置目标"
        )
    from app.core import targets

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    op = str(params.get("op") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    period_type = str(params.get("period_type") or "").strip().lower()
    try:
        value = float(params.get("value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    if metric not in targets.METRICS or op not in targets.OPS or value <= 0:
        return _action_result(
            state,
            started,
            "没太听明白要设置什么目标。可以这样说：「本月线索成本目标不超过 80」"
            "或「本周抖音 ROI 目标不低于 2」。",
            ok=False,
            summary="目标参数不完整",
        )

    payload: dict[str, Any] = {
        "metric": metric,
        "op": op,
        "target_value": value,
        "scope_type": scope_type,
        "scope_value": scope_value,
    }
    if period_type:
        payload["period_type"] = period_type
        if period_type == "custom":
            payload["start_date"] = params.get("start_date") or None
            payload["end_date"] = params.get("end_date") or None

    try:
        existing_rows = targets.list_targets()
    except Exception as exc:  # noqa: BLE001 - 存储不可用时仍让 create/update 给出明确失败原因
        logger.warning("读取目标列表失败：%s", exc)
        existing_rows = []
    candidates = [
        item
        for item in existing_rows
        if item.get("metric") == metric
        and item.get("scope_type") == scope_type
        and (item.get("scope_value") or "") == scope_value
    ]
    if period_type:
        candidates = [item for item in candidates if item.get("period_type") == period_type]
    existing = candidates[0] if candidates else None

    try:
        if existing is not None:
            auto = targets._auto_name(
                existing["metric"],
                existing["op"],
                float(existing["target_value"]),
                existing["scope_type"],
                existing["scope_value"],
            )
            if existing.get("name") == auto:
                payload["name"] = ""  # 原名是自动生成的，随新阈值刷新
            saved = targets.update_target(existing["id"], payload)
            verb = "已更新目标"
        else:
            saved = targets.create_target(payload, created_by=str(state.get("user_id") or ""))
            verb = "已设定目标"
    except targets.TargetError as exc:
        return _action_result(
            state, started, f"目标没有保存成功：{exc}", ok=False, summary="目标校验失败"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("对话保存目标失败：%s", exc)
        return _action_result(
            state, started, f"目标保存失败：{exc}", ok=False, summary="目标保存失败"
        )

    report = (
        f"{verb}「{saved['name']}」。\n\n"
        f"- 目标条件：{targets.describe_target(saved)}\n"
        "- 状态：已启用，数据看板「目标达成」与问答会自动对照这个目标\n\n"
        "数据看板右上角「目标」里可以修改或停用，也可以直接问我「这个目标完成得怎么样」。"
    )
    return _action_result(
        state, started, report, name=str(saved.get("name") or ""), summary=f"{verb}：{saved.get('name')}"
    )


def _action_create_alert_rule(state: AgentState, started: float) -> dict:
    """对话添加指标巡检规则；完全相同的规则不重复创建。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "指标巡检规则为全局配置，仅管理员可用。", ok=False, summary="无权限添加巡检规则"
        )
    from app.core import metric_alerts

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    op = str(params.get("op") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    try:
        threshold = float(params.get("value") or 0)
    except (TypeError, ValueError):
        threshold = 0.0
    try:
        consecutive = int(params.get("consecutive") or 1)
    except (TypeError, ValueError):
        consecutive = 1
    consecutive = max(1, min(consecutive, 14))
    if metric not in metric_alerts.METRICS or op not in metric_alerts.OPS or threshold <= 0:
        return _action_result(
            state,
            started,
            "没太听明白要设置什么预警。可以这样说：「加一条预警：线索成本连续 3 天超过 120」"
            "或「抖音 ROI 低于 1.2 连续 2 天提醒我」。",
            ok=False,
            summary="巡检规则参数不完整",
        )
    payload = {
        "metric": metric,
        "op": op,
        "threshold": threshold,
        "scope_type": scope_type,
        "scope_value": scope_value,
        "consecutive_days": consecutive,
    }
    try:
        existing_rows = metric_alerts.list_rules()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取巡检规则失败：%s", exc)
        existing_rows = []
    duplicate = next(
        (
            rule
            for rule in existing_rows
            if rule.get("metric") == metric
            and rule.get("op") == op
            and abs(float(rule.get("threshold") or 0) - threshold) < 1e-9
            and rule.get("scope_type") == scope_type
            and (rule.get("scope_value") or "") == scope_value
            and int(rule.get("consecutive_days") or 1) == consecutive
        ),
        None,
    )
    if duplicate is not None:
        report = (
            f"已经有相同的巡检规则「{duplicate['name']}」，无需重复添加。\n\n"
            f"- 触发条件：{metric_alerts.describe_rule(duplicate)}\n"
            "- 命中后会在通知中心提醒管理员，并按通知推送配置外发。"
        )
        return _action_result(
            state, started, report, name=str(duplicate.get("name") or ""), summary="巡检规则已存在"
        )
    try:
        rule = metric_alerts.create_rule(payload)
    except metric_alerts.MetricAlertError as exc:
        return _action_result(
            state, started, f"巡检规则没有保存成功：{exc}", ok=False, summary="巡检规则校验失败"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("对话保存巡检规则失败：%s", exc)
        return _action_result(
            state, started, f"巡检规则保存失败：{exc}", ok=False, summary="巡检规则保存失败"
        )
    report = (
        f"已添加巡检规则「{rule['name']}」。\n\n"
        f"- 触发条件：{metric_alerts.describe_rule(rule)}\n"
        "- 命中后：写入通知中心并推送给管理员，每日调度会自动检查\n\n"
        "在数据源页「指标异常巡检」里可以修改、停用或立即巡检。"
    )
    return _action_result(
        state,
        started,
        report,
        name=str(rule.get("name") or ""),
        summary=f"添加巡检规则：{rule.get('name')}",
    )


def _action_delete_target(state: AgentState, started: float) -> dict:
    """对话删除投放目标：按指标 + 指定范围/周期匹配，未指定范围时匹配该指标的所有范围。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "投放目标为全局配置，仅管理员可用。", ok=False, summary="无权限删除目标"
        )
    from app.core import targets

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    period_type = str(params.get("period_type") or "").strip().lower()
    start_date = str(params.get("start_date") or "").strip()
    end_date = str(params.get("end_date") or "").strip()
    if metric not in targets.METRICS:
        return _action_result(
            state,
            started,
            "没太听明白要删除哪个目标。可以这样说：「删除本月线索成本目标」或「取消抖音 ROI 目标」。",
            ok=False,
            summary="目标参数不完整",
        )
    try:
        rows = targets.list_targets()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取目标列表失败：%s", exc)
        return _action_result(state, started, f"读取目标失败：{exc}", ok=False, summary="读取目标失败")
    matches = []
    for item in rows:
        if item.get("metric") != metric:
            continue
        if scope_type in {"channel", "plan"} and (
            item.get("scope_type") != scope_type or (item.get("scope_value") or "") != scope_value
        ):
            continue
        if period_type and item.get("period_type") != period_type:
            continue
        if period_type == "custom" and start_date and end_date and (
            item.get("start_date") != start_date or item.get("end_date") != end_date
        ):
            continue
        matches.append(item)
    if not matches:
        existing = "；".join(
            f"{item.get('name')}（{targets.describe_target(item)}）" for item in rows[:5]
        ) or "当前还没有设定任何目标"
        return _action_result(
            state,
            started,
            f"没有找到匹配的{targets.METRICS[metric]['label']}目标，未删除任何内容。\n\n当前目标：{existing}",
            ok=False,
            summary="未找到匹配目标",
        )
    deleted: list[dict[str, Any]] = []
    failed = 0
    for item in matches:
        try:
            if targets.delete_target(str(item["id"])):
                deleted.append(item)
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("删除目标失败 %s：%s", item.get("id"), exc)
            failed += 1
    if not deleted:
        return _action_result(state, started, "目标删除失败，请稍后重试或到数据看板「目标」里删除。", ok=False, summary="删除目标失败")
    lines = "\n".join(
        f"- {item.get('name')}：{targets.describe_target(item)}" for item in deleted
    )
    report = f"已删除 {len(deleted)} 个目标：\n\n{lines}\n\n如需重新设置，直接说「本月线索成本目标不超过 80」即可。"
    if failed:
        report += f"\n\n另有 {failed} 个目标删除失败，请稍后重试或到数据看板「目标」里处理。"
    return _action_result(
        state,
        started,
        report,
        name=str(deleted[0].get("name") or ""),
        summary=f"删除 {len(deleted)} 个目标",
    )


def _action_delete_alert_rule(state: AgentState, started: float) -> dict:
    """对话删除指标巡检规则：按指标 + 可选范围/比较符/阈值/连续天数匹配。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "指标巡检规则为全局配置，仅管理员可用。", ok=False, summary="无权限删除巡检规则"
        )
    from app.core import metric_alerts

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    op = str(params.get("op") or "").strip().lower()
    try:
        value = float(params.get("value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    try:
        consecutive = int(params.get("consecutive") or 0)
    except (TypeError, ValueError):
        consecutive = 0
    if metric not in metric_alerts.METRICS:
        return _action_result(
            state,
            started,
            "没太听明白要删除哪条预警。可以这样说：「删除线索成本连续 3 天超过 120 的预警」或「取消抖音 ROI 预警」。",
            ok=False,
            summary="巡检规则参数不完整",
        )
    try:
        rows = metric_alerts.list_rules()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取巡检规则失败：%s", exc)
        return _action_result(state, started, f"读取巡检规则失败：{exc}", ok=False, summary="读取巡检规则失败")
    matches = []
    for rule in rows:
        if rule.get("metric") != metric:
            continue
        if scope_type in {"channel", "plan"} and (
            rule.get("scope_type") != scope_type or (rule.get("scope_value") or "") != scope_value
        ):
            continue
        if op and rule.get("op") != op:
            continue
        if value > 0 and abs(float(rule.get("threshold") or 0) - value) > 1e-6:
            continue
        if consecutive > 0 and int(rule.get("consecutive_days") or 1) != consecutive:
            continue
        matches.append(rule)
    if not matches:
        existing = "\n".join(
            f"- {rule.get('name')}：{metric_alerts.describe_rule(rule)}（{'启用' if rule.get('enabled', True) else '停用'}）"
            for rule in rows[:6]
        ) or "当前还没有任何巡检规则"
        return _action_result(
            state,
            started,
            f"没有找到匹配的{metric_alerts.METRICS[metric]['label']}预警规则，未删除任何内容。\n\n当前规则：\n{existing}",
            ok=False,
            summary="未找到匹配巡检规则",
        )
    deleted: list[dict[str, Any]] = []
    failed = 0
    for rule in matches:
        try:
            if metric_alerts.delete_rule(str(rule["id"])):
                deleted.append(rule)
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("删除巡检规则失败 %s：%s", rule.get("id"), exc)
            failed += 1
    if not deleted:
        return _action_result(state, started, "巡检规则删除失败，请稍后重试或到数据源页「指标异常巡检」里删除。", ok=False, summary="删除巡检规则失败")
    lines = "\n".join(
        f"- {rule.get('name')}：{metric_alerts.describe_rule(rule)}" for rule in deleted
    )
    report = f"已删除 {len(deleted)} 条巡检规则：\n\n{lines}\n\n需要时可以直接说「加一条预警：线索成本连续 3 天超过 120」重新添加。"
    if failed:
        report += f"\n\n另有 {failed} 条规则删除失败，请稍后重试或到数据源页「指标异常巡检」里处理。"
    return _action_result(
        state,
        started,
        report,
        name=str(deleted[0].get("name") or ""),
        summary=f"删除 {len(deleted)} 条巡检规则",
    )


def action_node(state: AgentState) -> dict:
    """对话动作：创建技能 / 创建定时任务 / 通过任务标识操作任务 / 设置与删除目标 / 添加与删除巡检规则 / 预算建议 / 素材健康。"""
    started = time.perf_counter()
    action_type = str(state.get("action_type") or "")
    if action_type == "create_task":
        return _action_create_task(state, started)
    if action_type == "create_skill":
        return _action_create_skill(state, started)
    if action_type == "budget_review":
        return _action_budget_review(state, started)
    if action_type == "material_health":
        return _action_material_health(state, started)
    if action_type == "scriptize_task":
        return _action_scriptize_task(state, started)
    if action_type == "set_target":
        return _action_set_target(state, started)
    if action_type == "delete_target":
        return _action_delete_target(state, started)
    if action_type == "create_alert_rule":
        return _action_create_alert_rule(state, started)
    if action_type == "delete_alert_rule":
        return _action_delete_alert_rule(state, started)
    if action_type == "create_playbook":
        return _action_create_playbook(state, started)
    if action_type == "run_playbook":
        return _action_run_playbook(state, started)
    if action_type == "list_playbooks":
        return _action_list_playbooks(state, started)
    if action_type == "delete_playbook":
        return _action_delete_playbook(state, started)
    if action_type == "save_playbook_from_session":
        return _action_save_playbook_from_session(state, started)
    if action_type in {"run_task", "enable_task", "disable_task", "view_task", "update_task"}:
        return _action_task_command(state, started)
    return _action_result(state, started, "暂不支持这个操作。", ok=False, summary="未知动作")


# ---------------------------------------------------------------- 预算建议 / 素材健康
def _fmt_metric_text(value: Any) -> str:
    """报告里的指标文本：数值按 :g 展示，None 显示为 —。"""
    return f"{float(value):g}" if isinstance(value, (int, float)) else "—"


def _action_budget_review(state: AgentState, started: float) -> dict:
    """对话里的预算建议：计划级降/观察/稳/加四档（确定性规则，只读）。"""
    from app.core import budget_advice

    try:
        result = budget_advice.build_suggestions(days=7)
    except Exception as exc:  # noqa: BLE001 - 数据库不可用等
        return _action_result(
            state, started, f"预算建议生成失败：{exc}", ok=False, summary="预算建议失败"
        )
    items = [item for item in result.get("items") or []]
    summary = result.get("summary") or {}
    if not items:
        return _action_result(
            state,
            started,
            "近 7 天没有窗口内消耗的计划，暂时给不出预算建议。",
            summary="暂无预算数据",
        )

    def _entry(item: dict) -> str:
        metrics = item.get("metrics") or {}
        reasons = "；".join(item.get("reasons") or [])
        impact = "；".join(item.get("impact") or [])
        return (
            f"- **{item.get('action_label')}** · {item.get('channel_label')} · {item.get('plan_name')}："
            f"ROI {_fmt_metric_text(metrics.get('roi'))}、CPL ¥{_fmt_metric_text(metrics.get('cpl'))}"
            f"——{reasons}（建议：{impact}）"
        )

    reduce_items = [item for item in items if item.get("action") == "reduce"]
    scale_items = [item for item in items if item.get("action") == "scale"]
    watch_count = int(summary.get("watch") or 0)
    hold_count = int(summary.get("hold") or 0)

    lines = ["近 7 天计划级预算建议（只读，调整需在投放平台人工执行）："]
    if reduce_items:
        lines.append(f"\n**降预算 {len(reduce_items)} 条**")
        lines.extend(_entry(item) for item in reduce_items[:5])
    if scale_items:
        lines.append(f"\n**加预算 {len(scale_items)} 条**")
        lines.extend(_entry(item) for item in scale_items[:5])
    if watch_count or hold_count:
        lines.append(
            f"\n其余：观察 {watch_count} 条（信号矛盾或样本太小，先别动）、保持 {hold_count} 条（指标正常区间）。"
        )
    lines.append("\n完整理由与预期影响见数据看板「今日预算建议」。")

    return _action_result(
        state, started, "\n".join(lines), name="预算建议", summary="预算建议已生成"
    )


def _action_material_health(state: AgentState, started: float) -> dict:
    """对话里的素材健康：生命周期四阶段 + 换新优先队列（确定性规则，只读）。"""
    from app.core import material_lifecycle

    try:
        result = material_lifecycle.lifecycle_overview(days=7)
    except Exception as exc:  # noqa: BLE001 - 数据库不可用等
        return _action_result(
            state, started, f"素材健康查询失败：{exc}", ok=False, summary="素材健康失败"
        )
    items = result.get("items") or []
    if not items:
        return _action_result(
            state,
            started,
            "还没有可判定的投放数据，暂无素材健康结论。",
            summary="暂无素材数据",
        )

    summary = result.get("summary") or {}
    need_refresh = [item for item in result.get("need_refresh") or []][:5]
    lines = [
        "素材生命周期（基准：起量期 ROI vs 近 3 天）："
        f"待换新 {int(summary.get('exhausted') or 0)} 条、"
        f"衰退 {int(summary.get('declining') or 0)} 条、"
        f"稳定 {int(summary.get('stable') or 0)} 条、"
        f"新品 {int(summary.get('new') or 0)} 条。"
    ]
    if need_refresh:
        lines.append("\n**换新优先队列**（素材分析 → 素材健康度可一键生成换新需求，跳工坊预填分镜）：")
        for item in need_refresh:
            launch = item.get("launch") or {}
            recent = item.get("recent") or {}
            decay = item.get("roi_decay")
            decay_text = (
                f"，较起量期衰减 {decay * 100:.0f}%"
                if isinstance(decay, (int, float))
                else ""
            )
            days_text = item.get("days_to_floor")
            floor_text = (
                f"，约 {int(days_text)} 天后跌破盈亏线"
                if isinstance(days_text, (int, float))
                else ""
            )
            title = (
                item.get("creative_title")
                or item.get("title")
                or item.get("creative_id")
            )
            lines.append(
                f"- 「{title}」{item.get('stage_label')}："
                f"起量期 ROI {_fmt_metric_text(launch.get('roi'))}"
                f" → 近期 {_fmt_metric_text(recent.get('roi'))}{decay_text}{floor_text}"
            )

    return _action_result(
        state, started, "\n".join(lines), name="素材健康", summary="素材健康已生成"
    )


# ---------------------------------------------------------------- 自定义流程
def _resolve_playbook(state: AgentState, playbooks) -> dict[str, Any] | None:
    """按 state 里的 id / 名称 / 最近使用解析流程（限本人归属）。"""
    owner = str(state.get("user_id") or "").strip()
    playbook_id = str(state.get("action_playbook_id") or "").strip()
    if playbook_id:
        found = playbooks.get_playbook(playbook_id, owner_id=owner)
        if found is not None:
            return found
    name = str(state.get("action_playbook_name") or state.get("action_question") or "").strip()
    if name:
        found = playbooks.find_by_name(name, owner_id=owner)
        if found is not None:
            return found
    # 「按上次的流程」：本人最近使用的流程
    mine = playbooks.list_playbooks(owner_id=owner)
    for item in mine:
        if item.get("last_used_at"):
            return item
    return (mine or [None])[0] if mine else None


def _action_create_playbook(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    name = str(state.get("action_playbook_name") or state.get("action_question") or "").strip()
    steps = [str(step) for step in (state.get("action_playbook_steps") or []) if str(step).strip()]
    if len(steps) < 2:
        return _action_result(
            state,
            started,
            "我在记流程，但没拆出至少两个步骤。可以这样告诉我："
            "「记住流程：名字，第一步……，第二步……，第三步……」，"
            "或者「先把刚才的问答保存为流程」直接沉淀当前会话。",
            ok=False,
            summary="流程步骤不足",
        )
    try:
        created = playbooks.create_playbook(
            name or steps[0][:16],
            steps,
            owner_id=str(state.get("user_id") or ""),
            source="chat",
        )
    except playbooks.PlaybookError as exc:
        return _action_result(state, started, str(exc), ok=False, summary="流程创建失败")

    lines = "\n".join(
        f"{index + 1}. {step}" for index, step in enumerate(created["steps"])
    )
    report = (
        f"已记住流程「{created['name']}」，共 {len(created['steps'])} 步：\n\n{lines}\n\n"
        f"以后说「执行{created['name']}流程」，或直接提到「{created['name']}」，"
        "我就按这套步骤逐步执行并汇总成一份报告。"
    )
    return _action_result(
        state, started, report, name=created["name"], summary="流程已记住"
    )


def _action_run_playbook(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    playbook = _resolve_playbook(state, playbooks)
    if playbook is None:
        available = playbooks.list_playbooks(owner_id=str(state.get("user_id") or ""))
        hint = (
            "、".join(item["name"] for item in available[:5]) or "还没有保存过流程"
        )
        return _action_result(
            state,
            started,
            f"没找到要执行的流程。当前可用的流程：{hint}。"
            "也可以先说「记住流程：名字，第一步……第二步……」教我一个。",
            ok=False,
            summary="流程不存在",
        )
    if not playbook.get("enabled", True):
        return _action_result(
            state,
            started,
            f"流程「{playbook['name']}」当前已停用，请到流程管理启用后再执行。",
            ok=False,
            summary="流程已停用",
        )

    def _progress(index: int, total: int, step: str, done: bool) -> None:
        # 流式入口：把每步的开始/结束作为思考增量推给前端，非流式调用是空操作
        stream_bus.thinking(
            f"{'✔' if done else '▶'} 步骤 {index + 1}/{total}：{step[:40]}"
        )

    result = playbooks.run_playbook(
        playbook,
        user_id=str(state.get("user_id") or ""),
        playbook_depth=int(state.get("playbook_depth") or 0),
        on_step=_progress,
    )
    info = result.get("playbook") or {}
    return {
        **_answer_model_patch(),
        "report": result.get("report") or "",
        "intent": "in_scope",
        "intent_title": result.get("intent_title") or f"流程「{playbook['name']}」执行完成",
        "intent_reason": result.get("intent_reason") or f"按自定义流程「{playbook['name']}」执行",
        "sql": "",
        "sql_valid": True,
        "time_matched": True,
        "playbook": info,
        "trace": _append_trace(
            state,
            "action",
            started,
            f"流程「{playbook['name']}」{len(info.get('steps') or [])} 步"
            f"（失败 {info.get('failed') or 0} 步）",
        ),
    }


def _action_list_playbooks(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    items = playbooks.list_playbooks(owner_id=str(state.get("user_id") or ""))
    if not items:
        return _action_result(
            state,
            started,
            "你还没有保存任何流程。可以说「记住流程：名字，第一步……第二步……」教我一个，"
            "或者说「把刚才的问答保存为流程」沉淀当前会话。",
            summary="暂无流程",
        )
    lines = "\n".join(
        f"- {item['name']}（{len(item['steps'])} 步，已用 {item['use_count']} 次，"
        f"{'启用' if item.get('enabled', True) else '停用'}）"
        for item in items[:10]
    )
    return _action_result(state, started, f"当前保存了 {len(items)} 个流程：\n\n{lines}", summary="流程列表")


def _action_delete_playbook(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    name = str(state.get("action_playbook_name") or state.get("action_question") or "").strip()
    owner = str(state.get("user_id") or "")
    target = None
    if name:
        target = playbooks.find_by_name(name, owner_id=owner)
    if target is None:
        mine = playbooks.list_playbooks(owner_id=owner)
        if len(mine) == 1:
            target = mine[0]
    if target is None:
        return _action_result(
            state,
            started,
            "没找到要删除的流程。可以先说「流程列表」看看已保存的流程名。",
            ok=False,
            summary="流程不存在",
        )
    playbooks.delete_playbook(target["id"], owner_id=owner)
    return _action_result(
        state, started, f"已删除流程「{target['name']}」。", summary="流程已删除"
    )


def _action_save_playbook_from_session(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    session_id = str(state.get("session_id") or "").strip()
    if not session_id:
        return _action_result(
            state,
            started,
            "当前对话还没有会话记录，无法沉淀流程。先正常问几轮问题后再保存。",
            ok=False,
            summary="缺少会话记录",
        )
    try:
        created = playbooks.save_recent_as_playbook(
            session_id,
            str(state.get("user_id") or ""),
            name=str(state.get("action_question") or "").strip(),
        )
    except playbooks.PlaybookError as exc:
        return _action_result(state, started, str(exc), ok=False, summary="沉淀失败")

    lines = "\n".join(
        f"{index + 1}. {step}" for index, step in enumerate(created["steps"])
    )
    return _action_result(
        state,
        started,
        f"已把刚才的问答沉淀为流程「{created['name']}」：\n\n{lines}\n\n"
        f"以后说「执行{created['name']}流程」即可一键重跑这套步骤。",
        name=created["name"],
        summary="流程已沉淀",
    )


def _render_entries_from_state(state: AgentState) -> tuple[list[dict[str, Any]], str]:
    """收集待渲染分镜条目：消息内联 JSON > 附件 JSON > 分镜目录（按名匹配 / 批量 / 仅列出）。"""
    question = str(state.get("question") or state.get("original_question") or "")
    original = str(state.get("original_question") or question)
    text = "\n".join(item for item in (original, question) if item)
    storyboards = video_render.extract_storyboards_from_text(text)
    if not storyboards:
        for file_id in state.get("attachment_ids") or []:
            try:
                record = attachment_store.get_attachment(str(file_id))
            except Exception:  # noqa: BLE001
                continue
            if not record:
                continue
            if not str(record.get("filename") or "").lower().endswith(".json"):
                continue
            storyboards.extend(
                video_render.extract_storyboards_from_text(str(record.get("text") or ""))
            )
            if len(storyboards) >= video_render.MAX_BATCH_ITEMS:
                break
    if not storyboards and state.get("attachment_context"):
        storyboards = video_render.extract_storyboards_from_text(
            str(state.get("attachment_context") or "")
        )
    if storyboards:
        entries = [
            {"label": str(item.get("name") or ""), "storyboard": item}
            for item in storyboards[: video_render.MAX_BATCH_ITEMS]
        ]
        return entries, "inline"
    entries = video_render.load_storyboards_dir()
    if not entries:
        return [], "none"
    scope = f"{original}\n{question}".lower()
    matched = [
        entry
        for entry in entries
        if entry.get("label") and str(entry.get("label")).lower() in scope
    ]
    if matched:
        return matched[: video_render.MAX_BATCH_ITEMS], "dir_matched"
    if any(
        word in scope
        for word in ("批量", "全部", "所有", "目录", "示例", "storyboards", "分镜库", "都渲染")
    ):
        return entries[: video_render.MAX_BATCH_ITEMS], "dir_all"
    return entries[: video_render.MAX_BATCH_ITEMS], "list_only"


def video_render_node(state: AgentState) -> dict:
    """视频渲染技能：分镜 JSON → 渲染 → 校验（单条/批量），输出中文报告与结构化结果。"""
    started = time.perf_counter()
    try:
        entries, source = _render_entries_from_state(state)
    except Exception as exc:  # noqa: BLE001 - 分镜解析异常降级为可读报错
        logger.warning("collect render entries failed: %s", exc)
        entries, source = [], f"error:{exc}"
    if not entries or source == "list_only":
        available = [
            str(entry.get("label"))
            for entry in entries
            if isinstance(entry, dict) and entry.get("label")
        ]
        report = video_render.build_usage_text()
        if available:
            report += (
                "\n\n当前已有分镜："
                + "、".join(f"`{name}`" for name in available[:10])
                + "。直接说「渲染 <分镜名>」或「批量渲染全部分镜」。"
            )
        result = {
            "ok": False,
            "summary": {"total": 0, "ok": 0, "failed": 0},
            "items": [],
            "available_storyboards": available,
        }
        return {
            "report": report,
            "general_answer": True,
            "video_render": True,
            "video_render_result": result,
            "reply_title": "视频渲染",
            "skill_name": "video_render",
            "intent_reason": "视频渲染技能用法说明",
            "trace": _append_trace(state, "video_render", started, "未找到待渲染分镜，返回用法说明"),
        }
    try:
        manifest = video_render.render_batch(entries, max_workers=2)
        summary = manifest.get("summary") or {}
        result = {**manifest, "ok": bool(summary.get("ok"))}
        report = video_render.build_report(manifest)
        trace_summary = (
            f"渲染 {summary.get('total', 0)} 条，成功 {summary.get('ok', 0)} 失败 {summary.get('failed', 0)}"
        )
        trace_status = "success" if int(summary.get("failed", 0) or 0) == 0 else "failed"
    except Exception as exc:  # noqa: BLE001 - 渲染异常不打断对话，返回可读原因
        logger.warning("video_render_node failed: %s", exc, exc_info=True)
        message = str(exc) if isinstance(exc, video_render.VideoRenderError) else f"视频渲染失败：{exc}"
        result = {
            "ok": False,
            "summary": {"total": len(entries), "ok": 0, "failed": len(entries)},
            "items": [],
            "error": message,
        }
        report = f"## 视频渲染失败\n\n{message}"
        trace_summary = message[:80]
        trace_status = "failed"
    return {
        "report": report,
        "general_answer": True,
        "video_render": True,
        "video_render_result": result,
        "reply_title": "视频渲染",
        "skill_name": "video_render",
        "intent_reason": "分镜 JSON 渲染并完成成片校验",
        "trace": _append_trace(state, "video_render", started, trace_summary, status=trace_status),
    }


_WEB_LOOKUP_HINTS = (
    "最新",
    "实时",
    "新闻",
    "热搜",
    "天气",
    "气温",
    "股价",
    "股票",
    "汇率",
    "油价",
    "金价",
    "比分",
    "赛程",
    "赛事",
    "现在",
    "今天",
    "明天",
    "昨天",
    "本周",
    "最近",
    "查一下",
    "搜一下",
    "搜索",
    "联网",
    "网上",
)


def _needs_web_lookup(question: str) -> bool:
    """按实时关键词规则判断是否需要联网；仅在 AI 判定不可用时兜底。"""
    if not bool(getattr(get_settings(), "web_search_enabled", True)):
        return False
    text = str(question or "").lower()
    return any(hint in text for hint in _WEB_LOOKUP_HINTS)


def _web_decision_context(state: AgentState | None) -> str:
    """给联网决策模型提供最近对话背景，支持“那明天呢”这类指代补全。"""
    if not state:
        return "无"
    parts: list[str] = []
    context_summary = str(state.get("context_summary") or "").strip()
    if context_summary:
        parts.append(f"【对话摘要】\n{context_summary[-1200:]}")
    recent = _understanding_recent_dialogue(state)
    if recent:
        parts.append(f"【最近对话】\n{recent[-1800:]}")
    return "\n\n".join(parts)[-2400:] or "无"


def _fallback_web_decision(question: str, reason: str = "") -> dict[str, Any]:
    """AI 不可用或输出不合法时，用实时关键词规则兜底。"""
    need_web = bool(_needs_web_lookup(question))
    clean_question = re.sub(r"\s+", " ", question or "").strip()
    return {
        "need_web": need_web,
        "query": clean_question[:100] if need_web else "",
        "reason": reason
        or ("命中实时信息关键词，按规则联网" if need_web else "未命中实时信息关键词，无需联网"),
        "source": "rule",
    }


def _decide_web_need(
    question: str, state: AgentState | None = None
) -> dict[str, Any]:
    """让 AI 根据问题与对话上下文判断是否需要联网，并生成检索词。

    返回 {need_web, query, reason, source}：
    - source=llm：模型返回合法 JSON，由 AI 决定是否需要联网及检索词
    - source=rule：模型不可用 / 调用失败 / 输出不合法时按关键词规则兜底
    联网检索总开关是否开启由调用方在真正检索前判断，这里仍保留 AI 判定结果。
    """
    if not llm_client.available:
        return _fallback_web_decision(question, "模型不可用，按实时关键词规则兜底")

    text = re.sub(r"\s+", " ", question or "").strip()
    try:
        raw = llm_client.chat(
            "你是联网检索决策器，只输出 JSON。",
            render_prompt(
                "web_decision",
                current_date=_current_date_label(),
                context=_web_decision_context(state),
                question=text[:500],
            ),
            json_mode=True,
            temperature=0,
            max_tokens=220,
            history=None,
        )
        payload = extract_json_any(raw)
        raw_need = payload.get("need_web")
        if isinstance(raw_need, bool):
            need_web = raw_need
        elif isinstance(raw_need, (int, float)):
            need_web = bool(raw_need)
        elif isinstance(raw_need, str) and raw_need.strip().lower() in {
            "true",
            "false",
            "1",
            "0",
            "yes",
            "no",
        }:
            need_web = raw_need.strip().lower() in {"true", "1", "yes"}
        else:
            raise ValueError("need_web 字段无效")

        query = re.sub(r"\s+", " ", str(payload.get("query") or "")).strip()
        query = query.strip("\"'“”‘’「」")[:100]
        reason = re.sub(r"\s+", " ", str(payload.get("reason") or "")).strip()[:60]
        if need_web:
            if not query:
                query = re.sub(
                    r"^(?:请|麻烦)?(?:帮我)?(?:联网)?(?:搜索一下|搜索|搜一下|查一下|查查|查)[:：，,\s]*",
                    "",
                    text,
                ).strip()[:100]
            query = query or text[:100]
        else:
            query = ""
        return {
            "need_web": need_web,
            "query": query,
            "reason": reason or ("需要联网检索" if need_web else "无需联网检索"),
            "source": "llm",
        }
    except Exception as exc:  # noqa: BLE001 - 判定失败不能阻断回答，退回关键词规则
        logger.info("联网决策模型输出不可用，退回关键词规则：%s", type(exc).__name__)
        return _fallback_web_decision(question, "AI 判定失败，按实时关键词规则兜底")


def _web_lookup_context(question: str) -> tuple[str, dict[str, Any]]:
    """按给定检索词取一次外部资料；返回（提示词片段, 检索元信息）。

    是否检索由调用方（AI 联网判定）决定。检索失败不阻断回答：只记录原因，
    由模型按提示词的“无法获取实时信息”分支作答，绝不把未取到的信息编造成结论。
    """
    query = str(question or "").strip()
    try:
        result = web_search.search(query)
    except Exception as exc:  # 检索异常不能拖垮整轮问答
        return "", {
            "ok": False,
            "query": query[:120],
            "error": f"检索异常：{type(exc).__name__}",
        }
    if not result.ok:
        return "", {
            "ok": False,
            "provider": result.provider,
            "query": query[:120],
            "error": result.error,
        }
    context = web_search.build_context(query, result)
    return context, {
        "ok": True,
        "provider": result.provider,
        "query": query[:120],
        "count": len(result.results),
        "urls": [item.get("url", "") for item in result.results[:3] if item.get("url")],
    }


def general_answer_node(state: AgentState) -> dict:
    """域外问题：正常回答后追加投放分析引导；乱码/缺指标/模型不可用仍走拒答。"""
    started = time.perf_counter()
    # 有理解节点产物时优先使用独立问句；原文只用于日期直答等兜底
    question = (
        state.get("normalized_question")
        or state.get("original_question")
        or state.get("question")
        or ""
    ).strip()
    link_urls = list(state.get("link_urls") or [])
    if not link_urls:
        link_urls = link_fetch.extract_urls(question) or link_fetch.extract_urls(
            str(state.get("original_question") or "")
        )

    calendar_answer = _calendar_answer(question)
    if calendar_answer:
        return {
            "report": calendar_answer,
            "general_answer": True,
            "intent_reason": "已直接回答日期 / 时间",
            "sql": "",
            "time_matched": True,
            "trace": _append_trace(state, "general_answer", started, "日期直答"),
        }

    metric_answer = _metric_definition_answer(question)
    if metric_answer:
        return {
            "report": metric_answer,
            "general_answer": True,
            "intent_reason": "已按指标口径直接回答",
            "sql": "",
            "time_matched": True,
            "trace": _append_trace(state, "general_answer", started, "指标口径直答"),
        }

    if state.get("invalid_question") or state.get("clarify_question"):
        return reject_node(state)
    if not llm_client.available and not link_urls:
        return reject_node(state)

    # 引导语只给“真域外”问题：投放域内问题（如被误判的分析建议类问句）
    # 和软件内跳转（看板下钻/评估试问等，source=app）再回答也不该被教育。
    # 平台名（抖音/快手/小红书）不算强域词——“抖音明天天气怎么样”仍是域外。
    lowered = question.lower()
    from_app = state.get("question_source") == "app"
    self_intro = _is_self_intro_question(question)
    hit_domain = any(keyword in lowered for keyword in _STRONG_DOMAIN_KEYWORDS)
    has_attachment = bool(state.get("attachment_context") or state.get("attachment_names"))
    has_link = bool(link_urls)
    # 已有对话上下文时，当前句通常是“重新判断/再分析/按维度”这类追问，
    # 即使模型把它判成域外，也不该再追加“我平时主要做……”的职责引导。
    has_context = bool(
        state.get("history")
        or state.get("context_hint")
        or state.get("context_summary")
        or state.get("user_references")
    )
    follow_up_data = followups.build(question, intent="out_of_scope")
    if from_app or self_intro or has_context or has_link:
        follow_up_data = {"prompt": "", "suggestions": []}
    prompt = str(follow_up_data.get("prompt") or "").strip()
    guidance = ""
    if not (
        from_app
        or self_intro
        or hit_domain
        or has_attachment
        or has_context
        or has_link
        or state.get("understanding_applied")
    ):
        guidance = f"\n\n---\n\n{prompt}\n\n{GENERAL_GUIDANCE}" if prompt else f"\n\n---\n\n{GENERAL_GUIDANCE}"

    # 引用续问或短句追问时，当前问题可能只有“再来一个 / 继续”。
    # 把引用上下文和最近真实对话一起交给通用回答模型，避免它误判为“没看到问题”。
    context_summary = (state.get("context_summary") or "").strip()
    recent_dialogue = _understanding_recent_dialogue(state)
    context_blocks: list[str] = []
    if context_summary:
        context_blocks.append(
            "【对话上下文（可能包含用户引用的上一条问答）】\n"
            f"{context_summary[:1800]}"
        )
    if recent_dialogue:
        context_blocks.append(f"【最近对话】\n{recent_dialogue}")
    # 行业知识库（含 AI 外部学习自动启用的知识）：通用问答同样按关键词匹配注入，
    # 使学习结果不只用于数据报告，也能在行业规则/玩法/趋势类问答中被引用。
    knowledge_docs: list[Any] = []
    if not link_urls:
        try:
            if get_settings().knowledge_enabled:
                knowledge_docs = knowledge.select_knowledge(question)
        except Exception:  # noqa: BLE001 - 知识库异常不影响通用问答
            knowledge_docs = []
        if knowledge_docs:
            context_blocks.append(
                "【行业知识库参考（系统知识库自动匹配，仅在与当前问题相关时采用）】\n"
                f"{knowledge.format_knowledge(knowledge_docs)}\n"
                "使用规则：相关时自然融入回答，并在回答末尾注明「知识库参考：<标题>」；"
                "不相关就忽略，不要强行引用；自动学习的外部知识仅作行业参考，"
                "不要把它写成人人必须遵守的官方政策，也不要编造具体数据、条款或来源。"
            )
    knowledge_refs = knowledge.refs(knowledge_docs)
    # 链接内容分析：先抓取用户提供的 URL 正文，再交给模型作答；
    # 抓取失败也把明确原因交给模型，避免模型假装看过页面。
    link_results: list[dict[str, Any]] = []
    link_meta: dict[str, Any] = {}
    if link_urls:

        def _link_progress(stage: str, info: dict[str, Any]) -> None:
            url = str(info.get("url") or "").strip()
            if not url:
                return
            call_id = f"link:{url}"
            if stage == "start":
                stream_bus.tool(
                    "读取链接", call_id=call_id, args=url, status="running"
                )
                return
            if info.get("ok"):
                title = str(info.get("title") or "").strip()
                chars = int(info.get("chars") or 0)
                summary = f"已读取 {chars} 字" + (f"：{title}" if title else "")
                stream_bus.tool(
                    "读取链接",
                    call_id=call_id,
                    args=url,
                    status="success",
                    summary=summary,
                )
            else:
                stream_bus.tool(
                    "读取链接",
                    call_id=call_id,
                    args=url,
                    status="failed",
                    summary=str(info.get("error") or "读取失败"),
                )

        link_results = link_fetch.fetch_links(link_urls, progress=_link_progress)
        link_meta = link_fetch.lookup_meta(link_results)
        link_context = link_fetch.build_context(link_results, query=question)
        if link_context:
            context_blocks.append(link_context)
        else:
            context_blocks.append(link_fetch.build_failure_context(link_results))

    settings = get_settings()
    if link_urls:
        # 用户已提供链接：直接基于抓取内容作答，不再额外触发联网搜索
        need_web = False
        web_decision = {
            "need_web": False,
            "query": "",
            "reason": "已识别用户提供的链接并尝试抓取，不再额外联网搜索",
            "source": "link",
        }
        search_enabled = bool(getattr(settings, "web_search_enabled", True))
        web_profile = None
        prompt_name = "link_answer"
        search_query = ""
        web_meta: dict[str, Any] = {}
        web_context = ""
    else:
        # 由 AI 结合问题与上下文判断是否需要联网；该判定直接决定下一步：
        # 是否检索、用什么检索词、使用联网模型/提示词，还是直接按通用问答作答。
        web_decision = _decide_web_need(question, state)
        need_web = bool(web_decision.get("need_web"))
        search_enabled = bool(getattr(settings, "web_search_enabled", True))
        if need_web:
            web_decision["search_enabled"] = search_enabled
        web_profile = web_model_profile(settings) if need_web else None
        prompt_name = "general_answer_web" if need_web else "general_answer"
        search_query = str(web_decision.get("query") or question).strip() or question
        web_meta = {}
        web_context = ""
        if need_web and not search_enabled:
            web_meta = {
                "ok": False,
                "error": "联网检索已关闭",
                "query": search_query,
                "reason": str(web_decision.get("reason") or ""),
                "source": str(web_decision.get("source") or ""),
            }
        elif need_web:
            web_context, web_meta = _web_lookup_context(search_query)
            # AI 改写后的检索词没搜到结果时，用原问题再搜一次（仅限“无结果”场景）
            if (
                not web_context
                and web_meta.get("ok") is False
                and search_query != question
                and "未返回可用结果" in str(web_meta.get("error") or "")
            ):
                retry_context, retry_meta = _web_lookup_context(question)
                if retry_context or retry_meta.get("ok"):
                    web_context, web_meta = retry_context, retry_meta
                    search_query = question
            if web_meta:
                web_meta = {
                    **web_meta,
                    "query": str(web_meta.get("query") or search_query),
                    "reason": str(web_decision.get("reason") or ""),
                    "source": str(web_decision.get("source") or ""),
                }
        if web_context:
            context_blocks.append(web_context)
        elif web_meta.get("error"):
            # 检索没拿到资料时如实告知模型，避免它编造“已联网查到”的结论
            context_blocks.append(
                "【联网检索状态】本轮未能获取外部实时信息"
                f"（原因：{web_meta['error']}）。请明确告诉用户当前回答未使用联网检索结果，"
                "不要编造实时数据、价格或新闻。"
            )
    # 问到本系统界面时注入真实导航，避免模型凭印象编出不存在的页面（如 /settings/memory）
    nav_hint = project_guide.nav_hint_for(question)
    if nav_hint:
        context_blocks.append(nav_hint)

    # 模型不可用时，链接分析仍返回已抓取到的正文或明确失败原因
    if not llm_client.available:
        report = link_fetch.fallback_report(link_results)
        return {
            "report": report,
            "general_answer": True,
            "intent_reason": "已读取链接并返回抓取结果",
            "sql": "",
            "time_matched": True,
            "link_urls": link_urls,
            "link_lookup": link_meta,
            "web_decision": web_decision,
            "trace": _append_trace(
                state,
                "general_answer",
                started,
                f"链接内容分析（模型不可用，返回抓取结果，成功 {link_meta.get('success_count', 0)} 个）",
                source="template",
            ),
        }

    user_prompt = question[:500]
    if context_blocks:
        user_prompt = (
            "\n\n".join(context_blocks)
            + "\n\n【用户当前问题】\n"
            + f"{question[:500]}"
        )
    # 通用问答没有异常与结果行，自动模式只按问句难度判断
    resolved, think_reason = _resolve_thinking(state)
    try:
        answer = _llm_reply(
            _answer_system(render_prompt(prompt_name, current_date=_current_date_label())),
            user_prompt,
            temperature=0.3,
            max_tokens=900 if link_urls else 600,
            **({"profile": web_profile} if web_profile else {}),
            **_thinking_kwargs(state, resolved),
        ).strip()
    except Exception:
        answer = ""

    if not answer:
        stream_bus.reset()
        if link_urls:
            return {
                **_answer_model_patch(),
                **_reasoning_patch(),
                "thinking_resolved": resolved,
                "thinking_reason": think_reason,
                "report": link_fetch.fallback_report(link_results),
                "general_answer": True,
                "intent_reason": "链接分析模型失败，已返回抓取结果",
                "sql": "",
                "time_matched": True,
                "link_urls": link_urls,
                "link_lookup": link_meta,
                "web_decision": web_decision,
                "trace": _append_trace(
                    state,
                    "general_answer",
                    started,
                    "链接分析回答失败，展示抓取结果",
                    status="failed",
                ),
            }
        return {
            "report": f"这个问题暂时没能回答出来。{guidance}",
            "general_answer": False,
            "sql": "",
            "knowledge_refs": knowledge_refs,
            "web_decision": web_decision,
            "trace": _append_trace(state, "general_answer", started, "回答失败", status="failed"),
        }

    # 末尾引导语在模型正文之后拼接，流式时补发，保证与最终 report 一致
    if guidance:
        stream_bus.content(guidance)

    decision_source = str(web_decision.get("source") or "")
    if link_urls:
        trace_summary = (
            f"链接内容分析（{len(link_urls)} 个链接，成功抓取 "
            f"{int(link_meta.get('success_count') or 0)} 个）"
        )
    elif need_web:
        if web_meta.get("ok"):
            trace_summary = (
                f"通用回答（AI 判断需联网 · 检索「{search_query[:20]}」"
                f"{int(web_meta.get('count') or 0)} 条）"
            )
        elif "关闭" in str(web_meta.get("error") or ""):
            trace_summary = "通用回答（AI 判断需联网 · 联网检索已关闭）"
        else:
            trace_summary = "通用回答（AI 判断需联网 · 检索未成功）"
    elif decision_source == "llm":
        trace_summary = "通用回答（AI 判断无需联网）"
    else:
        trace_summary = "通用回答（规则判断无需联网）"
    if hit_domain and not link_urls:
        trace_summary += "（域内问题，未附引导）"
    if knowledge_refs:
        trace_summary += f" · 引用知识库 {len(knowledge_refs)} 条"

    return {
        **_answer_model_patch(),
        **_reasoning_patch(),
        "thinking_resolved": resolved,
        "thinking_reason": think_reason,
        "report": f"{answer}{guidance}",
        "general_answer": True,
        "intent_reason": "已完成链接内容分析" if link_urls else "已作为通用问题回答",
        "follow_up": prompt,
        "suggestions": follow_up_data.get("suggestions", []),
        "sql": "",
        "time_matched": True,
        "knowledge_refs": knowledge_refs,
        "web_decision": web_decision,
        **({"web_lookup": web_meta} if web_meta else {}),
        **(
            {"link_urls": link_urls, "link_lookup": link_meta}
            if link_urls
            else {}
        ),
        "trace": _append_trace(
            state,
            "general_answer",
            started,
            trace_summary,
        ),
    }


# ---------------------------------------------------------------- data_status
def data_status_node(state: AgentState) -> dict:
    """数据覆盖情况：主库与导入数据源的起止日、行数、缺口，直接查库作答。"""
    started = time.perf_counter()
    payload = data_status.build()
    date_end = payload.get("date_end")
    earliest = payload.get("date_start")
    return {
        "report": payload["report"],
        # 本轮不经过模型，如实标注作答方式，避免前端把主模型写成作答者
        "answer_model": {"model": "库内数据直答", "name": ""},
        "columns": payload["columns"],
        "rows": payload["rows"],
        "intent": "in_scope",
        "intent_reason": "数据覆盖情况，已按库内实际日期作答",
        "sql": "",
        "sql_valid": True,
        "time_matched": True,
        "date_start": earliest.isoformat() if earliest else "",
        "date_end": date_end.isoformat() if date_end else "",
        "follow_up": "",
        "suggestions": [
            {"label": "最近 7 天各渠道消耗", "question": "最近 7 天各渠道的消耗和线索成本"},
            {"label": "上周最差三个计划", "question": "上周投产比最差的三个计划是哪些"},
            {"label": "生成昨日投放日报", "question": "生成昨日投放日报"},
        ],
        "trace": _append_trace(
            state,
            "data_status",
            started,
            f"数据覆盖直答，最新 {date_end.isoformat() if date_end else '无数据'}",
        ),
    }


# ---------------------------------------------------------------- config_answer
def config_answer_node(state: AgentState) -> dict:
    """项目配置/接入类问题：按代码现状给文件地址与步骤；模型不可用时走确定性指引。"""
    started = time.perf_counter()
    question = (
        state.get("normalized_question")
        or state.get("original_question")
        or state.get("question")
        or ""
    ).strip()
    # 事实块由代码生成（路径/接口/字段/当前档位），模型只负责组织语言，不能改地址
    facts = project_guide.config_facts()
    # 对话模型 API 配置：路径、字段与保存顺序都能按当前界面确定，直接走规则直答，
    # 省掉一次组织语言的模型调用，也避免模型把本地地址或按钮位置写偏。
    answer = ""
    source = "rule"
    if project_guide.is_model_api_guide_question(question):
        answer = project_guide.model_api_guide()
    else:
        source = "llm"
        if llm_client.available and not (
            state.get("invalid_question") or state.get("clarify_question")
        ):
            try:
                answer = llm_client.chat(
                    system=render_prompt("config_answer", current_date=_current_date_label()),
                    user=f"{facts}\n\n【用户问题】\n{question[:300]}",
                    temperature=0.2,
                    max_tokens=800,
                ).strip()
            except Exception:
                answer = ""
    if not answer:
        answer = project_guide.fallback_guide(question)
        source = "template"

    return {
        **_answer_model_patch(),
        "report": answer,
        "general_answer": True,
        "intent": "out_of_scope",
        "reply_title": "项目配置指引",
        "intent_reason": "项目配置/接入类问题，按代码现状作答",
        # 配置指引不需要投放域追问，避免回答后又被引导去看消耗
        "follow_up": "",
        "suggestions": [],
        "sql": "",
        "time_matched": True,
        "trace": _append_trace(
            state,
            "config_answer",
            started,
            "配置指引"
            + {
                "llm": "（模型）",
                "rule": "（规则直答）",
                "template": "（确定性兜底）",
            }.get(source, ""),
            source=source,
        ),
    }


# ---------------------------------------------------------------- retrieve_meta
def retrieve_meta_node(state: AgentState) -> dict:
    started = time.perf_counter()
    if _eval_mode() == "bare":
        return {
            "meta_context": [],
            "trace": _append_trace(state, "retrieve_meta", started, "skipped(bare)"),
        }
    try:
        result = meta_store.search_meta(state.get("question", ""))
        if isinstance(result, tuple):
            context, source = result
        else:  # 兼容旧返回结构
            context, source = result, "keyword"
    except Exception as exc:  # 元信息检索失败不应阻断主流程
        context = [doc.to_context() for doc in meta_store.load_docs()]
        source = f"yaml_fallback:{exc}"
    return {
        "meta_context": context,
        "trace": _append_trace(state, "retrieve_meta", started, f"{len(context)} docs", source=source),
    }


# ---------------------------------------------------------------- gen_sql
# 指标列与 FROM 骨架在四张模板间共享：模板只声明维度列与分组，避免 77 行重复
# 指标列与 FROM 骨架在四张模板间共享：模板只声明维度列与分组，避免 77 行重复
_METRIC_COLS = """       ROUND(SUM(s.cost), 2) AS cost,
       SUM(s.impression) AS impression,
       SUM(s.click) AS click,
       SUM(s.leads) AS leads,
       SUM(s.conversion) AS conversion,
       ROUND(SUM(s.revenue), 2) AS revenue,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.leads), 0), 2) AS cpl,
       ROUND(SUM(s.click) / NULLIF(SUM(s.impression), 0), 4) AS ctr,
       ROUND(SUM(s.conversion) / NULLIF(SUM(s.click), 0), 4) AS cvr,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.impression), 0) * 1000, 2) AS cpm,
       ROUND(SUM(s.revenue) / NULLIF(SUM(s.cost), 0), 2) AS roi"""

_FROM_PLAN = "FROM ad_stat s\nJOIN ad_plan p ON p.plan_id = s.plan_id\nWHERE {date_filter}"

_PLAN_SQL = (
    "SELECT p.plan_id, p.plan_name, p.channel,\n" + _METRIC_COLS + "\n"
    + _FROM_PLAN + "\nGROUP BY p.plan_id, p.plan_name, p.channel\nORDER BY cost DESC"
)

_CHANNEL_SQL = (
    "SELECT p.channel,\n" + _METRIC_COLS + "\n"
    + _FROM_PLAN + "\nGROUP BY p.channel\nORDER BY cost DESC"
)

_CREATIVE_SQL = (
    "SELECT c.creative_id, c.title AS creative_title, p.plan_name, p.channel,\n" + _METRIC_COLS + "\n"
    "FROM ad_stat s\nJOIN ad_creative c ON c.creative_id = s.creative_id\n"
    "JOIN ad_plan p ON p.plan_id = s.plan_id\nWHERE {date_filter}\n"
    "GROUP BY c.creative_id, c.title, p.plan_name, p.channel\nORDER BY cost DESC"
)

_TOTAL_SQL = (
    "SELECT " + _METRIC_COLS.strip() + "\n" + _FROM_PLAN
)

CHANNELS = (("抖音", "douyin"), ("快手", "kuaishou"), ("小红书", "xiaohongshu"))
CHANNEL_LABELS = {code: name for name, code in CHANNELS}


def _display_object(value: Any) -> str:
    """渠道代码转中文，避免面向用户的报告出现 douyin 这类内部值。"""
    text = str(value)
    return CHANNEL_LABELS.get(text, text)

_RANKING_METRICS = (
    ("线索成本", "cpl"),
    ("cpl", "cpl"),
    ("点击率", "ctr"),
    ("ctr", "ctr"),
    ("转化率", "cvr"),
    ("cvr", "cvr"),
    ("投产比", "roi"),
    ("roi", "roi"),
    ("千次曝光成本", "cpm"),
    ("cpm", "cpm"),
    ("消耗", "cost"),
    ("花费", "cost"),
    ("线索", "leads"),
    ("点击", "click"),
    ("曝光", "impression"),
    ("成交金额", "revenue"),
    ("成交额", "revenue"),
    ("revenue", "revenue"),
    ("收入", "revenue"),
    ("转化数", "conversion"),
    ("转化量", "conversion"),
    ("conversion", "conversion"),
)


def _apply_ranking(sql: str, question: str) -> str:
    """最高/最低/排名类问题收紧为 ORDER BY + LIMIT，避免返回全量表。

    “最差/最好”额外返回 5 个候选，方便报告层说明“最低/最高是谁”，
    同时避免一次只返回 1 行导致无法复核。
    """
    if "ORDER BY" not in sql.upper():
        return sql
    if not any(
        word in question
        for word in ("最高", "最低", "最多", "最少", "最差", "最好", "排名")
    ):
        return sql

    column = _ranking_metric(question) or "cost"
    if any(word in question for word in ("最低", "最少")):
        direction = "ASC"
    elif any(word in question for word in ("最高", "最多")):
        direction = "DESC"
    elif "最差" in question:
        # ROI/点击率/转化率越低越差；成本类越高越差
        direction = "DESC" if column in {"cpl", "cpm", "cost"} else "ASC"
    elif "最好" in question:
        direction = "ASC" if column in {"cpl", "cpm", "cost"} else "DESC"
    else:
        direction = "DESC"
    if "排名" in question:
        limit = _ranking_limit(question, 10) or 10
    elif any(word in question for word in ("最差", "最好")):
        limit = _ranking_limit(question, 5) or 5
    else:
        limit = _ranking_limit(question, 1) or 1
    ranked = re.sub(
        r"ORDER BY\s+cost\s+DESC",
        f"ORDER BY {column} {direction}",
        sql,
        count=1,
        flags=re.I,
    )
    return ranked.rstrip() + f"\nLIMIT {limit}\n"


def _force_superlative_candidates(sql: str, question: str) -> str:
    """把模型生成的“最差/最好”查询收紧到 5 行候选，避免同一问题时多时少。

    只处理句末顶层 LIMIT，且不碰用户明确写了“前 N / top N”的问题。
    """
    text = (question or "").lower()
    if not any(word in text for word in ("最差", "最好")):
        return sql
    if not _ranking_metric(question):
        return sql
    limit = _ranking_limit(question, 5) or 5

    cleaned = sql.strip().rstrip(";").rstrip()
    if not cleaned:
        return sql
    if re.search(r"\bLIMIT\s+\d+\s*$", cleaned, flags=re.I):
        return re.sub(
            r"\bLIMIT\s+\d+\s*$", f"LIMIT {limit}", cleaned, count=1, flags=re.I
        )
    return f"{cleaned}\nLIMIT {limit}"


def _fallback_sql(
    question: str,
    original_question: str | None = None,
    date_range: list[str] | None = None,
) -> tuple[str, str]:
    """未配置 LLM 或调用失败时的确定性模板，保证主链路可演示。

    兜底原则：模板覆盖不了的问题形态（如多对象对比）宁可显式告知能力边界，
    也不输出形状错误的答案。时间解析只使用本轮原句；追问未带时间时由
    gen_sql 传入继承自上一轮的 date_range。
    """
    parse_text = original_question or question
    start, end = _range_from_hint(date_range) or _resolve_range(parse_text)
    date_filter = to_sql_filter(start, end)

    # 两个及以上渠道同时出现时，模板无法给出对比结论（只判本轮原句，
    # 避免上一轮渠道与追问渠道被误判成“对比”）
    present_channels = [name for name, _code in CHANNELS if name in parse_text]
    if len(present_channels) >= 2:
        return (
            "",
            "该问题需要对比多个对象（渠道/计划），当前模板兜底无法给出可靠结论，"
            "请换一种问法（如各渠道消耗排名）或稍后重试。",
        )

    # 模板只擅长「取数 + 排名 + 阈值筛选」，原因/趋势/占比类问题宁可说明边界，
    # 也不要用一张普通聚合表硬答
    for words, label in _BOUNDARY_PATTERNS:
        if any(word in parse_text for word in words):
            return (
                "",
                f"该问题属于{label}，当前模板兜底无法保证结论正确，"
                "请换一种问法（如各计划消耗排名）或稍后重试。",
            )

    channel_matches = [
        (question.rfind(channel_name), channel_code)
        for channel_name, channel_code in CHANNELS
        if channel_name in question
    ]
    if channel_matches:
        _, channel_code = max(channel_matches)
        date_filter += f" AND p.channel = '{channel_code}'"

    reason = f"按计划聚合（{start.isoformat()} ~ {end.isoformat()}）"
    threshold_clauses = _threshold_clauses(_extract_user_thresholds(parse_text))

    # 异常问句里的“有没有线索成本异常”会误含“没有线索”，不能走零线索筛选
    zero_leads_query = (
        _anomaly_requirements(parse_text) is None
        and any(keyword in question for keyword in ("零线索", "没有线索", "无线索"))
    )
    if zero_leads_query:
        sql = _with_having(
            _PLAN_SQL.format(date_filter=date_filter),
            ["SUM(s.leads) = 0", *threshold_clauses],
        )
        return _apply_ranking(sql, question), "筛选零线索计划，" + reason
    if any(keyword in question for keyword in ("总消耗", "总成本", "总计", "一共")):
        return _with_having(
            _TOTAL_SQL.format(date_filter=date_filter), threshold_clauses
        ), "汇总总计，" + reason
    if any(keyword in question for keyword in ("创意", "素材", "视频")):
        return _apply_ranking(
            _with_having(
                _CREATIVE_SQL.format(date_filter=date_filter), threshold_clauses
            ),
            question,
        ), "按创意聚合，" + reason
    if "渠道" in question:
        return _apply_ranking(
            _with_having(
                _CHANNEL_SQL.format(date_filter=date_filter), threshold_clauses
            ),
            question,
        ), "按渠道聚合，" + reason
    return _apply_ranking(
        _with_having(_PLAN_SQL.format(date_filter=date_filter), threshold_clauses),
        question,
    ), reason


def _metrics_compact() -> str:
    """指标口径压成单行式注入（替代整份 yaml dump，提示词省 ~800 字符）。

    保留公式/单位/告警阈值/中文名；别名与长定义对 SQL 生成无增量价值。
    """
    lines = []
    for key, meta in meta_store.load_metrics_config().items():
        parts = [f"公式 {meta.get('formula', key)}"]
        if meta.get("unit"):
            parts.append(f"单位 {meta['unit']}")
        threshold = meta.get("threshold")
        if threshold is not None:
            op = ">" if meta.get("threshold_op") == "gt" else "<"
            parts.append(f"告警阈值 {op}{threshold}")
        if meta.get("table_name"):
            parts.append(f"表 {meta['table_name']}")
        lines.append(f"{key}（{meta.get('display_name', key)}）：{'，'.join(parts)}")
    return "\n".join(lines)


def gen_sql_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = state.get("question", "")
    original = _current_question(state)
    validate_msg = state.get("validate_msg", "")
    start, end, time_matched = _resolve_range_detail(original)
    own_time_question = original if time_matched else ""
    # 理解节点可能把“那抖音呢”补成带“最近7天”的独立问句；
    # 原句没有时间表达时，从归一后的问句补一次时间槽位。
    if not time_matched and question and question != original:
        normalized_start, normalized_end, normalized_matched = _resolve_range_detail(question)
        if normalized_matched:
            start, end, time_matched = normalized_start, normalized_end, True
            own_time_question = question
    # 追问未带时间表达时，继承上一轮实际使用的时间范围（来自会话槽位），
    # 避免退回“最近 7 天”把“上周…→抖音里面呢”查成错误区间
    inherited = _range_from_hint(state.get("inherited_date_range"))
    if not time_matched and inherited:
        start, end = inherited
        time_matched = True
        own_time_question = ""
    # “数据情况”这类泛问，或问题点名了导入表里的某个品牌/客户/商品对象时，
    # 没有时间表达就用目标导入表的完整日期范围，避免默认最近 7 天漏掉历史数据。
    range_scope = f"{original}\n{question}" if question != original else original
    imported_span: tuple[date, date] | None = None
    try:
        matched_imported = meta_store.match_imported_table(range_scope)
    except Exception:  # noqa: BLE001 - 匹配失败退回核心表逻辑
        matched_imported = None
    if matched_imported is not None or meta_store._is_overview_question(original):
        imported_range = _latest_imported_range(range_scope)
        if imported_range:
            imported_span = imported_range
            if not time_matched:
                start, end = imported_range
                time_matched = True
    # 导入表的数据日期范围通常落后于核心表/今天：命中具体品牌、表名或泛维度问句时，
    # 固定相对时间（今天/昨天/前天/本月等）改按该表最新数据日解释，避免查到 0 行。
    # “最近 N 天”等滚动窗口仍交给 coverage.align 去夹紧并生成口径说明。
    anchor_note = ""
    if matched_imported is not None and imported_span and own_time_question:
        try:
            rolling = coverage.is_rolling_window(own_time_question, True)
        except Exception:  # noqa: BLE001 - 窗口判断失败按普通相对时间处理
            rolling = False
        if not rolling:
            try:
                anchored_start, anchored_end, anchored_ok = resolve_date_range_detail(
                    own_time_question, imported_span[1]
                )
            except Exception:  # noqa: BLE001
                anchored_ok = False
            if anchored_ok and (anchored_start, anchored_end) != (start, end):
                start, end = anchored_start, anchored_end
                table_name = str(matched_imported.get("table_name") or "导入表")
                anchor_note = (
                    f"当前问题命中的导入表 {table_name} 数据范围为 "
                    f"{imported_span[0].isoformat()} 至 {imported_span[1].isoformat()}，"
                    f"已将相对时间按该表最新数据日 {imported_span[1].isoformat()} 对齐。"
                )
    # 多时段对比问句（如「本周和上周消耗对比」）：解析出每个时段的独立起止日期，
    # 提示词逐段给出，并在 SQL 生成后把各日期谓词对齐到这些时段，避免只取单个时段或日期漂移。
    compare_periods: list[tuple[str, date, date]] = []
    try:
        compare_base = (
            imported_span[1]
            if matched_imported is not None and imported_span
            else _latest_stat_date()
        )
        raw_periods = resolve_compare_periods(original, compare_base)
        if not raw_periods and question and question != original:
            raw_periods = resolve_compare_periods(question, compare_base)
        if len(raw_periods) >= 2:
            resolved_periods: list[tuple[str, date, date]] = []
            for item in raw_periods:
                p_label = str(item.get("label") or "")
                p_start = item.get("start")
                p_end = item.get("end")
                if not isinstance(p_start, date) or not isinstance(p_end, date):
                    continue
                if matched_imported is not None and imported_span:
                    overlap_start = max(p_start, imported_span[0])
                    overlap_end = min(p_end, imported_span[1])
                    if overlap_start <= overlap_end:
                        p_start, p_end = overlap_start, overlap_end
                resolved_periods.append((p_label, p_start, p_end))
            if len(resolved_periods) >= 2:
                compare_periods = resolved_periods
                start = min(item[1] for item in compare_periods)
                end = max(item[2] for item in compare_periods)
                time_matched = True
                anchor_note = "对比时段：" + "；".join(
                    f"{label} {p_start.isoformat()} 至 {p_end.isoformat()}"
                    for label, p_start, p_end in compare_periods
                )
                if matched_imported is not None and imported_span:
                    compare_table = str(matched_imported.get("table_name") or "导入表")
                    anchor_note += (
                        f"；命中导入表 {compare_table} 数据范围为 {imported_span[0].isoformat()}"
                        f" 至 {imported_span[1].isoformat()}，超出部分按实际有数日期裁剪，完全范围外时段会返回空"
                    )
                anchor_note += "。"
    except Exception:  # noqa: BLE001 - 对比时段识别失败退回单时段逻辑
        compare_periods = []
    # 「品牌 + 最近7天」这类滚动窗口也要对齐到目标导入表的真实日期范围；
    # 核心表 / 未命中导入表的问句继续使用 ad_stat 对齐（span=None）。
    aligned_start, aligned_end, coverage_note = coverage.align(
        start,
        end,
        f"{original}\n{question}",
        time_matched=time_matched,
        span=imported_span if matched_imported is not None else None,
    )
    range_note = ""
    if coverage_note:
        start, end = aligned_start, aligned_end
        range_note = coverage_note
    elif anchor_note:
        range_note = anchor_note
    user_thresholds = _extract_user_thresholds(original)
    # 输入框显式引用的技能优先；未引用、已停用或已删除时回退关键词自动路由
    override = (state.get("skill_override") or "").strip()
    disabled_skills = set(get_settings().disabled_skills or [])
    skill = (
        next(
            (
                item
                for item in load_skills()
                if item.name == override and item.name not in disabled_skills
            ),
            None,
        )
        if override
        else None
    )
    if skill is None:
        skill = select_skill(original)
    skill_name = skill.name if skill else ""
    skill_guidance = (
        f"当前技能：{skill.title}\n{skill.guidance}"
        if skill
        else "无（按通用规则处理）"
    )
    # 用户显式引用的指标 / 数据表作为补充上下文，交给模型理解口径，不拼接 SQL
    references = state.get("user_references") or []
    refs_text = "；".join(
        f"{item.get('label', '')}={item.get('value', '')}"
        for item in references
        if isinstance(item, dict) and item.get("label") and item.get("type") != "knowledge"
    )
    context_hint = state.get("context_hint") or ""
    if refs_text:
        context_hint = f"{context_hint}\n用户显式引用：{refs_text}".strip()
    metric_boundary_note = _unsupported_metric_note(original, question)
    if metric_boundary_note:
        context_hint = f"{context_hint}\n[指标口径限制] {metric_boundary_note}".strip()
    reversed_range = find_reversed_date_range(original, _latest_stat_date())
    if reversed_range:
        first, second = reversed_range
        context_hint = (
            f"用户原始日期顺序写反了（{first.isoformat()} 在 {second.isoformat()} 之后），"
            f"已按时间先后归一为 {second.isoformat()} 至 {first.isoformat()}。"
            "请直接按[已解析时间范围]查询，不要判为域外，也不要再要求用户确认日期顺序。\n"
            f"{context_hint}"
        ).strip()

    # 用户给的数字可能是账号ID，也可能是客户ID（客户名下有多账号）。
    # 先查归属再生成 SQL，避免拿客户ID去过滤账号字段后误报“没有这个账号数据”。
    # 多轮追问时 ID 可能只在理解节点改写后的 question 里（如“那12/8的数据呢”）。
    entity = entity_resolver.resolve(original)
    if (entity is None or entity.kind == "unknown") and question != original:
        alternative = entity_resolver.resolve(question)
        if alternative and alternative.kind != "unknown":
            entity = alternative
    entity_note = entity.note if entity else ""
    entity_kind = entity.kind if entity else ""
    scope_text = f"{original}\n{question}" if question != original else original
    if entity_note:
        context_hint = f"{context_hint}\n[标识识别] {entity_note}".strip()
    unknown_account_like = bool(
        entity
        and entity.kind == "unknown"
        and any(word in scope_text for word in ("账号", "账户", "客户"))
    )
    if entity and (
        entity_resolver.is_identity_question(original)
        or entity_resolver.is_identity_question(question)
        or unknown_account_like
    ):
        return {
            "intent": "in_scope",
            "intent_reason": "只询问ID归属，不取数",
            "sql": "",
            "identity_only": True,
            "sql_valid": True,
            "validate_msg": "",
            "exec_error": False,
            "time_matched": time_matched,
            "date_start": start.isoformat(),
            "date_end": end.isoformat(),
            "user_thresholds": user_thresholds,
            "skill_name": skill_name,
            "entity_note": entity_note,
            "entity_kind": entity_kind,
            "entity_accounts": entity.accounts,
            "trace": _append_trace(
                state,
                "gen_sql",
                started,
                "只询问ID归属，跳过取数",
                source="entity",
                time_matched=time_matched,
                skill=skill_name or "none",
            ),
        }
    if entity and entity.is_customer:
        customer_sql = entity_resolver.build_customer_sql(
            entity, start.isoformat(), end.isoformat(), question=scope_text
        )
        if customer_sql:
            return {
                "intent": "in_scope",
                "intent_reason": "客户ID按名下账号拆分取数",
                "sql": customer_sql,
                "validate_msg": "",
                "exec_error": False,
                "time_matched": time_matched,
                "date_start": start.isoformat(),
                "date_end": end.isoformat(),
                "user_thresholds": user_thresholds,
                "skill_name": skill_name,
                "entity_note": entity_note,
                "entity_kind": entity_kind,
                "entity_accounts": entity.accounts,
                "trace": _append_trace(
                    state,
                    "gen_sql",
                    started,
                    f"识别为客户ID，按名下 {len(entity.accounts)} 个账号拆分取数",
                    source="entity",
                    time_matched=time_matched,
                    skill=skill_name or "none",
                ),
            }

    if llm_client.available:
        metrics_yaml = _metrics_compact()
        # 别名无关注入：导入表没有 s 别名，直接给裸 stat_date 条件示例
        date_range = (
            f"{start.isoformat()} 至 {end.isoformat()}"
            f"（stat_date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'）"
        )
        if compare_periods:
            period_lines = "\n".join(
                f"- {label}：{p_start.isoformat()} 至 {p_end.isoformat()}"
                f"（stat_date BETWEEN '{p_start.isoformat()}' AND '{p_end.isoformat()}'）"
                for label, p_start, p_end in compare_periods
            )
            date_range = (
                "本次问题包含多时段对比，必须严格按以下各时段分别取数（按问句顺序，不得合并成一个区间，"
                "也不得自行推算或改写日期）：\n"
                f"{period_lines}\n"
                "请用 UNION ALL 或条件聚合分别输出每个时段，并在结果中保留时段标签。"
            )
        if range_note:
            date_range += (
                f"\n口径说明：{range_note.rstrip('。')}。"
                "必须原样使用上面的起止日期，不要按今天日期自行推算相对时间。"
            )
        try:
            sql_prompt = render_prompt(
                "gen_sql",
                meta_context="\n".join(state.get("meta_context", [])),
                metrics_yaml=metrics_yaml,
                date_range=date_range,
                validate_msg=validate_msg or "无",
                question=question,
                skill_guidance=skill_guidance,
                context_summary=state.get("context_summary") or "无",
                context_hint=context_hint or "无",
            )
            try:
                targets_note = targets.prompt_block(ref_date=end)
            except Exception:  # noqa: BLE001 - 目标说明仅增强提示词，失败不影响问数
                targets_note = ""
            if targets_note:
                sql_prompt = f"{sql_prompt}\n\n{targets_note}"
            try:
                from app.core import metric_alerts as _metric_alerts

                alerts_note = _metric_alerts.prompt_block()
            except Exception:  # noqa: BLE001 - 巡检规则说明仅增强提示词
                alerts_note = ""
            if alerts_note:
                sql_prompt = f"{sql_prompt}\n\n{alerts_note}"
            raw = llm_client.chat(
                "你是 NL2SQL 助手，只能输出 JSON。",
                sql_prompt,
                json_mode=True,
                temperature=0,
                max_tokens=3000,
                # 恢复 history 注入（build_history 已按字符预算裁剪）：动作轮/通用轮
                # 的槽位为空，改写句与 context_hint 带不全上下文——追踪码 ebcf8e96
                # 的“发一下前天的”因模型看不到上一轮“日报任务”被判域外
                history=state.get("history"),
            )
            payload = extract_json_any(raw)
            intent = str(payload.get("intent", "")).strip()
            intent_reason = str(payload.get("intent_reason", "")).strip()
            sql = str(payload.get("sql", "")).strip()
            if intent in {"out_of_scope", "unsafe"}:
                # 日期写反时模型偶尔会把它当成“范围无效”的域外问题；
                # 只要模板能确定性生成取数 SQL，就按时间先后归一后继续查询。
                if intent == "out_of_scope" and reversed_range:
                    fallback_sql, fallback_reason = _fallback_sql(
                        question, original, [start.isoformat(), end.isoformat()]
                    )
                    if fallback_sql:
                        return {
                            "intent": "in_scope",
                            "intent_reason": intent_reason or "日期顺序已按时间先后归一",
                            "sql": fallback_sql,
                            "validate_msg": "",
                            "exec_error": False,
                            "time_matched": time_matched,
                            "date_start": start.isoformat(),
                            "date_end": end.isoformat(),
                            "user_thresholds": user_thresholds,
                            "skill_name": skill_name,
                            "trace": _append_trace(
                                state,
                                "gen_sql",
                                started,
                                "日期倒序，按模板兜底取数",
                                source="template",
                                note=fallback_reason,
                                time_matched=time_matched,
                                skill=skill_name or "none",
                            ),
                        }
                # 意图分类与 SQL 生成合并后，域外/危险问题在这里直接给出结论
                return {
                    "intent": intent,
                    "intent_reason": intent_reason,
                    "sql": "",
                    "sql_valid": False,
                    "time_matched": time_matched,
                    "skill_name": skill_name,
                    "trace": _append_trace(
                        state,
                        "gen_sql",
                        started,
                        f"intent={intent}",
                        source="llm",
                        tokens=_usage(),
                    ),
                }
            if sql:
                sql = _enforce_stat_date(
                    sql,
                    start,
                    end,
                    [(item[1], item[2]) for item in compare_periods] if compare_periods else None,
                )
                sql = _force_superlative_candidates(sql, question)
                return {
                    "intent": "in_scope",
                    "intent_reason": intent_reason,
                    "sql": sql,
                    "validate_msg": "",
                    "exec_error": False,
                    "time_matched": time_matched,
                    "date_start": start.isoformat(),
                    "date_end": end.isoformat(),
                    "range_note": range_note,
                    "metric_boundary_note": metric_boundary_note,
                    "user_thresholds": user_thresholds,
                    "entity_note": entity_note,
                    "entity_kind": entity_kind,
                    "trace": _append_trace(
                        state,
                        "gen_sql",
                        started,
                        str(payload.get("reason", ""))[:80],
                        source="llm",
                        tokens=_usage(),
                        time_matched=time_matched,
                        skill=skill_name or "none",
                    ),
                    "skill_name": skill_name,
                }
        except Exception as exc:
            fallback_reason = f"LLM 生成失败，模板降级：{exc}{_llm_meta_note()}"
    else:
        fallback_reason = "未配置 LLM，使用模板"

    if state.get("intent_uncertain"):
        # 范围本应由模型判定，模型不可用/没给出 SQL 时不能拿模板硬答
        return {
            "sql": "",
            "boundary_message": (
                "没能判断出这个问题和投放数据的关系。可以把时间、渠道和指标说得更具体一些，"
                "比如「昨天抖音的消耗和线索成本」。"
            ),
            "time_matched": time_matched,
            "date_start": start.isoformat(),
            "date_end": end.isoformat(),
            "skill_name": skill_name,
            "trace": _append_trace(
                state,
                "gen_sql",
                started,
                "范围待确认，不出模板 SQL",
                source="template",
                note=fallback_reason,
            ),
        }

    sql, reason = _fallback_sql(question, original, [start.isoformat(), end.isoformat()])
    if not sql:
        return {
            "sql": "",
            "boundary_message": reason,
            "time_matched": time_matched,
            "date_start": start.isoformat(),
            "date_end": end.isoformat(),
            "skill_name": skill_name,
            "trace": _append_trace(
                state,
                "gen_sql",
                started,
                "能力边界：" + reason,
                source="template",
                note=fallback_reason,
                skill=skill_name or "none",
            ),
        }
    return {
        "sql": sql,
        "validate_msg": "",
        "exec_error": False,
        "time_matched": time_matched,
        "date_start": start.isoformat(),
        "date_end": end.isoformat(),
        "range_note": range_note,
        "metric_boundary_note": metric_boundary_note,
        "user_thresholds": user_thresholds,
        "skill_name": skill_name,
        "entity_note": entity_note,
        "entity_kind": entity_kind,
        "trace": _append_trace(
            state,
            "gen_sql",
            started,
            reason,
            source="template",
            note=fallback_reason,
            time_matched=time_matched,
            skill=skill_name or "none",
        ),
    }


# ---------------------------------------------------------------- validate_sql
def validate_sql_node(state: AgentState) -> dict:
    started = time.perf_counter()
    sql = state.get("sql", "")
    mode = _eval_mode()

    if state.get("boundary_message"):
        return {
            "sql_valid": False,
            "validate_msg": state["boundary_message"],
            "trace": _append_trace(state, "validate_sql", started, "boundary"),
        }

    if mode in {"bare", "meta"}:
        # 对比实验中的“无校验”配置：仅靠只读账号与执行层行数限制
        return {
            "sql_valid": True,
            "validate_msg": "ok(skip guard)",
            "trace": _append_trace(state, "validate_sql", started, "skipped", mode=mode),
        }

    result = validate_sql(
        sql,
        max_rows=get_settings().sql_max_rows,
        known_columns=_known_columns(),
    )
    if result.ok:
        return {
            "sql": result.sql,
            "sql_valid": True,
            "sql_tables": result.tables,
            "validate_msg": "ok",
            "trace": _append_trace(
                state, "validate_sql", started, "pass", tables=result.tables, warnings=result.warnings
            ),
        }

    retry_count = int(state.get("retry_count", 0)) + 1
    return {
        "sql_valid": False,
        "validate_msg": result.message,
        "retry_count": retry_count,
        "trace": _append_trace(
            state,
            "validate_sql",
            started,
            "fail",
            status="failed",
            message=result.message,
            retry_count=retry_count,
        ),
    }


# ---------------------------------------------------------------- execute_sql
def execute_sql_node(state: AgentState) -> dict:
    started = time.perf_counter()
    try:
        max_rows = get_settings().sql_max_rows
        columns, rows = db.execute_select(state.get("sql", ""), max_rows)
        normalized_columns = [_canonical_column(column) for column in columns]
        normalized_rows = [
            {_canonical_column(key): value for key, value in row.items()} for row in rows
        ]
        # db 层多取一行标记精确截断；测试桩返回普通 list 时按行数兜底
        truncated = bool(
            getattr(rows, "truncated", len(rows) >= max_rows)
        )
        return {
            "columns": normalized_columns,
            "rows": normalized_rows,
            "truncated": truncated,
            "exec_error": False,
            "trace": _append_trace(
                state, "execute_sql", started, f"{len(rows)} rows", truncated=truncated
            ),
        }
    except Exception as exc:
        retry_count = int(state.get("retry_count", 0)) + 1
        message = str(exc)[:300]
        return {
            "rows": [],
            "columns": [],
            "exec_error": True,
            "validate_msg": f"SQL 执行失败：{message}",
            "retry_count": retry_count,
            "trace": _append_trace(
                state,
                "execute_sql",
                started,
                "error",
                status="failed",
                message=message,
                retry_count=retry_count,
            ),
        }


# ---------------------------------------------------------------- attachment
def attachment_answer_node(state: AgentState) -> dict:
    started = time.perf_counter()
    context = state.get("attachment_context", "")
    question = state.get("question", "")

    if llm_client.available:
        try:
            answer = _llm_reply(
                _answer_system("你是短视频投放数据分析师，只基于附件内容回答。"),
                render_prompt("attachment_answer", context=context, question=question),
                temperature=0.2,
                max_tokens=1200,
                history=state.get("history"),
            )
            if answer.strip():
                return {
                    **_answer_model_patch(),
                    "report": answer.strip(),
                    # 文件问答不执行 SQL，标记为通过避免前端误报“校验未通过”
                    "sql_valid": True,
                    "trace": _append_trace(
                        state, "answer_attachment", started, "llm", source="llm", tokens=_usage()
                    ),
                }
            stream_bus.reset()
            note = "LLM 返回空内容，展示解析原文"
        except Exception as exc:
            stream_bus.reset()
            note = f"LLM 附件问答失败，展示解析原文：{exc}"
    else:
        note = "未配置 LLM，展示解析原文"

    return {
        "report": f"## 附件解析结果\n\n{context}\n\n> {note}",
        "sql_valid": True,
        "trace": _append_trace(
            state, "answer_attachment", started, "template", source="template", note=note
        ),
    }


# ---------------------------------------------------------------- mcp_answer
def mcp_answer_node(state: AgentState) -> dict:
    """域外问题 × 已配置 MCP 外部工具：让模型选工具、生成参数并调用。

    与 attachment_answer_node 同构：绕过 SQL 链直接产 report；
    任一环节失败都降级到 general_answer_node / reject_node，不影响主链路。
    """
    started = time.perf_counter()
    # 乱码/待澄清输入不套工具，按原拒答文案处理
    if state.get("invalid_question") or state.get("clarify_question"):
        return reject_node(state)

    question = (state.get("original_question") or state.get("question") or "").strip()
    # 没有对象的泛问（「有哪些」）不交给工具路由硬猜（追踪码 67f82892）
    if _vague_question(question) and not state.get("history"):
        handoff = dict(
            state,
            trace=_append_trace(
                state, "mcp_answer", started, "问题缺少对象，未调用外部工具，转通用回答"
            ),
        )
        return general_answer_node(handoff)
    catalog = mcp_hub.collect_tool_catalog()
    if not catalog or not llm_client.available:
        # 没有可用工具或模型：退回通用域外回答（内部自带拒答降级）；留下路由痕迹
        handoff = dict(
            state,
            trace=_append_trace(state, "mcp_answer", started, "无可用工具/模型，转通用回答"),
        )
        return general_answer_node(handoff)

    tools_text = json.dumps(catalog, ensure_ascii=False)
    server = tool = ""
    payload: dict = {}
    try:
        raw = llm_client.chat(
            system="你是外部工具路由助手，只输出 JSON。",
            user=render_prompt(
                "mcp_tool",
                tools=tools_text,
                today=date.today().isoformat(),
                question=question[:500],
            ),
            json_mode=True,
            temperature=0,
            max_tokens=600,
        )
        payload = extract_json_any(raw)
        server = str(payload.get("server") or "").strip()
        tool = str(payload.get("tool") or "").strip()
        args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
        matched = bool(payload.get("match")) and any(
            item["server"] == server and item["name"] == tool for item in catalog
        )
    except Exception:
        matched = False
        args = {}
    if not matched:
        # 没有合适工具：按普通域外问题回答
        reason = str(payload.get("reason", ""))[:80]
        handoff = dict(
            state,
            trace=_append_trace(
                state, "mcp_answer", started, f"无匹配工具，转通用回答：{reason}"
            ),
        )
        return general_answer_node(handoff)

    tool_name = f"{server} / {tool}"
    stream_bus.tool(
        tool_name,
        call_id=tool_name,
        args=json.dumps(args, ensure_ascii=False)[:200] if args else "",
        status="running",
    )
    try:
        result = mcp_hub.call_tool(server, tool, args)
    except Exception as exc:
        message = str(exc)[:300]
        stream_bus.tool(tool_name, call_id=tool_name, status="failed", summary=message)
        return {
            "report": (
                f"外部工具 **{server} / {tool}** 调用失败：{message}\n\n"
                "可以稍后重试，或在「设置 → 数据源」检查该 MCP 服务的配置与连接。"
            ),
            "mcp_server": server,
            "mcp_tool": tool,
            "sql": "",
            "sql_valid": True,
            "intent_reason": f"工具 {tool} 调用失败",
            "trace": _append_trace(
                state, "mcp_answer", started, f"{server}/{tool} 调用失败",
                status="failed", server=server, tool=tool,
            ),
        }
    stream_bus.tool(
        tool_name,
        call_id=tool_name,
        status="success",
        summary=f"返回 {len(str(result))} 字符",
    )

    answer = ""
    try:
        answer = _llm_reply(
            _answer_system("你是外部工具数据分析师，只基于工具返回内容回答。"),
            render_prompt(
                "mcp_answer", server=server, tool=tool, question=question[:500], result=result
            ),
            temperature=0.2,
            max_tokens=1200,
            history=state.get("history"),
        ).strip()
    except Exception:
        answer = ""
    if not answer:
        stream_bus.reset()
    report = answer or f"## 工具返回\n\n{result}\n\n> 未能生成总结，以上为工具原始返回。"

    return {
        **_answer_model_patch(),
        "report": report,
        "mcp_server": server,
        "mcp_tool": tool,
        "sql": "",
        "sql_valid": True,
        "time_matched": True,
        "intent_reason": f"通过外部工具 {server} / {tool} 回答",
        "trace": _append_trace(
            state, "mcp_answer", started, f"{server}/{tool}", source="mcp",
            server=server, tool=tool, chars=len(result),
        ),
    }


# ---------------------------------------------------------------- check_result
_ANOMALY_WORDS = ("异常", "超标", "偏高", "过低", "低于", "高于")
_ANOMALY_METRIC_WORDS = {
    "线索成本": "cpl",
    "cpl": "cpl",
    "点击率": "ctr",
    "ctr": "ctr",
    "转化率": "cvr",
    "cvr": "cvr",
    "投产比": "roi",
    "roi": "roi",
    "cpm": "cpm",
    "消耗": "cost",
    "线索": "leads",
}
_ANOMALY_OBJECT_COLUMNS = {
    "plan_id",
    "plan_name",
    "channel",
    "creative_id",
    "creative_title",
}


# “高于/低于/超过 + 数字”是过滤条件，不是异常诊断意图
_THRESHOLD_COMPARE = re.compile(r"(高于|低于|超过|大于|小于|不少于|不超过)\s*[¥￥]?\s*\d")


def _anomaly_requirements(question: str) -> set[str] | None:
    text = question.lower()
    if _THRESHOLD_COMPARE.search(text):
        return None
    if not any(word in text for word in _ANOMALY_WORDS):
        return None
    metrics = {
        metric for word, metric in _ANOMALY_METRIC_WORDS.items() if word in text
    }
    return metrics or {"cpl", "ctr", "cvr", "roi"}


def _period_changes(state: AgentState) -> list[dict[str, Any]]:
    """同一 SQL 回查上一个等长周期，给出主要指标的环比变化。"""
    rows = state.get("rows", [])
    sql = state.get("sql", "")
    if not rows or not sql:
        return []

    columns = {_canonical_column(column) for column in state.get("columns", [])}
    key = next(
        (name for name in ("plan_id", "channel", "creative_id") if name in columns),
        "",
    )
    if not key:
        return []

    # 用本轮实际生效的区间回查上一周期；继承来的时间同样参与环比
    start, end = _range_from_hint(_state_date_range(state)) or _resolve_range(
        _current_question(state)
    )
    if start.isoformat() not in sql or end.isoformat() not in sql:
        return []

    days = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    prev_sql = sql.replace(start.isoformat(), prev_start.isoformat()).replace(
        end.isoformat(), prev_end.isoformat()
    )
    try:
        _, prev_rows = db.execute_select(prev_sql, max_rows=len(rows) + 10)
    except Exception:
        return []
    if not prev_rows:
        return []

    previous = {
        str(row.get(key)): row for row in prev_rows if row.get(key) is not None
    }
    metrics = {
        "cost": "消耗",
        "leads": "线索",
        "cpl": "线索成本",
        "ctr": "点击率",
        "cvr": "转化率",
        "roi": "投产比",
        "cpm": "千次曝光成本",
    }
    changes: list[dict[str, Any]] = []
    for row in rows:
        object_key = str(row.get(key))
        old = previous.get(object_key)
        if not old:
            continue
        for metric, label in metrics.items():
            if metric not in columns:
                continue
            try:
                current = float(row[metric])
                before = float(old[metric])
            except (KeyError, TypeError, ValueError):
                continue
            if before == 0:
                continue
            change = (current - before) / abs(before)
            if abs(change) < 0.3:
                continue
            changes.append(
                {
                    "metric": metric,
                    "metric_name": label,
                    "object": row.get("plan_name")
                    or row.get("channel")
                    or row.get("creative_title")
                    or object_key,
                    "current": current,
                    "previous": before,
                    "change": round(change, 4),
                    "period": f"{prev_start.isoformat()} ~ {prev_end.isoformat()}",
                }
            )
            if len(changes) >= 8:
                return changes
    return changes


def _required_dimension_groups(question: str) -> list[set[str]]:
    text = question.lower()
    groups: list[set[str]] = []
    channels = [name for name in ("抖音", "快手", "小红书") if name in text]
    # 出现“渠道”维度或多个渠道时要求 channel 列；只说“抖音的”时
    # 单渠道已经写在 WHERE 里，不必再强制返回 channel 列。
    if (
        "渠道" in text
        or any(word in text for word in ("各渠道", "渠道对比", "分渠道", "哪个渠道"))
        or len(channels) >= 2
    ):
        groups.append({"channel"})
    if any(word in text for word in ("创意", "素材", "视频")):
        groups.append({"creative_id", "creative_title"})
    if any(
        word in text
        for word in ("各计划", "计划排名", "哪个计划", "计划消耗", "计划线索")
    ):
        groups.append({"plan_id", "plan_name"})
    return groups


def _anomaly_probe(
    question: str,
    thresholds: dict[str, dict[str, Any]] | None = None,
    date_range: list[str] | None = None,
) -> tuple[list[str], list[dict], list[dict], bool] | None:
    """完整链路兜底：用确定性模板重查一次，避免模型漏指标列导致异常漏报。"""
    try:
        max_rows = get_settings().sql_max_rows
        sql, _ = _fallback_sql(question, date_range=date_range)
        columns, rows = db.execute_select(sql, max_rows=max_rows)
    except Exception:
        return None
    if not rows:
        return None
    anomalies = detect_anomalies(rows, thresholds=thresholds or {})
    anomalies.extend(check_metric_consistency(rows))
    truncated = bool(getattr(rows, "truncated", len(rows) >= max_rows))
    return columns, rows, anomalies, truncated


def _row_object(row: dict[str, Any]) -> str:
    for key in ("plan_name", "creative_title", "title", "plan_id", "channel"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return "整体"


def check_result_node(state: AgentState) -> dict:
    started = time.perf_counter()
    rows = state.get("rows", [])
    columns = {_canonical_column(column) for column in state.get("columns", [])}
    question = _current_question(state)

    missing_dimensions = [
        group
        for group in _required_dimension_groups(question)
        if not (columns & group)
    ]
    if rows and missing_dimensions:
        need = "/".join(sorted(next(iter(group)) for group in missing_dimensions))
        message = (
            f"结果缺少维度列（{need}）：问题按该维度筛选/分组时必须返回对应列，"
            "请重新生成 SQL"
        )
        return {
            "anomalies": [],
            "period_changes": [],
            "result_ok": False,
            "validate_msg": message,
            "retry_count": int(state.get("retry_count", 0)) + 1,
            "trace": _append_trace(
                state, "check_result", started, "缺少维度列，触发重试", status="failed"
            ),
        }

    thresholds = state.get("user_thresholds") or {}
    baselines = _compute_baselines(state, columns)
    anomalies = detect_anomalies(rows, thresholds=thresholds, baselines=baselines)
    anomalies.extend(check_metric_consistency(rows))
    requirements = _anomaly_requirements(question)
    probe_note = ""
    replace_result = False
    replace_columns: list[str] = []
    replace_truncated = False

    if requirements and effective_max_retry() > 0:
        missing = requirements - columns
        hit_metric = any(item.get("metric") in requirements for item in anomalies)
        if missing or not hit_metric:
            probe = _anomaly_probe(question, thresholds, _state_date_range(state))
            if probe:
                probe_columns, probe_rows, probe_anomalies, probe_truncated = probe
                if not rows:
                    # 用户结果为空时，补查结果可以直接作为结果主体
                    rows = probe_rows
                    columns = {_canonical_column(column) for column in probe_columns}
                    anomalies = list(probe_anomalies)
                    replace_result = True
                    replace_columns = probe_columns
                    replace_truncated = probe_truncated
                    probe_note = (
                        f"确定性补查：{len(probe_rows)} rows, "
                        f"{len(probe_anomalies)} anomalies"
                    )
                else:
                    # 已有结果只增补异常，绝不替换用户的 rows/columns
                    user_objects = {_row_object(row) for row in rows}
                    existing = {
                        (item.get("metric"), item.get("object")) for item in anomalies
                    }
                    added = 0
                    for item in probe_anomalies:
                        if item.get("object") not in user_objects:
                            continue
                        key = (item.get("metric"), item.get("object"))
                        if key in existing:
                            continue
                        anomalies.append(item)
                        existing.add(key)
                        added += 1
                    probe_note = f"确定性补查：补充异常 {added} 条（未替换用户结果）"

    if rows and requirements and not anomalies:
        missing = sorted(requirements - columns)
        has_object = bool(columns & _ANOMALY_OBJECT_COLUMNS)
        if missing or not has_object:
            need = ",".join(missing or sorted(requirements))
            message = (
                f"异常查询需要同时返回指标列（{need}）和对象列"
                "（plan_id/plan_name/channel），请重新生成 SQL"
            )
            return {
                "anomalies": [],
                "period_changes": [],
                "result_ok": False,
                "validate_msg": message,
                "retry_count": int(state.get("retry_count", 0)) + 1,
                "trace": _append_trace(
                    state, "check_result", started, "需要补充指标列，触发重试", status="failed"
                ),
            }

    period_changes = _period_changes(state)
    freshness_result = freshness.check(
        state.get("date_end"), tables=state.get("sql_tables")
    )
    freshness_note = freshness_result.get("message", "")
    data_latest = str(freshness_result.get("latest") or "")
    summary = (
        f"{len(rows)} rows, {len(anomalies)} anomalies, "
        f"{len(period_changes)} period changes"
    )
    if probe_note:
        summary = f"{probe_note}；{summary}"
    baseline_note = ""
    if baselines.get("by_object"):
        baseline_note = (
            f"基线窗口 {baselines.get('window')}，"
            f"覆盖 {len(baselines['by_object'])} 个对象"
        )
    if baseline_note:
        summary = f"{summary}；{baseline_note}"
    result = {
        "anomalies": anomalies,
        "period_changes": period_changes,
        "baselines": baselines,
        "result_ok": True,
        "data_warning": freshness_note,
        "data_latest": data_latest,
        "trace": _append_trace(state, "check_result", started, summary),
    }
    if replace_result:
        result["rows"] = rows
        result["columns"] = replace_columns
        result["truncated"] = replace_truncated
    return result


# ---------------------------------------------------------------- gen_report
def _metric_evidence(item: dict) -> str:
    """把异常项的数据整理成可核对的依据，用于「建议（依据：…）」。"""
    metric = str(item.get("metric") or "")
    name = str(item.get("metric_name") or metric)
    value = _fmt_metric_value(metric, item.get("value"))
    threshold = _fmt_metric_value(metric, item.get("threshold"))
    bits: list[str] = []
    if item.get("kind") == "consistency":
        return f"依据：{name} 当前值 {value or '—'} 与公式计算不一致"
    if value:
        bits.append(f"{name} {value}")
    if threshold:
        bits.append(f"阈值 {threshold}")
    ratio = item.get("ratio")
    if isinstance(ratio, (int, float)) and ratio:
        bits.append(f"{ratio:.1f} 倍")
    if item.get("kind") == "baseline":
        stats = item.get("baseline") or {}
        median = stats.get("median")
        if isinstance(median, (int, float)):
            bits.append(f"自身中位 {median:g}")
    return f"依据：{'，'.join(bits)}" if bits else ""


def _verify_note(item: dict) -> str:
    """给建议补上可验证的收尾：验证窗口 + 观察指标 + 止损条件。

    完全由本轮异常（指标、阈值、样本要求）推导，模型不参与，保证每条建议
    都能"照着做、做完知道该不该停"。
    """
    metric = str(item.get("metric") or "")
    name = str(item.get("metric_name") or metric)
    op = str(item.get("threshold_op") or "gt")
    if item.get("kind") == "consistency":
        return "复核口径后重跑同一问句，确认指标与公式一致。"
    target = _fmt_metric_value(metric, item.get("threshold"))
    if not target:
        return ""
    label, floor = sample_requirement(metric) or ("", 0)
    sample = f"（累计{label}≥{floor:,.0f}）" if label and floor else ""
    window = "跑满 3 天"
    if op == "lt":
        return (
            f"验证：{window}{sample}后看{name}是否回到 {target} 以上；"
            f"仍低于 {target} 就停投该对象或换一组素材重测。"
        )
    threshold = item.get("threshold")
    alert = _fmt_metric_value(metric, float(threshold) * 1.5) if threshold else ""
    stop = f"连续 2 天仍高于 {alert} " if alert else "连续 2 天仍未改善"
    return (
        f"验证：{window}{sample}后看{name}是否回到 {target} 以内；"
        f"{stop}就暂停该对象或把预算降到一半。"
    )


def _with_evidence(action: str, item: dict) -> str:
    """建议后面补上依据与验证/止损；没有可用数据就不加括号，避免空依据。"""
    evidence = _metric_evidence(item)
    verify = _verify_note(item)
    text = f"{action}（{evidence}）" if evidence else action
    if verify:
        text = f"{text}。{verify}"
    return text if text.endswith("。") else f"{text}。"


def _row_evidence(action: str, rows: list[dict]) -> str:
    """无异常时用查询结果里的对象数值做依据，比「未发现越界」更有信息量。"""
    for row in rows[:50]:
        name = next(
            (
                str(value)
                for value in row.values()
                if isinstance(value, str) and value and value in action
            ),
            "",
        )
        if not name:
            continue
        bits: list[str] = []
        cost = row.get("cost")
        if isinstance(cost, (int, float)):
            bits.append(f"消耗 {cost:,.0f} 元")
        leads = row.get("leads")
        if isinstance(leads, (int, float)):
            bits.append(f"线索 {leads:.0f} 条")
        if bits:
            return f"依据：{'，'.join(bits)}"
    return ""


def _hinted_metrics(action: str) -> tuple[str, ...]:
    """动作里点到的指标（按关键词映射），用于挑同口径的依据。"""
    text = action or ""
    picked: list[str] = []
    for words, metrics in _EVIDENCE_HINTS:
        if any(word in text for word in words):
            for key in metrics:
                if key not in picked:
                    picked.append(key)
    return tuple(picked)


def _verify_for_key(key: str) -> str:
    """按指标口径生成验证与止损话术（阈值来自 metrics.yaml）。"""
    meta = (meta_store.load_metrics_config().get(key) or {})
    threshold = meta.get("threshold")
    name = str(meta.get("display_name", key))
    target = _fmt_metric_value(key, threshold)
    if threshold is None or not target:
        return ""
    label, floor = sample_requirement(key) or ("", 0)
    sample = f"（累计{label}≥{floor:,.0f}）" if label and floor else ""
    op = str(meta.get("threshold_op") or "gt")
    if op == "lt":
        return (
            f"验证：跑满 3 天{sample}后看{name}是否回到 {target} 以上；"
            f"仍低于 {target} 就停投该对象或换一组素材重测。"
        )
    alert = _fmt_metric_value(key, float(threshold) * 1.5)
    stop = f"连续 2 天仍高于 {alert} " if alert else "连续 2 天仍未改善"
    return f"验证：跑满 3 天{sample}后看{name}是否回到 {target} 以内；{stop}就暂停该对象或把预算降到一半。"


def _row_metric_evidence(action: str, rows: list[dict], keys: tuple[str, ...]) -> str:
    """无异常时，用同一行结果里该对象的具体指标值做依据（比合计更有针对性）。"""
    metrics = meta_store.load_metrics_config()
    for row in rows[:60]:
        name = next(
            (
                str(value)
                for value in row.values()
                if isinstance(value, str) and value and value in action
            ),
            "",
        )
        if not name:
            continue
        for key in keys:
            value = row.get(key)
            formatted = _fmt_metric_value(key, value)
            if not formatted:
                continue
            meta = metrics.get(key) or {}
            label = str(meta.get("display_name", key))
            target = _fmt_metric_value(key, meta.get("threshold"))
            suffix = f"，阈值 {target}" if target else ""
            return f"依据：{name} {label} {formatted}{suffix}"
    return ""


def _attach_evidence(action: str, anomalies: list[dict], rows: list[dict] | None = None) -> str:
    """去掉模型自带的依据，用本轮真实数据重新拼，再补验证与止损条件。

    原则：动作点到哪个指标，就只挂那个指标的异常依据；没有该环节异常时
    宁可用同一对象的具体数值，也不拿别的指标顶替（避免"说CVR、挂CPM"）。
    """
    clean = _EVIDENCE_PATTERN.sub("", action or "").strip().rstrip("。.,，")
    keys = _hinted_metrics(clean)
    item = _pick_evidence_item(clean, anomalies, strict=bool(keys))
    if item:
        evidence = _metric_evidence(item)
        verify = _verify_note(item)
        text = f"{clean}（{evidence}）" if evidence else clean
        if verify:
            text = f"{text}。{verify}"
        return text.rstrip("。") + "。"

    rows = rows or []
    for key in keys:
        row_evidence = _row_metric_evidence(clean, rows, (key,))
        if row_evidence:
            verify = _verify_for_key(key) or _threshold_verify(clean)
            return f"{clean}（{row_evidence}）。{verify}"

    row_evidence = _row_evidence(clean, rows)
    if row_evidence:
        return f"{clean}（{row_evidence}）。{_threshold_verify(clean)}"
    if keys:
        return (
            f"{clean}（依据：本轮数据未在该环节检出越界）。{_threshold_verify(clean)}"
        )
    return f"{clean}（依据：本轮规则检测未发现越界指标）。{_threshold_verify(clean)}"


def _threshold_verify(action: str) -> str:
    """按动作涉及的指标取口径阈值，生成验证与止损；无匹配指标时给通用复盘。"""
    for key in _hinted_metrics(action):
        verify = _verify_for_key(key)
        if verify:
            return verify
    return "验证：3 天后复盘同一指标；若没有改善就先暂停这个动作，避免继续放量。"


# 动作关键词 → 异常指标：模型给动作、代码按本轮数据拼依据，避免模型自算数字出错
_EVIDENCE_HINTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("线索成本", "cpl", "CPL"), ("cpl",)),
    (("点击率", "ctr", "CTR", "素材", "封面", "前 3 秒", "前3秒"), ("ctr",)),
    (("投产", "roi", "ROI"), ("roi",)),
    (("转化率", "cvr", "CVR", "落地页", "表单", "转化"), ("cvr", "leads")),
    (("千次", "cpm", "CPM", "展现"), ("cpm",)),
    # 预算/放量类动作看的是成本效率，按「消耗 → CPM → CPL → ROI」找依据
    (("消耗", "预算", "花费", "放量", "收缩", "减半", "关停"), ("cost", "cpm", "cpl", "roi")),
)

_EVIDENCE_PATTERN = re.compile(r"[（(]\s*依据[:：].*?[)）]")

# 动作关键词 → 漏斗阶段：先定位环节，再挑该环节的异常做依据
_STAGE_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("素材", "封面", "前 3 秒", "前3秒", "标题", "钩子", "点击率", "ctr", "CTR", "曝光", "展现"),
        "曝光→点击",
    ),
    (
        ("落地页", "表单", "转化率", "cvr", "CVR", "线索成本", "cpl", "CPL", "私信", "客服", "咨询"),
        "点击→转化",
    ),
    (("预算", "出价", "投产", "roi", "ROI", "成交", "放量", "收缩", "关停", "暂停"), "转化→成交"),
)


def _stage_of_action(action: str) -> str:
    text = action or ""
    for words, stage in _STAGE_HINTS:
        if any(word in text for word in words):
            return stage
    return ""


def _pick_evidence_item(
    action: str, anomalies: list[dict], *, strict: bool = False
) -> dict | None:
    """为一条建议挑依据来源：点名对象 > 动作映射指标 > 漏斗阶段 > 首条异常。

    strict=True（动作已点明指标/环节）时不回落到无关指标，宁可返回 None。
    """
    text = action or ""
    for item in anomalies:
        obj = str(item.get("object") or "")
        if obj and obj in text:
            return item
    hinted = _hinted_metrics(text)
    if hinted:
        # 按动作关键词的优先级挑：先命中的指标组优先
        for key in hinted:
            for item in anomalies:
                if str(item.get("metric") or "") == key:
                    return item
        if strict:
            return None
    stage = _stage_of_action(text)
    if stage:
        for item in anomalies:
            if str(item.get("stage") or "") == stage:
                return item
    if strict:
        return None
    return anomalies[0] if anomalies else None


def _row_evidence(action: str, rows: list[dict]) -> str:
    """无异常时用查询结果里的对象数值做依据，比「未发现越界」更有信息量。"""
    for row in rows[:50]:
        name = next(
            (
                str(value)
                for value in row.values()
                if isinstance(value, str) and value and value in action
            ),
            "",
        )
        if not name:
            continue
        bits: list[str] = []
        cost = row.get("cost")
        if isinstance(cost, (int, float)):
            bits.append(f"消耗 {cost:,.0f} 元")
        leads = row.get("leads")
        if isinstance(leads, (int, float)):
            bits.append(f"线索 {leads:.0f} 条")
        if bits:
            return f"依据：{'，'.join(bits)}"
    return ""


def _suggestions(anomalies: list[dict]) -> list[str]:
    suggestions: list[str] = []
    for item in anomalies:
        metric = item.get("metric")
        obj = _display_object(item.get("object"))
        if item.get("kind") == "consistency":
            suggestions.append(
                _with_evidence(f"复核 {obj} 的 {item.get('metric_name')} 计算口径", item)
            )
        elif item.get("kind") == "baseline":
            window = str((item.get("baseline") or {}).get("window") or "近30天")
            suggestions.append(
                _with_evidence(
                    f"核对 {obj} 的 {item.get('metric_name')} 在 {window} 以来的变更后再调整",
                    item,
                )
            )
        elif metric == "cpl":
            suggestions.append(_with_evidence(f"优先排查 {obj} 的定向与素材", item))
        elif metric == "ctr":
            suggestions.append(_with_evidence(f"更换 {obj} 的素材封面或前 3 秒", item))
        elif metric == "roi":
            suggestions.append(_with_evidence(f"对 {obj} 收缩预算", item))
        elif metric == "cvr":
            suggestions.append(_with_evidence(f"检查 {obj} 的落地页与转化链路", item))
        elif metric == "leads":
            suggestions.append(_with_evidence(f"检查 {obj} 的落地页与表单", item))
        elif metric == "cpm":
            suggestions.append(_with_evidence(f"关注 {obj} 的流量成本", item))
        if len(suggestions) >= 3:
            break
    if not suggestions:
        suggestions.append(
            "各项指标在阈值范围内，保持当前投放节奏并持续观察"
            "（依据：本轮规则检测未发现越界指标）。"
        )
    return suggestions


def _template_conclusion(
    rows: list[dict], anomalies: list[dict], truncated: bool = False
) -> str:
    # 截断时只能表述“所列 N 项合计”，不能冒充本次查询全量合计
    scope = f"所列 {len(rows)} 项" if truncated else "本次查询"
    total_cost = sum(float(row["cost"]) for row in rows if row.get("cost") is not None)
    has_leads = any(row.get("leads") is not None for row in rows)
    total_leads = (
        sum(float(row["leads"]) for row in rows if row.get("leads") is not None)
        if has_leads
        else None
    )
    if anomalies:
        if total_cost and total_leads is not None:
            return (
                f"{scope}合计消耗 {total_cost:.2f} 元，获取 {total_leads:.0f} 条线索，"
                f"发现 {len(anomalies)} 项指标异常。"
            )
        if total_cost:
            return f"{scope}合计消耗 {total_cost:.2f} 元，发现 {len(anomalies)} 项指标异常。"
        return f"共发现 {len(anomalies)} 项指标异常，需要优先处理。"
    if total_cost:
        if total_leads is None:
            return f"{scope}合计消耗 {total_cost:.2f} 元。"
        if total_leads:
            cpl = total_cost / total_leads
            return (
                f"{scope}合计消耗 {total_cost:.2f} 元，获取 {total_leads:.0f} 条线索，"
                f"整体线索成本 {cpl:.2f} 元。"
            )
        return f"{scope}合计消耗 {total_cost:.2f} 元，未获取线索。"
    return f"本次查询返回 {len(rows)} 行结果。"


_RAW_COUNT_COLUMNS = {"impression", "click", "conversion"}


def _column_label(key: str) -> str:
    """列的中文标签：指标口径优先，其次 column_meta，最后原样。"""
    metric = meta_store.load_metrics_config().get(key)
    if metric:
        return str(metric.get("display_name", key))
    label = meta_store.load_column_meta_config().get(key, {}).get("label")
    return str(label or key)


def _fmt_metric_value(key: str, value: Any) -> str | None:
    """按列类型格式化指标值；无法解析时返回 None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if key in {"ctr", "cvr", "cpl", "cpm", "roi"}:
        return format_metric_value(key, number)
    if key in {"cost", "revenue"}:
        return _money(number)
    if key == "leads":
        return f"{number:.0f} 条"
    if key in _RAW_COUNT_COLUMNS:
        return f"{number / 10000:.1f} 万" if abs(number) >= 10000 else f"{number:.0f}"
    return f"{number:g}"


def _asked_metrics(question: str) -> list[str]:
    """按问句中出现的指标词（具体词优先）给出指标列，供模板回答选列。"""
    text = (question or "").lower()
    metrics: list[str] = []
    for word, metric in _RANKING_METRICS:
        if word in text and metric not in metrics:
            metrics.append(metric)
    return metrics


def _object_column(question: str, columns: list[str]) -> str:
    """对象列：按问句维度优先；默认计划名优先于渠道，避免计划级答案报渠道名。"""
    text = (question or "").lower()
    preferred: list[str] = []
    if any(word in text for word in ("账号", "账户")):
        preferred.extend(("account_name", "account_id"))
    if any(word in text for word in ("创意", "素材", "视频")):
        preferred.extend(("creative_title", "title"))
    if "渠道" in text:
        preferred.append("channel")
    for key in (
        *preferred,
        "account_name",
        "account_id",
        "plan_name",
        "creative_title",
        "channel",
        "stat_date",
    ):
        if key in columns:
            return key
    return ""


def _compare_detail(rows: list[dict], metric_keys: list[str], question: str) -> str:
    """两对象对比问句补充差值；其余场景返回空。"""
    if len(rows) != 2 or not metric_keys:
        return ""
    if not any(word in question for word in ("谁", "对比", "比较", "还是", "相差", "差多少")):
        return ""
    key = metric_keys[0]
    try:
        diff = abs(float(rows[0].get(key)) - float(rows[1].get(key)))
    except (TypeError, ValueError):
        return ""
    formatted = _fmt_metric_value(key, diff)
    return f"两者{_column_label(key)}相差 {formatted}" if formatted else ""


def _money(value: Any) -> str:
    number = float(value)
    if abs(number) >= 10000:
        return f"{number / 10000:.1f} 万元"
    return f"{number:.0f} 元"


def _metric_answer(
    rows: list[dict],
    columns: list[str],
    truncated: bool = False,
    question: str = "",
) -> str:
    """按对象直接回答（最多 3 项）：优先展示问句提到的指标，避免答非所问。"""
    columns = [_canonical_column(column) for column in columns]
    object_key = _object_column(question, columns)
    if not rows or not object_key:
        return ""

    metric_keys = [key for key in _asked_metrics(question) if key in columns]
    for key in ("cost", "leads"):  # 基础上下文指标
        if key in columns and key not in metric_keys:
            metric_keys.append(key)
    metric_keys = metric_keys[:3]

    parts: list[str] = []
    for row in rows[:3]:
        metrics: list[str] = []
        for key in metric_keys:
            formatted = _fmt_metric_value(key, row.get(key))
            if formatted is not None:
                metrics.append(f"{_column_label(key)} {formatted}")
        if metrics:
            parts.append(f"{_display_object(row.get(object_key))}：{'、'.join(metrics)}")
    if not parts:
        return ""

    suffix = f"；另有 {len(rows) - 3} 项" if len(rows) > 3 else ""
    scope = "所列" if truncated else "共"
    detail = _compare_detail(rows, metric_keys, question)
    tail = f" {detail}" if detail else ""
    return f"{scope} {len(rows)} 项，{'；'.join(parts)}{suffix}。{tail}"


def _time_note(state: AgentState) -> str:
    # 区间被对齐过时先讲清楚用了哪几天，避免用户把 N 天数据当 N+ 天看
    range_note = str(state.get("range_note") or "").strip()
    if range_note:
        return f"> {range_note}\n\n"
    if state.get("time_matched", True):
        return ""
    return "> 未识别到明确时间范围，默认按最近 7 天统计。\n\n"


def _period_line(changes: list[dict], question: str = "") -> str:
    """优先展示用户所问指标的环比；未命中再取变化最大的一条。"""
    if not changes:
        return ""
    asked = set(_asked_metrics(question))
    pool = [item for item in changes if item.get("metric") in asked] or changes
    top = max(pool, key=lambda item: abs(float(item.get("change", 0) or 0)))
    change = float(top.get("change", 0) or 0)
    direction = "上升" if change >= 0 else "下降"
    return (
        f"{top.get('metric_name', '')}（{_display_object(top.get('object', ''))}）"
        f"较上期{direction} {abs(change) * 100:.1f}%"
    )


_EVIDENCE_TAIL = re.compile(r"[（(]\s*(依据[:：][^)）]*)[)）][。.]?\s*$")
_EVIDENCE_ANY = _EVIDENCE_TAIL
_VERIFY_TAIL = re.compile(r"。\s*(验证[:：].+)$")


def _split_suggestion_tails(item: str) -> tuple[str, str, str]:
    """把一条建议拆成 (动作, 验证说明, 依据)，供相同尾巴的去重合并。

    顺序先验证后依据：模型可能把「验证：…」放在最末（证据嵌在验证段里），
    也可能证据在末尾而验证在其前，两种排布都要拆得出来。
    """
    text = str(item).strip()
    verify_text = ""
    match = _VERIFY_TAIL.search(text)
    if match:
        verify_text = match.group(1).strip()
        text = text[: match.start()].rstrip("。.,， ")
    evidence = ""
    match = _EVIDENCE_TAIL.search(text)
    if match:
        evidence = match.group(1)
        text = text[: match.start()].rstrip("。.,， ")
    elif verify_text:
        # 证据 paren 嵌在验证段末尾：从验证里剥出来
        nested = _EVIDENCE_TAIL.search(verify_text)
        if nested:
            evidence = nested.group(1)
            verify_text = verify_text[: nested.start()].rstrip("。.,， ")
    verify = re.sub(r"^验证[:：]\s*", "", verify_text.strip().rstrip("。"))
    return text, verify, evidence


def _suggestion_section(suggestions: list[str]) -> str:
    """建议列表的 Markdown：各条的「依据 / 验证」完全相同时只在末尾各附一次。

    模型被要求给每条建议附验证窗口与止损条件，同一轮多条建议适用的窗口
    往往相同——逐条重复同一段「验证：…」与重复依据一样是模板感来源。
    """
    items = [str(item).strip() for item in suggestions if str(item).strip()][:2]
    if not items:
        return ""
    parts = [_split_suggestion_tails(item) for item in items]
    shared_verify = ""
    if len(parts) > 1 and all(verify for _body, verify, _ev in parts):
        shared_verify = parts[0][1] if len({verify for _b, verify, _e in parts}) == 1 else ""
    shared_evidence = ""
    if len(parts) > 1 and all(evidence for _b, _v, evidence in parts):
        shared_evidence = parts[0][2] if len({ev for _b, _v, ev in parts}) == 1 else ""
    lines = []
    for body, verify, evidence in parts:
        text = body.rstrip("。.,， ")
        if verify and not shared_verify:
            text += f"。验证：{verify}"
        if evidence and not shared_evidence:
            text += f"（{evidence}）"
        lines.append(f"- {text}。")
    section = "\n".join(lines)
    if shared_verify:
        section += f"\n\n验证：{shared_verify}"
    if shared_evidence:
        label = (
            shared_evidence[3:]
            if shared_evidence.startswith("依据：")
            else shared_evidence
        )
        section += f"\n\n依据：{label}"
    return section


def _compose_report(
    answer: str,
    suggestions: list[str],
    period_changes: list[dict] | None = None,
    question: str = "",
    *,
    include_period: bool = True,
    suggestion_title: str = "建议",
) -> str:
    """面向用户的精简报告：正文直出，建议按需附加；明细交给界面表格。

    include_period=False 用于模型路径（环比已要求织入正文）；模板兜底路径
    保持 True，用固定行补上环比信息。
    """
    parts = [answer.strip()]
    if include_period:
        period_line = _period_line(period_changes or [], question)
        if period_line:
            parts.append(f"**环比**\n{period_line}")
    section = _suggestion_section(suggestions)
    if section:
        parts.append(f"**{suggestion_title}**\n{section}")
    return "\n\n".join(parts)


def _report_tail(suggestions: list[str], title: str = "建议") -> str:
    """模型路径流式补发：只补建议（环比已由模型织入正文），供流式阶段对齐最终 report。"""
    section = _suggestion_section(suggestions)
    return f"\n\n**{title}**\n{section}" if section else ""


def _fallback_report(state: AgentState) -> str:
    rows = state.get("rows", [])
    columns = state.get("columns", [])
    anomalies = state.get("anomalies", [])
    truncated = bool(state.get("truncated", False))

    if not rows:
        start = str(state.get("date_start") or "")
        end = str(state.get("date_end") or "")
        period = (
            f"{start} ~ {end}"
            if start and end and start != end
            else (start or end or "当前统计窗口")
        )
        return _time_note(state) + _threshold_note(state) + (
            f"在 {period} 未查询到符合条件的数据；这不等于数据缺失。\n\n"
            "**口径提醒**\n"
            "- 如果是 ROI / 成本类阈值筛选，长周期按累计值计算，短期低于阈值的计划"
            "可能被长周期摊平；可以改用最近 7 天或按日复核。\n"
            "- 如果问题包含计划状态、渠道或素材条件，再确认对应筛选是否过窄。\n\n"
            "**建议**\n"
            "- 先缩短到最近 7 天，或按日查看趋势\n"
            "- 去掉部分筛选条件后再查一次，确认是口径差异还是确实为空"
        )

    answer = _metric_answer(
        rows, columns, truncated, _current_question(state)
    ) or _template_conclusion(rows, anomalies, truncated)
    return _time_note(state) + _threshold_note(state) + _compose_report(
        answer,
        _suggestions(anomalies),
        state.get("period_changes", []),
        _current_question(state),
    )


_DIRECT_LOOKUP_PATTERN = re.compile(
    r"最高|最低|最多|最少|最大|最小|多少|几[条个天号]|哪[个条天一]|排[名在]第|第一名|最后一名"
)


def _is_direct_lookup(state: AgentState) -> bool:
    """简单取数直答档：结果极少且无异常无环比时 1-3 句直答，不带建议栏。

    单行结果（聚合值 / Top-1）一律直答；2-3 行还需问句本身是单值查询
    （最高 / 多少 / 哪个…），多行列举与对比仍走完整分析。
    """
    if state.get("anomalies") or state.get("period_changes"):
        return False
    rows = state.get("rows") or []
    if not rows:
        return False
    if len(rows) == 1:
        return True
    return len(rows) <= 3 and bool(_DIRECT_LOOKUP_PATTERN.search(_current_question(state)))


# ---------------------------------------------------------------- 回答形态
# 按问句问法选择作答骨架：取数只要数值，对比讲差距，诊断讲环节，决策给取舍。
# 形态只决定「怎么讲」，不改变数据口径与事实约束（那些仍由 gen_report 的规则管）。
_SHAPE_LABELS = {
    "lookup": "单点取数",
    "rank": "排名盘点",
    "compare": "对象对比",
    "trend": "趋势变化",
    "diagnose": "异常诊断",
    "decide": "投放决策",
    "summary": "整体复盘",
    "explain": "概念与操作说明",
}

# 每种形态写给模型看的是“这轮要回答到什么程度”，不是逐句填空模板；
# 句式、段落和顺序留给模型按内容和上下文自行组织，避免每条回答长得一样。
_SHAPE_CONTRACTS = {
    "lookup": (
        "目标：用最少的话把对象、数值和必要口径说清。一句话或两句话都行，"
        "先给数还是先交代对象由你决定；不需要列表、小标题和建议。"
    ),
    "rank": (
        "目标：让用户一眼看到头部是谁、差距多大。开头可以直接给第一名的判断，"
        "也可以先亮头部差距；下文用短段落、几条要点或小表格列头部几项都行，"
        "选最省事的写法，其余对象交给界面表格，不硬加建议。"
    ),
    "compare": (
        "目标：讲清差距大小、差距在哪。先亮关键差距，再用自然的短段落或一张"
        "小对照表解释；对象少可以用表，对象多就只讲头部与尾部，不硬加建议。"
    ),
    "trend": (
        "目标：讲清走势方向、拐点和幅度。可以按「拐点→幅度→可能环节」推进，"
        "也可以用两三句顺着时间讲；不要逐个指标报流水账，有异常时才给动作。"
    ),
    "diagnose": (
        "目标：把现象、可能环节和还不确定的地方说清楚。分段、分点或先给判断再解释"
        "都可以，怎么顺怎么来；原因只写可能性与验证方式，不写确定因果；"
        "有明确可执行的动作再放进建议，没有就不硬凑。"
    ),
    "decide": (
        "目标：给出明确取舍和理由。第一句亮判断；理由用短段落或几条要点讲清对象、"
        "指标与力度即可；可执行动作写进建议，最多 2 条，不与理由重复同义内容。"
    ),
    "summary": (
        "目标：给出整体判断和关键变化。可以先总后分，也可以按渠道或对象顺着讲；"
        "只展开异常项与头部项，不逐行复述表格；没有异常就不凑风险点或削减动作。"
    ),
    "explain": (
        "目标：讲清是什么 / 怎么做。短段落或步骤列表按内容选，不必强行分步；"
        "给具体入口与参数，不掺投放数据结论，也不硬加建议。"
    ),
}

# 判定顺序＝优先级：决策、诊断这类问句即使只返回少量行，也不该压成一句取数
_SHAPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("explain", ("怎么配置", "如何配置", "怎么设置", "怎么用", "在哪里", "入口", "是什么",
                 "什么意思", "区别是", "支持吗", "能不能", "步骤")),
    ("decide", ("要不要", "该不该", "值不值", "加投", "加预算", "停投", "暂停", "关掉",
                "怎么调整", "怎么优化", "如何优化", "怎么分配", "给多少预算", "建议怎么")),
    ("diagnose", ("为什么", "原因", "归因", "异常", "诊断", "排查", "掉量", "下滑", "下降",
                  "飙升", "波动", "跑不动", "起不来", "变差")),
    ("compare", ("对比", "比较", "差异", "差别", "差距", "vs", "哪个更", "谁更好", "哪个高", "哪个低")),
    ("trend", ("趋势", "走势", "变化", "按天", "每天", "逐日", "环比", "同比", "这几天", "最近几天")),
    ("rank", ("排名", "排行", "榜单", "前几", "top", "最高", "最低", "最多", "最少", "第一名", "倒数")),
)


def _answer_shape(state: AgentState) -> str:
    """本轮建议采用的作答形态；模型可在 JSON 里改判，这里只给一个高置信起点。"""
    question = _current_question(state).lower()
    shape = ""
    for candidate, terms in _SHAPE_RULES:
        if any(term in question for term in terms):
            shape = candidate
            break
    # 结果极少时才允许压成一句直答，且不能覆盖对比 / 诊断 / 决策 / 说明这类需要展开的问法
    if _is_direct_lookup(state) and shape not in ("compare", "diagnose", "decide", "explain"):
        return "lookup"
    return shape or "summary"


def _shape_brief(shape: str, state: AgentState) -> str:
    """拼给模型的形态推荐：说明推荐理由，并明确允许它按自己的判断改判。"""
    signals = [f"结果 {len(state.get('rows') or [])} 行"]
    if state.get("anomalies"):
        signals.append(f"规则异常 {len(state.get('anomalies') or [])} 条")
    if state.get("period_changes"):
        signals.append("含环比")
    return (
        f"推荐形态：{_SHAPE_LABELS[shape]}（{'、'.join(signals)}）\n"
        f"{_SHAPE_CONTRACTS[shape]}\n"
        "这只是参考，不是填空模板：若按问句判断应采用别的形态，直接换；"
        "同一形态下也请根据本轮内容换一种组织方式（短段落 / 要点 / 表格），"
        "不要连续两轮都套「结论 + 短横线 + 建议」，并在 JSON 的 shape 字段写上实际采用的形态。"
    )


def _previous_answer_opening(state: AgentState) -> str:
    """上一轮回答的首句，供本轮换开头、换骨架，避免连续两轮同款。"""
    for message in reversed(state.get("history") or []):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        text = str(message.get("content") or "").strip()
        if text:
            return text.split("\n", 1)[0].strip()[:60]
    return ""


# 这些形态本来就以动作为落点；复盘 / 趋势要有异常才值得给动作
_SHAPE_ACTION_SHAPES = ("diagnose", "decide")


def _allows_suggestions(state: AgentState, shape: str) -> bool:
    if shape in _SHAPE_ACTION_SHAPES:
        return True
    if shape in ("trend", "summary"):
        return bool(state.get("anomalies"))
    return False


# 建议栏标题随形态换，避免每条回答都以同一句「**建议**」收尾
_SHAPE_TAIL_TITLES = {
    "decide": "下一步",
    "diagnose": "建议",
    "trend": "建议",
    "summary": "建议",
}


def _field_legend(columns: list[str]) -> str:
    """把本轮查询列翻成「中文名（单位）」，给报告提示词统一指标叫法与单位。"""
    metrics = meta_store.load_metrics_config()
    lines: list[str] = []
    seen: set[str] = set()
    for raw in columns:
        key = str(raw or "").strip()
        lower = key.lower()
        if not key or lower in seen:
            continue
        seen.add(lower)
        metric = metrics.get(lower)
        if isinstance(metric, dict) and metric:
            label = str(metric.get("display_name") or key)
            unit = str(metric.get("unit") or "").strip()
            lines.append(f"- {key} → {label}（单位：{unit or '无'}）")
            continue
        try:
            meta = meta_store.build_column_meta([key])
            item = meta[0] if meta else {}
        except Exception:
            item = {}
        label = str(item.get("label") or key)
        col_type = str(item.get("type") or "")
        unit = {"percent": "%", "currency": "元"}.get(col_type, "")
        lines.append(f"- {key} → {label}（单位：{unit or '无'}）")
    return "\n".join(lines) if lines else "无"


def _metric_term_map() -> dict[str, str]:
    """原始列名 → 中文口径名；用于兜底清洗正文里残留的英文列名。"""
    labels: dict[str, str] = {}
    try:
        for key, meta in meta_store.load_metrics_config().items():
            if isinstance(meta, dict) and meta.get("display_name"):
                labels[str(key).lower()] = str(meta["display_name"])
        for key, meta in meta_store.load_column_meta_config().items():
            lowered = str(key).lower()
            # 只收数值类口径（指标/金额/比率/数量）；名称、状态、日期等维度列不替换
            if (
                lowered not in labels
                and isinstance(meta, dict)
                and meta.get("label")
                and str(meta.get("type") or "") in {"percent", "currency", "number"}
            ):
                labels[lowered] = str(meta["label"])
    except Exception:
        return {}
    # 只处理纯小写英文字母的原始列名；CPL/CTR/ROI 等大写缩写由模型按规范书写，不动
    return {
        key: label
        for key, label in labels.items()
        if key.isascii() and key.isalpha() and key == key.lower()
    }


def _polish_answer_terms(answer: str) -> str:
    """模型偶发把原始列名（如 cost、leads）写进正文时，兜底换成中文指标名。"""
    text = str(answer or "")
    if not text:
        return text
    for raw_key, label in _metric_term_map().items():
        text = re.sub(
            rf"(?<![A-Za-z0-9_]){re.escape(raw_key)}(?![A-Za-z0-9_])", label, text
        )
    return text


_SUM_METRIC_KEYS = {
    "cost",
    "impression",
    "click",
    "conversion",
    "leads",
    "revenue",
    "order_amount",
    "play",
    "play_cnt",
    "play_count",
    "interaction",
    "interaction_cnt",
    "interaction_count",
    "fans",
    "fans_cnt",
    "follower_gain",
    "live_reservation",
}


def _sum_note(rows: list[dict]) -> str:
    """给报告层一份全量合计，避免它用局部行心算占比。"""
    if not rows:
        return ""
    totals: list[str] = []
    for key in _SUM_METRIC_KEYS:
        values: list[float] = []
        for row in rows:
            value = row.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values.append(float(value))
        if len(values) == len(rows) and values:
            totals.append(f"{key}={sum(values):,.2f}")
    return f"全量合计：{'、'.join(totals)}" if totals else ""


def _report_visible_limit(state: AgentState) -> int:
    """数据概况类问题要覆盖全部对象，避免只拿前 20 个账户冒充全量。"""
    q = _current_question(state)
    if any(
        token in q
        for token in (
            "数据情况",
            "整体情况",
            "数据概况",
            "概况",
            "数据怎么样",
            "情况怎么样",
            "数据源导入",
            "刚导入",
            "我导入",
            "导入的",
            "这份数据",
            "这批数据",
        )
    ):
        return 60
    return 30


def _data_scope_note(state: AgentState, visible_limit: int | None = None) -> str:
    """告知模型结果规模与截断情况，避免在局部数据上冒充全量结论。"""
    if visible_limit is None:
        visible_limit = _report_visible_limit(state)
    total = len(state.get("rows", []))
    parts = [f"共 {total} 行结果"]
    if total > visible_limit:
        parts.append(f"下面只展示前 {visible_limit} 行，结论必须注明仅基于所列行")
    if state.get("truncated"):
        parts.append("查询结果因行数上限被截断，合计只能表述为“所列 N 项”")
    sum_note = _sum_note(state.get("rows", []))
    if sum_note:
        parts.append(sum_note)
    return "；".join(parts) + "。"


def _answer_looks_complete(answer: str) -> bool:
    """拒绝把模型被截断的半句直接展示给用户。"""
    text = (answer or "").strip()
    if len(text) < 8:
        return False
    text = text.rstrip("”\"'）)】」*_` ").strip()
    return text.endswith(("。", "！", "？", "!", "?", "；", ";", "…"))


def _anomalies_compact(anomalies: list[dict], limit: int = 10) -> str:
    """异常列表压成紧凑文本（替代嵌套 JSON dump，提示词省 ~60%）。

    基线信息并成一句"偏离自身基线（中位 X，窗口）"，保留判定所需全部字段。
    """
    if not anomalies:
        return "无"
    items: list[str] = []
    for item in anomalies[:limit]:
        stage = str(item.get("stage") or "")
        parts = [
            f"{item.get('metric_name')} {item.get('object')} 当前 {item.get('value')}",
        ]
        if stage:
            parts.append(f"环节 {stage}")
        baseline = item.get("baseline") or {}
        if item.get("kind") == "baseline":
            parts.append(
                f"偏离自身基线（中位 {baseline.get('median')}，"
                f"P25~P75 {baseline.get('p25')}~{baseline.get('p75')}，"
                f"{baseline.get('window')}）"
            )
        else:
            parts.append(f"越过阈值 {item.get('threshold')}")
            if baseline:
                parts.append(f"自身中位 {baseline.get('median')}")
        if item.get("deviation") is not None:
            parts.append(f"偏离 {item.get('deviation')} 倍")
        items.append("，".join(str(part) for part in parts))
    return "；\n".join(items)


def _entity_note_block(state: AgentState) -> str:
    """把 ID 归属解释放在回答最前面，先告诉用户“这是什么”。"""
    note = str(state.get("entity_note") or "").strip()
    return f"**标识识别**\n{note}\n\n" if note else ""


def _entity_metric_text(key: str, value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if key in {"cost", "revenue", "order_amount"} or key.endswith("_cost"):
        return f"¥{number:,.2f}"
    if key in {
        "impression",
        "click",
        "play_count",
        "interaction_count",
        "follower_gain",
        "live_reservation",
        "comment_click",
    }:
        return f"{int(round(number)):,}"
    if key == "roi":
        return f"{number:.2f}"
    if key in {"ctr", "cpc", "cpm"}:
        return f"{number:,.2f}"
    return f"{number:g}"


def _identity_report(state: AgentState) -> str:
    """只问 ID 归属时的回答：说明是什么，并给下一步问法。"""
    note = _entity_note_block(state).strip()
    kind = str(state.get("entity_kind") or "")
    if not note:
        note = "**标识识别**\n没能识别这个ID的归属。"
    if kind == "customer" and state.get("entity_accounts"):
        tail = "你可以继续问「这个客户 12/8 各账号的数据」，我会直接按账号拆分展示。"
    elif kind == "account":
        tail = "你可以继续问「这个账号 12/8 的数据」，我会按这个账号取数。"
    else:
        tail = "可以确认一下它来自哪个后台或报表，我再帮你定位对应账号/客户。"
    return f"{note}\n\n{tail}"


def _customer_report(state: AgentState) -> str:
    """客户ID场景的确定性回答：先解释归属，再按账号列出核心指标。

    不走 LLM，避免它看到“问题里写账号3065291、结果里没有账号3065291”
    又生成“没有这个账号数据”的错误结论。
    """
    rows = state.get("rows", [])
    columns = {_canonical_column(column) for column in state.get("columns", [])}
    start = str(state.get("date_start") or "")
    end = str(state.get("date_end") or "")
    period = (
        f"{start} 至 {end}"
        if start and end and start != end
        else (start or end or "当前统计窗口")
    )
    parts: list[str] = []
    note = _entity_note_block(state).strip()
    if note:
        parts.append(note)

    if not rows:
        parts.append(
            f"**回答**\n在 {period} 未查询到该客户名下账号的数据；"
            "客户ID本身已识别成功，可能是该时间段没有投放记录。"
        )
        return "\n\n".join(parts)

    account_ids = {
        str(row.get("account_id") or "").strip()
        for row in rows
        if str(row.get("account_id") or "").strip()
    }
    account_count = len(account_ids) or len(rows)
    if account_count != len(rows):
        intro = (
            f"**回答**\n以下是该客户名下 {account_count} 个账号在 {period} 的 "
            f"{len(rows)} 条按日记录（按账号拆分）："
        )
    else:
        intro = (
            f"**回答**\n以下是该客户名下 {account_count} 个账号在 {period} 的数据"
            "（按账号拆分）："
        )
    lines = [intro]
    metric_keys = ["cost", "impression", "click"]
    revenue_key = "order_amount" if "order_amount" in columns else "revenue"
    if revenue_key in columns:
        metric_keys.append(revenue_key)
    metric_keys.append("roi")
    question = _current_question(state)
    for key, words in (
        ("play_count", ("播放量", "播放数")),
        ("interaction_count", ("互动量", "互动数")),
        ("follower_gain", ("涨粉数", "涨粉")),
        ("live_reservation", ("预约数", "直播预约")),
        ("play_cost", ("播放成本",)),
        ("fans_cost", ("涨粉成本",)),
        ("comment_click", ("评论点击数",)),
        ("comment_click_cost", ("评论点击成本",)),
        ("live_reservation_cost", ("预约成本",)),
    ):
        if key in columns and any(word in question for word in words):
            metric_keys.append(key)

    for row in rows[:30]:
        account_id = str(row.get("account_id") or "").strip()
        account_name = str(row.get("account_name") or "").strip()
        label = f"{account_id} {account_name}".strip() or "未命名账号"
        if "stat_date" in columns and row.get("stat_date") and start != end:
            label = f"{row.get('stat_date')} {label}"
        metrics = []
        for key in metric_keys:
            if key not in columns:
                continue
            formatted = _entity_metric_text(key, row.get(key))
            if formatted:
                metrics.append(f"{_column_label(key)} {formatted}")
        if metrics:
            lines.append(f"- {label}：{'、'.join(metrics)}")
    if len(rows) > 30:
        lines.append(f"- 另有 {len(rows) - 30} 个账号未在文字中展开，见下方明细表")

    totals = []
    for key in ("cost", "impression", "click", revenue_key):
        if key not in columns:
            continue
        values: list[float] = []
        for row in rows:
            try:
                values.append(float(row.get(key)))
            except (TypeError, ValueError):
                values = []
                break
        if values:
            formatted = _entity_metric_text(key, sum(values))
            if formatted:
                totals.append(f"{_column_label(key)} {formatted}")
    if totals:
        lines.append(f"合计：{'、'.join(totals)}。")

    parts.append("\n".join(lines))
    return "\n\n".join(parts)


def _user_preference_block(state: AgentState) -> str:
    """用户长期偏好（回答风格/默认关注指标）；不按问句相关性筛选，确保每轮生效。"""
    user_id = str(state.get("user_id") or "").strip()
    if not user_id:
        return "无"
    try:
        text = memory_store.preference_prompt(user_id)
    except Exception:
        text = ""
    return text or "无"


_RANKING_CONTRAST_RE = re.compile(
    r"(?:最高|最多|最大)[^，,。；;\n]{0,50}?"
    r"(\d[\d,]*(?:\.\d+)?)\s*(万|亿)?\s*(元|条|个|次|%)"
    r"[^，,。；;\n]{0,16}[，,]\s*(?:其次|第二|次高|排第二)[^，,。；;\n]{0,50}?"
    r"(\d[\d,]*(?:\.\d+)?)\s*(万|亿)?\s*(元|条|个|次|%)"
)


def _ranking_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().replace(",", "").replace("%", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _scaled_rank_value(num_text: str, scale: str | None) -> float:
    value = float(num_text.replace(",", ""))
    if scale == "万":
        return value * 10000
    if scale == "亿":
        return value * 100000000
    return value


def _ranking_contradiction(answer: str) -> str:
    """检测“最高 X 元，其次 Y 元”且 Y > X 的明显数值排序矛盾。"""
    text = answer or ""
    for match in _RANKING_CONTRAST_RE.finditer(text):
        first_unit = match.group(3)
        second_unit = match.group(6)
        if first_unit != second_unit:
            continue
        first = _scaled_rank_value(match.group(1), match.group(2))
        second = _scaled_rank_value(match.group(4), match.group(5))
        if second > first + max(1e-6, abs(first) * 1e-6):
            return f"“最高”项为 {match.group(1)}{match.group(2) or ''}{first_unit}，小于“其次”项的 {match.group(4)}{match.group(5) or ''}{second_unit}"
    return ""


def _ranking_reference(rows: list[dict], columns: list[str], question: str) -> str:
    """按当前查询结果预计算数值排名，供报告模型照实引用，避免把最高/其次说反。"""
    if len(rows) < 2 or not columns:
        return ""
    text = (question or "").lower()
    object_key = ""
    if any(word in text for word in ("品牌", "客户", "公司", "商品", "店铺", "门店", "商家")):
        for key in ("customer_name", "brand_name", "company_name", "product_name", "shop_name"):
            if key in columns:
                object_key = key
                break
    if not object_key:
        object_key = _object_column(question, columns)
    if not object_key:
        for key in (
            "customer_name",
            "account_name",
            "plan_name",
            "creative_title",
            "channel",
            "brand_name",
            "company_name",
            "product_name",
            "name",
        ):
            if key in columns:
                object_key = key
                break
    if not object_key:
        for key in columns:
            if key.endswith("_id") or key in {"id", "stat_date", "date", "month"}:
                continue
            values = [row.get(key) for row in rows[:10] if row.get(key) is not None]
            if values and all(isinstance(value, str) and _ranking_number(value) is None for value in values):
                object_key = key
                break
    if not object_key or object_key in {"stat_date", "date", "month", "week_label", "period"}:
        return ""

    metric_keys: list[str] = []
    candidates = [key for key in _asked_metrics(question) if key in columns]
    candidates += [
        "cost",
        "revenue",
        "conversion",
        "leads",
        "impression",
        "click",
        "roi",
        "ctr",
        "cvr",
        "cpl",
        "cpm",
    ]
    for key in candidates:
        if key in metric_keys or key == object_key or key not in columns:
            continue
        numeric_count = sum(1 for row in rows if _ranking_number(row.get(key)) is not None)
        if numeric_count >= 2:
            metric_keys.append(key)
    for key in columns:
        if key in metric_keys or key == object_key:
            continue
        if key.endswith("_id") or key in {"id", "plan_id", "creative_id", "account_id", "stat_date", "date"}:
            continue
        if len(metric_keys) >= 3:
            break
        numeric_count = sum(1 for row in rows if _ranking_number(row.get(key)) is not None)
        if numeric_count >= 2:
            metric_keys.append(key)
    metric_keys = metric_keys[:3]
    if not metric_keys:
        return ""

    lines: list[str] = []
    for key in metric_keys:
        pairs: list[tuple[str, float]] = []
        for row in rows:
            number = _ranking_number(row.get(key))
            object_value = row.get(object_key)
            if number is None or object_value is None:
                continue
            pairs.append((str(object_value), number))
        if len(pairs) < 2:
            continue
        ordered = sorted(pairs, key=lambda item: item[1], reverse=True)
        label = _column_label(key)
        parts: list[str] = []
        for index, (name, value) in enumerate(ordered[:3]):
            formatted = _fmt_metric_value(key, value) or f"{value:,.2f}".rstrip("0").rstrip(".")
            prefix = "最高" if index == 0 else ("其次" if index == 1 else "第三")
            parts.append(f"{prefix} {_display_object(name)} {formatted}")
        if len(ordered) > 3:
            last_name, last_value = ordered[-1]
            last_formatted = _fmt_metric_value(key, last_value) or f"{last_value:,.2f}".rstrip("0").rstrip(".")
            parts.append(f"最低 {_display_object(last_name)} {last_formatted}")
        lines.append(f"- {label}：" + "；".join(parts))
    return "\n".join(lines)


def gen_report_node(state: AgentState) -> dict:
    started = time.perf_counter()
    rows = state.get("rows", [])
    anomalies = state.get("anomalies", [])

    if state.get("identity_only"):
        return {
            "report": _identity_report(state),
            "trace": _append_trace(
                state,
                "gen_report",
                started,
                "只回答ID归属",
                source="entity",
            ),
        }

    if state.get("entity_kind") == "customer":
        return {
            "report": _customer_report(state),
            "trace": _append_trace(
                state,
                "gen_report",
                started,
                "客户ID按账号拆分",
                source="entity",
            ),
        }

    if llm_client.available and rows and not _eval_fast():
        note = ""
        question = state.get("question", "")
        # 前缀注记（ID归属 / 时间口径 / 阈值说明）不依赖模型，流式时先发出去，
        # 保证前端看到的正文顺序与最终 report 完全一致
        report_prefix = (
            _entity_note_block(state) + _time_note(state) + _threshold_note(state)
        )
        # 自动模式在这里落成具体模式：此时异常、环比、行数都已就绪，判断比入口更准
        resolved, think_reason = _resolve_thinking(state)
        stream_settings = get_settings()
        current_question = _current_question(state)

        # 报告上下文预取：基线/知识库/反馈/长期偏好互不依赖，并行查询降低首字前串行等待
        metric_meta = {
            key: (str(meta.get("display_name", key)), str(meta.get("unit", "")))
            for key, meta in meta_store.load_metrics_config().items()
        }
        forced_docs = [
            item.get("value", "")
            for item in (state.get("user_references") or [])
            if isinstance(item, dict) and item.get("type") == "knowledge"
        ]

        def _load_account_baseline() -> str:
            try:
                return baseline_store.account_baseline_note(state.get("baselines"), metric_meta)
            except Exception:
                return ""

        def _load_industry() -> tuple[str, list[str], list[dict[str, Any]]]:
            try:
                if forced_docs and stream_settings.knowledge_enabled:
                    docs = [
                        doc for doc in knowledge.load_knowledge() if doc.name in forced_docs
                    ]
                elif stream_settings.knowledge_enabled:
                    docs = knowledge.select_knowledge(current_question)
                else:
                    docs = []
                return (
                    knowledge.format_knowledge(docs),
                    [str(doc.name) for doc in docs],
                    knowledge.refs(docs),
                )
            except Exception:
                return "", [], []

        def _load_feedback() -> tuple[str, str]:
            try:
                return feedback_store.prompt_sections(current_question)
            except Exception:
                return "", ""

        def _load_preferences() -> str:
            try:
                return _user_preference_block(state)
            except Exception:
                return "无"

        with ThreadPoolExecutor(max_workers=4) as pool:
            fut_baseline = pool.submit(_load_account_baseline)
            fut_industry = pool.submit(_load_industry)
            fut_feedback = pool.submit(_load_feedback)
            fut_preferences = pool.submit(_load_preferences)
            account_baseline = fut_baseline.result()
            industry_reference, knowledge_names, knowledge_refs = fut_industry.result()
            feedback_good, feedback_bad = fut_feedback.result()
            user_preferences = fut_preferences.result()

        feedback_section = "\n".join(
            part for part in (feedback_good, feedback_bad) if part
        ) or "无"
        date_start = str(state.get("date_start") or "")
        date_end = str(state.get("date_end") or "")
        date_range_text = (
            f"{date_start} 至 {date_end}" if date_start and date_end else "未指定"
        )
        # 回答形态：先定本轮骨架（形态只影响怎么讲，口径仍由下方规则约束）
        shape = _answer_shape(state)
        answer_shape = _shape_brief(shape, state)
        previous_opening = _previous_answer_opening(state) or "无（本会话第一轮）"
        # 字段口径：本轮查询列 → 中文指标名（单位），让正文统一叫法、不直出英文列名
        columns = state.get("columns") or []
        if not columns and rows and isinstance(rows[0], dict):
            columns = list(rows[0].keys())
        field_legend = _field_legend([str(col) for col in columns])
        ranking_reference = _ranking_reference(
            rows[: _report_visible_limit(state)], [str(col) for col in columns], current_question
        )
        data = json.dumps(
            rows[: _report_visible_limit(state)], ensure_ascii=False, default=str
        )
        anomaly_data = _anomalies_compact(anomalies)
        period_data = json.dumps(
            state.get("period_changes", [])[:5], ensure_ascii=False, default=str
        )
        # 结果缓存：数据指纹（日期/行/异常/环比/列/模型/形态/偏好/知识）+ 归一化问句
        cache_enabled = bool(getattr(stream_settings, "report_cache_enabled", True))
        cache_ttl = int(getattr(stream_settings, "report_cache_ttl_sec", 600) or 600)
        cache_max = int(getattr(stream_settings, "report_cache_max", 256) or 256)
        cache_fp, cache_q = answer_cache.build_key(
            question=current_question,
            rows=rows[: _report_visible_limit(state)],
            anomalies=anomalies,
            period_changes=state.get("period_changes", [])[:5],
            date_start=date_start,
            date_end=date_end,
            model=f"{getattr(stream_settings, 'llm_active_model', '') or stream_settings.llm_model}|{shape}|{resolved}",
            shape=shape,
            thinking=resolved,
            preferences=user_preferences,
            knowledge_names=knowledge_names,
            columns=[str(col) for col in columns],
        )
        if cache_enabled:
            cached = answer_cache.get(cache_fp, cache_q)
            if cached and cached.get("report"):
                cached_report = str(cached["report"])
                cached_shape = str(cached.get("shape") or shape)
                stream_bus.content(cached_report)
                return {
                    "thinking_resolved": resolved,
                    "thinking_reason": f"{think_reason}；命中相似问题缓存" if think_reason else "命中相似问题缓存",
                    "direct_answer": bool(cached.get("direct_answer", cached_shape == "lookup")),
                    "answer_shape": cached_shape,
                    "report": cached_report,
                    "knowledge_refs": knowledge_refs,
                    "trace": _append_trace(
                        state,
                        "gen_report",
                        started,
                        "cache",
                        source="cache",
                        shape=cached_shape,
                    ),
                }
        ranking_retry_hint = ""
        for attempt in range(2):
            # 自动模式首轮判为快速但输出不完整时，中途升级深度思考重试一次
            attempt_mode = resolved
            attempt_reason = think_reason
            if attempt and resolved == "fast" and str(state.get("thinking_mode") or "") == "auto":
                attempt_mode = "deep"
                attempt_reason = f"{think_reason}；首轮回答不完整，已中途升级深度思考重试"
            if attempt:
                # 重试前清掉上一条流式正文，避免两段答案拼在一起
                stream_bus.reset()
            try:
                prompt_question = question
                if attempt:
                    if ranking_retry_hint:
                        prompt_question += ranking_retry_hint
                    else:
                        prompt_question += (
                            "\n\n（上一次输出在句子中间被截断。请重新输出完整 JSON，"
                            "answer 必须完整成句并以句号结尾。）"
                        )
                report_prompt = render_prompt(
                    "gen_report",
                    question=prompt_question,
                    answer_shape=answer_shape,
                    previous_opening=previous_opening,
                    field_legend=field_legend,
                    date_range=date_range_text,
                    data_scope=_data_scope_note(state),
                    data=data,
                    anomalies=anomaly_data,
                    period_changes=period_data or "无",
                    account_baseline=account_baseline,
                    industry_reference=industry_reference,
                    feedback=feedback_section,
                )
                if ranking_reference:
                    report_prompt += (
                        "\n\n[系统计算的数值排名参考（必须以此为准；写最高/最低/其次前逐项核对，"
                        "不得把数值大小说反）]\n" + ranking_reference
                    )
                if user_preferences and user_preferences != "无":
                    report_prompt += (
                        "\n\n[用户长期偏好（来自长期记忆，仅用于调整称呼/详略/排版/关注指标；"
                        "与本轮数据冲突时以数据为准，不要主动复述）]\n" + user_preferences
                    )
                metric_boundary_note = str(state.get("metric_boundary_note") or "").strip()
                if metric_boundary_note:
                    report_prompt += (
                        "\n\n[指标口径限制（必须遵守，回答开头先说明）]\n" + metric_boundary_note
                    )
                try:
                    _ref_raw = state.get("date_end")
                    _ref_date = date.fromisoformat(str(_ref_raw)[:10]) if _ref_raw else None
                    targets_note = targets.prompt_block(ref_date=_ref_date)
                except Exception:  # noqa: BLE001 - 目标说明仅增强提示词
                    targets_note = ""
                if targets_note:
                    report_prompt += "\n\n" + targets_note
                try:
                    from app.core import metric_alerts as _metric_alerts

                    alerts_note = _metric_alerts.prompt_block()
                except Exception:  # noqa: BLE001 - 巡检规则说明仅增强提示词
                    alerts_note = ""
                if alerts_note:
                    report_prompt += "\n\n" + alerts_note
                raw = _llm_reply(
                    _answer_system("你是短视频投放数据分析师，只输出 JSON。"),
                    report_prompt,
                    json_answer=True,
                    on_first=lambda: stream_bus.content(report_prefix),
                    json_mode=True,
                    temperature=0.35,
                    max_tokens=1600,
                    history=state.get("history"),
                    thinking="enabled" if attempt_mode == "deep" else "disabled",
                )
                insight = extract_json_any(raw)
                answer = _polish_answer_terms(
                    str(insight.get("answer") or insight.get("conclusion") or "").strip()
                )
                # 模型可改判形态：以它实际采用的骨架为准，再决定要不要给动作
                chosen = str(insight.get("shape") or "").strip().lower()
                if chosen in _SHAPE_LABELS and chosen != shape:
                    shape = chosen
                direct = shape == "lookup"
                suggestions = (
                    [
                        _attach_evidence(
                            str(item).strip(),
                            state.get("anomalies") or [],
                            state.get("rows") or [],
                        )
                        for item in (insight.get("suggestions") or [])
                        if str(item).strip()
                    ][:2]
                    if _allows_suggestions(state, shape)
                    else []
                )
                rank_issue = _ranking_contradiction(answer) if answer else ""
                if rank_issue and attempt == 0:
                    ranking_retry_hint = (
                        "\n\n（上一次回答出现数值排序矛盾："
                        f"{rank_issue}。本次必须严格按照[数据]和[系统计算的数值排名参考]中的真实数值"
                        "重新核对，写最高/最低/其次前先比较数值大小，不得把更小的数值写成最高或把更大的数值写成其次。）"
                    )
                    note = f"LLM 回答排名数值矛盾，已重试：{rank_issue}"
                elif rank_issue:
                    note = f"LLM 回答排名数值仍矛盾，模板降级：{rank_issue}"
                elif answer and _answer_looks_complete(answer):
                    tail_title = _SHAPE_TAIL_TITLES.get(shape, "建议")
                    report_tail = _report_tail(suggestions, tail_title)
                    # 建议在 JSON 解析后才确定，流式时补发到正文末尾
                    stream_bus.content(report_tail)
                    final_report = report_prefix + _compose_report(
                        answer,
                        suggestions,
                        state.get("period_changes", []),
                        _current_question(state),
                        include_period=False,
                        suggestion_title=tail_title,
                    )
                    if cache_enabled:
                        answer_cache.put(
                            cache_fp,
                            cache_q,
                            {
                                "report": final_report,
                                "shape": shape,
                                "direct_answer": direct,
                            },
                            cache_ttl,
                            cache_max,
                        )
                    return {
                        **_answer_model_patch(),
                        **_reasoning_patch(),
                        "thinking_resolved": attempt_mode,
                        "thinking_reason": attempt_reason,
                        "direct_answer": direct,
                        "answer_shape": shape,
                        "report": final_report,
                        "knowledge_refs": knowledge_refs,
                        "trace": _append_trace(
                            state,
                            "gen_report",
                            started,
                            "llm",
                            source="llm",
                            tokens=_usage(),
                            shape=shape,
                        ),
                    }
                else:
                    note = (
                        "LLM 回答不完整，已重试"
                        if attempt == 0
                        else "LLM 回答仍不完整，模板降级"
                    )
            except Exception as exc:
                note = f"LLM 日报生成失败，模板降级：{exc}{_llm_meta_note()}"
                break
    elif _eval_fast():
        note = "评估快速模式：跳过 LLM 日报生成"
    else:
        note = "未调用 LLM 或结果为空，使用模板"

    fallback_mode, fallback_reason = _resolve_thinking(state)
    # 走模板兜底：清掉流式阶段可能的半截正文，由最终 report 整段替换
    stream_bus.reset()
    return {
        "report": _entity_note_block(state) + _time_note(state) + _fallback_report(state),
        "thinking_resolved": fallback_mode,
        "thinking_reason": fallback_reason,
        "trace": _append_trace(
            state, "gen_report", started, "template", source="template", note=note
        ),
    }


# ---------------------------------------------------------------- trace_log
def trace_log_node(state: AgentState) -> dict:
    started = time.perf_counter()
    settings = get_settings()
    # 本请求 token 消耗：各节点记录的是"该次调用时 llm_client.last_usage"快照，
    # 对 gen_sql / gen_report 各调用一次的常见链路，求和即近似请求总消耗
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for entry in state.get("trace", []):
        tokens = entry.get("tokens")
        if isinstance(tokens, dict):
            for key in usage:
                usage[key] += int(tokens.get(key, 0) or 0)
    record = {
        "request_id": state.get("request_id", ""),
        # 用量归属：普通用户只统计自己的消耗，超管统计全站
        "user_id": str(state.get("user_id") or ""),
        # 会话归属：排查多轮上下文问题时必需（缺失曾导致无法从日志核对会话）
        "session_id": state.get("session_id"),
        "question": state.get("question", ""),
        "original_question": state.get("original_question", ""),
        "intent": state.get("intent", ""),
        "sql": state.get("sql", ""),
        "sql_valid": state.get("sql_valid", False),
        "validate_result": {
            "ok": state.get("sql_valid", False),
            "message": state.get("validate_msg", ""),
        },
        "retry_count": state.get("retry_count", 0),
        "row_count": len(state.get("rows", [])),
        "anomaly_count": len(state.get("anomalies", [])),
        "answer_shape": state.get("answer_shape", ""),
        "truncated": bool(state.get("truncated", False)),
        "time_matched": bool(state.get("time_matched", True)),
        "model": settings.llm_model,
        "prompt_hash": (
            llm_client.prompt_hashes_snapshot()
            if hasattr(llm_client, "prompt_hashes_snapshot")
            else {}
        ),
        "usage": usage,
        "latency_ms": round((time.time() - state.get("started_at", time.time())) * 1000, 2),
        "report": state.get("report", ""),
        # 质量看板口径：是否命中结果缓存、是否模板降级、实际作答模型
        "cache_hit": any(
            isinstance(e, dict) and e.get("source") == "cache"
            for e in (state.get("trace") or [])
        ),
        "fallback_used": any(
            isinstance(e, dict)
            and e.get("node") == "gen_report"
            and e.get("source") == "template"
            and "评估快速模式" not in str(e.get("note") or "")
            for e in (state.get("trace") or [])
        ),
        "answer_model": state.get("answer_model") or {},
        "trace": state.get("trace", []),
    }
    try:
        from datetime import datetime
        from pathlib import Path

        log_dir = Path(settings.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"trace-{datetime.now():%Y%m%d}.jsonl"
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        note = "written"
    except Exception as exc:  # 日志失败不能影响主流程
        note = f"log failed: {exc}"

    from app.core.observability import send_langfuse_trace

    if send_langfuse_trace(record):
        note = f"{note}; langfuse sent"

    return {
        "trace": _append_trace(state, "trace_log", started, note),
    }
