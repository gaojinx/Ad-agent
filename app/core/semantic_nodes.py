"""Agent 语义通道节点：DATA_CHANNEL=semantic 时替换 NL2SQL 三节点。

分层位置（最顶层「AI 会话」的站内形态）：
    本模块（Agent 会话，角色固定 agent）
      → app.gateway.facade（鉴权/白名单/限流/审计，进程内）
      → app.mcp.report_tools（瘦工具）
      → app.semantic（声明式语义层，编译成参数化 SQL）
      → app.core.db 只读引擎（只读副本 + 最小权限账号，root 硬禁用）

节点与 NL2SQL 链一一对应、state 键完全兼容（sql/sql_valid/exec_error/rows/...），
因此 graph.py 的路由函数（route_gen_sql/route_validate/route_execute）无需改动：
- retrieve_reports_node ← 替换 retrieve_meta_node：从网关目录生成报表元信息上下文
- gen_query_node       ← 替换 gen_sql_node：LLM 产出 query_report_tool 查询规格（不写 SQL）
- validate_query_node  ← 替换 validate_sql_node：dry_run 编译校验（语义层拒绝可反馈重试）
- execute_query_node   ← 替换 execute_sql_node：经网关真实执行，产出 rows/columns

已知边界（与 NL2SQL 通道的差异）：语义层只声明核心 ad_stat/ad_plan/ad_creative
报表；用户导入表、客户ID 拆账号等场景仍走 NL2SQL 通道（默认 data_channel=nl2sql）。
"""

from __future__ import annotations

import time
from typing import Any

from app.core import corrections, coverage
from app.core.nodes import (
    _analysis_context_note,
    _append_trace,
    _current_question,
    _extract_user_thresholds,
    _llm_meta_note,
    _range_from_hint,
    _resolve_range_detail,
    _usage,
    extract_json_any,
    llm_client,
    render_prompt,
)
from app.core.state import AgentState
from app.gateway import policy
from app.gateway.facade import GatewayError, call_tool
from app.semantic import SemanticError

# 站内 Agent 会话在网关注册的角色（行级权限、报表可见性按此收敛；AI 无法自报）
AGENT_ROLE = "agent"

# 目录缓存：键为 (语义层版本, 角色)。目录只随语义层声明变化，逐题重建既慢又
# 会给审计灌入 6 条/题的噪音；声明文件改动后版本号/mtime 变化自动失效。
_CATALOG_CACHE: dict[tuple[int, str, tuple[str, ...]], list[str]] = {}


def _catalog_blocks() -> list[str]:
    """经网关取报表目录 + 每张报表的 schema，拼成提示词上下文（按语义层版本与服务状态缓存）。

    直调 report_tools 实现：目录构建是进程内受信代码路径，不走 facade 的
    限流/审计（查询类调用仍走 facade，保证每次真实取数都被审计）。
    """
    from app.mcp import report_tools
    from app.semantic.loader import load_manifest

    if not (
        policy.is_tool_enabled("query_report_tool")
        and policy.is_tool_enabled("list_reports_tool")
        and policy.is_tool_enabled("get_report_schema_tool")
    ):
        return []
    manifest = load_manifest()
    cache_key = (manifest.version, AGENT_ROLE, tuple(sorted(policy.disabled_tools())))
    cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    blocks: list[str] = []
    for report in report_tools.list_reports_impl(role=AGENT_ROLE):
        schema = report_tools.get_report_schema_impl(report["name"], role=AGENT_ROLE)
        dims = "、".join(
            f"{item['name']}({item['display_name']}"
            + (f"，取值 {'/'.join(item['values'])}" if item.get("values") else "")
            + ")"
            for item in schema["dimensions"]
        )
        metrics = "、".join(
            f"{item['name']}({item['display_name']}，{item['definition'][:40]})"
            for item in schema["metrics"]
        )
        blocks.append(
            f"### {schema['report']}（{schema['display_name']}）\n"
            f"{schema['description']}\n"
            f"维度：{dims or '无（整体汇总）'}\n"
            f"指标：{metrics}\n"
            f"默认输出：{'、'.join(schema['default_metrics'])}；默认排序：{schema['default_order']}"
        )
    _CATALOG_CACHE.clear()  # 只保留最新版本，防陈旧堆积
    _CATALOG_CACHE[cache_key] = blocks
    return blocks


