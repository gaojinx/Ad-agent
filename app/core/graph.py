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
from app.core import context as context_store
from app.core.state import AgentState


def route_intent(state: AgentState) -> str:
    intent = state.get("intent")
    if intent == "unsafe":
        return "reject"
    if state.get("action_type"):
        return "action"
    if intent == "out_of_scope":
        # 乱码/缺指标/模型不可用时节点内部会退回拒答
        return "general_answer"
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


def route_gen_sql(state: AgentState) -> str:
    """合并意图与生成后，域外/危险问题不再进入 SQL 校验链。"""
    if state.get("intent") == "out_of_scope" and not state.get("sql"):
        return "general_answer"
    if state.get("intent") == "unsafe" and not state.get("sql"):
        return "reject"
    return "validate_sql"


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
    builder.add_node("general_answer", nodes.general_answer_node)
    builder.add_node("action", nodes.action_node)
    builder.add_node("trace_log", nodes.trace_log_node)

    builder.set_entry_point("intent")
    builder.add_conditional_edges(
        "intent",
        route_intent,
        {
            "reject": "reject",
            "general_answer": "general_answer",
            "action": "action",
            "answer_attachment": "answer_attachment",
            "retrieve_meta": "retrieve_meta",
        },
    )
    builder.add_edge("answer_attachment", "trace_log")
    builder.add_edge("general_answer", "trace_log")
    builder.add_edge("action", "trace_log")
    builder.add_edge("retrieve_meta", "gen_sql")
    builder.add_conditional_edges(
        "gen_sql",
        route_gen_sql,
        {"validate_sql": "validate_sql", "reject": "reject", "general_answer": "general_answer"},
    )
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
    history: list[dict[str, Any]] | None = None,
    context_summary: str = "",
    context_hint: str = "",
    inherited_date_range: list[str] | None = None,
) -> AgentState:
    return {
        "request_id": request_id,
        "session_id": session_id,
        "question": question,
        "original_question": original_question or question,
        "skill_name": "",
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
        "date_start": "",
        "date_end": "",
        "truncated": False,
        "data_warning": "",
        "boundary_message": "",
        "history": history or [],
        "context_summary": context_summary,
        "context_hint": context_hint,
        # 追问可继承的上一轮时间范围（ISO 日期对），本轮带时间时不生效
        "inherited_date_range": list(inherited_date_range or []),
        "report": "",
        "trace": [],
    }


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


def _intent_title(result: dict[str, Any]) -> str:
    """拒答场景的用户可见标题：由后端统一措辞，避免前端写死生硬文案。"""
    if result.get("invalid_question"):
        return "没太看懂这个问题"
    intent = result.get("intent")
    if intent == "out_of_scope":
        return "这个问题不在投放分析范围内"
    if intent == "unsafe":
        return "该请求已被拦截"
    return ""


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
        "intent_title": result.get("reply_title") or _intent_title(result),
        "invalid_question": bool(result.get("invalid_question", False)),
        "clarify_question": bool(result.get("clarify_question", False)),
        "general_answer": bool(result.get("general_answer", False)),
        "action_type": result.get("action_type", ""),
        "action_name": result.get("action_name", ""),
        "skill": result.get("skill_name", ""),
        "sql": result.get("sql", ""),
        "sql_valid": result.get("sql_valid", False),
        "validate_msg": result.get("validate_msg", ""),
        "retry_count": result.get("retry_count", 0),
        "columns": columns,
        "column_meta": meta_store.build_column_meta(columns),
        "rows": rows,
        "row_count": len(rows),
        "truncated": bool(result.get("truncated", False)),
        "data_warning": result.get("data_warning", ""),
        "exec_error": bool(result.get("exec_error", False)),
        "anomalies": _public_anomalies(result.get("anomalies", [])),
        "period_changes": result.get("period_changes", []),
        "time_matched": bool(result.get("time_matched", True)),
        "date_start": result.get("date_start", ""),
        "date_end": result.get("date_end", ""),
        "report": result.get("report", ""),
        "latency_ms": result.get("latency_ms"),
        "model": get_settings().llm_model,
        "created_at": result.get("created_at")
        or datetime.now().isoformat(timespec="seconds"),
        "trace": _public_trace(result.get("trace", [])),
    }


def _prepare_context(
    original: str, session_id: str | None
) -> tuple[context_store.ResolvedQuestion, list[dict[str, Any]], str]:
    """加载会话上下文：追问改写 + 历史消息 + 摘要。"""
    context = context_store.load(session_id)
    resolved = context_store.resolve_question(context, original)
    history, summary = context_store.build_history(context)
    return resolved, history, summary


def _inherited_range(resolved: context_store.ResolvedQuestion) -> list[str]:
    """从解析槽位取可继承的时间范围；本轮显式给时间时 gen_sql 不会采用。"""
    slot = resolved.slots.get("time") if isinstance(resolved.slots, dict) else None
    if isinstance(slot, dict) and slot.get("start") and slot.get("end"):
        return [str(slot["start"]), str(slot["end"])]
    return []


def _finalize(
    result: dict[str, Any],
    question: str,
    request_id: str,
    session_id: str | None,
    started: float,
    resolved: context_store.ResolvedQuestion | None = None,
) -> dict[str, Any]:
    result["request_id"] = request_id
    result["question"] = question
    result["session_id"] = session_id
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
    result["created_at"] = datetime.now().isoformat(timespec="seconds")
    slots = dict(resolved.slots) if resolved else {}
    time_slot = slots.get("time")
    if (
        isinstance(time_slot, dict)
        and result.get("date_start")
        and result.get("date_end")
    ):
        # 以 gen_sql 实际生效的区间回写时间槽位，保证追问继承与首轮口径一致
        slots["time"] = {
            **time_slot,
            "start": str(result["date_start"]),
            "end": str(result["date_end"]),
        }
    context_store.record_turn(
        session_id,
        question=question,
        rewritten=resolved.question if resolved else question,
        answer=result.get("report", ""),
        sql=result.get("sql", ""),
        intent=result.get("intent", ""),
        slots=slots,
        mode=resolved.mode if resolved else "standalone",
    )
    # 后台从成功对话中沉淀技能，不阻塞本次响应
    try:
        from app.skills.learner import schedule_learn

        schedule_learn(
            question=question,
            sql=result.get("sql", ""),
            report=result.get("report", ""),
            rows=result.get("rows", []),
            skill_name=result.get("skill_name", ""),
        )
    except Exception:
        pass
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
    resolved, history, context_summary = _prepare_context(original, session_id)
    attachment_context, attachment_names = (
        attachments.build_attachment_context(attachment_ids) if attachment_ids else ("", [])
    )

    started = time.perf_counter()
    result = get_graph().invoke(
        _initial_state(
            resolved.question,
            request_id,
            session_id,
            attachment_context,
            attachment_names,
            original_question=original,
            history=history,
            context_summary=context_summary,
            context_hint=resolved.hint,
            inherited_date_range=_inherited_range(resolved),
        )
    )
    return _finalize(result, original, request_id, session_id, started, resolved)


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
    resolved, history, context_summary = _prepare_context(original, session_id)
    attachment_context, attachment_names = (
        attachments.build_attachment_context(attachment_ids) if attachment_ids else ("", [])
    )

    started = time.perf_counter()
    initial = _initial_state(
        resolved.question,
        request_id,
        session_id,
        attachment_context,
        attachment_names,
        original_question=original,
        history=history,
        context_summary=context_summary,
        context_hint=resolved.hint,
        inherited_date_range=_inherited_range(resolved),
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
        _finalize(final, original, request_id, session_id, started, resolved)
    )}
