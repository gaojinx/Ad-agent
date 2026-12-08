"""LangGraph 状态机构图与入口。"""

from __future__ import annotations

import time
import uuid
from functools import lru_cache
from typing import Any

from langgraph.graph import END, StateGraph

from app.core import attachments, nodes
from app.core import session as session_store
from app.core.state import AgentState


def route_intent(state: AgentState) -> str:
    if state.get("intent") != "in_scope":
        return "reject"
    if state.get("attachment_context"):
        return "answer_attachment"
    return "retrieve_meta"


def route_validate(state: AgentState) -> str:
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
) -> AgentState:
    return {
        "request_id": request_id,
        "session_id": session_id,
        "question": question,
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
        "report": "",
        "trace": [],
    }


def public_response(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "request_id": result.get("request_id"),
        "session_id": result.get("session_id"),
        "question": result.get("question"),
        "attachments": result.get("attachment_names", []),
        "intent": result.get("intent"),
        "intent_reason": result.get("intent_reason", ""),
        "sql": result.get("sql", ""),
        "sql_valid": result.get("sql_valid", False),
        "retry_count": result.get("retry_count", 0),
        "columns": result.get("columns", []),
        "rows": result.get("rows", []),
        "anomalies": result.get("anomalies", []),
        "period_changes": result.get("period_changes", []),
        "report": result.get("report", ""),
        "latency_ms": result.get("latency_ms"),
        "trace": result.get("trace", []),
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
    session_store.append_turn(session_id, question, result.get("sql", ""))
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
            effective, request_id, session_id, attachment_context, attachment_names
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
        effective, request_id, session_id, attachment_context, attachment_names
    )
    final: dict[str, Any] = dict(initial)
    seen = 0

    for snapshot in get_graph().stream(initial, stream_mode="values"):
        final = dict(snapshot)
        trace = snapshot.get("trace", [])
        for entry in trace[seen:]:
            yield {
                "type": "node",
                **entry,
                "sql": snapshot.get("sql", ""),
                "row_count": len(snapshot.get("rows", [])),
                "anomaly_count": len(snapshot.get("anomalies", [])),
            }
        seen = len(trace)

    yield {"type": "done", "response": public_response(
        _finalize(final, original, request_id, session_id, started)
    )}
