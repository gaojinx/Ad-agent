"""Agent 数据 MCP 通道节点：DATA_CHANNEL=mcp 时替换 NL2SQL 取数链。

分层位置：
    本模块（站内 Agent 会话，角色固定 agent）
      → app.gateway.facade（白名单/版本/限流/审计，进程内）
      → app.mcp.data_tools（按数据域拆分的 MCP 工具：投放事实/计划/创意/导入表）
      → app.core.db 只读引擎（只读账号守卫 + 参数绑定）

节点名与 state 键和 NL2SQL / 语义通道完全兼容（sql/sql_valid/exec_error/rows/...），
graph.py 的路由函数无需感知通道差异：
- retrieve_meta：从数据目录生成上下文（list_data_sources_tool / get_data_schema_tool）
- gen_sql：LLM 选择数据工具与参数（不写 SQL），无 LLM 走确定性模板
- validate_sql：经网关 dry_run 校验并生成 SQL 预览
- execute_sql：经网关执行对应数据工具，回填 rows/columns/sql/sql_tables
"""

from __future__ import annotations

import json
import time
from typing import Any

from app.core import corrections, coverage, meta_store
from app.core.nodes import (
    _analysis_context_note,
    _append_trace,
    _current_question,
    _extract_user_thresholds,
    _latest_imported_range,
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
from app.mcp import data_tools

AGENT_ROLE = "agent"

_IMPORTED_KEYWORDS = ("导入",)
_PERF_KEYWORDS = (
    "消耗",
    "曝光",
    "点击",
    "线索",
    "成本",
    "cpl",
    "ctr",
    "cvr",
    "cpm",
    "roi",
    "转化",
    "成交",
    "效果",
    "排名",
    "趋势",
    "走势",
    "对比",
    "异常",
)


def _schema_blocks() -> list[str]:
    if not policy.is_tool_enabled("list_data_sources_tool"):
        return []
    can_schema = policy.is_tool_enabled("get_data_schema_tool")
    sources = data_tools.list_data_sources_impl(role=AGENT_ROLE)
    by_type = {item["data_type"]: item for item in sources.get("data_types", [])}
    blocks: list[str] = []
    stat = by_type.get("ad_stat") or {}
    if stat and can_schema and policy.is_tool_enabled("query_ad_stat_tool"):
        schema = data_tools.get_data_schema_impl("ad_stat", role=AGENT_ROLE)
        dims = "、".join(
            f"{item['name']}({item['display_name']}"
            + (f"，取值 {'/'.join(item['values'])}" if item.get("values") else "")
            + ")"
            for item in schema.get("dimensions", [])
        )
        metrics = "、".join(
            f"{item['name']}({item['display_name']}，{item['definition'][:40]})"
            for item in schema.get("metrics", [])
        )
        blocks.append(
            "### 数据类型 ad_stat（投放事实数据）→ 工具 query_ad_stat_tool\n"
            f"{schema.get('description', '')}\n维度：{dims}\n指标：{metrics}"
        )
    for data_type, title in (("ad_plan", "投放计划"), ("ad_creative", "投放创意")):
        tool = f"query_{data_type}_tool"
        if not can_schema or not policy.is_tool_enabled(tool):
            continue
        schema = data_tools.get_data_schema_impl(data_type, role=AGENT_ROLE)
        columns = "、".join(
            f"{item['name']}({item['description'][:24]})" for item in schema.get("columns", [])
        )
        blocks.append(
            f"### 数据类型 {data_type}（{title}）→ 工具 {schema.get('tool')}\n字段：{columns}"
        )
    imported = by_type.get("imported") or {}
    tables = imported.get("tables") or []
    if can_schema and policy.is_tool_enabled("query_imported_data_tool"):
        if tables:
            imported_block = ["### 数据类型 imported（导入数据）→ 工具 query_imported_data_tool"]
            for table in tables:
                columns = "、".join(
                    f"{item['name']}({item['description'] or item['type']})"
                    for item in (table.get("column_details") or [])
                )
                imported_block.append(
                    f"- {table.get('table_name')}（{table.get('display_name')}，{table.get('row_count')} 行）：{columns}"
                )
            blocks.append("\n".join(imported_block))
        else:
            blocks.append(
                "### 数据类型 imported（导入数据）→ 工具 query_imported_data_tool\n当前没有已导入的数据表"
            )
    if policy.is_tool_enabled("get_metric_definitions_tool"):
        metric_defs = data_tools.get_metric_definitions_impl().get("metrics") or []
        if metric_defs:
            blocks.append(
                "### 指标口径（get_metric_definitions_tool）\n"
                + "；".join(
                    f"{item['name']}={item.get('display_name', '')}（{item.get('definition', '')[:30]}）"
                    for item in metric_defs
                )
            )
    return blocks


def _question_scope(state: AgentState) -> str:
    question = str(state.get("question") or "")
    original = _current_question(state)
    return f"{original}\n{question}" if question and question != original else original


def _matched_imported(state: AgentState) -> dict[str, Any] | None:
    """问题中的品牌/客户/表名等业务对象是否命中某张导入表（与 NL2SQL 链同源）。"""
    try:
        return meta_store.match_imported_table(_question_scope(state))
    except Exception:  # noqa: BLE001 - 匹配失败不影响常规取数
        return None


def _imported_match_block(scope: str) -> str:
    """命中导入表业务对象时，给选工具模型一个强约束块，避免误选 ad_stat。"""
    if not policy.is_tool_enabled("query_imported_data_tool"):
        return ""
    try:
        row = meta_store.match_imported_table(scope)
    except Exception:  # noqa: BLE001
        row = None
    if not row:
        return ""
    table = str(row.get("table_name") or "").strip()
    if not table:
        return ""
    display = str(row.get("display_name") or table)
    terms = meta_store.extract_subject_terms(scope)
    name_columns = meta_store._imported_text_columns(row.get("columns_json"))
    term = terms[0] if terms else ""
    lines = [
        "### 问题命中导入表（强制规则）",
        f"问题中的业务对象「{'、'.join(terms[:3]) or scope.strip()[:20]}」命中导入表 {table}（{display}）。",
        f"本轮必须选择 query_imported_data_tool，且 table_name 必须为 {table}；"
        "不能选择 query_ad_stat_tool / query_ad_plan_tool 等其他工具。",
    ]
    if name_columns and term:
        example = json.dumps(
            {"fields": name_columns, "op": "like", "value": term}, ensure_ascii=False
        )
        lines.append(
            "按业务对象过滤时，filters 可用 fields 数组同时匹配多个名称字段（字段间 OR LIKE），例如："
            f"{example}。"
        )
    return "\n".join(lines)


_IMPORTED_SUM_METRICS = ("cost", "impression", "click", "leads", "conversion", "revenue")


def _imported_spec(
    row: dict[str, Any], question: str, start, end
) -> dict[str, Any] | None:
    """按命中导入表的实际字段生成确定性查询参数（LLM 选错工具/失败时兜底）。"""
    table = str(row.get("table_name") or "").strip()
    if not table:
        return None
    columns = [name for name, _orig, _type in meta_store._imported_columns(row.get("columns_json"))]
    colset = set(columns)
    scope = question or ""
    group_by: list[str] = []
    if "stat_date" in colset and any(
        word in scope for word in ("日报", "每天", "每日", "按天", "逐日", "趋势", "走势")
    ):
        group_by = ["stat_date"]
    aggregations = [
        {"column": name, "op": "sum", "alias": name}
        for name in _IMPORTED_SUM_METRICS
        if name in colset
    ]
    if not aggregations:
        aggregations = [{"column": "*", "op": "count", "alias": "row_count"}]
    args: dict[str, Any] = {
        "table_name": table,
        "group_by": group_by,
        "aggregations": aggregations,
        "filters": [],
        "limit": 100,
    }
    terms = meta_store.extract_subject_terms(question)
    name_columns = meta_store._imported_text_columns(row.get("columns_json"))
    if terms and name_columns:
        args["filters"].append({"fields": name_columns, "op": "like", "value": terms[0]})
    if "stat_date" in colset:
        args["date_column"] = "stat_date"
        args["date_start"] = start.isoformat()
        args["date_end"] = end.isoformat()
    if group_by == ["stat_date"]:
        args["order_by"] = "stat_date asc"
    elif "cost" in colset:
        args["order_by"] = "cost desc"
    return {"tool": "query_imported_data_tool", "args": args}


def retrieve_data_sources_node(state: AgentState) -> dict:
    """替换 retrieve_meta_node：从数据 MCP 工具目录生成字段/指标上下文。"""
    started = time.perf_counter()
    try:
        blocks = _schema_blocks()
        hint = _imported_match_block(_question_scope(state))
        if hint:
            blocks.append(hint)
        source = "mcp_data"
    except Exception as exc:  # noqa: BLE001 - 目录不可用时给出降级说明，不阻断链路
        blocks = [f"数据目录暂不可用：{str(exc)[:200]}"]
        source = f"error:{str(exc)[:80]}"
    return {
        "meta_context": blocks,
        "trace": _append_trace(state, "retrieve_meta", started, f"{len(blocks)} blocks", source=source),
    }


def _imported_tables() -> list[dict[str, Any]]:
    sources = data_tools.list_data_sources_impl(role=AGENT_ROLE)
    for item in sources.get("data_types", []):
        if item.get("data_type") == "imported":
            return list(item.get("tables") or [])
    return []


def _match_imported_table(scope: str, tables: list[dict[str, Any]]) -> str:
    lowered = scope.lower()
    for table in sorted(tables, key=lambda item: len(str(item.get("display_name") or "")), reverse=True):
        name = str(table.get("table_name") or "")
        display = str(table.get("display_name") or "")
        if (name and name.lower() in lowered) or (display and display in scope):
            return name
    return str(tables[0].get("table_name") or "") if tables else ""


def _fallback_spec(
    question: str,
    original: str,
    start,
    end,
    matched_imported: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    scope = f"{original}\n{question}"
    text = scope.lower()
    if matched_imported is not None and policy.is_tool_enabled("query_imported_data_tool"):
        forced = _imported_spec(matched_imported, question or original, start, end)
        if forced:
            return forced
    tables = _imported_tables()
    imported_hit = any(word in scope for word in _IMPORTED_KEYWORDS) or any(
        str(table.get("display_name") or "") in scope
        or str(table.get("table_name") or "").lower() in text
        for table in tables
    )
    if imported_hit and tables and policy.is_tool_enabled("query_imported_data_tool"):
        table_name = _match_imported_table(scope, tables)
        if table_name:
            return {"tool": "query_imported_data_tool", "args": {"table_name": table_name, "limit": 100}}
    perf = any(word in text for word in _PERF_KEYWORDS)
    if "计划" in scope and not perf:
        if not policy.is_tool_enabled("query_ad_plan_tool"):
            return None
        return {"tool": "query_ad_plan_tool", "args": {"limit": 100}}
    if any(word in scope for word in ("创意", "素材")) and not perf:
        if not policy.is_tool_enabled("query_ad_creative_tool"):
            return None
        return {"tool": "query_ad_creative_tool", "args": {"limit": 100}}
    if not policy.is_tool_enabled("query_ad_stat_tool"):
        return None
    dims: list[str] = []
    if any(word in scope for word in ("趋势", "走势", "按天", "每天", "逐日")):
        dims.append("stat_date")
    if "渠道" in scope or any(word in text for word in ("douyin", "kuaishou", "xiaohongshu", "bilibili")):
        dims.append("channel")
    if "计划" in scope:
        dims.extend(["plan_id", "plan_name"])
    if any(word in scope for word in ("创意", "素材")):
        dims.extend(["creative_id", "creative_title"])
    dims = list(dict.fromkeys(dims))
    args: dict[str, Any] = {
        "metrics": [],
        "dimensions": dims,
        "date_start": start.isoformat(),
        "date_end": end.isoformat(),
        "limit": 100,
    }
    if dims == ["stat_date"]:
        args["order_by"] = "stat_date asc"
    elif any(word in scope for word in ("排名", "最高", "最低", "最差", "最好")):
        args["order_by"] = "cost desc"
    return {"tool": "query_ad_stat_tool", "args": args}


def _normalize_spec(
    payload: dict[str, Any], start, end, tables: list[dict[str, Any]]
) -> dict[str, Any] | None:
    tool = str(payload.get("tool") or "").strip()
    if tool not in data_tools.QUERY_TOOL_NAMES or not policy.is_tool_enabled(tool):
        return None
    raw_args = payload.get("args")
    args = dict(raw_args) if isinstance(raw_args, dict) else {}
    args["limit"] = max(1, min(int(args.get("limit") or 100), 500)) if str(args.get("limit") or "").isdigit() else 100
    if tool == "query_ad_stat_tool":
        args["metrics"] = [str(item) for item in (args.get("metrics") or []) if str(item).strip()]
        args["dimensions"] = [str(item) for item in (args.get("dimensions") or []) if str(item).strip()]
        args["filters"] = [item for item in (args.get("filters") or []) if isinstance(item, dict)]
        args["date_start"] = start.isoformat()
        args["date_end"] = end.isoformat()
        if not args.get("order_by") and args["dimensions"] == ["stat_date"]:
            args["order_by"] = "stat_date asc"
    elif tool in {"query_ad_plan_tool", "query_ad_creative_tool"}:
        args["fields"] = [str(item) for item in (args.get("fields") or []) if str(item).strip()]
        args["filters"] = [item for item in (args.get("filters") or []) if isinstance(item, dict)]
    elif tool == "query_imported_data_tool":
        table_name = str(args.get("table_name") or "").strip().lower()
        known = {str(table.get("table_name") or "").lower() for table in tables}
        if table_name not in known:
            return None
        args["table_name"] = table_name
        for key in ("columns", "group_by"):
            if not isinstance(args.get(key), list):
                args[key] = []
        args["aggregations"] = [item for item in (args.get("aggregations") or []) if isinstance(item, dict)]
        args["filters"] = [item for item in (args.get("filters") or []) if isinstance(item, dict)]
    return {"tool": tool, "args": args}


def gen_query_node(state: AgentState) -> dict:
    """替换 gen_sql_node：LLM 选择数据 MCP 工具与参数，不产出 SQL。"""
    started = time.perf_counter()
    question = state.get("question", "")
    original = _current_question(state)
    validate_msg = state.get("validate_msg", "")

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

    range_note = ""
    scope = f"{original}\n{question}" if question and question != original else original
    try:
        matched_imported = meta_store.match_imported_table(scope)
    except Exception:  # noqa: BLE001 - 匹配失败退回核心表逻辑
        matched_imported = None
    imported_span = _latest_imported_range(scope) if matched_imported is not None else None
    if matched_imported is not None and imported_span and not time_matched:
        start, end = imported_span
        time_matched = True
    try:
        start, end, coverage_note = coverage.align(
            start,
            end,
            scope,
            time_matched=time_matched,
            span=imported_span if matched_imported is not None else None,
        )
        if coverage_note:
            range_note = coverage_note
    except Exception:  # noqa: BLE001 - 对齐失败按原始区间执行
        pass

    user_thresholds = _extract_user_thresholds(original)
    fallback_reason = ""
    enabled_query_tools = [
        name for name in data_tools.QUERY_TOOL_NAMES if policy.is_tool_enabled(name)
    ]
    if not enabled_query_tools:
        return {
            "intent": "out_of_scope",
            "intent_reason": "当前没有启用的数据查询工具",
            "sql": "",
            "query_spec": None,
            "sql_valid": False,
            "time_matched": time_matched,
            "skill_name": "",
            "trace": _append_trace(
                state, "gen_sql", started, "no-enabled-query-tool", source="policy"
            ),
        }
    tables = _imported_tables()

    if llm_client.available:
        try:
            catalog = "\n\n".join(state.get("meta_context") or [])
            if "###" not in catalog:
                catalog = "\n\n".join(_schema_blocks())
            context_hint = state.get("context_hint") or ""
            scope_note = _analysis_context_note(state)
            if scope_note:
                context_hint = f"{context_hint}\n[分析上下文] {scope_note}".strip()
            date_range_text = f"{start.isoformat()} 至 {end.isoformat()}"
            if range_note:
                date_range_text += (
                    f"\n口径说明：{range_note.rstrip('。')}。"
                    "必须原样使用上面的起止日期，不要按今天日期自行推算相对时间。"
                )
            prompt = render_prompt(
                "gen_mcp_query",
                catalog=catalog,
                date_range=date_range_text,
                tool_enum="|".join(enabled_query_tools),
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
            spec = _normalize_spec(payload, start, end, tables)
            # 业务对象命中导入表时，工具与表名以命中结果为准：
            # 模型若仍选了 ad_stat 或其他表，直接用命中导入表生成确定性查询参数。
            if matched_imported is not None:
                target_table = str(matched_imported.get("table_name") or "").strip().lower()
                chosen_table = (
                    str(((spec or {}).get("args") or {}).get("table_name") or "").strip().lower()
                )
                if (
                    not spec
                    or spec.get("tool") != "query_imported_data_tool"
                    or chosen_table != target_table
                ):
                    forced = _imported_spec(
                        matched_imported, question or original, start, end
                    )
                    if forced:
                        spec = forced
                elif spec.get("tool") == "query_imported_data_tool":
                    args = spec.setdefault("args", {})
                    columns = {
                        name
                        for name, _orig, _type in meta_store._imported_columns(
                            matched_imported.get("columns_json")
                        )
                    }
                    if "stat_date" in columns and time_matched:
                        args.setdefault("date_column", "stat_date")
                        args["date_start"] = start.isoformat()
                        args["date_end"] = end.isoformat()
            if spec:
                return {
                    "intent": "in_scope",
                    "intent_reason": intent_reason,
                    "sql": "",
                    "query_spec": spec,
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
                        f"{spec['tool']} {str(payload.get('reason', ''))[:60]}",
                        source="llm",
                        tokens=_usage(),
                        time_matched=time_matched,
                    ),
                    "skill_name": "",
                }
            fallback_reason = "模型未给出合法数据工具，模板降级"
        except Exception as exc:
            fallback_reason = f"LLM 生成失败，模板降级：{exc}{_llm_meta_note()}"
    else:
        fallback_reason = "未配置 LLM，使用模板"

    spec = _fallback_spec(question, original, start, end, matched_imported=matched_imported)
    if spec is None:
        return {
            "intent": "out_of_scope",
            "intent_reason": "无法映射到数据工具",
            "sql": "",
            "sql_valid": False,
            "time_matched": time_matched,
            "skill_name": "",
            "trace": _append_trace(state, "gen_sql", started, "no-tool", source="template"),
        }
    return {
        "intent": "in_scope",
        "intent_reason": fallback_reason,
        "sql": "",
        "query_spec": spec,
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
            spec["tool"],
            source="template",
            note=fallback_reason,
            time_matched=time_matched,
        ),
        "skill_name": "",
    }


def validate_query_node(state: AgentState) -> dict:
    """替换 validate_sql_node：经网关 dry_run 校验数据工具参数并取 SQL 预览。"""
    started = time.perf_counter()
    spec = state.get("query_spec")
    tool = str((spec or {}).get("tool") or "") if isinstance(spec, dict) else ""
    args = (spec or {}).get("args") if isinstance(spec, dict) else None
    if not tool or not isinstance(args, dict):
        retry_count = int(state.get("retry_count", 0)) + 1
        return {
            "sql_valid": False,
            "validate_msg": "缺少数据工具调用参数",
            "retry_count": retry_count,
            "trace": _append_trace(
                state,
                "validate_sql",
                started,
                "fail",
                status="failed",
                message="missing query_spec",
                retry_count=retry_count,
            ),
        }
    try:
        result = call_tool(
            tool, {**args, "dry_run": True}, role=AGENT_ROLE, session="agent"
        )
        preview_sql = str(result.get("sql") or "")
        violations = corrections.sql_table_violations(
            preview_sql,
            state.get("correction_rules"),
            "gen_sql",
            tables=[
                str(args.get("table_name") or ""),
                *corrections.sql_table_names(preview_sql),
            ],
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
                    tool=tool,
                    message=message,
                    retry_count=retry_count,
                ),
            }
        return {
            "sql_valid": True,
            "validate_msg": "",
            "sql": preview_sql,
            "trace": _append_trace(
                state,
                "validate_sql",
                started,
                "ok",
                tool=tool,
                sql=preview_sql[:200],
            ),
        }
    except (GatewayError, data_tools.DataToolError) as exc:
        retry_count = int(state.get("retry_count", 0)) + 1
        message = str(exc)[:300]
        return {
            "sql_valid": False,
            "validate_msg": f"数据工具 {tool} 参数被拒绝：{message}",
            "retry_count": retry_count,
            "trace": _append_trace(
                state,
                "validate_sql",
                started,
                "fail",
                status="failed",
                tool=tool,
                message=message,
                retry_count=retry_count,
            ),
        }