def retrieve_reports_node(state: AgentState) -> dict:
    """替换 retrieve_meta_node：元信息来自网关目录（get_report_schema_tool）。"""
    started = time.perf_counter()
    try:
        blocks = _catalog_blocks()
        source = "mcp_gateway"
    except Exception as exc:  # 目录不可用时给出明确降级说明，不阻断链路
        blocks = [f"报表目录暂不可用：{str(exc)[:200]}"]
        source = f"error:{str(exc)[:80]}"
    return {
        "meta_context": blocks,
        "trace": _append_trace(state, "retrieve_meta", started, f"{len(blocks)} reports", source=source),
    }


def _fallback_spec(question: str, original: str) -> dict[str, Any] | None:
    """无 LLM / 生成失败时的确定性兜底：关键词映射到报表（对齐 NL2SQL 模板思路）。"""
    scope = f"{original}\n{question}"
    text = scope.lower()
    trend = any(word in scope for word in ("趋势", "走势", "按天", "每天", "逐日"))
    if "渠道" in scope or any(word in text for word in ("douyin", "kuaishou", "xiaohongshu")):
        if trend:
            return {"report": "channel_daily", "dimensions": ["stat_date", "channel"],
                    "metrics": ["cost", "leads", "cpl"], "order_by": "stat_date asc", "limit": 60}
        return {"report": "channel_summary", "dimensions": ["channel"], "metrics": []}
    if any(word in scope for word in ("创意", "素材")):
        return {"report": "creative_performance", "dimensions": ["creative_id", "creative_title"], "metrics": []}
    if trend:
        return {"report": "daily_trend", "dimensions": ["stat_date"], "metrics": [],
                "order_by": "stat_date asc", "limit": 60}
    if "计划" in scope:
        return {"report": "plan_performance", "dimensions": ["plan_id", "plan_name"], "metrics": []}
    return {"report": "plan_performance", "dimensions": ["plan_id", "plan_name"], "metrics": []}


def _normalize_spec(payload: dict[str, Any]) -> dict[str, Any]:
    """把 LLM 输出收敛为合法查询规格（字段白名单 + 类型规整）。"""
    spec = {
        "report": str(payload.get("report") or "").strip(),
        "metrics": [str(m) for m in (payload.get("metrics") or []) if str(m).strip()],
        "dimensions": [str(d) for d in (payload.get("dimensions") or []) if str(d).strip()],
        "filters": [item for item in (payload.get("filters") or []) if isinstance(item, dict)],
        "order_by": str(payload.get("order_by") or "").strip(),
        "limit": payload.get("limit") or 100,
    }
    try:
        spec["limit"] = max(1, min(int(spec["limit"]), 500))
    except (TypeError, ValueError):
        spec["limit"] = 100
    return spec


