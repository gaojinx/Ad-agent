"""瘦工具实现：list_reports_tool / get_report_schema_tool / query_report_tool / get_semantic_version_tool。

纯函数、无 MCP 依赖：
- 网关 facade（app/gateway/facade.py）进程内直接调用本模块——站内 Agent 走这条路，
  与外部 AI 会话（经 MCP 协议）命中完全相同的口径与权限；
- report_server 把本模块包装成 MCP 工具，供 Claude Code 等外部会话 stdio/HTTP 接入。

role 参数由调用方（网关）解析注入，AI 侧永远不能自报角色。
"""

from __future__ import annotations

from typing import Any

from app.semantic import SemanticError
from app.semantic.executor import execute_query
from app.semantic.loader import load_manifest
from app.semantic.models import QueryRequest

# 工具名清单与描述（网关白名单 / 目录展示 / 文档共用；描述与 report_server 装饰处保持一致）
TOOL_NAMES = ("list_reports_tool", "get_report_schema_tool", "query_report_tool", "get_semantic_version_tool")
TOOL_DESCRIPTIONS = {
    "list_reports_tool": "列出可查询的报表目录：名称、说明、支持的维度与指标",
    "get_report_schema_tool": "查看一张报表的元数据：维度（含枚举取值）、指标口径（公式/单位/阈值）、默认输出与排序",
    "query_report_tool": (
        "通用报表查询：report 必填；metrics/dimensions 用 get_report_schema_tool 里的名称；"
        "filters 为 [{dimension, op, value}]（op ∈ eq/ne/in/not_in/gte/lte/like/not_like）；"
        "date_start/date_end 为 YYYY-MM-DD；order_by 如 'cost desc'；limit ≤ 500"
    ),
    "get_semantic_version_tool": "当前语义层版本号与更新日期（口径对齐用）",
}

DEFAULT_ROLE = "analyst"


def get_semantic_version_impl() -> dict[str, Any]:
    manifest = load_manifest()
    return {"version": manifest.version, "updated": manifest.updated}


def list_reports_impl(role: str = DEFAULT_ROLE) -> list[dict[str, Any]]:
    """目录：有哪些报表，各自支持哪些维度/指标（按角色可见性过滤）。"""
    manifest = load_manifest()
    reports: list[dict[str, Any]] = []
    for report in manifest.reports.values():
        allowed = report.roles or ["*"]
        if "*" not in allowed and role not in allowed:
            continue
        reports.append(
            {
                "name": report.name,
                "display_name": report.display_name,
                "description": report.description,
                "dimensions": report.dimensions,
                "metrics": report.metrics,
                "default_metrics": report.default_metrics or report.metrics,
                "default_order": report.default_order,
                "semantic_version": manifest.version,
            }
        )
    return reports


def get_report_schema_impl(report: str, role: str = DEFAULT_ROLE) -> dict[str, Any]:
    """元数据：一张报表的维度、指标、过滤参数与口径定义。"""
    manifest = load_manifest()
    target = manifest.reports.get(str(report or "").strip())
    if target is None:
        known = "、".join(sorted(manifest.reports))
        raise SemanticError(f"未知报表「{report}」，可用报表：{known}")
    allowed = target.roles or ["*"]
    if "*" not in allowed and role not in allowed:
        raise SemanticError(f"角色 {role} 无权访问报表 {target.name}")

    dimension_details = []
    for name in target.dimensions:
        dim = manifest.dimensions[name]
        dimension_details.append(
            {
                "name": name,
                "display_name": dim.display_name,
                "data_type": dim.data_type,
                "values": dim.values,
                "filter_ops": ["eq", "ne", "in", "not_in", "gte", "lte", "like", "not_like"],
            }
        )
    metric_details = []
    for name in target.metrics:
        metric = manifest.metrics[name]
        metric_details.append(
            {
                "name": name,
                "display_name": metric.display_name,
                "definition": metric.definition,
                "unit": metric.unit,
                "decimals": metric.decimals,
                "threshold": metric.threshold,
                "threshold_op": metric.threshold_op,
            }
        )
    return {
        "report": target.name,
        "display_name": target.display_name,
        "description": target.description,
        "date_column": "date 参数（date_start / date_end，YYYY-MM-DD，作用于统计日期）",
        "dimensions": dimension_details,
        "metrics": metric_details,
        "default_metrics": target.default_metrics or target.metrics,
        "default_order": target.default_order,
        "max_limit": target.max_limit,
        "semantic_version": manifest.version,
    }


def query_report_impl(
    report: str,
    metrics: list[str] | None = None,
    dimensions: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
    date_start: str = "",
    date_end: str = "",
    order_by: str = "",
    limit: int = 100,
    role: str = DEFAULT_ROLE,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """一个通用查询工具打天下：报表 + 指标 + 维度 + 过滤 + 日期范围。

    dry_run=True 只编译不执行（Agent 通道用它做前置校验并取回 SQL 预览）。
    参数类型/格式问题统一抛 SemanticError（AI 可读，走既有重试反馈循环），
    不让 pydantic/ValueError 裸异常穿透到调用方。
    """
    try:
        safe_limit = max(1, min(int(limit or 100), 500))
        request = QueryRequest(
            report=str(report or ""),
            metrics=[str(m) for m in (metrics or [])],
            dimensions=[str(d) for d in (dimensions or [])],
            filters=[item for item in (filters or []) if isinstance(item, dict)],
            date_start=str(date_start or ""),
            date_end=str(date_end or ""),
            order_by=str(order_by or ""),
            limit=safe_limit,
        )
    except (ValueError, TypeError) as exc:
        raise SemanticError(f"query_report_tool 参数非法：{exc}") from exc
    if dry_run:
        from app.semantic.compiler import compile_query

        sql, params = compile_query(request, role=role)
        return {"sql": sql, "params": params, "rows": [], "columns": [], "truncated": False}
    result = execute_query(request, role=role)
    result.pop("params", None)  # 绑定参数属内部实现，不回给 AI 侧
    return result