def execute_query_node(state: AgentState) -> dict:
    """替换 execute_sql_node：经网关执行对应数据工具，产出兼容的 rows/columns。"""
    started = time.perf_counter()
    spec = state.get("query_spec")
    tool = str((spec or {}).get("tool") or "") if isinstance(spec, dict) else ""
    args = (spec or {}).get("args") if isinstance(spec, dict) else None
    try:
        if not tool or not isinstance(args, dict):
            raise data_tools.DataToolError("缺少数据工具调用参数")
        result = call_tool(tool, args, role=AGENT_ROLE, session="agent")
        return {
            "columns": list(result.get("columns") or []),
            "rows": list(result.get("rows") or []),
            "truncated": bool(result.get("truncated")),
            "sql": str(result.get("sql") or state.get("sql") or ""),
            "sql_tables": list(result.get("tables") or []),
            "exec_error": False,
            "trace": _append_trace(
                state,
                "execute_sql",
                started,
                f"{len(result.get('rows') or [])} rows",
                tool=tool,
                truncated=bool(result.get("truncated")),
            ),
        }
    except (GatewayError, data_tools.DataToolError) as exc:
        retry_count = int(state.get("retry_count", 0)) + 1
        message = str(exc)[:300]
        return {
            "rows": [],
            "columns": [],
            "exec_error": True,
            "validate_msg": f"查询执行失败：{message}",
            "retry_count": retry_count,
            "trace": _append_trace(
                state,
                "execute_sql",
                started,
                "error",
                status="failed",
                tool=tool,
                message=message,
                retry_count=retry_count,
            ),
        }
