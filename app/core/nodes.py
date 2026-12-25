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
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.config import get_settings, web_model_profile
from app.core import (
    answer_cache,  # noqa: F401 - 兼容测试 monkeypatch nodes.answer_cache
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
    web_search,
)
from app.core import baselines as baseline_store
from app.core import corrections as correction_store
from app.core import feedback as feedback_store  # noqa: F401 - 兼容测试 monkeypatch
from app.core import memory as memory_store  # noqa: F401 - 兼容测试 monkeypatch
from app.core.actions import detect_action
from app.core.anomalies import (
    check_metric_consistency,
    detect_anomalies,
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
def _analysis_context_note(state: AgentState) -> str:
    """看板下钻携带的渠道/计划/数据源上下文，注入提示词约束查询范围。"""
    context = state.get("analysis_context") or {}
    if not isinstance(context, dict):
        return ""
    parts: list[str] = []
    channel = str(context.get("channel") or "").strip()
    plan = str(context.get("plan") or "").strip()
    data_source = str(context.get("data_source") or "").strip()
    if channel:
        parts.append(f"渠道={channel}")
    if plan:
        parts.append(f"计划={plan}")
    if data_source:
        parts.append(f"数据源={data_source}")
    if not parts:
        return ""
    return (
        "用户看板下钻前的筛选范围：" + "；".join(parts)
        + "。问题本身未指定该维度时，按此范围过滤；问题明确指定了其他范围时以问题为准。"
    )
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
def _should_understand(state: AgentState, question: str) -> tuple[bool, str]:
    """按需触发理解节点：只处理引用、短句和指代，不为普通取数增加一次模型调用。"""
    if not get_settings().understanding_enabled:
        return False, "理解节点已关闭"
    original = (state.get("original_question") or question or "").strip()
    if not original:
        return False, "空问题"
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
    if not state.get("attachment_context") and not link_fetch.extract_urls(question):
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
        understand_prompt = render_prompt(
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
        )
        correction_note = correction_store.prompt_block(
            state.get("correction_rules"),
            "understand",
            question,
            request_id=str(state.get("request_id") or ""),
        )
        if correction_note:
            understand_prompt = f"{understand_prompt}\n\n{correction_note}"
        raw = llm_client.chat(
            "你是对话问题理解器，只输出 JSON。",
            understand_prompt,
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
def intent_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = state.get("question", "").strip()
    original_question = (state.get("original_question") or question).strip()
    # 兜底再做一次轻量错别字纠正（理解节点被关闭或跳过时仍能识别「销耗/点机率/前台」等）
    if not state.get("attachment_context") and not link_fetch.extract_urls(question):
        typo_fixed, typo_fixes = typo.correct(question)
        if typo_fixes and typo_fixed != question:
            question = typo_fixed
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
_STRONG_DOMAIN_KEYWORDS = tuple(
    keyword for keyword in DOMAIN_KEYWORDS if keyword not in {"抖音", "快手", "小红书"}
)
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

    correction_note = correction_store.prompt_block(
        state.get("correction_rules"),
        "general_answer",
        question,
        request_id=str(state.get("request_id") or ""),
    )
    if correction_note:
        context_blocks.append(correction_note)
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

    if answer:
        # 明确“回答不要用表格”等输出格式规则时，对通用回答同样做确定性兜底
        corrected = correction_store.apply_report_rules(
            answer, state.get("correction_rules"), "general_answer"
        )
        if corrected != answer:
            stream_bus.reset()
            stream_bus.content(corrected)
            answer = corrected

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
                correction_note = correction_store.prompt_block(
                    state.get("correction_rules"),
                    "config_answer",
                    question,
                    request_id=str(state.get("request_id") or ""),
                )
                user_content = f"{facts}\n\n【用户问题】\n{question[:300]}"
                if correction_note:
                    user_content = f"{facts}\n\n{correction_note}\n\n【用户问题】\n{question[:300]}"
                answer = llm_client.chat(
                    system=render_prompt("config_answer", current_date=_current_date_label()),
                    user=user_content,
                    temperature=0.2,
                    max_tokens=800,
                ).strip()
            except Exception:
                answer = ""
    if not answer:
        answer = project_guide.fallback_guide(question)
        source = "template"
    if answer:
        answer = correction_store.apply_report_rules(
            answer, state.get("correction_rules"), "config_answer"
        )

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
    # 追问未带时间表达时：优先按看板下钻携带的分析上下文统计（同一下钻链路保持同一区间），
    # 其次继承上一轮实际使用的时间范围（来自会话槽位），
    # 避免退回“最近 7 天”把“上周…→抖音里面呢”查成错误区间
    carried = _range_from_hint(
        [
            str((state.get("analysis_context") or {}).get("date_start") or ""),
            str((state.get("analysis_context") or {}).get("date_end") or ""),
        ]
        if state.get("analysis_context")
        else None
    )
    inherited = _range_from_hint(state.get("inherited_date_range"))
    if not time_matched and carried:
        start, end = carried
        time_matched = True
        own_time_question = ""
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
    # 看板下钻携带的渠道/计划/数据源上下文：问题本身未点名该范围时按它约束查询
    scope_note = _analysis_context_note(state)
    if scope_note:
        context_hint = f"{context_hint}\n[分析上下文] {scope_note}".strip()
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
            correction_note = correction_store.prompt_block(
                state.get("correction_rules"),
                "gen_sql",
                question,
                request_id=str(state.get("request_id") or ""),
            )
            if correction_note:
                sql_prompt = f"{sql_prompt}\n\n{correction_note}"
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
        # 纠错规则的确定性硬约束：用户明确要求“不要用某张表”时，即使模型仍生成了该表，
        # 也在校验阶段拦截并触发重试，不把违规 SQL 执行出去。
        violations = correction_store.sql_table_violations(
            result.sql,
            state.get("correction_rules"),
            "gen_sql",
            tables=list(getattr(result, "tables", None) or []),
        )
        if violations:
            retry_count = int(state.get("retry_count", 0)) + 1
            message = correction_store.sql_guard_message(violations)
            return {
                "sql_valid": False,
                "validate_msg": message,
                "retry_count": retry_count,
                "trace": _append_trace(
                    state,
                    "validate_sql",
                    started,
                    "correction-guard",
                    status="failed",
                    message=message,
                    retry_count=retry_count,
                    tables=result.tables,
                ),
            }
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
def attachment_answer_node(state: AgentState) -> dict:
    started = time.perf_counter()
    context = state.get("attachment_context", "")
    question = state.get("question", "")

    if llm_client.available:
        try:
            attachment_prompt = render_prompt("attachment_answer", context=context, question=question)
            correction_note = correction_store.prompt_block(
                state.get("correction_rules"),
                "general_answer",
                question,
                request_id=str(state.get("request_id") or ""),
            )
            if correction_note:
                attachment_prompt = f"{attachment_prompt}\n\n{correction_note}"
            answer = _llm_reply(
                _answer_system("你是短视频投放数据分析师，只基于附件内容回答。"),
                attachment_prompt,
                temperature=0.2,
                max_tokens=1200,
                history=state.get("history"),
            )
            answer = answer.strip()
            if answer:
                corrected = correction_store.apply_report_rules(
                    answer, state.get("correction_rules"), "general_answer"
                )
                if corrected != answer:
                    stream_bus.reset()
                    stream_bus.content(corrected)
                    answer = corrected
                return {
                    **_answer_model_patch(),
                    "report": answer,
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
        answer_prompt = render_prompt(
            "mcp_answer", server=server, tool=tool, question=question[:500], result=result
        )
        correction_note = correction_store.prompt_block(
            state.get("correction_rules"),
            "general_answer",
            question,
            request_id=str(state.get("request_id") or ""),
        )
        if correction_note:
            answer_prompt = f"{answer_prompt}\n\n{correction_note}"
        answer = _llm_reply(
            _answer_system("你是外部工具数据分析师，只基于工具返回内容回答。"),
            answer_prompt,
            temperature=0.2,
            max_tokens=1200,
            history=state.get("history"),
        ).strip()
    except Exception:
        answer = ""
    if not answer:
        stream_bus.reset()
    report = answer or f"## 工具返回\n\n{result}\n\n> 未能生成总结，以上为工具原始返回。"
    corrected_report = correction_store.apply_report_rules(
        report, state.get("correction_rules"), "general_answer"
    )
    if corrected_report != report:
        stream_bus.reset()
        stream_bus.content(corrected_report)
        report = corrected_report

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


# ---------------------------------------------------------------- 动作执行（已拆分到 app/core/action_nodes.py）
# 对外保持 nodes.action_node 与相关辅助函数可用（graph 装配与测试按 nodes.xxx 引用）
from app.core.action_nodes import (  # noqa: E402,F401
    _FREQ_LABELS,
    _WEEKDAY_LABELS,
    _action_budget_review,
    _action_create_alert_rule,
    _action_create_playbook,
    _action_create_skill,
    _action_create_task,
    _action_delete_alert_rule,
    _action_delete_playbook,
    _action_delete_target,
    _action_list_playbooks,
    _action_result,
    _action_run_playbook,
    _action_save_playbook_from_session,
    _action_scriptize_task,
    _action_set_target,
    _action_task_command,
    _actor_can_manage,
    _fmt_metric_text,
    _last_turn,
    _resolve_playbook,
    _task_for_state,
    _task_schedule_label,
    _task_state_label,
    action_node,
)

# ---------------------------------------------------------------- 报告生成（已拆分到 app/core/report_nodes.py）
# 对外保持 nodes.gen_report_node / trace_log_node / 报告辅助与常量可用
from app.core.report_nodes import (  # noqa: E402,F401
    _DIRECT_LOOKUP_PATTERN,
    _EVIDENCE_ANY,
    _EVIDENCE_HINTS,
    _EVIDENCE_PATTERN,
    _EVIDENCE_TAIL,
    _RANKING_CONTRAST_RE,
    _RAW_COUNT_COLUMNS,
    _SHAPE_ACTION_SHAPES,
    _SHAPE_CONTRACTS,
    _SHAPE_LABELS,
    _SHAPE_RULES,
    _SHAPE_TAIL_TITLES,
    _STAGE_HINTS,
    _SUM_METRIC_KEYS,
    _VERIFY_TAIL,
    _allows_suggestions,
    _anomalies_compact,
    _answer_looks_complete,
    _answer_shape,
    _asked_metrics,
    _attach_evidence,
    _column_label,
    _compare_detail,
    _compose_report,
    _customer_report,
    _data_scope_note,
    _entity_metric_text,
    _entity_note_block,
    _fallback_report,
    _field_legend,
    _fmt_metric_value,
    _hinted_metrics,
    _identity_report,
    _is_direct_lookup,
    _metric_answer,
    _metric_evidence,
    _metric_term_map,
    _money,
    _object_column,
    _period_line,
    _pick_evidence_item,
    _polish_answer_terms,
    _previous_answer_opening,
    _ranking_contradiction,
    _ranking_number,
    _ranking_reference,
    _report_tail,
    _report_visible_limit,
    _row_evidence,
    _row_metric_evidence,
    _scaled_rank_value,
    _shape_brief,
    _split_suggestion_tails,
    _stage_of_action,
    _suggestion_section,
    _suggestions,
    _sum_note,
    _template_conclusion,
    _threshold_verify,
    _time_note,
    _user_preference_block,
    _verify_for_key,
    _verify_note,
    _with_evidence,
    gen_report_node,
    trace_log_node,
)
