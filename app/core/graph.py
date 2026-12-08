"""LangGraph 状态机构图与入口。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from functools import lru_cache
from typing import Any

from langgraph.graph import END, StateGraph

from app.config import get_settings
from app.core import attachments, meta_store, nodes
from app.core import session as session_store
from app.core.state import AgentState


def route_intent(state: AgentState) -> str:
    if state.get("intent") != "in_scope":
        return "reject"
    if state.get("attachment_context"):
        return "answer_attachment"
    return "retrieve_meta"


def route_validate(state: AgentState) -> str:
    if state.get("boundary_message"):
        return "reject"
    if state.get("sql_valid"):
        return "execute_sql"
    if int(state.get("retry_count", 0)) <= nodes.effective_max_retry():
        return "gen_sql"
    return "reject"


def route_execute(state: AgentState) -> str:
    if not state.get("exec_error"):
        return "check_result"
    if int(state.get("retry_count", 0)) <= nodes.effective_max_retry():
        return "gen_sql"
    return "reject"


def route_check(state: AgentState) -> str:
    if state.get("result_ok", True):
        return "gen_report"
    if int(state.get("retry_count", 0)) <= nodes.effective_max_retry():
        return "gen_sql"
    return "gen_report"


def build_graph():
    builder = StateGraph(AgentState)

    builder.add_node("intent", nodes.intent_node)
    builder.add_node("answer_attachment", nodes.attachment_answer_node)
    builder.add_node("retrieve_meta", nodes.retrieve_meta_node)
    builder.add_node("gen_sql", nodes.gen_sql_node)
    builder.add_node("validate_sql", nodes.validate_sql_node)
    builder.add_node("execute_sql", nodes.execute_sql_node)
    builder.add_node("check_result", nodes.check_result_node)
    builder.add_node("gen_report", nodes.gen_report_node)
    builder.add_node("reject", nodes.reject_node)
    builder.add_node("trace_log", nodes.trace_log_node)

    builder.set_entry_point("intent")
    builder.add_conditional_edges(
        "intent",
        route_intent,
        {
            "reject": "reject",
            "answer_attachment": "answer_attachment",
            "retrieve_meta": "retrieve_meta",
        },
    )
    builder.add_edge("answer_attachment", "trace_log")
    builder.add_edge("retrieve_meta", "gen_sql")
    builder.add_edge("gen_sql", "validate_sql")
    builder.add_conditional_edges(
        "validate_sql",
        route_validate,
        {"execute_sql": "execute_sql", "gen_sql": "gen_sql", "reject": "reject"},
    )
    builder.add_conditional_edges(
        "execute_sql",
        route_execute,
        {"check_result": "check_result", "gen_sql": "gen_sql", "reject": "reject"},
    )
    builder.add_conditional_edges(
        "check_result",
        route_check,
        {"gen_report": "gen_report", "gen_sql": "gen_sql"},
    )
    builder.add_edge("gen_report", "trace_log")
    builder.add_edge("reject", "trace_log")
    builder.add_edge("trace_log", END)

    return builder.compile()


@lru_cache
def get_graph():
    return build_graph()


def _initial_state(
    question: str,
    request_id: str,
    session_id: str | None,
    attachment_context: str = "",
    attachment_names: list[str] | None = None,
    original_question: str | None = None,
) -> AgentState:
    return {
        "request_id": request_id,
        "session_id": session_id,
        "question": question,
        "original_question": original_question or question,
        "started_at": time.time(),
        "attachment_context": attachment_context,
        "attachment_names": attachment_names or [],
        "intent": "",
        "meta_context": [],
        "sql": "",
        "sql_valid": False,
        "validate_msg": "",
        "retry_count": 0,
        "exec_error": False,
        "result_ok": True,
        "rows": [],
        "columns": [],
        "anomalies": [],
        "period_changes": [],
        "time_matched": True,
        "truncated": False,
        "boundary_message": "",
        "report": "",
        "trace": [],
    }


COLUMN_LABELS = {
    "stat_date": "日期",
    "plan_id": "计划ID",
    "plan_name": "计划名称",
    "channel": "渠道",
    "creative_id": "创意ID",
    "creative_title": "创意标题",
    "title": "创意标题",
    "cost": "消耗",
    "impression": "曝光量",
    "click": "点击量",
    "leads": "线索数",
    "conversion": "转化数",
    "revenue": "成交金额",
    "budget": "预算",
    "status": "状态",
    "start_date": "开始日期",
    "end_date": "结束日期",
    "created_at": "创建时间",
    "video_type": "创意类型",
    "duration_sec": "时长(秒)",
    "cpl": "线索成本",
    "ctr": "点击率",
    "cvr": "转化率",
    "cpm": "千次曝光成本",
    "roi": "投产比",
}
_CURRENCY_COLUMNS = {"cost", "revenue", "budget", "cpl", "cpm"}
_PERCENT_COLUMNS = {"ctr", "cvr"}
_DATE_COLUMNS = {"stat_date", "start_date", "end_date", "created_at"}


def _column_meta(columns: list[str]) -> list[dict[str, Any]]:
    """按后端元信息生成列头，避免前端只能显示英文原始列名。"""
    metrics = meta_store.load_metrics_config()
    meta: list[dict[str, Any]] = []
    for column in columns:
        key = str(column)
        lowered = key.lower()
        metric = metrics.get(lowered, {})
        label = COLUMN_LABELS.get(lowered) or metric.get("display_name") or key
        if lowered in _PERCENT_COLUMNS:
            item = {"key": key, "label": label, "type": "percent", "precision": 2}
        elif lowered in _CURRENCY_COLUMNS:
            item = {"key": key, "label": label, "type": "currency", "precision": 2}
        elif lowered in _DATE_COLUMNS:
            item = {"key": key, "label": label, "type": "date"}
        elif lowered == "roi":
            item = {"key": key, "label": label, "type": "number", "precision": 2}
        elif lowered in {"plan_id", "creative_id", "leads", "impression", "click", "conversion"}:
            item = {"key": key, "label": label, "type": "number", "precision": 0}
        else:
            item = {"key": key, "label": label, "type": "string"}
        meta.append(item)
    return meta


def _public_trace(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """内部 trace（elapsed_ms/summary）映射为前端契约 {node,status,duration_ms,...}。"""
    result: list[dict[str, Any]] = []
    for entry in trace:
        summary = str(entry.get("summary", ""))
        status = entry.get("status")
        if not status:
            if summary.startswith("skipped") or summary == "skipped":
                status = "skipped"
            elif entry.get("node") in {"reject"} or summary in {"fail", "error"}:
                status = "failed"
            else:
                status = "success"
        item: dict[str, Any] = {
            "node": entry.get("node", ""),
            "status": status,
            "duration_ms": entry.get("duration_ms", entry.get("elapsed_ms", 0)),
            "summary": summary,
        }
        tokens = entry.get("tokens")
        if isinstance(tokens, dict):
            item["tokens"] = {
                "prompt": int(tokens.get("prompt_tokens", tokens.get("prompt", 0)) or 0),
                "completion": int(
                    tokens.get("completion_tokens", tokens.get("completion", 0)) or 0
                ),
            }
        result.append(item)
    return result


def _public_anomalies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in items:
        merged = dict(item)
        # 前端契约使用 metric_label/ratio，保留旧键兼容
        merged.setdefault("metric_label", item.get("metric_name", item.get("metric", "")))
        merged.setdefault("ratio", item.get("deviation"))
        result.append(merged)
    return result


def public_response(result: dict[str, Any]) -> dict[str, Any]:
    rows = result.get("rows", [])
    columns = result.get("columns", [])
    return {
        "request_id": result.get("request_id"),
        "session_id": result.get("session_id"),
        "question": result.get("question"),
        "attachments": result.get("attachment_names", []),
        "intent": result.get("intent"),
        "intent_reason": result.get("intent_reason", ""),
        "sql": result.get("sql", ""),
        "sql_valid": result.get("sql_valid", False),
        "validate_msg": result.get("validate_msg", ""),
        "retry_count": result.get("retry_count", 0),
        "columns": columns,
        "column_meta": _column_meta(columns),
        "rows": rows,
        "row_count": len(rows),
        "truncated": bool(result.get("truncated", False)),
        "anomalies": _public_anomalies(result.get("anomalies", [])),
        "period_changes": result.get("period_changes", []),
        "report": result.get("report", ""),
        "latency_ms": result.get("latency_ms"),
        "model": get_settings().llm_model,
        "created_at": result.get("created_at")
        or datetime.now().isoformat(timespec="seconds"),
        "trace": _public_trace(result.get("trace", [])),
    }


def _finalize(
    result: dict[str, Any],
    question: str,
    request_id: str,
    session_id: str | None,
    started: float,
) -> dict[str, Any]:
    result["request_id"] = request_id
    result["question"] = question
    result["session_id"] = session_id
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
    result["created_at"] = datetime.now().isoformat(timespec="seconds")
    session_store.append_turn(
        session_id, question, result.get("sql", ""), result.get("columns", [])
    )
    return result


def run_agent(
    question: str,
    request_id: str | None = None,
    session_id: str | None = None,
    attachment_ids: list[str] | None = None,
) -> dict[str, Any]:
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")

    request_id = request_id or uuid.uuid4().hex[:12]
    session_id = session_id or None
    effective = session_store.compose_question(session_id, original)
    attachment_context, attachment_names = (
        attachments.build_attachment_context(attachment_ids) if attachment_ids else ("", [])
    )

    started = time.perf_counter()
    result = get_graph().invoke(
        _initial_state(
            effective,
            request_id,
            session_id,
            attachment_context,
            attachment_names,
            original_question=original,
        )
    )
    return _finalize(result, original, request_id, session_id, started)


def stream_agent(
    question: str,
    request_id: str | None = None,
    session_id: str | None = None,
    attachment_ids: list[str] | None = None,
):
    """按节点流式产出事件，最后给出与 /chat 一致的完整响应。"""
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")

    request_id = request_id or uuid.uuid4().hex[:12]
    session_id = session_id or None
    effective = session_store.compose_question(session_id, original)
    attachment_context, attachment_names = (
        attachments.build_attachment_context(attachment_ids) if attachment_ids else ("", [])
    )

    started = time.perf_counter()
    initial = _initial_state(
        effective,
        request_id,
        session_id,
        attachment_context,
        attachment_names,
        original_question=original,
    )
    final: dict[str, Any] = dict(initial)
    seen = 0

    for snapshot in get_graph().stream(initial, stream_mode="values"):
        final = dict(snapshot)
        trace = snapshot.get("trace", [])
        for entry in trace[seen:]:
            yield {
                "type": "node",
                **_public_trace([entry])[0],
                "sql": snapshot.get("sql", ""),
                "row_count": len(snapshot.get("rows", [])),
                "anomaly_count": len(snapshot.get("anomalies", [])),
            }
        seen = len(trace)

    yield {"type": "done", "response": public_response(
        _finalize(final, original, request_id, session_id, started)
    )}
