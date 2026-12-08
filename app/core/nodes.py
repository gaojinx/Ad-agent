"""LangGraph 的 8 个节点实现。

节点都是纯函数式的 state -> partial state，便于单测；所有外部依赖
（LLM / MySQL / embedding）不可用时都有确定性降级路径。
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import date, timedelta
from typing import Any

import yaml

from app.config import get_settings
from app.core import db, meta_store
from app.core.anomalies import check_metric_consistency, detect_anomalies, format_metric_value
from app.core.llm import extract_json, llm_client, render_prompt
from app.core.sql_guard import validate_sql
from app.core.state import AgentState
from app.core.time_range import resolve_date_range_detail, to_sql_filter

UNSAFE_KEYWORDS = (
    "删除", "删掉", "删了", "清空", "修改", "更新", "写入", "插入", "改表", "建表",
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
}


def _canonical_column(name: str) -> str:
    cleaned = str(name).strip()
    return COLUMN_ALIASES.get(cleaned.lower(), cleaned.lower())


def _eval_mode() -> str:
    """评估对比实验用：bare / meta / guard / full。"""
    return os.getenv("EVAL_MODE", "full")


def _eval_fast() -> bool:
    """评估快速模式：关闭 LLM 意图与日报生成，只评估 SQL/结果/异常链路。"""
    return os.getenv("EVAL_FAST", "0") == "1"


def effective_max_retry() -> int:
    return get_settings().sql_max_retry if _eval_mode() == "full" else 0


def _append_trace(state: AgentState, node: str, started: float, summary: str, **extra: Any) -> list[dict]:
    entry = {
        "node": node,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "summary": summary,
    }
    entry.update(extra)
    return [*state.get("trace", []), entry]


def _usage() -> dict[str, int]:
    return dict(llm_client.last_usage)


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
    """取数据表最大日期作为相对时间基准，缓存 5 分钟。"""
    global _DATE_CACHE
    now = time.time()
    if _DATE_CACHE and now - _DATE_CACHE[0] < _SCHEMA_TTL_SEC:
        return _DATE_CACHE[1]

    base = date.today()
    try:
        _, rows = db.execute_select("SELECT MAX(stat_date) AS max_date FROM ad_stat", 1)
        value = rows[0].get("max_date") if rows else None
        if isinstance(value, str) and value:
            base = date.fromisoformat(value[:10])
    except Exception:
        pass
    _DATE_CACHE = (now, base)
    return base


def reset_date_cache() -> None:
    global _DATE_CACHE
    _DATE_CACHE = None


def _resolve_range_detail(question: str) -> tuple[date, date, bool]:
    return resolve_date_range_detail(question, _latest_stat_date())


def _resolve_range(question: str) -> tuple[date, date]:
    start, end, _ = _resolve_range_detail(question)
    return start, end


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


# ---------------------------------------------------------------- intent
def intent_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = state.get("question", "").strip()
    lowered = question.lower()
    check_text = lowered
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

    if state.get("attachment_context"):
        return {
            "intent": "in_scope",
            "intent_reason": "携带附件，进入文件问答",
            "trace": _append_trace(state, "intent", started, "attachment"),
        }

    if llm_client.available and _eval_mode() != "bare" and not _eval_fast():
        try:
            raw = llm_client.chat(
                "你是意图分类器，只输出 JSON。",
                render_prompt("intent", question=question),
                json_mode=True,
                max_tokens=256,
            )
            payload = extract_json(raw)
            intent = str(payload.get("intent", "")).strip()
            if intent in {"in_scope", "out_of_scope", "unsafe"}:
                return {
                    "intent": intent,
                    "intent_reason": str(payload.get("reason", "")),
                    "trace": _append_trace(
                        state, "intent", started, intent, source="llm", tokens=_usage()
                    ),
                }
        except Exception as exc:
            reason = f"LLM 意图识别失败，降级关键词：{exc}"
        else:  # pragma: no cover - 正常不会走到
            reason = "LLM 返回非法 intent，降级关键词"
    else:
        reason = "未配置 LLM，使用关键词规则"

    if any(keyword in lowered for keyword in DOMAIN_KEYWORDS):
        intent = "in_scope"
    else:
        intent = "out_of_scope"
    return {
        "intent": intent,
        "intent_reason": reason,
        "trace": _append_trace(state, "intent", started, intent, source="keyword"),
    }


def reject_node(state: AgentState) -> dict:
    started = time.perf_counter()
    intent = state.get("intent", "out_of_scope")
    if intent == "unsafe":
        message = (
            "该请求涉及修改数据或敏感字段，已拦截。\n\n"
            "本 Agent 只执行只读 SELECT 查询，无法删除、更新数据或读取密钥/个人信息。"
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
            "可以这样问：\n"
            "- 上周各计划的消耗和线索成本是多少\n"
            "- 最近 7 天有没有线索成本异常的计划\n"
            "- 生成昨日投放日报"
        )
    return {
        "report": message,
        "sql_valid": state.get("sql_valid", False),
        "trace": _append_trace(state, "reject", started, intent),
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
_PLAN_SQL = """
SELECT p.plan_id, p.plan_name, p.channel,
       ROUND(SUM(s.cost), 2) AS cost,
       SUM(s.impression) AS impression,
       SUM(s.click) AS click,
       SUM(s.leads) AS leads,
       SUM(s.conversion) AS conversion,
       ROUND(SUM(s.revenue), 2) AS revenue,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.leads), 0), 2) AS cpl,
       ROUND(SUM(s.click) / NULLIF(SUM(s.impression), 0), 4) AS ctr,
       ROUND(SUM(s.conversion) / NULLIF(SUM(s.click), 0), 4) AS cvr,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.impression), 0) * 1000, 2) AS cpm,
       ROUND(SUM(s.revenue) / NULLIF(SUM(s.cost), 0), 2) AS roi