def gen_query_node(state: AgentState) -> dict:
    """替换 gen_sql_node：LLM 生成 query_report_tool 查询规格，不产出 SQL。"""
    started = time.perf_counter()
    question = state.get("question", "")
    original = _current_question(state)
    validate_msg = state.get("validate_msg", "")

    # 时间范围解析与 NL2SQL 链同源：改写句补槽 + 看板下钻上下文 + 继承上一轮
    start, end, time_matched = _resolve_range_detail(original)
    if not time_matched and question and question != original:
        start, end, matched = _resolve_range_detail(question)
        if matched:
            time_matched = True
    if not time_matched:
        carried = _range_from_hint(
            [
                str((state.get("analysis_context") or {}).get("date_start") or ""),
                str((state.get("analysis_context") or {}).get("date_end") or ""),
            ]
            if state.get("analysis_context")
            else None
        )
        if carried:
            start, end = carried
            time_matched = True
    if not time_matched:
        inherited = _range_from_hint(state.get("inherited_date_range"))
        if inherited:
            start, end = inherited
            time_matched = True

    # 滚动窗口对齐到数据实际覆盖范围（与 NL2SQL 链的 coverage.align 同源）：
    # 「最近7天」但数据只到前天时整体前移，避免按未来空日期查回 0 行误报「没有数据」
    range_note = ""
    try:
        start, end, coverage_note = coverage.align(
            start, end, f"{original}\n{question}", time_matched=time_matched
        )
        if coverage_note:
            range_note = coverage_note
    except Exception:  # noqa: BLE001 - 对齐失败按原始区间执行
        pass

    if not policy.is_tool_enabled("query_report_tool"):
        return {
            "intent": "out_of_scope",
            "intent_reason": "语义报表查询工具已停用",
            "sql": "",
            "query_spec": None,
            "sql_valid": False,
            "time_matched": time_matched,
            "skill_name": "",
            "trace": _append_trace(
                state, "gen_sql", started, "query-report-tool-disabled", source="policy"
            ),
        }

    user_thresholds = _extract_user_thresholds(original)
    fallback_reason = ""

    if llm_client.available:
        try:
            catalog = "\n\n".join(state.get("meta_context") or [])
            if "###" not in catalog:  # 目录缺失/损坏（如上一节点降级）时现取一次
                catalog = "\n".join(_catalog_blocks())
            # 看板下钻携带的渠道/计划上下文：注入提示词约束查询范围（与 NL2SQL 链同源）
            context_hint = state.get("context_hint") or ""
            scope_note = _analysis_context_note(state)
            if scope_note:
                context_hint = f"{context_hint}\n[分析上下文] {scope_note}".strip()
            prompt = render_prompt(
                "gen_query",
                catalog=catalog,
                date_range=f"{start.isoformat()} 至 {end.isoformat()}（stat_date）",
                validate_msg=validate_msg or "无",
                question=question,
                context_summary=state.get("context_summary") or "无",
                context_hint=context_hint or "无",
            )
            correction_note = corrections.prompt_block(
                state.get("correction_rules"),
                "gen_sql",
                question,
                request_id=str(state.get("request_id") or ""),
            )
            if correction_note:
                prompt = f"{prompt}\n\n{correction_note}"
            raw = llm_client.chat(
                "你是报表查询助手，只能输出 JSON。",
                prompt,
                json_mode=True,
                temperature=0,
                max_tokens=1500,
                history=state.get("history"),
            )
            payload = extract_json_any(raw)
            intent = str(payload.get("intent", "")).strip()
            intent_reason = str(payload.get("intent_reason", "")).strip()
            if intent in {"out_of_scope", "unsafe"}:
                return {
                    "intent": intent,
                    "intent_reason": intent_reason,
                    "sql": "",
                    "query_spec": None,
                    "sql_valid": False,
                    "time_matched": time_matched,
                    "skill_name": "",
                    "trace": _append_trace(
                        state, "gen_sql", started, f"intent={intent}", source="llm", tokens=_usage()
                    ),
                }
            spec = _normalize_spec(payload)
            if spec["report"]:
                return {
                    "intent": "in_scope",
                    "intent_reason": intent_reason,
                    "sql": "",
                    "query_spec": {**spec, "date_start": start.isoformat(), "date_end": end.isoformat()},
                    "validate_msg": "",
                    "exec_error": False,
                    "time_matched": time_matched,
                    "date_start": start.isoformat(),
                    "date_end": end.isoformat(),
                    "range_note": range_note,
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
                    "skill_name": "",
                }
            fallback_reason = "模型未给出报表，模板降级"
        except Exception as exc:
            fallback_reason = f"LLM 生成失败，模板降级：{exc}{_llm_meta_note()}"
    else:
        fallback_reason = "未配置 LLM，使用模板"

    spec = _fallback_spec(question, original)
    if spec is None:
        return {
            "intent": "out_of_scope",
            "intent_reason": "无法映射到报表",
            "sql": "",
            "sql_valid": False,
            "time_matched": time_matched,
            "skill_name": "",
            "trace": _append_trace(state, "gen_sql", started, "no-report", source="template"),
        }
    return {
        "intent": "in_scope",
        "intent_reason": fallback_reason,
        "sql": "",
        "query_spec": {**spec, "date_start": start.isoformat(), "date_end": end.isoformat()},
        "validate_msg": "",
        "exec_error": False,
        "time_matched": time_matched,
        "date_start": start.isoformat(),
        "date_end": end.isoformat(),
        "range_note": range_note,
        "user_thresholds": user_thresholds,
        "trace": _append_trace(
            state, "gen_sql", started, "template", source="template",
            note=fallback_reason, time_matched=time_matched,
        ),
        "skill_name": "",
    }


