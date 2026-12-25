"""报告生成节点（从 nodes.py 拆分）：证据装配、模板/模型报告与追踪日志。

模板兜底报告在模型不可用时保证确定性输出；与 nodes.py 共享的解析助手通过
节点模块惰性取用（兼容测试对 nodes.xxx 的 monkeypatch），``gen_report_node``
等对外仍由 nodes.py 再导出。
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any

from app.config import get_settings
from app.core import (
    answer_cache,
    knowledge,
    meta_store,
    stream_bus,
    targets,
)
from app.core import baselines as baseline_store
from app.core import corrections as correction_store
from app.core import feedback as feedback_store
from app.core import memory as memory_store
from app.core.anomalies import format_metric_value, sample_requirement
from app.core.llm import extract_json_any, render_prompt
from app.core.state import AgentState

logger = logging.getLogger(__name__)


def _nodes_mod():
    """取 nodes 模块；模块尚未加载完成时返回 None。"""
    return sys.modules.get("app.core.nodes")


class _CompatLlmClient:
    """代理 llm_client：优先取 nodes.llm_client（测试 monkeypatch 兼容），否则用 core 默认实例。"""

    def __getattr__(self, name: str) -> Any:
        nodes_mod = _nodes_mod()
        target = getattr(nodes_mod, "llm_client", None) if nodes_mod is not None else None
        if target is None:
            from app.core.llm import llm_client as target
        return getattr(target, name)


llm_client = _CompatLlmClient()




# ---------------------------------------------------------------- 共享助手包装（优先走 nodes 模块，兼容测试 monkeypatch）
def _append_trace(*args: Any, **kwargs: Any) -> Any:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_append_trace", None) if nodes_mod is not None else None
    if target is None:
        raise RuntimeError("nodes._append_trace 不可用")
    return target(*args, **kwargs)


def _answer_model_patch() -> dict[str, dict]:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_answer_model_patch", None) if nodes_mod is not None else None
    return target() if target is not None else {}


def _answer_system(prompt: str) -> str:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_answer_system", None) if nodes_mod is not None else None
    return target(prompt) if target is not None else prompt


def _reasoning_patch() -> dict[str, dict]:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_reasoning_patch", None) if nodes_mod is not None else None
    return target() if target is not None else {}


def _usage() -> dict[str, int]:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_usage", None) if nodes_mod is not None else None
    return target() if target is not None else {}


def _llm_meta_note() -> str:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_llm_meta_note", None) if nodes_mod is not None else None
    return target() if target is not None else ""


def _llm_reply(*args: Any, **kwargs: Any) -> Any:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_llm_reply", None) if nodes_mod is not None else None
    if target is None:
        raise RuntimeError("nodes._llm_reply 不可用")
    return target(*args, **kwargs)


def _canonical_column(name: str) -> str:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_canonical_column", None) if nodes_mod is not None else None
    return target(name) if target is not None else str(name).strip().lower()


def _current_question(state: AgentState) -> str:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_current_question", None) if nodes_mod is not None else None
    if target is not None:
        return target(state)
    return str(state.get("original_question") or state.get("question") or "")


def _display_object(value: Any) -> str:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_display_object", None) if nodes_mod is not None else None
    return target(value) if target is not None else str(value)


def _eval_fast() -> bool:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_eval_fast", None) if nodes_mod is not None else None
    return bool(target()) if target is not None else False


def _resolve_thinking(state: AgentState) -> tuple[str, str]:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_resolve_thinking", None) if nodes_mod is not None else None
    if target is not None:
        return target(state)
    return "fast", ""


def _threshold_note(state: AgentState) -> str:
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_threshold_note", None) if nodes_mod is not None else None
    return target(state) if target is not None else ""


def _local_override(name: str):
    """nodes 模块上被测试替换过的同名函数（不是本模块包装函数本身时返回它）。"""
    nodes_mod = _nodes_mod()
    if nodes_mod is None:
        return None
    target = getattr(nodes_mod, name, None)
    own = globals().get(name)
    if target is not None and target is not own:
        return target
    return None


def _answer_shape(state: AgentState) -> str:
    fn = _local_override("_answer_shape")
    return fn(state) if fn is not None else _answer_shape_impl(state)


def _shape_brief(shape: str, state: AgentState) -> str:
    fn = _local_override("_shape_brief")
    return fn(shape, state) if fn is not None else _shape_brief_impl(shape, state)


def _report_visible_limit(state: AgentState) -> int:
    fn = _local_override("_report_visible_limit")
    return fn(state) if fn is not None else _report_visible_limit_impl(state)


def _data_scope_note(state: AgentState, visible_limit: int | None = None) -> str:
    fn = _local_override("_data_scope_note")
    if fn is not None:
        if visible_limit is None:
            return fn(state)
        return fn(state, visible_limit)
    return _data_scope_note_impl(state, visible_limit)


def _field_legend(columns: list[str]) -> str:
    fn = _local_override("_field_legend")
    return fn(columns) if fn is not None else _field_legend_impl(columns)


def _previous_answer_opening(state: AgentState) -> str:
    fn = _local_override("_previous_answer_opening")
    return fn(state) if fn is not None else _previous_answer_opening_impl(state)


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


def _ranking_metrics():
    nodes_mod = _nodes_mod()
    target = getattr(nodes_mod, "_RANKING_METRICS", None) if nodes_mod is not None else None
    return target if target is not None else _RANKING_METRICS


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
    for word, metric in _ranking_metrics():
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


def _answer_shape_impl(state: AgentState) -> str:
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


def _shape_brief_impl(shape: str, state: AgentState) -> str:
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


def _previous_answer_opening_impl(state: AgentState) -> str:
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


def _field_legend_impl(columns: list[str]) -> str:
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


def _report_visible_limit_impl(state: AgentState) -> int:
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


def _data_scope_note_impl(state: AgentState, visible_limit: int | None = None) -> str:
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
        correction_note = correction_store.prompt_block(
            state.get("correction_rules"),
            "gen_report",
            current_question,
            request_id="",
        )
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
            preferences=f"{user_preferences}\n{correction_note}".strip(),
            knowledge_names=knowledge_names,
            columns=[str(col) for col in columns],
        )
        if cache_enabled:
            cached = answer_cache.get(cache_fp, cache_q)
            if cached and cached.get("report"):
                cached_report = str(cached["report"])
                cached_shape = str(cached.get("shape") or shape)
                if correction_note:
                    # 缓存的答案同样受纠错规则约束：补记本轮命中的规则与“已应用”摘要
                    correction_store.prompt_block(
                        state.get("correction_rules"),
                        "gen_report",
                        current_question,
                        request_id=str(state.get("request_id") or ""),
                    )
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
        rule_retry_hint = ""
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
                    if rule_retry_hint:
                        prompt_question += rule_retry_hint
                    elif ranking_retry_hint:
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
                live_correction_note = correction_store.prompt_block(
                    state.get("correction_rules"),
                    "gen_report",
                    current_question,
                    request_id=str(state.get("request_id") or ""),
                )
                if live_correction_note:
                    report_prompt += "\n\n" + live_correction_note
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
                report_rule_issue = (
                    correction_store.report_rule_violation(
                        answer, state.get("correction_rules"), "gen_report"
                    )
                    if answer
                    else ""
                )
                answer_rewritten = False
                if report_rule_issue and attempt == 0:
                    rule_retry_hint = (
                        "\n\n（上一次回答违反纠错规则："
                        f"{report_rule_issue}。本次必须严格遵守上方[纠错规则]，"
                        "重新输出完整 JSON，answer 不得再次违反。）"
                    )
                    note = f"LLM 回答违反纠错规则，已重试：{report_rule_issue}"
                else:
                    if report_rule_issue:
                        guarded = correction_store.apply_report_rules(
                            answer, state.get("correction_rules"), "gen_report"
                        )
                        answer_rewritten = guarded != answer
                        answer = guarded
                        note = f"LLM 回答仍违反纠错规则，已按规则自动修正：{report_rule_issue}"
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
                        if answer_rewritten:
                            # 流式阶段已输出原始表格，修正后重置并重发合规正文，避免前后不一致
                            stream_bus.reset()
                            stream_bus.content(report_prefix + answer)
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
                                note=note,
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

    # Prometheus 指标：LLM 用量、SQL 结果与 Agent 意图分布（失败不影响主流程）
    try:
        from app.core import metrics as prom

        prom.record_llm_tokens(
            int(usage.get("prompt_tokens", 0) or 0),
            int(usage.get("completion_tokens", 0) or 0),
        )
        if state.get("sql"):
            prom.record_sql("valid" if state.get("sql_valid") else "invalid")
        if state.get("exec_error"):
            prom.record_sql("error")
        prom.record_agent(str(state.get("intent") or "unknown"))
        if state.get("exec_error"):
            prom.record_agent("error")
    except Exception:  # noqa: BLE001 - 指标失败不能影响回答
        pass

    from app.core.observability import send_langfuse_trace

    if send_langfuse_trace(record):
        note = f"{note}; langfuse sent"

    return {
        "trace": _append_trace(state, "trace_log", started, note),
    }