FROM ad_stat s
JOIN ad_plan p ON p.plan_id = s.plan_id
WHERE {date_filter}
GROUP BY p.plan_id, p.plan_name, p.channel
ORDER BY cost DESC
"""

_CHANNEL_SQL = """
SELECT p.channel,
       ROUND(SUM(s.cost), 2) AS cost,
       SUM(s.impression) AS impression,
       SUM(s.click) AS click,
       SUM(s.leads) AS leads,
       SUM(s.conversion) AS conversion,
       ROUND(SUM(s.revenue), 2) AS revenue,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.leads), 0), 2) AS cpl,
       ROUND(SUM(s.click) / NULLIF(SUM(s.impression), 0), 4) AS ctr,
       ROUND(SUM(s.conversion) / NULLIF(SUM(s.click), 0), 4) AS cvr,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.impression), 0) * 1000, 2) AS cpm,
       ROUND(SUM(s.revenue) / NULLIF(SUM(s.cost), 0), 2) AS roi
FROM ad_stat s
JOIN ad_plan p ON p.plan_id = s.plan_id
WHERE {date_filter}
GROUP BY p.channel
ORDER BY cost DESC
"""

_CREATIVE_SQL = """
SELECT c.creative_id, c.title AS creative_title, p.plan_name, p.channel,
       ROUND(SUM(s.cost), 2) AS cost,
       SUM(s.impression) AS impression,
       SUM(s.click) AS click,
       SUM(s.leads) AS leads,
       SUM(s.conversion) AS conversion,
       ROUND(SUM(s.revenue), 2) AS revenue,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.leads), 0), 2) AS cpl,
       ROUND(SUM(s.click) / NULLIF(SUM(s.impression), 0), 4) AS ctr,
       ROUND(SUM(s.conversion) / NULLIF(SUM(s.click), 0), 4) AS cvr,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.impression), 0) * 1000, 2) AS cpm,
       ROUND(SUM(s.revenue) / NULLIF(SUM(s.cost), 0), 2) AS roi