def validate_query_node(state: AgentState) -> dict:
    """替换 validate_sql_node：dry_run 编译校验，语义层拒绝可回灌重试。"""
    started = time.perf_counter()
    spec = state.get("query_spec")
    if not isinstance(spec, dict) or not spec.get("report"):
        retry_count = int(state.get("retry_count", 0)) + 1
        return {
            "sql_valid": False,
            "validate_msg": "缺少查询规格（report 为空）",
            "retry_count": retry_count,
            "trace": _append_trace(
                state, "validate_sql", started, "fail", status="failed",
                message="missing query_spec", retry_count=retry_count,
            ),
        }
    try:
        result = call_tool(
            "query_report_tool", {**spec, "dry_run": True}, role=AGENT_ROLE, session="agent"
        )
        compiled_sql = str(result.get("sql") or "")  # 编译产物给前端展示与追踪
        violations = corrections.sql_table_violations(
            compiled_sql,
            state.get("correction_rules"),
            "gen_sql",
        )
        if violations:
            retry_count = int(state.get("retry_count", 0)) + 1
            message = corrections.sql_guard_message(violations)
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
                ),
            }
        return {
            "sql_valid": True,
            "validate_msg": "",
            "sql": compiled_sql,
            "trace": _append_trace(state, "validate_sql", started, "ok", sql=compiled_sql[:200]),
        }
    except (GatewayError, SemanticError) as exc:
        retry_count = int(state.get("retry_count", 0)) + 1
        message = str(exc)[:300]
        return {
            "sql_valid": False,
            "validate_msg": f"查询规格被语义层拒绝：{message}",
            "retry_count": retry_count,
            "trace": _append_trace(
                state, "validate_sql", started, "fail", status="failed",
                message=message, retry_count=retry_count,
            ),
        }


def execute_query_node(state: AgentState) -> dict:
    """替换 execute_sql_node：经网关真实执行，产出与 NL2SQL 链兼容的 rows/columns。"""
    started = time.perf_counter()
    spec = state.get("query_spec")
    try:
        result = call_tool(
            "query_report_tool", dict(spec or {}), role=AGENT_ROLE, session="agent"
        )
        # 回填 sql_tables：check_result 的数据新鲜度提醒按引用事实表判断滞后
        sql_tables: list[str] = []
        try:
            from app.semantic.loader import load_manifest

            report = load_manifest().reports.get(str((spec or {}).get("report") or ""))
            if report is not None:
                sql_tables = report.tables
        except Exception:  # noqa: BLE001 - 新鲜度提醒失败不影响取数
            pass
        return {
            "columns": list(result.get("columns") or []),
            "rows": list(result.get("rows") or []),
            "truncated": bool(result.get("truncated")),
            "sql": str(result.get("sql") or state.get("sql") or ""),
            "sql_tables": sql_tables,
            "exec_error": False,
            "trace": _append_trace(
                state, "execute_sql", started, f"{len(result.get('rows') or [])} rows",
                truncated=bool(result.get("truncated")),
            ),
        }
    except (GatewayError, SemanticError) as exc:
        retry_count = int(state.get("retry_count", 0)) + 1
        message = str(exc)[:300]
        return {
            "rows": [],
            "columns": [],
            "exec_error": True,
            "validate_msg": f"查询执行失败：{message}",
            "retry_count": retry_count,
            "trace": _append_trace(
                state, "execute_sql", started, "error", status="failed",
                message=message, retry_count=retry_count,
            ),
        }
