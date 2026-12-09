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
from app.core import db, freshness, meta_store
from app.core.actions import detect_action
from app.core.anomalies import (
    check_metric_consistency,
    detect_anomalies,
    format_metric_value,
)
from app.core.llm import extract_json_any, llm_client, render_prompt
from app.core.sql_guard import validate_sql
from app.core.state import AgentState
from app.core.time_range import (
    find_time_expression,
    resolve_date_range_detail,
    to_sql_filter,
)
from app.skills import select_skill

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
    return [*state.get("trace", []), entry]


def _usage() -> dict[str, int]:
    return dict(llm_client.last_usage)


def _llm_meta_note() -> str:
    """LLM 失败降级时附带最近一次响应的元信息，便于定位截断/空内容原因。"""
    meta = getattr(llm_client, "last_meta", None) or {}
    parts = [f"{key}={value}" for key, value in meta.items() if value not in (None, "")]
    return f"（{', '.join(parts)}）" if parts else ""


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
        # 1~2 位数字可能是“12 号/12 月”这类时间，交给追问澄清；更长的数字按乱码处理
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

    action = detect_action(question)
    if action is not None:
        return {
            "intent": "in_scope",
            "action_type": action.type,
            "action_question": action.question,
            "action_frequency": action.frequency,
            "action_time": action.time,
            "action_weekday": action.weekday,
            "trace": _append_trace(state, "intent", started, f"action:{action.type}"),
        }

    if state.get("attachment_context"):
        return {
            "intent": "in_scope",
            "intent_reason": "携带附件，进入文件问答",
            "trace": _append_trace(state, "intent", started, "attachment"),
        }

    # 意图分类不再单独调 LLM：这里只做关键词快筛，范围判定与 SQL 生成合并为一次调用
    if any(keyword in lowered for keyword in DOMAIN_KEYWORDS):
        intent = "in_scope"
        reason = "命中投放域关键词，进入合并生成"
    elif _looks_meaningless(lowered):
        return {
            "intent": "out_of_scope",
            "invalid_question": True,
            "intent_reason": "这段内容不太像一句完整的投放问题",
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
    if intent == "unsafe":
        message = (
            "该请求涉及修改数据或敏感字段，已拦截。\n\n"
            "本 Agent 只执行只读 SELECT 查询，无法删除、更新数据或读取密钥/个人信息。"
        )
    elif state.get("clarify_message"):
        message = state["clarify_message"]
    elif state.get("invalid_question"):
        message = (
            "没太看懂这个问题。\n\n"
            "可以把时间、渠道和指标说具体一点，比如：\n"
            "- 昨天抖音的消耗和线索成本\n"
            "- 最近 7 天线索成本超过 120 元的计划\n"
            "- 上周各渠道的点击率对比"
        )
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
    return {
        "report": message,
        "sql_valid": state.get("sql_valid", False),
        "trace": _append_trace(state, "reject", started, intent, status="failed"),
    }


GENERAL_GUIDANCE = "我平时主要做短视频投放数据分析，想看消耗、线索成本或异常诊断，直接问我就行。"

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
                "name": target[:20],
                "question": target,
                "frequency": frequency,
                "time": time_text,
                "weekday": weekday,
                "enabled": True,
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


def _action_create_skill(state: AgentState, started: float) -> dict:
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

            executed = run_agent(question)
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
        created = create_skill_from_turn(question, sql, answer)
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


def action_node(state: AgentState) -> dict:
    """对话动作：创建技能 / 创建定时任务。"""
    started = time.perf_counter()
    action_type = str(state.get("action_type") or "")
    if action_type == "create_task":
        return _action_create_task(state, started)
    if action_type == "create_skill":
        return _action_create_skill(state, started)
    return _action_result(state, started, "暂不支持这个操作。", ok=False, summary="未知动作")


def general_answer_node(state: AgentState) -> dict:
    """域外问题：正常回答后追加投放分析引导；乱码/缺指标/模型不可用仍走拒答。"""
    started = time.perf_counter()
    if (
        state.get("invalid_question")
        or state.get("clarify_question")
        or not llm_client.available
    ):
        return reject_node(state)

    question = (state.get("original_question") or state.get("question") or "").strip()
    try:
        answer = llm_client.chat(
            system=render_prompt("general_answer"),
            user=question[:500],
            temperature=0.3,
            max_tokens=300,
        ).strip()
    except Exception:
        answer = ""

    if not answer:
        return {
            "report": f"这个问题暂时没能回答出来。\n\n{GENERAL_GUIDANCE}",
            "general_answer": False,
            "sql": "",
            "trace": _append_trace(state, "general_answer", started, "回答失败", status="failed"),
        }

    return {
        "report": f"{answer}\n\n---\n\n{GENERAL_GUIDANCE}",
        "general_answer": True,
        "intent_reason": "已作为通用问题回答",
        "sql": "",
        "time_matched": True,
        "trace": _append_trace(state, "general_answer", started, "通用回答"),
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


def gen_sql_node(state: AgentState) -> dict:
    started = time.perf_counter()
    question = state.get("question", "")
    original = _current_question(state)
    validate_msg = state.get("validate_msg", "")
    start, end, time_matched = _resolve_range_detail(original)
    # 追问未带时间表达时，继承上一轮实际使用的时间范围（来自会话槽位），
    # 避免退回“最近 7 天”把“上周…→抖音里面呢”查成错误区间
    inherited = _range_from_hint(state.get("inherited_date_range"))
    if not time_matched and inherited:
        start, end = inherited
        time_matched = True
    user_thresholds = _extract_user_thresholds(original)
    skill = select_skill(original)
    skill_name = skill.name if skill else ""
    skill_guidance = (
        f"当前技能：{skill.title}\n{skill.guidance}"
        if skill
        else "无（按通用规则处理）"
    )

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
                    skill_guidance=skill_guidance,
                    context_summary=state.get("context_summary") or "无",
                    context_hint=state.get("context_hint") or "无",
                ),
                json_mode=True,
                temperature=0,
                max_tokens=3000,
                history=state.get("history"),
            )
            payload = extract_json_any(raw)
            intent = str(payload.get("intent", "")).strip()
            intent_reason = str(payload.get("intent_reason", "")).strip()
            sql = str(payload.get("sql", "")).strip()
            if intent in {"out_of_scope", "unsafe"}:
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
                return {
                    "intent": "in_scope",
                    "intent_reason": intent_reason,
                    "sql": sql,
                    "validate_msg": "",
                    "exec_error": False,
                    "time_matched": time_matched,
                    "date_start": start.isoformat(),
                    "date_end": end.isoformat(),
                    "user_thresholds": user_thresholds,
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
        "user_thresholds": user_thresholds,
        "skill_name": skill_name,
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
            answer = llm_client.chat(
                "你是短视频投放数据分析师，只基于附件内容回答。",
                render_prompt("attachment_answer", context=context, question=question),
                temperature=0.2,
                max_tokens=1200,
                history=state.get("history"),
            )
            if answer.strip():
                return {
                    "report": answer.strip(),
                    # 文件问答不执行 SQL，标记为通过避免前端误报“校验未通过”
                    "sql_valid": True,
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
        "sql_valid": True,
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
    anomalies = detect_anomalies(rows, thresholds=thresholds)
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
    freshness_note = freshness.check(state.get("date_end")).get("message", "")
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
        "data_warning": freshness_note,
        "trace": _append_trace(state, "check_result", started, summary),
    }
    if replace_result:
        result["rows"] = rows
        result["columns"] = replace_columns
        result["truncated"] = replace_truncated
    return result


# ---------------------------------------------------------------- gen_report
def _suggestions(anomalies: list[dict]) -> list[str]:
    suggestions: list[str] = []
    for item in anomalies:
        metric = item.get("metric")
        obj = _display_object(item.get("object"))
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
    if any(word in text for word in ("创意", "素材", "视频")):
        preferred.extend(("creative_title", "title"))
    if "渠道" in text:
        preferred.append("channel")
    for key in (*preferred, "plan_name", "creative_title", "channel", "stat_date"):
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


def _compose_report(
    answer: str,
    suggestions: list[str],
    period_changes: list[dict] | None = None,
) -> str:
    """面向用户的精简报告：先直接回答，再给建议；明细交给界面表格。"""
    parts = [f"**回答**\n{answer}"]
    period_line = _period_line(period_changes or [])
    if period_line:
        parts.append(f"**环比**\n{period_line}")
    if suggestions:
        items = "\n".join(f"- {item}" for item in suggestions[:2])
        parts.append(f"**建议**\n{items}")
    return "\n\n".join(parts)


def _fallback_report(state: AgentState) -> str:
    rows = state.get("rows", [])
    columns = state.get("columns", [])
    anomalies = state.get("anomalies", [])
    truncated = bool(state.get("truncated", False))

    if not rows:
        return _time_note(state) + _threshold_note(state) + (
            "**回答**\n未查询到符合条件的数据。\n\n"
            "**建议**\n"
            "- 确认时间范围是否覆盖投放数据。\n"
            "- 检查计划状态是否为 running。"
        )

    answer = _metric_answer(
        rows, columns, truncated, _current_question(state)
    ) or _template_conclusion(rows, anomalies, truncated)
    return _time_note(state) + _threshold_note(state) + _compose_report(
        answer,
        _suggestions(anomalies),
        state.get("period_changes", []),
    )


def _data_scope_note(state: AgentState, visible_limit: int = 30) -> str:
    """告知模型结果规模与截断情况，避免在局部数据上冒充全量结论。"""
    total = len(state.get("rows", []))
    parts = [f"共 {total} 行结果"]
    if total > visible_limit:
        parts.append(f"下面只展示前 {visible_limit} 行，结论必须注明仅基于所列行")
    if state.get("truncated"):
        parts.append("查询结果因行数上限被截断，合计只能表述为“所列 N 项”")
    return "；".join(parts) + "。"


def gen_report_node(state: AgentState) -> dict:
    started = time.perf_counter()
    rows = state.get("rows", [])
    anomalies = state.get("anomalies", [])

    if llm_client.available and rows and not _eval_fast():
        try:
            data = json.dumps(rows[:30], ensure_ascii=False, default=str)
            anomaly_data = json.dumps(anomalies[:10], ensure_ascii=False, default=str)
            period_data = json.dumps(
                state.get("period_changes", [])[:5], ensure_ascii=False, default=str
            )
            raw = llm_client.chat(
                "你是短视频投放数据分析师，只输出 JSON。",
                render_prompt(
                    "gen_report",
                    question=state.get("question", ""),
                    data_scope=_data_scope_note(state),
                    data=data,
                    anomalies=anomaly_data,
                    period_changes=period_data or "无",
                ),
                json_mode=True,
                temperature=0.2,
                max_tokens=1200,
                history=state.get("history"),
            )
            insight = extract_json_any(raw)
            answer = str(insight.get("answer") or insight.get("conclusion") or "").strip()
            suggestions = [
                str(item).strip()
                for item in (insight.get("suggestions") or [])
                if str(item).strip()
            ][:2]
            if answer:
                return {
                    "report": _time_note(state)
                    + _threshold_note(state)
                    + _compose_report(
                        answer,
                        suggestions,
                        state.get("period_changes", []),
                        _current_question(state),
                    ),
                    "trace": _append_trace(
                        state, "gen_report", started, "llm", source="llm", tokens=_usage()
                    ),
                }
            note = "LLM 返回字段不完整，模板降级"
        except Exception as exc:
            note = f"LLM 日报生成失败，模板降级：{exc}{_llm_meta_note()}"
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