FROM ad_stat s
JOIN ad_creative c ON c.creative_id = s.creative_id
JOIN ad_plan p ON p.plan_id = s.plan_id
WHERE {date_filter}
GROUP BY c.creative_id, c.title, p.plan_name, p.channel
ORDER BY cost DESC
"""

_TOTAL_SQL = """
SELECT ROUND(SUM(s.cost), 2) AS cost,
       SUM(s.impression) AS impression,
       SUM(s.click) AS click,
       SUM(s.leads) AS leads,
       SUM(s.conversion) AS conversion,
       ROUND(SUM(s.revenue), 2) AS revenue,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.leads), 0), 2) AS cpl,
       ROUND(SUM(s.click) / NULLIF(SUM(s.impression), 0), 4) AS ctr,
       ROUND(SUM(s.conversion) / NULLIF(SUM(s.click), 0), 4) AS cvr,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.impression), 0) * 1000, 2) AS cpm,
       ROUND(SUM(s.revenue) / NULLIF(SUM(s.cost), 0), 2) AS roi
FROM ad_stat s
JOIN ad_plan p ON p.plan_id = s.plan_id
WHERE {date_filter}
"""


CHANNELS = (("抖音", "douyin"), ("快手", "kuaishou"), ("小红书", "xiaohongshu"))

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
)


def _apply_ranking(sql: str, question: str) -> str:
    """最高/最低/排名类问题收紧为 ORDER BY + LIMIT，避免返回全量表。"""
    if "ORDER BY" not in sql.upper():
        return sql
    if not any(word in question for word in ("最高", "最低", "最多", "最少", "排名")):
        return sql

    column = "cost"
    for word, metric in _RANKING_METRICS:
        if word in question:
            column = metric
            break
    direction = "ASC" if any(word in question for word in ("最低", "最少")) else "DESC"
    limit = 10 if "排名" in question else 1
    ranked = re.sub(
        r"ORDER BY\s+cost\s+DESC",
        f"ORDER BY {column} {direction}",
        sql,
        count=1,
        flags=re.I,
    )
    return ranked.rstrip() + f"\nLIMIT {limit}\n"


def _fallback_sql(question: str, original_question: str | None = None) -> tuple[str, str]:
    """未配置 LLM 或调用失败时的确定性模板，保证主链路可演示。

    兜底原则：模板覆盖不了的问题形态（如多对象对比）宁可显式告知能力边界，
    也不输出形状错误的答案。时间解析只使用本轮原句。
    """
    parse_text = original_question or question
    start, end, _ = _resolve_range_detail(parse_text)
    date_filter = to_sql_filter(start, end)

    # 两个及以上渠道同时出现时，模板无法给出对比结论（只判本轮原句，
    # 避免上一轮渠道与追问渠道被误判成“对比”）
    present_channels = [name for name, _code in CHANNELS if name in parse_text]
    if len(present_channels) >= 2:
        return (
            "",
            "该问题需要对比多个对象（渠道/计划），当前模板兜底无法给出对比结论，"
            "请配置 LLM 后使用。",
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


def gen_sql_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = state.get("question", "")
    original = _current_question(state)
    validate_msg = state.get("validate_msg", "")
    start, end, time_matched = _resolve_range_detail(original)
    user_thresholds = _extract_user_thresholds(original)

    if llm_client.available:
        metrics_yaml = yaml.safe_dump(
            meta_store.load_metrics_config(), allow_unicode=True, sort_keys=False
        )
        date_range = f"{start.isoformat()} 至 {end.isoformat()}（{to_sql_filter(start, end)}）"
        try:
            raw = llm_client.chat(
                "你是 NL2SQL 助手，只能输出 JSON。",
                render_prompt(
                    "gen_sql",
                    meta_context="\n".join(state.get("meta_context", [])),
                    metrics_yaml=metrics_yaml,
                    date_range=date_range,
                    validate_msg=validate_msg or "无",
                    question=question,
                ),
                json_mode=True,
                temperature=0,
                max_tokens=900,
            )
            payload = extract_json(raw)
            sql = str(payload.get("sql", "")).strip()
            if sql:
                return {
                    "sql": sql,
                    "validate_msg": "",
                    "exec_error": False,
                    "time_matched": time_matched,
                    "user_thresholds": user_thresholds,
                    "trace": _append_trace(
                        state,
                        "gen_sql",
                        started,
                        str(payload.get("reason", ""))[:80],
                        source="llm",
                        tokens=_usage(),
                        time_matched=time_matched,
                    ),
                }
        except Exception as exc:
            fallback_reason = f"LLM 生成失败，模板降级：{exc}"
    else:
        fallback_reason = "未配置 LLM，使用模板"

    sql, reason = _fallback_sql(question, original)
    if not sql:
        return {
            "sql": "",
            "boundary_message": reason,
            "time_matched": time_matched,
            "trace": _append_trace(
                state, "gen_sql", started, "能力边界：" + reason, source="template"
            ),
        }
    return {
        "sql": sql,
        "validate_msg": "",
        "exec_error": False,
        "time_matched": time_matched,
        "user_thresholds": user_thresholds,
        "trace": _append_trace(
            state,
            "gen_sql",
            started,
            reason,
            source="template",
            note=fallback_reason,
            time_matched=time_matched,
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
            state, "validate_sql", started, "fail", message=result.message, retry_count=retry_count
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
        truncated = len(rows) >= max_rows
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
                state, "execute_sql", started, "error", message=message, retry_count=retry_count
            ),
        }


# ---------------------------------------------------------------- attachment
def attachment_answer_node(state: AgentState) -> dict:
    started = time.perf_counter()
    context = state.get("attachment_context", "")
    question = state.get("question", "")

    if llm_client.available:
        try:
            answer = llm_client.chat(
                "你是短视频投放数据分析师，只基于附件内容回答。",
                render_prompt("attachment_answer", context=context, question=question),
                temperature=0.2,
                max_tokens=1200,
            )
            if answer.strip():
                return {
                    "report": answer.strip(),
                    "trace": _append_trace(
                        state, "answer_attachment", started, "llm", source="llm", tokens=_usage()
                    ),
                }
            note = "LLM 返回空内容，展示解析原文"
        except Exception as exc:
            note = f"LLM 附件问答失败，展示解析原文：{exc}"
    else:
        note = "未配置 LLM，展示解析原文"

    return {
        "report": f"## 附件解析结果\n\n{context}\n\n> {note}",
        "trace": _append_trace(
            state, "answer_attachment", started, "template", source="template", note=note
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

    start, end = _resolve_range(_current_question(state))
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
    if any(word in text for word in ("渠道", "抖音", "快手", "小红书")):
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
    question: str, thresholds: dict[str, dict[str, Any]] | None = None
) -> tuple[list[str], list[dict], list[dict]] | None:
    """完整链路兜底：用确定性模板重查一次，避免模型漏指标列导致异常漏报。"""
    try:
        sql, _ = _fallback_sql(question)
        columns, rows = db.execute_select(sql, max_rows=get_settings().sql_max_rows)
    except Exception:
        return None
    if not rows:
        return None
    anomalies = detect_anomalies(rows, thresholds=thresholds or {})
    anomalies.extend(check_metric_consistency(rows))
    return columns, rows, anomalies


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
                state, "check_result", started, "缺少维度列，触发重试"
            ),
        }

    thresholds = state.get("user_thresholds") or {}
    anomalies = detect_anomalies(rows, thresholds=thresholds)
    anomalies.extend(check_metric_consistency(rows))
    requirements = _anomaly_requirements(question)
    probe_note = ""
    replace_result = False
    replace_columns: list[str] = []

    if requirements and effective_max_retry() > 0:
        missing = requirements - columns
        hit_metric = any(item.get("metric") in requirements for item in anomalies)
        if missing or not hit_metric:
            probe = _anomaly_probe(question, thresholds)
            if probe:
                probe_columns, probe_rows, probe_anomalies = probe
                if not rows:
                    # 用户结果为空时，补查结果可以直接作为结果主体
                    rows = probe_rows
                    columns = {_canonical_column(column) for column in probe_columns}
                    anomalies = list(probe_anomalies)
                    replace_result = True
                    replace_columns = probe_columns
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
                    state, "check_result", started, "需要补充指标列，触发重试"
                ),
            }

    period_changes = _period_changes(state)
    summary = (
        f"{len(rows)} rows, {len(anomalies)} anomalies, "
        f"{len(period_changes)} period changes"
    )
    if probe_note:
        summary = f"{probe_note}；{summary}"
    result = {
        "anomalies": anomalies,
        "period_changes": period_changes,
        "result_ok": True,
        "trace": _append_trace(state, "check_result", started, summary),
    }
    if replace_result:
        result["rows"] = rows
        result["columns"] = replace_columns
    return result


# ---------------------------------------------------------------- gen_report
def _fmt(value: Any, key: str = "") -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if key in {"ctr", "cvr"}:
            return f"{value * 100:.2f}%"
        return f"{value:.2f}"
    return str(value)


def _table_markdown(rows: list[dict], columns: list[str], limit: int = 15) -> str:
    if not rows:
        return "_无数据_"
    preferred = [
        "plan_name", "channel", "creative_title",
        "cost", "leads", "cpl", "ctr", "cvr", "roi", "cpm",
    ]
    selected = [column for column in preferred if column in columns]
    if not selected:
        selected = columns[:6]
    header = "| " + " | ".join(selected) + " |"
    separator = "| " + " | ".join("---" for _ in selected) + " |"
    lines = [header, separator]
    for row in rows[:limit]:
        lines.append("| " + " | ".join(_fmt(row.get(column), column) for column in selected) + " |")
    if len(rows) > limit:
        lines.append(f"\n_仅展示前 {limit} 行，共 {len(rows)} 行。_")
    return "\n".join(lines)


def _anomaly_markdown(anomalies: list[dict]) -> str:
    if not anomalies:
        return "无"
    lines = ["| 指标 | 对象 | 当前值 | 阈值/应为 | 偏离 |", "| --- | --- | --- | --- | --- |"]
    has_consistency = False
    for item in anomalies[:10]:
        consistency = item.get("kind") == "consistency"
        if consistency:
            has_consistency = True
            metric = f"{item.get('metric_name')} [口径错误]"
        else:
            level = "高" if item.get("level") == "high" else "低"
            metric = f"{item.get('metric_name')} [{level}]"
        value = format_metric_value(item["metric"], item.get("value"), {item["metric"]: item})
        threshold = format_metric_value(item["metric"], item.get("threshold"), {item["metric"]: item})
        deviation = item.get("deviation")
        if consistency and deviation is not None:
            deviation_text = f"{deviation * 100:.1f}%"
        else:
            deviation_text = "-" if deviation is None else str(deviation)
        lines.append(
            f"| {metric} | {item.get('object')} | {value} | {threshold} | {deviation_text} |"
        )
    if len(anomalies) > 10:
        lines.append(f"\n_共 {len(anomalies)} 项异常，仅展示前 10 项。_")
    if has_consistency:
        lines.append("\n_口径错误表示当前指标值与公式计算结果偏离超过 2%。_")
    return "\n".join(lines)


def _suggestions(anomalies: list[dict]) -> list[str]:
    suggestions: list[str] = []
    for item in anomalies:
        metric = item.get("metric")
        obj = item.get("object")
        if item.get("kind") == "consistency":
            suggestions.append(f"复核 {obj} 的 {item.get('metric_name')} 计算口径，当前值与公式不一致。")
        elif metric == "cpl":
            suggestions.append(f"优先排查 {obj} 的定向与素材，线索成本已高于阈值。")
        elif metric == "ctr":
            suggestions.append(f"更换 {obj} 的素材封面或前 3 秒，点击率低于阈值。")
        elif metric == "roi":
            suggestions.append(f"对 {obj} 收缩预算，投产比低于 1.2。")
        elif metric == "cvr":
            suggestions.append(f"检查 {obj} 的落地页与转化链路，转化率偏低。")
        elif metric == "leads":
            suggestions.append(f"检查 {obj} 的落地页与表单，有消耗但未产生线索。")
        elif metric == "cpm":
            suggestions.append(f"关注 {obj} 的流量成本，千次曝光成本偏高。")
        if len(suggestions) >= 3:
            break
    if not suggestions:
        suggestions.append("各项指标在阈值范围内，保持当前投放节奏并持续观察。")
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


def _time_note(state: AgentState) -> str:
    if state.get("time_matched", True):
        return ""
    return "> 未识别到明确时间范围，默认按最近 7 天统计。\n\n"


def _period_markdown(changes: list[dict]) -> str:
    lines = ["| 指标 | 对象 | 上期 | 本期 | 变化 |", "| --- | --- | --- | --- | --- |"]
    for item in changes:
        metric = item.get("metric", "")
        lines.append(
            f"| {item.get('metric_name')} | {item.get('object')} | "
            f"{_fmt(item.get('previous'), metric)} | {_fmt(item.get('current'), metric)} | "
            f"{item.get('change', 0) * 100:+.1f}% |"
        )
    return "\n".join(lines)


def _compose_report(
    conclusion: str,
    rows: list[dict],
    columns: list[str],
    anomalies: list[dict],
    suggestions: list[str],
    period_changes: list[dict] | None = None,
) -> str:
    suggestion_md = "\n".join(f"- {item}" for item in suggestions)
    period_section = ""
    if period_changes:
        period_section = f"## 环比\n{_period_markdown(period_changes)}\n\n"
    return (
        f"## 结论\n{conclusion}\n\n"
        f"## 核心数据\n{_table_markdown(rows, columns)}\n\n"
        f"{period_section}"
        f"## 异常提醒\n{_anomaly_markdown(anomalies)}\n\n"
        f"## 建议\n{suggestion_md}\n"
    )


def _fallback_report(state: AgentState) -> str:
    rows = state.get("rows", [])
    columns = state.get("columns", [])
    anomalies = state.get("anomalies", [])

    if not rows:
        return _time_note(state) + _threshold_note(state) + (
            "## 结论\n未查询到符合条件的数据。\n\n"
            "## 核心数据\n_无数据_\n\n"
            "## 异常提醒\n无\n\n"
            "## 建议\n"
            "- 确认时间范围是否覆盖投放数据。\n"
            "- 检查计划状态是否为 running。\n"
        )

    return _time_note(state) + _threshold_note(state) + _compose_report(
        _template_conclusion(rows, anomalies, bool(state.get("truncated", False))),
        rows,
        columns,
        anomalies,
        _suggestions(anomalies),
        state.get("period_changes", []),
    )


def gen_report_node(state: AgentState) -> dict:
    started = time.perf_counter()
    rows = state.get("rows", [])
    columns = state.get("columns", [])
    anomalies = state.get("anomalies", [])

    if llm_client.available and rows and not _eval_fast():
        try:
            data = json.dumps(rows[:30], ensure_ascii=False, default=str)
            anomaly_data = json.dumps(anomalies[:10], ensure_ascii=False, default=str)
            raw = llm_client.chat(
                "你是短视频投放数据分析师，只输出 JSON。",
                render_prompt(
                    "gen_report",
                    question=state.get("question", ""),
                    sql=state.get("sql", ""),
                    data=data,
                    anomalies=anomaly_data,
                ),
                json_mode=True,
                temperature=0.2,
                max_tokens=500,
            )
            insight = extract_json(raw)
            conclusion = str(insight.get("conclusion", "")).strip()
            suggestions = [
                str(item).strip()
                for item in (insight.get("suggestions") or [])
                if str(item).strip()
            ][:3]
            if conclusion and suggestions:
                return {
                    "report": _time_note(state)
                    + _threshold_note(state)
                    + _compose_report(
                        conclusion,
                        rows,
                        columns,
                        anomalies,
                        suggestions,
                        state.get("period_changes", []),
                    ),
                    "trace": _append_trace(
                        state, "gen_report", started, "llm", source="llm", tokens=_usage()
                    ),
                }
            note = "LLM 返回字段不完整，模板降级"
        except Exception as exc:
            note = f"LLM 日报生成失败，模板降级：{exc}"
    elif _eval_fast():
        note = "评估快速模式：跳过 LLM 日报生成"
    else:
        note = "未调用 LLM 或结果为空，使用模板"

    return {
        "report": _fallback_report(state),
        "trace": _append_trace(
            state, "gen_report", started, "template", source="template", note=note
        ),
    }


# ---------------------------------------------------------------- trace_log
def trace_log_node(state: AgentState) -> dict:
    started = time.perf_counter()
    settings = get_settings()
    record = {
        "request_id": state.get("request_id", ""),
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
        "truncated": bool(state.get("truncated", False)),
        "time_matched": bool(state.get("time_matched", True)),
        "model": settings.llm_model,
        "latency_ms": round((time.time() - state.get("started_at", time.time())) * 1000, 2),
        "report": state.get("report", ""),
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
