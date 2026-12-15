"""LangGraph 状态机构图与入口。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from functools import lru_cache
from typing import Any

from langgraph.graph import END, StateGraph

from app.config import context_budget, get_settings
from app.core import attachments, followups, mcp_hub, meta_store, nodes, project_guide
from app.core import context as context_store
from app.core import memory as memory_store
from app.core.state import AgentState


def _out_of_scope_target(state: AgentState) -> str:
    """域外问题的去向：项目配置/接入类先走配置指引，其余看 MCP 或通用回答。

    乱码/待澄清输入由 mcp_answer_node 内部退回拒答，这里不重复判断。
    """
    question = (
        state.get("normalized_question")
        or state.get("original_question")
        or state.get("question")
        or ""
    )
    if state.get("project_help") or project_guide.is_project_config_question(question):
        return "config_answer"
    try:
        return "mcp_answer" if mcp_hub.mcp_enabled() else "general_answer"
    except Exception:
        return "general_answer"


def route_intent(state: AgentState) -> str:
    intent = state.get("intent")
    if intent == "unsafe":
        return "reject"
    if state.get("action_type"):
        return "action"
    if state.get("data_status"):
        return "data_status"
    if intent == "out_of_scope":
        # 配置/接入类问题即使被理解节点改写，也要走配置指引而不是通用回答
        if state.get("project_help") or project_guide.is_project_config_question(
            state.get("normalized_question")
            or state.get("original_question")
            or state.get("question")
            or ""
        ):
            return "config_answer"
        # 理解节点已把引用/短句补全成明确问句时，直接走通用回答，
        # 不再让外部工具路由改写这轮语义。
        if state.get("understanding_applied"):
            return "general_answer"
        # 乱码/缺指标/模型不可用时节点内部会退回拒答
        return _out_of_scope_target(state)
    if state.get("attachment_context"):
        return "answer_attachment"
    return "retrieve_meta"


def route_understand(state: AgentState) -> str:
    """理解节点只负责“要不要先问清楚”，不需要澄清就继续意图判定。"""
    return "clarify" if state.get("needs_clarification") else "intent"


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
    if state.get("identity_only"):
        return "gen_report"
    if state.get("intent") == "out_of_scope" and not state.get("sql"):
        return _out_of_scope_target(state)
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


_STREAM_NODE_NAMES = {
    "understand",
    "clarify",
    "intent",
    "answer_attachment",
    "retrieve_meta",
    "gen_sql",
    "validate_sql",
    "execute_sql",
    "check_result",
    "gen_report",
    "reject",
    "general_answer",
    "config_answer",
    "mcp_answer",
    "data_status",
    "action",
    "trace_log",
}


def build_graph():
    builder = StateGraph(AgentState)

    builder.add_node("understand", nodes.understand_node)
    builder.add_node("clarify", nodes.clarify_node)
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
    builder.add_node("config_answer", nodes.config_answer_node)
    builder.add_node("mcp_answer", nodes.mcp_answer_node)
    builder.add_node("data_status", nodes.data_status_node)
    builder.add_node("action", nodes.action_node)
    builder.add_node("trace_log", nodes.trace_log_node)

    builder.set_entry_point("understand")
    builder.add_conditional_edges(
        "understand",
        route_understand,
        {"intent": "intent", "clarify": "clarify"},
    )
    builder.add_edge("clarify", "trace_log")
    builder.add_conditional_edges(
        "intent",
        route_intent,
        {
            "reject": "reject",
            "general_answer": "general_answer",
            "config_answer": "config_answer",
            "mcp_answer": "mcp_answer",
            "action": "action",
            "data_status": "data_status",
            "answer_attachment": "answer_attachment",
            "retrieve_meta": "retrieve_meta",
        },
    )
    builder.add_edge("answer_attachment", "trace_log")
    builder.add_edge("general_answer", "trace_log")
    builder.add_edge("config_answer", "trace_log")
    builder.add_edge("mcp_answer", "trace_log")
    builder.add_edge("data_status", "trace_log")
    builder.add_edge("action", "trace_log")
    builder.add_edge("retrieve_meta", "gen_sql")
    builder.add_conditional_edges(
        "gen_sql",
        route_gen_sql,
        {
            "validate_sql": "validate_sql",
            "reject": "reject",
            "general_answer": "general_answer",
            "config_answer": "config_answer",
            "mcp_answer": "mcp_answer",
            "gen_report": "gen_report",
        },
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
    skill_override: str = "",
    user_references: list[dict[str, Any]] | None = None,
    question_source: str = "",
    thinking_mode: str = "",
) -> AgentState:
    return {
        "request_id": request_id,
        "session_id": session_id,
        "question": question,
        "original_question": original_question or question,
        "normalized_question": "",
        "understanding_applied": False,
        "understanding_reason": "",
        "needs_clarification": False,
        "clarification_question": "",
        "question_source": question_source or "",
        "thinking_mode": str(thinking_mode or "fast").strip().lower()
        if str(thinking_mode or "").strip().lower() in {"fast", "deep", "auto"}
        else "fast",
        # 实际执行模式由作答节点按数据判定后回写；这里先给保守默认
        "thinking_resolved": "deep"
        if str(thinking_mode or "").strip().lower() == "deep"
        else "fast",
        "thinking_reason": "",
        "skill_name": "",
        "skill_override": skill_override or "",
        "user_references": user_references or [],
        "started_at": time.time(),
        "attachment_context": attachment_context,
        "attachment_names": attachment_names or [],
        "mcp_server": "",
        "mcp_tool": "",
        "intent": "",
        "meta_context": [],
        "sql": "",
        "sql_valid": False,
        "sql_tables": [],
        "validate_msg": "",
        "retry_count": 0,
        "entity_note": "",
        "entity_kind": "",
        "entity_accounts": [],
        "identity_only": False,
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
    if result.get("general_answer"):
        # 通用问题已有正文，前端用「通用回答」徽标；导出标题回退到真实问句
        return ""
    if result.get("invalid_question"):
        return "想确认一下你的意思"
    intent = result.get("intent")
    if intent == "out_of_scope":
        return "这个问题不在投放分析范围内"
    if intent == "unsafe":
        return "该请求已被拦截"
    return ""


def public_response(result: dict[str, Any]) -> dict[str, Any]:
    rows = result.get("rows", [])
    columns = result.get("columns", [])
    if "follow_up" in result:
        follow_up = {
            "prompt": str(result.get("follow_up") or ""),
            "suggestions": result.get("suggestions") or [],
        }
    elif result.get("invalid_question"):
        follow_up = followups.for_invalid(str(result.get("question") or ""))
    else:
        follow_up = followups.build(
            str(result.get("question") or ""),
            intent=str(result.get("intent") or ""),
            report=str(result.get("report") or ""),
            anomalies=result.get("anomalies") or [],
            action_type=str(result.get("action_type") or ""),
        )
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
        "mcp_server": result.get("mcp_server", ""),
        "mcp_tool": result.get("mcp_tool", ""),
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
        "follow_up": follow_up.get("prompt", ""),
        "suggestions": follow_up.get("suggestions", []),
        "latency_ms": result.get("latency_ms"),
        # 如实展示本轮实际作答的模型；兜底接管时置 fallback_used 供前端提示
        "model": str((result.get("answer_model") or {}).get("model") or get_settings().llm_model),
        "answer_profile": str((result.get("answer_model") or {}).get("name") or ""),
        "fallback_used": bool((result.get("answer_model") or {}).get("fallback")),
        # 联网检索结果：ok=True 表示本轮确实取到了外部资料
        "web_lookup": result.get("web_lookup") or {},
        # 回答模式与思考过程：deep/auto 时前端展示可折叠的推理摘要与耗时
        "thinking_mode": result.get("thinking_mode") or "fast",
        "thinking_resolved": result.get("thinking_resolved") or "fast",
        "thinking_reason": result.get("thinking_reason") or "",
        "reasoning": result.get("reasoning") or {},
        "context_meta": result.get("context_meta", {}),
        "created_at": result.get("created_at")
        or datetime.now().isoformat(timespec="seconds"),
        "trace": _public_trace(result.get("trace", [])),
    }


def _prepare_context(
    original: str,
    session_id: str | None,
    context_seed: str = "",
    user_id: str = "",
) -> tuple[context_store.ResolvedQuestion, list[dict[str, Any]], str, dict[str, Any]]:
    """加载会话上下文与用户长期记忆：自动压缩 + 追问改写 + 历史消息 + 摘要。

    context_seed 用于“任务对话续开”：新会话没有历史，但需要继承上一段
    对话的最近上下文；长期记忆按 user_id 召回后一起并入摘要，供后续
    提示词使用，并明确标注仅作背景。
    """
    context, history, summary, context_meta = context_store.prepare_for_prompt(
        session_id, owner_id=user_id or None
    )
    resolved = context_store.resolve_question(context, original)
    limits = context_budget()
    seed_limit = min(2000, max(400, limits["summary_chars"]))
    seed = (context_seed or "").strip()[:seed_limit]
    memory_text, memory_count = memory_store.prompt_for(user_id, original) if user_id else ("", 0)
    parts = [part for part in (memory_text, seed, summary) if part]
    if parts:
        memory_limit = get_settings().memory_max_prompt_chars
        total_limit = min(7000, seed_limit + limits["summary_chars"] + memory_limit)
        summary = "\n\n".join(parts).strip()[:total_limit]
    if seed:
        context_meta = {**context_meta, "seeded": True, "seed_chars": len(seed)}
    if memory_count:
        context_meta = {
            **context_meta,
            "memory_count": memory_count,
            "memory_chars": len(memory_text),
        }
    return resolved, history, summary, context_meta


def _inherited_range(resolved: context_store.ResolvedQuestion) -> list[str]:
    """从解析槽位取可继承的时间范围；本轮显式给时间时 gen_sql 不会采用。"""
    slot = resolved.slots.get("time") if isinstance(resolved.slots, dict) else None
    if isinstance(slot, dict) and slot.get("start") and slot.get("end"):
        return [str(slot["start"]), str(slot["end"])]
    return []


def _attachments_for_turn(
    attachment_ids: list[str] | None,
    session_id: str | None,
    resolved: context_store.ResolvedQuestion,
) -> list[str]:
    """短追问/维度切换没重新上传时，沿用同会话最近一次附件。"""
    if attachment_ids:
        return list(attachment_ids)
    if not session_id or resolved.mode == "standalone":
        return []
    return context_store.last_attachments(session_id)


def _finalize(
    result: dict[str, Any],
    question: str,
    request_id: str,
    session_id: str | None,
    started: float,
    resolved: context_store.ResolvedQuestion | None = None,
    user_id: str = "",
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
        preserve_slots=bool(result.get("general_answer")),
        request_id=request_id,
        owner_id=user_id,
    )
    # 长期记忆只从用户稳定陈述中异步沉淀，不阻塞本次响应
    if user_id:
        memory_store.remember_turn_async(
            user_id,
            question,
            result.get("report", ""),
            session_id=session_id or "",
            request_id=request_id,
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
    # 后台从有数据结果的回答中沉淀行业知识，不阻塞本次响应
    try:
        from app.core.knowledge_learner import schedule_learn as schedule_knowledge_learn

        schedule_knowledge_learn(
            question=question,
            sql=result.get("sql", ""),
            report=result.get("report", ""),
            rows=result.get("rows", []),
        )
    except Exception:
        pass
    return result


def run_agent(
    question: str,
    request_id: str | None = None,
    session_id: str | None = None,
    attachment_ids: list[str] | None = None,
    skill: str | None = None,
    references: list[dict[str, Any]] | None = None,
    source: str | None = None,
    reference_ids: list[str] | None = None,
    context_seed: str = "",
    user_id: str = "",
    thinking_mode: str = "",
) -> dict[str, Any]:
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")

    request_id = request_id or uuid.uuid4().hex[:12]
    session_id = session_id or None
    resolved, history, context_summary, context_meta = _prepare_context(
        original, session_id, context_seed, user_id
    )
    effective_attachments = _attachments_for_turn(attachment_ids, session_id, resolved)
    attachment_context, attachment_names = (
        attachments.build_attachment_context(effective_attachments)
        if effective_attachments
        else ("", [])
    )
    if effective_attachments and attachment_context:
        context_store.remember_attachments(session_id, effective_attachments)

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
            skill_override=skill or "",
            user_references=references or [],
            question_source=(source or "").strip()[:16],
            thinking_mode=thinking_mode,
        )
    )
    result["context_meta"] = context_meta
    return _finalize(result, original, request_id, session_id, started, resolved, user_id)


def stream_agent(
    question: str,
    request_id: str | None = None,
    session_id: str | None = None,
    attachment_ids: list[str] | None = None,
    skill: str | None = None,
    references: list[dict[str, Any]] | None = None,
    source: str | None = None,
    reference_ids: list[str] | None = None,
    context_seed: str = "",
    user_id: str = "",
    thinking_mode: str = "",
):
    """按节点流式产出事件，最后给出与 /chat 一致的完整响应。"""
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")

    request_id = request_id or uuid.uuid4().hex[:12]
    session_id = session_id or None
    resolved, history, context_summary, context_meta = _prepare_context(
        original, session_id, context_seed, user_id
    )
    effective_attachments = _attachments_for_turn(attachment_ids, session_id, resolved)
    attachment_context, attachment_names = (
        attachments.build_attachment_context(effective_attachments)
        if effective_attachments
        else ("", [])
    )
    if effective_attachments and attachment_context:
        context_store.remember_attachments(session_id, effective_attachments)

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
        skill_override=skill or "",
        user_references=references or [],
        question_source=(source or "").strip()[:16],
        thinking_mode=thinking_mode,
    )
    initial["context_meta"] = context_meta
    final: dict[str, Any] = dict(initial)
    seen = 0
    started_nodes: set[str] = set()

    # values 用于取最终业务状态；debug 的 task 事件让前端在节点真正开始时
    # 就能切换“当前步骤”，而不是等节点跑完才一次性出现结果。
    for item in get_graph().stream(initial, stream_mode=["values", "debug"]):
        if isinstance(item, tuple) and len(item) == 2:
            mode, chunk = item
        else:
            mode, chunk = "values", item
        if mode == "debug":
            if not isinstance(chunk, dict) or chunk.get("type") != "task":
                continue
            node_name = (chunk.get("payload") or {}).get("name")
            if node_name in _STREAM_NODE_NAMES and node_name not in started_nodes:
                started_nodes.add(node_name)
                yield {
                    "type": "node_start",
                    "node": node_name,
                    "status": "running",
                    "duration_ms": 0,
                    "summary": "",
                }
            continue
        if not isinstance(chunk, dict):
            continue
        snapshot = chunk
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

    final["context_meta"] = context_meta
    yield {"type": "done", "response": public_response(
        _finalize(final, original, request_id, session_id, started, resolved, user_id)
    )}
