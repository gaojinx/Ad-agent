"""LangGraph 状态机构图与入口。"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime
from functools import lru_cache, wraps
from typing import Any

from langgraph.graph import END, StateGraph

from app.config import context_budget, get_settings
from app.core import attachments, corrections, followups, mcp_hub, meta_store, nodes, project_guide
from app.core import context as context_store
from app.core import memory as memory_store
from app.core.state import AgentState

logger = logging.getLogger("ad_agent.graph")


class AgentBusyError(RuntimeError):
    """同时运行的 Agent 轮数达到上限（AGENT_MAX_CONCURRENCY）。"""


_SLOT_LOCK = threading.Lock()
_AGENT_ACTIVE = 0
_SLOT_ZSET = "ad:agent:slots"


def _acquire_agent_slot() -> Any:
    """占用一个全局并发槽位；已满立即抛 AgentBusyError（接口层转 429）。

    返回值是占用凭证：False=未开启并发限制；True=进程内槽位；"redis:<member>"=Redis 槽位。
    配置 REDIS_URL 后走 Redis 有序集合（score 为占用时间，超租约自动清理，
    进程崩溃不会永久占坑），Web 与独立调度进程共享同一并发上限。
    """
    global _AGENT_ACTIVE
    limit = int(get_settings().agent_max_concurrency or 0)
    if limit <= 0:
        return False
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            now = time.time()
            lease = max(120, int(get_settings().reply_timeout_sec or 0) + 120)
            member = uuid.uuid4().hex
            client.zremrangebyscore(_SLOT_ZSET, 0, now - lease)
            # 先占位再看总数：超限时立刻撤销自己，避免并发占位把别人挤掉
            client.zadd(_SLOT_ZSET, {member: now})
            if int(client.zcard(_SLOT_ZSET)) > limit:
                client.zrem(_SLOT_ZSET, member)
                raise AgentBusyError("当前并发请求已满，请稍后重试")
            return f"redis:{member}"
        except AgentBusyError:
            raise
        except Exception as exc:  # noqa: BLE001 - Redis 异常降级进程内
            logger.warning("Redis 并发槽位不可用，回退进程内：%s", exc)
    with _SLOT_LOCK:
        if _AGENT_ACTIVE >= limit:
            raise AgentBusyError("当前并发请求已满，请稍后重试")
        _AGENT_ACTIVE += 1
        return True


def _release_agent_slot(acquired: Any) -> None:
    global _AGENT_ACTIVE
    if not acquired:
        return
    if isinstance(acquired, str) and acquired.startswith("redis:"):
        from app.core import shared_state

        client = shared_state.get_redis()
        if client is not None:
            try:
                client.zrem(_SLOT_ZSET, acquired.removeprefix("redis:"))
                return
            except Exception as exc:  # noqa: BLE001 - 释放失败由租约过期兜底
                logger.warning("Redis 释放并发槽位失败：%s", exc)
        return
    with _SLOT_LOCK:
        _AGENT_ACTIVE = max(0, _AGENT_ACTIVE - 1)


def active_agent_runs() -> int:
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            return int(client.zcard(_SLOT_ZSET))
        except Exception:  # noqa: BLE001
            pass
    with _SLOT_LOCK:
        return _AGENT_ACTIVE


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
    if state.get("link_urls"):
        return "general_answer"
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
    if state.get("metric_definition"):
        return "general_answer"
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


def _deadline_guard(node_fn):
    """节点边界止损：已过本轮截止时间就不再启动下一个节点。"""

    @wraps(node_fn)
    def wrapped(state, *args, **kwargs):
        deadline = state.get("deadline") if isinstance(state, dict) else None
        if deadline and time.time() > float(deadline):
            raise TimeoutError("reply timeout")
        return node_fn(state, *args, **kwargs)

    return wrapped


def build_graph():
    builder = StateGraph(AgentState)

    # 取数通道装配：
    # - mcp（默认）：经 MCP 网关按数据域调用 query_ad_stat_tool / query_ad_plan_tool /
    #   query_ad_creative_tool / query_imported_data_tool 等数据工具
    # - semantic：经 MCP 网关调用语义报表 query_report_tool 瘦工具
    # 两条通道节点名与 state 键与 NL2SQL 完全一致，路由函数无需感知通道差异。
    from app.core import mcp_data_nodes, semantic_nodes

    channel = str(get_settings().data_channel or "mcp").lower()
    if channel == "semantic":
        retrieve_impl = semantic_nodes.retrieve_reports_node
        gen_impl = semantic_nodes.gen_query_node
        validate_impl = semantic_nodes.validate_query_node
        execute_impl = semantic_nodes.execute_query_node
        logger.info("Agent 取数通道：semantic（经 MCP 网关 → 语义层）")
    elif channel == "mcp":
        retrieve_impl = mcp_data_nodes.retrieve_data_sources_node
        gen_impl = mcp_data_nodes.gen_query_node
        validate_impl = mcp_data_nodes.validate_query_node
        execute_impl = mcp_data_nodes.execute_query_node
        logger.info("Agent 取数通道：mcp（经 MCP 网关 → 数据域工具 → 只读库）")
    else:
        retrieve_impl = nodes.retrieve_meta_node
        gen_impl = nodes.gen_sql_node
        validate_impl = nodes.validate_sql_node
        execute_impl = nodes.execute_sql_node

    builder.add_node("understand", _deadline_guard(nodes.understand_node))
    builder.add_node("clarify", _deadline_guard(nodes.clarify_node))
    builder.add_node("intent", _deadline_guard(nodes.intent_node))
    builder.add_node("answer_attachment", _deadline_guard(nodes.attachment_answer_node))
    builder.add_node("retrieve_meta", _deadline_guard(retrieve_impl))
    builder.add_node("gen_sql", _deadline_guard(gen_impl))
    builder.add_node("validate_sql", _deadline_guard(validate_impl))
    builder.add_node("execute_sql", _deadline_guard(execute_impl))
    builder.add_node("check_result", _deadline_guard(nodes.check_result_node))
    builder.add_node("gen_report", _deadline_guard(nodes.gen_report_node))
    builder.add_node("reject", _deadline_guard(nodes.reject_node))
    builder.add_node("general_answer", _deadline_guard(nodes.general_answer_node))
    builder.add_node("config_answer", _deadline_guard(nodes.config_answer_node))
    builder.add_node("mcp_answer", _deadline_guard(nodes.mcp_answer_node))
    builder.add_node("data_status", _deadline_guard(nodes.data_status_node))
    builder.add_node("action", _deadline_guard(nodes.action_node))
    builder.add_node("trace_log", _deadline_guard(nodes.trace_log_node))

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


# ---------------------------------------------------------------- 单轮超时收口
# 超时说明只讲业务结果（哪些数据 / 结论好了、哪些没好），不向用户直出节点名与执行步骤
# 取数主链路的阶段顺序：用来推断「未完成」环节与预计耗时
_TIMEOUT_PIPELINE = (
    "understand",
    "retrieve_meta",
    "gen_sql",
    "validate_sql",
    "execute_sql",
    "check_result",
    "gen_report",
)

_TIMEOUT_ETA_BY_NODE = {
    "understand": "约 2-5 分钟",
    "retrieve_meta": "约 1-3 分钟",
    "gen_sql": "约 1-3 分钟",
    "validate_sql": "约 1-3 分钟",
    "execute_sql": "约 1-2 分钟",
    "check_result": "约 1-2 分钟",
    "gen_report": "约 1-2 分钟",
    "general_answer": "约 1-2 分钟",
    "config_answer": "约 1-2 分钟",
    "mcp_answer": "约 1-3 分钟",
}
_TIMEOUT_DEFAULT_ETA = "约 2-5 分钟"


def timeout_minutes(timeout_sec: int) -> int:
    return max(1, int(round(float(timeout_sec or 0) / 60.0)))


def timeout_limit_text(timeout_sec: int) -> str:
    """超时上限的口语化写法：1800 → 30 分钟，90 → 1 分 30 秒，30 → 30 秒。"""
    sec = max(1, int(round(float(timeout_sec or 0))))
    if sec >= 60:
        minutes, rest = divmod(sec, 60)
        return f"{minutes} 分钟" if rest == 0 else f"{minutes} 分 {rest} 秒"
    return f"{sec} 秒"


_QUERY_NODES = {
    "retrieve_meta",
    "gen_sql",
    "validate_sql",
    "execute_sql",
    "check_result",
    "gen_report",
}


def _timeout_column_labels(snapshot: dict[str, Any]) -> list[str]:
    """本轮查询列名翻成业务指标名（如 cost → 消耗），拿不到就退回原列名。"""
    columns = [str(col) for col in (snapshot.get("columns") or []) if str(col)]
    if not columns:
        return []
    mapping: dict[str, str] = {}
    try:
        for item in meta_store.build_column_meta(columns):
            if isinstance(item, dict) and item.get("key"):
                mapping[str(item["key"]).strip().lower()] = str(
                    item.get("label") or item["key"]
                )
    except Exception:
        mapping = {}
    labels: list[str] = []
    for col in columns:
        label = mapping.get(col.strip().lower(), col)
        if label and label not in labels:
            labels.append(label)
    return labels


def _timeout_business_summary(
    snapshot: dict[str, Any], current_node: str
) -> tuple[list[str], list[str], str, str]:
    """把执行进度翻成业务结果：哪些数据 / 结论已经好了、哪些还没好、下一轮怎么做。

    返回 (ready, pending, next_hint, eta)。只描述用户关心的结果，不提节点名、
    SQL 校验、召回等内部动作。
    """
    trace_nodes = [
        str(entry.get("node") or "")
        for entry in (snapshot.get("trace") or [])
        if isinstance(entry, dict)
    ]
    active = set(trace_nodes) | ({current_node} if current_node else set())
    rows = snapshot.get("rows") or []
    anomalies = [item for item in (snapshot.get("anomalies") or []) if isinstance(item, dict)]
    sql = str(snapshot.get("sql") or "").strip()
    report_text = str(snapshot.get("report") or "").strip()
    date_start = str(snapshot.get("date_start") or "")
    date_end = str(snapshot.get("date_end") or "")
    when = f"{date_start} 至 {date_end} " if date_start and date_end else ""

    # 非取数链路：按业务结果描述
    if "mcp_answer" in active:
        return (
            [],
            ["外部平台的数据还没取回来，回答也还没生成"],
            "回复「继续」，我会重新获取外部资料并把回答补上。",
            _TIMEOUT_ETA_BY_NODE.get("mcp_answer", _TIMEOUT_DEFAULT_ETA),
        )
    if "answer_attachment" in active:
        return (
            [],
            ["附件内容还没分析完，回答也还没生成"],
            "回复「继续」，我会接着分析附件并把回答补上。",
            _TIMEOUT_ETA_BY_NODE.get("mcp_answer", _TIMEOUT_DEFAULT_ETA),
        )
    if "action" in active:
        return (
            [],
            ["你要的操作还没执行完"],
            "回复「继续」，我会先确认这项操作是否已生效，没生效再补做，避免重复执行。",
            _TIMEOUT_DEFAULT_ETA,
        )
    other_answers = {"general_answer", "config_answer", "data_status", "reject"}
    if not (_QUERY_NODES & active) and (active & other_answers):
        return (
            [],
            ["回答内容还没写完"],
            "回复「继续」，我会接着把回答写完。",
            _TIMEOUT_ETA_BY_NODE.get(current_node, "约 1-2 分钟"),
        )

    ready: list[str] = []
    pending: list[str] = []
    # 只有节点跑完（进入 trace）才算数；正在跑的节点不能当成已拿到结果
    executed = "execute_sql" in trace_nodes
    checked = "check_result" in trace_nodes
    report_done = "gen_report" in trace_nodes or bool(report_text)

    # 1) 数据：哪些好了、哪些没好
    if executed:
        if rows:
            line = f"{when}的投放数据已经查好：共 {len(rows)} 行"
            labels = _timeout_column_labels(snapshot)
            if labels:
                line += f"（{'、'.join(labels[:4])}）"
            ready.append(line)
        else:
            ready.append(f"{when}的数据查询已经跑完，没有查到符合条件的记录")
    elif sql and current_node == "execute_sql":
        pending.append(
            f"{when}的数据还没查到：查询已提交，结果还没返回"
            if when
            else "数据还没查到：查询已提交，结果还没返回"
        )
    elif sql:
        pending.append(
            f"{when}的数据还没查到：查询范围已确定，结果还没返回"
            if when
            else "数据还没查到：查询范围已确定，结果还没返回"
        )
    else:
        pending.append("数据还没开始查")

    # 2) 异常检查
    if checked:
        if anomalies:
            objects = [str(item.get("object")) for item in anomalies if item.get("object")]
            suffix = (
                f"（{'、'.join(objects[:2])}{' 等' if len(objects) > 2 else ''}）"
                if objects
                else ""
            )
            ready.append(f"已检查出 {len(anomalies)} 条指标异常{suffix}")
        else:
            ready.append("已检查过指标异常，暂时没发现异常")
    elif executed:
        pending.append("指标异常还没检查完")

    # 3) 分析结论
    if report_done:
        ready.append("分析结论已生成")
    else:
        pending.append("分析结论还没生成，暂时给不出判断和建议")

    # 下一轮怎么做
    if executed and not report_done:
        if not checked:
            hint = "回复「继续」，我会基于已查到的数据补上异常检查和分析结论。"
        else:
            hint = "回复「继续」，我会基于已查到的数据补上分析结论和建议。"
    elif executed:
        hint = "回复「继续」，我会把剩下的部分补完。"
    elif sql:
        hint = "回复「继续」，我会接着把查询跑完，补上数据和分析结论。"
    elif trace_nodes or current_node:
        hint = "回复「继续」，我会接着查数据并给出分析结论。"
    else:
        hint = "回复「继续」，我会从头接着处理这个问题。"

    eta = _timeout_eta(trace_nodes, current_node)
    return ready, pending, hint, eta


def _timeout_eta(trace_nodes: list[str], current_node: str) -> str:
    if current_node and current_node in _TIMEOUT_ETA_BY_NODE:
        return _TIMEOUT_ETA_BY_NODE[current_node]
    if current_node and current_node not in _TIMEOUT_PIPELINE:
        return _TIMEOUT_ETA_BY_NODE.get(current_node, _TIMEOUT_DEFAULT_ETA)
    for node in reversed(_TIMEOUT_PIPELINE):
        if node in trace_nodes:
            return _TIMEOUT_ETA_BY_NODE.get(node, _TIMEOUT_DEFAULT_ETA)
    return _TIMEOUT_DEFAULT_ETA


def _timeout_report_text(
    snapshot: dict[str, Any], current_node: str, timeout_sec: int
) -> tuple[str, str]:
    """返回 (给用户看的超时说明, 未完成摘要)；按业务结果组织：已拿到 → 还缺 → 预计耗时 → 下一轮。"""
    limit_text = timeout_limit_text(timeout_sec)
    ready, pending, hint, eta = _timeout_business_summary(snapshot, current_node)
    parts: list[str] = [f"本轮处理超过 {limit_text}，已自动停止，结果还没整理完。"]
    parts.append("**已完成**")
    parts.append(
        "\n".join(f"- {line}" for line in ready) if ready else "- 暂时还没有可用的数据或结论"
    )
    parts.append("**未完成**")
    parts.append("\n".join(f"- {line}" for line in pending) if pending else "- 没有未完成项")
    parts.append(f"**预计还需**：{eta}。")
    parts.append(f"**下一轮**：{hint}")
    return "\n\n".join(parts), "；".join(pending)


def _timeout_record_note(unfinished: str, limit_text: str) -> str:
    """写入会话上下文的简短备注：下一轮理解节点据此把「继续」还原成原问题。"""
    return (
        f"（上一轮处理超过 {limit_text} 被中断，尚未完成：{unfinished}。"
        "用户回复「继续」表示接着完成这个问题。）"
    )


def _trace_raw_tokens(trace: list[dict[str, Any]] | None) -> int:
    """汇总本轮 trace 里各节点记录的 LLM tokens 快照（原始 tokens，未加权）。"""
    total = 0
    for entry in trace or []:
        tokens = entry.get("tokens") if isinstance(entry, dict) else None
        if not isinstance(tokens, dict):
            continue
        item = int(tokens.get("total_tokens", 0) or 0)
        if item <= 0:
            item = int(tokens.get("prompt_tokens", 0) or 0) + int(
                tokens.get("completion_tokens", 0) or 0
            )
        total += max(0, item)
    return total


def _trace_charge_summary(trace: list[dict[str, Any]] | None) -> dict[str, Any]:
    """汇总本轮 trace 的用量与计费信息。

    返回 billed_tokens（按模型权重折算）、raw_tokens（原始）、prompt_tokens、
    completion_tokens、model（命中的模型配置名，逗号拼接）、weight（加权平均权重）。
    """
    from app.core import credits as credit_store

    raw_total = 0
    weighted_total = 0.0
    prompt_total = 0
    completion_total = 0
    models: list[str] = []
    for entry in trace or []:
        if not isinstance(entry, dict):
            continue
        tokens = entry.get("tokens")
        if not isinstance(tokens, dict):
            continue
        item = int(tokens.get("total_tokens", 0) or 0)
        if item <= 0:
            item = int(tokens.get("prompt_tokens", 0) or 0) + int(
                tokens.get("completion_tokens", 0) or 0
            )
        item = max(0, item)
        prompt_total += max(0, int(tokens.get("prompt_tokens", 0) or 0))
        completion_total += max(0, int(tokens.get("completion_tokens", 0) or 0))
        if item <= 0:
            continue
        raw_total += item
        model_name = str(entry.get("model_name") or "").strip()
        if model_name and model_name not in models:
            models.append(model_name)
        weight = credit_store.model_credit_weight(
            model_name, str(entry.get("model") or "")
        )
        weighted_total += item * weight
    if raw_total > 0 and prompt_total + completion_total < raw_total:
        # 旧 trace 只有 total_tokens 或缺少明细：把差额归入 completion，保证流水拆项可核对
        completion_total += raw_total - (prompt_total + completion_total)
    billed = int(round(weighted_total))
    avg_weight = round(billed / raw_total, 2) if raw_total > 0 else 0.0
    return {
        "billed_tokens": billed,
        "raw_tokens": raw_total,
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
        "model": ",".join(models)[:128],
        "weight": avg_weight,
    }


def _trace_charge_tokens(
    trace: list[dict[str, Any]] | None,
) -> tuple[int, int]:
    """返回 (按模型计费权重折算后的计费 tokens, 原始 tokens)。"""
    summary = _trace_charge_summary(trace)
    return int(summary["billed_tokens"]), int(summary["raw_tokens"])


def _trace_tokens(trace: list[dict[str, Any]] | None) -> int:
    """兼容旧调用：返回计费 tokens（已按模型权重折算）。"""
    return _trace_charge_tokens(trace)[0]


def _ensure_credits(
    user_id: str, request_id: str = "", thinking_mode: str = ""
) -> dict[str, Any]:
    """开工前按单轮预算原子预扣额度：返回含 budget_tokens 的预扣结果。"""
    if not user_id:
        return {"budget_tokens": 0, "reserved_tokens": 0, "exempt": True}
    from app.core import credits

    return credits.reserve_turn(
        user_id, request_id=request_id, thinking_mode=thinking_mode
    )


def _charge_turn_credits(
    user_id: str, trace: list[dict[str, Any]] | None, request_id: str
) -> dict[str, Any] | None:
    """按本轮实际消耗的 tokens 结算预扣（多退少补），返回扣费明细供前端刷新余额。

    tokens 按命中的模型计费权重折算（credit_weight 默认 1.0）；
    流水同步记录模型名、prompt/completion 明细与权重；
    结算失败会重试；仍失败则写入待结算队列（MySQL / 本地应急文件）后续自动补扣，
    任何异常都不能影响正常作答。
    """
    if not user_id:
        return None
    from app.core import credits

    summary = _trace_charge_summary(trace)
    tokens = int(summary["billed_tokens"])
    raw_tokens = int(summary["raw_tokens"])
    if tokens <= 0:
        # 没产生用量也要释放开工前的预扣，避免额度被一直冻结
        try:
            credits.release_turn(user_id, request_id=request_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("释放积分预扣失败 user=%s req=%s：%s", user_id, request_id, exc)
        return None
    note = f"AI 对话消耗 {tokens:,} tokens"
    if tokens != raw_tokens:
        note += f"（原始 {raw_tokens:,} tokens，按模型计费权重折算）"
    meta = {
        "model": str(summary.get("model") or ""),
        "prompt_tokens": int(summary.get("prompt_tokens") or 0),
        "completion_tokens": int(summary.get("completion_tokens") or 0),
        "weight": float(summary.get("weight") or 0),
    }
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            result = credits.settle_turn(
                user_id,
                tokens,
                request_id=request_id,
                note=note,
                **meta,
            )
            if not result or result.get("exempt"):
                return None
            return result
        except Exception as exc:  # noqa: BLE001 - 记账失败不打断对话
            last_exc = exc
            if attempt < 2:
                time.sleep(0.2 * (attempt + 1))
    logger.error(
        "本轮积分扣减失败，写入待结算队列 user=%s tokens=%s req=%s：%s",
        user_id,
        tokens,
        request_id,
        last_exc,
    )
    try:
        credits.record_pending(
            user_id,
            tokens,
            request_id=request_id,
            note=note,
            **meta,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("积分待结算记录写入失败 user=%s req=%s：%s", user_id, request_id, exc)
    return None


def timeout_result(
    question: str,
    request_id: str,
    session_id: str | None,
    started: float,
    timeout_sec: int,
    snapshot: dict[str, Any] | None = None,
    current_node: str = "",
    resolved: context_store.ResolvedQuestion | None = None,
    user_id: str = "",
) -> dict[str, Any]:
    """超时收口：输出已完成 / 未完成 / 预计耗时，并把本轮记入上下文供下一轮「继续」。"""
    snapshot = snapshot or {}
    report, unfinished = _timeout_report_text(snapshot, current_node, timeout_sec)
    trace = list(snapshot.get("trace") or [])
    trace.append(
        {
            "node": "timeout",
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "summary": f"超过 {timeout_minutes(timeout_sec)} 分钟未完成，已停止等待",
            "status": "failed",
        }
    )
    result: dict[str, Any] = {
        "request_id": request_id,
        "question": question,
        "session_id": session_id,
        "intent": "",
        "intent_reason": "",
        "reply_title": "处理超时",
        "report": report,
        "sql": snapshot.get("sql", ""),
        "sql_valid": bool(snapshot.get("sql_valid", False)),
        "columns": snapshot.get("columns") or [],
        "rows": snapshot.get("rows") or [],
        "anomalies": snapshot.get("anomalies") or [],
        "period_changes": snapshot.get("period_changes") or [],
        "date_start": snapshot.get("date_start", ""),
        "date_end": snapshot.get("date_end", ""),
        "tables_used": snapshot.get("sql_tables") or [],
        "data_latest": snapshot.get("data_latest", ""),
        "range_note": snapshot.get("range_note", ""),
        "timed_out": True,
        "timeout_sec": timeout_sec,
        # 下一轮怎么做已写在正文的「下一轮」段；这里只留一个可点击的快捷选项
        "follow_up": "",
        "suggestions": [{"label": "继续处理", "question": "继续"}],
        "trace": trace,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    charge = _charge_turn_credits(user_id, trace, request_id)
    if charge:
        result["credit"] = charge
    context_store.record_turn(
        session_id,
        question=question,
        rewritten=resolved.question if resolved else question,
        answer=_timeout_record_note(unfinished, timeout_limit_text(timeout_sec)),
        sql=result["sql"],
        intent="timeout",
        slots=dict(resolved.slots) if resolved else {},
        mode=resolved.mode if resolved else "standalone",
        preserve_slots=True,
        request_id=request_id,
        owner_id=user_id,
        response=public_response(result),
    )
    return result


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
    user_id: str = "",
    trace: list[dict[str, Any]] | None = None,
    attachment_ids: list[str] | None = None,
    playbook_depth: int = 0,
    analysis_context: dict[str, Any] | None = None,
    correction_rules: list[dict[str, Any]] | None = None,
) -> AgentState:
    return {
        "request_id": request_id,
        "session_id": session_id,
        "user_id": user_id,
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
        # 自定义流程嵌套深度：流程步骤执行时 +1，步骤内部不再触发流程匹配（防递归）
        "playbook_depth": int(playbook_depth or 0),
        "attachment_context": attachment_context,
        "attachment_names": attachment_names or [],
        "attachment_ids": list(attachment_ids or []),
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
        "data_latest": "",
        "range_note": "",
        "boundary_message": "",
        "history": history or [],
        "context_summary": context_summary,
        "context_hint": context_hint,
        # 追问可继承的上一轮时间范围（ISO 日期对），本轮带时间时不生效
        "inherited_date_range": list(inherited_date_range or []),
        # 看板下钻携带的分析上下文（date_start/date_end/data_source/channel/plan）
        "analysis_context": {
            str(key): str(value)
            for key, value in (analysis_context or {}).items()
            if value
        },
        # 本轮预加载的纠错规则（当前用户 + 全局），由各节点按 target_node 二次筛选注入
        "correction_rules": list(correction_rules or []),
        "report": "",
        "trace": list(trace or []),
    }


def _load_correction_rules(user_id: str) -> list[dict[str, Any]]:
    """加载本轮启用的纠错规则；库不可用等异常静默为空，不影响主链路。"""
    if not user_id:
        return []
    try:
        return corrections.load_for_turn(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("加载纠错规则失败，本轮忽略：%s", exc)
        return []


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


def _skill_meta(name: str) -> dict[str, Any]:
    """技能来源与版本（M11）：未命中或读取失败返回空对象，不影响回答。"""
    clean = (name or "").strip()
    if not clean:
        return {}
    try:
        from app.skills.registry import get_skill_payload

        payload = get_skill_payload(clean)
    except Exception:  # noqa: BLE001 - 元信息仅用于展示
        payload = None
    if not payload:
        return {}
    return {
        "name": payload.get("name", clean),
        "title": payload.get("title", clean),
        "auto": bool(payload.get("auto")),
        "source": payload.get("source", ""),
        "version": payload.get("version", ""),
    }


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
            rows=rows,
            columns=columns,
            date_start=str(result.get("date_start") or ""),
            date_end=str(result.get("date_end") or ""),
            answer_shape=str(result.get("answer_shape") or ""),
        )
    return {
        "request_id": result.get("request_id"),
        "session_id": result.get("session_id"),
        "question": result.get("question"),
        "attachments": result.get("attachment_names", []),
        # 显式引用随响应落库：刷新/换设备回看时用户气泡仍能显示「指标 / 数据表 / 知识」标签
        "references": [
            {
                "type": str(item.get("type") or ""),
                "label": str(item.get("label") or ""),
                "value": str(item.get("value") or ""),
            }
            for item in (result.get("user_references") or [])[:6]
            if isinstance(item, dict) and item.get("label")
        ],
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
        # 引用技能来源与版本（M11）：回答卡片标出是技能还是知识、来自哪里
        "skill_meta": _skill_meta(str(result.get("skill_name") or "")),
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
        # 看板下钻携带的分析上下文：随响应落库，刷新/换设备回看时仍能识别统计范围
        "analysis_context": {
            str(key): str(value)
            for key, value in (result.get("analysis_context") or {}).items()
            if value
        },
        "tables_used": list(result.get("sql_tables") or []),
        "data_latest": str(result.get("data_latest") or ""),
        "range_note": str(result.get("range_note") or ""),
        "report": result.get("report", ""),
        "follow_up": follow_up.get("prompt", ""),
        "suggestions": follow_up.get("suggestions", []),
        "latency_ms": result.get("latency_ms"),
        # 如实展示本轮实际作答的模型；兜底接管时置 fallback_used 供前端提示
        "model": str((result.get("answer_model") or {}).get("model") or get_settings().llm_model),
        "answer_profile": str((result.get("answer_model") or {}).get("name") or ""),
        "fallback_used": bool((result.get("answer_model") or {}).get("fallback")),
        # 链接内容分析：ok=True 表示至少成功抓取到一个链接正文
        "link_lookup": result.get("link_lookup") or {},
        # 本轮执行的自定义流程信息 {id, name, steps, failed}（命中 playbook 时非空）
        "playbook": result.get("playbook") or {},
        # 本轮回答引用的知识库条目 [{name, title, auto}]（含 AI 外部学习自动启用的知识）
        "knowledge_refs": result.get("knowledge_refs") or [],
        "vision_recheck": result.get("vision_recheck") or {},
        # 联网检索结果：ok=True 表示本轮确实取到了外部资料
        "web_lookup": result.get("web_lookup") or {},
        # AI 联网判定：need_web / query / reason / source，说明为什么联网或不联网
        "web_decision": result.get("web_decision") or {},
        # 回答模式与思考过程：deep/auto 时前端展示可折叠的推理摘要与耗时
        "thinking_mode": result.get("thinking_mode") or "fast",
        "thinking_resolved": result.get("thinking_resolved") or "fast",
        "thinking_reason": result.get("thinking_reason") or "",
        "reasoning": result.get("reasoning") or {},
        # 本轮处理超时被中止：report 里是已完成 / 未完成 / 预计耗时说明
        "timed_out": bool(result.get("timed_out", False)),
        "timeout_sec": int(result.get("timeout_sec") or 0),
        "context_meta": result.get("context_meta", {}),
        "created_at": result.get("created_at")
        or datetime.now().isoformat(timespec="seconds"),
        # 本轮用户指出 AI 错误并自动沉淀纠错规则时返回摘要，前端据此提示“已记住”
        "correction_learned": result.get("correction_learned") or None,
        # 本轮实际注入到提示词的纠错规则摘要，前端据此提示“已应用”
        "corrections_applied": list(result.get("corrections_applied") or []),
        "trace": _public_trace(result.get("trace", [])),
        # 本轮积分扣费明细 {charged_tokens, charged_credits, balance_tokens, credits, exempt}；
        # 单机模式 / 超级管理员不限额（超管仍记账）时为 None
        "credit": result.get("credit") or None,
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


def _recheck_visual_context(
    file_ids: list[str] | None,
    user_id: str,
    question: str,
    history: list[dict[str, Any]] | None,
    context_summary: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """多轮追问命中视觉线索时，按新问题重新识别图片/视频关键帧。

    返回 (trace 条目列表, 给前端/历史落库的重识别元信息)。失败或预算不足时静默回退到
    原识别结果，不影响正常作答与积分结算；调用方负责激活外层 turn_budget。
    """
    if not file_ids:
        return [], {}
    try:
        result = attachments.recheck_visual_attachments(
            file_ids,
            owner_id=user_id,
            question=question,
            history=history,
            context_summary=context_summary,
        )
    except Exception as exc:  # noqa: BLE001 - 视觉重识别是增值能力，失败不能拖垮主链路
        logger.warning("视觉重识别跳过：%s", exc)
        return [], {}
    triggered = int(result.get("triggered") or 0)
    updated = int(result.get("updated") or 0)
    failed = int(result.get("failed") or 0)
    reused = int(result.get("reused") or 0)
    if triggered <= 0:
        return [], {}
    usage = result.get("usage") or {}
    tokens = {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }
    names = [str(name) for name in (result.get("names") or []) if name]
    updates = [item for item in (result.get("updates") or []) if isinstance(item, dict)]
    meta = {
        "triggered": triggered,
        "updated": updated,
        "failed": failed,
        "reused": reused,
        "updates": updates,
    }
    if updated > 0:
        summary = f"按本轮问题重新识别画面：{'、'.join(names[:3])}"[:120]
        if failed:
            summary = f"{summary}（{failed} 个失败，已沿用首次识别结果）"[:120]
        status = "success"
    elif failed > 0:
        summary = f"重新识别画面失败（{failed} 个），已沿用首次识别结果"
        status = "failed"
    else:
        summary = "未取得新的识别结果，已沿用首次识别结果"
        status = "failed"
    return [
        {
            "node": "vision_recheck",
            "elapsed_ms": float(result.get("elapsed_ms") or 0),
            "summary": summary,
            "status": status,
            "tokens": tokens,
            "model_name": str(usage.get("model") or ""),
            "model": str(usage.get("model_id") or ""),
            "triggered": triggered,
            "updated": updated,
            "failed": failed,
            "reused": reused,
        }
    ], meta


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
    # 按本轮实际 LLM 消耗扣减积分，并把扣费明细回传前端刷新余额
    charge = _charge_turn_credits(user_id, result.get("trace", []), request_id)
    if charge:
        result["credit"] = charge
    # 本轮实际注入过的纠错规则与本轮新学会的规则都先写入响应，再落会话历史，
    # 这样刷新/回放会话时也能看到“已应用/已记住”的提示。
    applied_corrections = corrections.consume_applied(request_id)
    if applied_corrections:
        result["corrections_applied"] = applied_corrections
    learned_correction = None
    if user_id:
        learned_correction = corrections.preview_turn_rule(user_id, question)
        if learned_correction:
            result["correction_learned"] = learned_correction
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
        response=public_response(result),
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
        # 用户指出 AI 错误时自动沉淀纠错规则；失败静默，不影响本轮回答
        corrections.remember_turn_async(
            user_id,
            question,
            result.get("report", ""),
            session_id=session_id or "",
            request_id=request_id,
        )
    corrections.flush_hits_async(request_id)
    # 后台从成功对话中沉淀技能，不阻塞本次响应
    try:
        from app.skills.learner import schedule_learn

        schedule_learn(
            question=question,
            sql=result.get("sql", ""),
            report=result.get("report", ""),
            rows=result.get("rows", []),
            skill_name=result.get("skill_name", ""),
            user_id=user_id,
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
            user_id=user_id,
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
    timeout_sec: int | None = None,
    playbook_depth: int = 0,
    analysis_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")
    request_id = request_id or uuid.uuid4().hex[:12]
    slot = _acquire_agent_slot()
    released = False
    reserved = False

    def _release_once() -> None:
        nonlocal released
        if not released:
            released = True
            _release_agent_slot(slot)

    try:
        # 开工前按单轮预算原子预扣额度：余额为 0 的账号直接拒绝，不再发起任何 LLM 调用
        reserve = _ensure_credits(user_id, request_id, thinking_mode=thinking_mode)
        reserved = True
        return _run_agent_inner(
            original=original,
            request_id=request_id,
            session_id=session_id,
            attachment_ids=attachment_ids,
            skill=skill,
            references=references,
            source=source,
            context_seed=context_seed,
            user_id=user_id,
            thinking_mode=thinking_mode,
            timeout_sec=timeout_sec,
            release_slot=_release_once,
            turn_budget_tokens=int((reserve or {}).get("budget_tokens") or 0),
            playbook_depth=playbook_depth,
            analysis_context=analysis_context,
        )
    except BaseException:
        _release_once()
        if reserved:
            # 异常中断：释放未结算的预扣额度（已结算的 release 幂等不生效）
            try:
                from app.core import credits

                credits.release_turn(user_id, request_id=request_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "释放积分预扣失败 user=%s req=%s", user_id, request_id, exc_info=True
                )
        raise


def _run_agent_inner(
    *,
    original: str,
    request_id: str | None,
    session_id: str | None,
    attachment_ids: list[str] | None,
    skill: str | None,
    references: list[dict[str, Any]] | None,
    source: str | None,
    context_seed: str,
    user_id: str,
    thinking_mode: str,
    timeout_sec: int | None,
    release_slot,
    turn_budget_tokens: int = 0,
    playbook_depth: int = 0,
    analysis_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    request_id = request_id or uuid.uuid4().hex[:12]
    session_id = session_id or None
    resolved, history, context_summary, context_meta = _prepare_context(
        original, session_id, context_seed, user_id
    )
    started = time.perf_counter()
    effective_attachments = _attachments_for_turn(attachment_ids, session_id, resolved)
    # 非流式路径与后续图执行共享同一轮预算：重识别消耗的 token 从 turn_budget_tokens 扣除
    recheck_budget_used = 0
    if effective_attachments and turn_budget_tokens and turn_budget_tokens > 0:
        from app.core import llm_budget

        with llm_budget.turn_budget(int(turn_budget_tokens)) as recheck_budget:
            visual_traces, vision_meta = _recheck_visual_context(
                effective_attachments,
                user_id,
                original,
                history,
                context_summary,
            )
        recheck_budget_used = int(getattr(recheck_budget, "used_tokens", 0) or 0)
    else:
        visual_traces, vision_meta = _recheck_visual_context(
            effective_attachments,
            user_id,
            original,
            history,
            context_summary,
        )
    remaining_turn_budget = (
        max(1, int(turn_budget_tokens) - recheck_budget_used)
        if turn_budget_tokens and turn_budget_tokens > 0
        else 0
    )
    attachment_context, attachment_names = (
        attachments.build_attachment_context(
            effective_attachments, owner_id=user_id, question=resolved.question
        )
        if effective_attachments
        else ("", [])
    )
    if effective_attachments and attachment_context:
        context_store.remember_attachments(session_id, effective_attachments)

    limit = get_settings().reply_timeout_sec if timeout_sec is None else timeout_sec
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
        user_id=user_id,
        trace=visual_traces,
        attachment_ids=list(effective_attachments),
        playbook_depth=playbook_depth,
        analysis_context=analysis_context,
        correction_rules=_load_correction_rules(user_id),
    )
    if limit and limit > 0:
        remaining = max(0.01, limit - (time.perf_counter() - started))
        initial["deadline"] = time.time() + remaining
    progress: dict[str, Any] = {"started": started, "resolved": resolved}
    box: dict[str, Any] = {}
    finished = threading.Event()

    def _work() -> None:
        from app.core import llm_budget

        budget_token = llm_budget.activate_turn_budget(remaining_turn_budget)
        try:
            last: dict[str, Any] = {}
            for snapshot in get_graph().stream(initial, stream_mode="values"):
                if isinstance(snapshot, dict):
                    last = snapshot
                    progress["snapshot"] = snapshot
            box["result"] = last
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc
        finally:
            llm_budget.deactivate_turn_budget(budget_token)
            # 超时提前返回时后台线程仍在跑，由线程自己结束后再释放并发槽位
            release_slot()
            finished.set()

    if limit and limit > 0:
        worker = threading.Thread(
            target=_work, name=f"agent-run-{request_id[:8]}", daemon=True
        )
        worker.start()
        if not finished.wait(timeout=max(0.01, limit - (time.perf_counter() - started))):
            result = timeout_result(
                question=original,
                request_id=request_id,
                session_id=session_id,
                started=started,
                timeout_sec=limit,
                snapshot=progress.get("snapshot") or {},
                resolved=resolved,
                user_id=user_id,
            )
            result["vision_recheck"] = vision_meta
            result["context_meta"] = context_meta
            return result
    else:
        _work()
    if "error" in box:
        raise box["error"]
    result = box.get("result") or {}
    result["vision_recheck"] = vision_meta
    result["context_meta"] = context_meta
    return _finalize(result, original, request_id, session_id, started, resolved, user_id)


def stream_agent(*args: Any, **kwargs: Any):
    """流式入口：先占用全局并发槽位，结束后释放（已满抛 AgentBusyError）。"""
    slot = _acquire_agent_slot()
    try:
        yield from _stream_agent_inner(*args, **kwargs)
    finally:
        _release_agent_slot(slot)


def _stream_agent_inner(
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
    timeout_sec: int | None = None,
    progress: dict[str, Any] | None = None,
    playbook_depth: int = 0,
    analysis_context: dict[str, Any] | None = None,
):
    """流式入口包装：开工前原子预扣额度，结束/异常/取消时结算或释放预扣。"""
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")
    request_id = request_id or uuid.uuid4().hex[:12]
    reserved = False
    budget_token = None
    try:
        reserve = _ensure_credits(user_id, request_id, thinking_mode=thinking_mode)
        reserved = True
        from app.core import llm_budget

        budget_token = llm_budget.activate_turn_budget(
            int((reserve or {}).get("budget_tokens") or 0)
        )
        yield from _stream_agent_events(
            original,
            request_id=request_id,
            session_id=session_id,
            attachment_ids=attachment_ids,
            skill=skill,
            references=references,
            source=source,
            reference_ids=reference_ids,
            context_seed=context_seed,
            user_id=user_id,
            thinking_mode=thinking_mode,
            timeout_sec=timeout_sec,
            progress=progress,
            playbook_depth=playbook_depth,
            analysis_context=analysis_context,
        )
    finally:
        if budget_token is not None:
            try:
                from app.core import llm_budget

                llm_budget.deactivate_turn_budget(budget_token)
            except Exception:  # noqa: BLE001
                pass
        if reserved:
            # 正常结束时预扣已在 _finalize 结算；异常/取消/超时后走到这里释放未结算的预扣
            try:
                from app.core import credits

                credits.release_turn(user_id, request_id=request_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "释放积分预扣失败 user=%s req=%s", user_id, request_id, exc_info=True
                )


def _stream_agent_events(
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
    timeout_sec: int | None = None,
    progress: dict[str, Any] | None = None,
    playbook_depth: int = 0,
    analysis_context: dict[str, Any] | None = None,
):
    """按节点流式产出事件，最后给出与 /chat 一致的完整响应。

    progress 供调用方在超时收口时读取本轮快照（trace / 当前节点 / 解析结果），
    不传则行为与原先完全一致。
    """
    original = (question or "").strip()
    if not original:
        raise ValueError("question 不能为空")

    request_id = request_id or uuid.uuid4().hex[:12]
    session_id = session_id or None
    resolved, history, context_summary, context_meta = _prepare_context(
        original, session_id, context_seed, user_id
    )
    started = time.perf_counter()
    effective_attachments = _attachments_for_turn(attachment_ids, session_id, resolved)
    if progress is not None:
        progress["started"] = started
        progress["resolved"] = resolved
        progress["original"] = original
    # 重识别在流式事件产出前同步执行：先推送 running 状态，避免用户等待时页面无反馈
    if effective_attachments and attachments.has_pending_visual_recheck(
        effective_attachments, user_id, original
    ):
        if progress is not None:
            progress["current_node"] = "vision_recheck"
        yield {
            "type": "node_start",
            "node": "vision_recheck",
            "status": "running",
            "duration_ms": 0,
            "summary": "正在按你的问题重新识别画面…",
        }
    # 流式路径外层 _stream_agent_inner 已激活 turn_budget，这里直接复用
    visual_traces, vision_meta = _recheck_visual_context(
        effective_attachments,
        user_id,
        original,
        history,
        context_summary,
    )
    attachment_context, attachment_names = (
        attachments.build_attachment_context(
            effective_attachments, owner_id=user_id, question=resolved.question
        )
        if effective_attachments
        else ("", [])
    )
    if effective_attachments and attachment_context:
        context_store.remember_attachments(session_id, effective_attachments)

    limit = get_settings().reply_timeout_sec if timeout_sec is None else timeout_sec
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
        user_id=user_id,
        trace=visual_traces,
        playbook_depth=playbook_depth,
        attachment_ids=list(effective_attachments),
        analysis_context=analysis_context,
        correction_rules=_load_correction_rules(user_id),
    )
    initial["context_meta"] = context_meta
    if limit and limit > 0:
        remaining = max(0.01, limit - (time.perf_counter() - started))
        initial["deadline"] = time.time() + remaining
    if progress is not None:
        progress["started"] = started
        progress["resolved"] = resolved
        progress["original"] = original
        progress["snapshot"] = initial
        progress["current_node"] = ""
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
                if progress is not None:
                    progress["current_node"] = node_name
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
        if progress is not None:
            progress["snapshot"] = snapshot
            progress["current_node"] = ""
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
    final["vision_recheck"] = vision_meta
    yield {"type": "done", "response": public_response(
        _finalize(final, original, request_id, session_id, started, resolved, user_id)
    )}
