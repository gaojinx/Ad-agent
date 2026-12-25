"""查询编译器：QueryRequest → 参数化 SQL。

安全模型：
- 标识符（表/列/别名）全部来自语义层声明（受版本管理的受信配置），
  请求里的任何字符串都不会拼接进 SQL；
- 值（过滤值/日期/LIMIT 之外的数字）一律参数绑定，操作符是固定枚举；
- 行级权限（角色过滤）在编译期强制注入，AI 会话无法绕过；
- 自动 LIMIT，默认取报表配置与全局上限的较小值。

报表骨架的表别名约定：s=ad_stat（事实表）、p=ad_plan（计划表）、c=ad_creative（创意表）。
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from app.config import get_settings
from app.semantic.models import QueryRequest, SemanticManifest

_ALLOWED_OPS = {"eq", "ne", "in", "not_in", "gte", "lte", "like", "not_like"}
_SQL_OP = {
    "eq": "=",
    "ne": "!=",
    "gte": ">=",
    "lte": "<=",
    "like": "LIKE",
    "not_like": "NOT LIKE",
}
_ORDER_PATTERN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(asc|desc)?$", re.IGNORECASE)


class SemanticError(Exception):
    """请求不符合语义层定义（未知报表/指标/维度/操作符、越权、日期非法等）。"""


def _require_report(manifest: SemanticManifest, request: QueryRequest, role: str):
    report = manifest.reports.get(request.report)
    if report is None:
        known = "、".join(sorted(manifest.reports))
        raise SemanticError(f"未知报表「{request.report}」，可用报表：{known}")
    allowed_roles = report.roles or ["*"]
    if "*" not in allowed_roles and role not in allowed_roles:
        raise SemanticError(f"角色 {role} 无权访问报表 {report.name}")
    return report


def _resolve_metrics(manifest: SemanticManifest, report, request: QueryRequest) -> list[str]:
    wanted = [m for m in request.metrics if str(m).strip()]
    if not wanted:
        wanted = list(report.default_metrics or report.metrics)
    unknown = [m for m in wanted if m not in report.metrics]
    if unknown:
        raise SemanticError(
            f"报表 {report.name} 不支持指标 {unknown}，可用指标：{'、'.join(report.metrics)}"
        )
    # 去重保序
    return list(dict.fromkeys(wanted))


def _resolve_dimensions(manifest: SemanticManifest, report, request: QueryRequest) -> list[str]:
    wanted = [d for d in request.dimensions if str(d).strip()]
    unknown = [d for d in wanted if d not in report.dimensions]
    if unknown:
        raise SemanticError(
            f"报表 {report.name} 不支持维度 {unknown}，可用维度：{'、'.join(report.dimensions)}"
        )
    return list(dict.fromkeys(wanted))


def _require_date(value: str, label: str) -> str:
    text = str(value or "").strip()
    try:
        dt.date.fromisoformat(text)
    except ValueError as exc:
        raise SemanticError(f"{label}日期非法：{value!r}（需 YYYY-MM-DD）") from exc
    return text


def _dimension_column(manifest: SemanticManifest, name: str) -> str:
    return manifest.dimensions[name].column


def _metric_expression(manifest: SemanticManifest, name: str) -> str:
    metric = manifest.metrics[name]
    if metric.agg == "sum":
        expr = f"SUM({metric.column})"
        return f"ROUND({expr}, {metric.decimals}) AS {metric.name}" if metric.decimals else f"{expr} AS {metric.name}"
    # ratio：分子/分母都是可加列，聚合后再相除，NULLIF 防除零
    numerator = f"SUM({metric.numerator})"
    denominator = f"NULLIF(SUM({metric.denominator}), 0)"
    expr = f"{numerator} / {denominator}"
    if metric.factor and metric.factor != 1.0:
        expr = f"({expr} * {metric.factor})"
    return f"ROUND({expr}, {metric.decimals}) AS {metric.name}"


def _bind_filter(
    manifest: SemanticManifest,
    report,
    dimension: str,
    op: str,
    value: Any,
    params: dict[str, str],
    index: int,
    *,
    forced: bool = False,
) -> str | None:
    """编译单个过滤条件为 SQL 片段；返回 None 表示按规则丢弃（如重复的强制条件）。"""
    if dimension not in report.dimensions:
        scope = "行级权限" if forced else "请求"
        raise SemanticError(
            f"{scope}过滤维度 {dimension} 不在报表 {report.name} 可用维度内：{'、'.join(report.dimensions)}"
        )
    if op not in _ALLOWED_OPS:
        raise SemanticError(f"不支持的操作符 {op!r}，可用：{'、'.join(sorted(_ALLOWED_OPS))}")
    dim = manifest.dimensions[dimension]
    column = dim.column

    if op in {"in", "not_in"}:
        values = value if isinstance(value, list) else [value]
        values = [str(item) for item in values if str(item).strip()]
        if not values:
            return None
        _check_enum(dim, dimension, values)
        names = []
        for offset, item in enumerate(values):
            param = f"f{index}_{offset}"
            params[param] = item
            names.append(f":{param}")
        keyword = "IN" if op == "in" else "NOT IN"
        return f"{column} {keyword} ({', '.join(names)})"

    text = str(value)
    if op in {"gte", "lte"} and dim.data_type == "date":
        text = _require_date(text, "过滤")
    if op in {"like", "not_like"}:
        text = f"%{text.strip('%')}%"
    if op in {"eq", "ne"}:
        _check_enum(dim, dimension, [text])
    param = f"f{index}"
    params[param] = text
    return f"{column} {_SQL_OP[op]} :{param}"


def _check_enum(dim, dimension: str, values: list[str]) -> None:
    """enum 维度校验取值合法，把「抖音 vs douyin」这类口径错误拦在编译期。"""
    if dim.data_type != "enum" or not dim.values:
        return
    illegal = [value for value in values if value not in dim.values]
    if illegal:
        raise SemanticError(
            f"维度 {dimension} 取值 {illegal} 不在合法枚举内：{'、'.join(dim.values)}"
        )


def _resolve_order(
    manifest: SemanticManifest, report, request: QueryRequest, metrics: list[str], dimensions: list[str]
) -> str:
    raw = str(request.order_by or report.default_order or "").strip()
    if not raw:
        return ""
    matched = _ORDER_PATTERN.match(raw)
    if not matched:
        raise SemanticError(f"排序表达式非法：{raw!r}（示例：cost desc）")
    field = matched.group(1)
    direction = (matched.group(2) or "desc").lower()
    if field in metrics:
        return f"{field} {direction}"
    if field in dimensions:
        column = _dimension_column(manifest, field)
        return f"{column} {direction}"
    raise SemanticError(
        f"排序字段 {field} 不在本次输出的指标/维度内（指标：{'、'.join(metrics) or '无'}；维度：{'、'.join(dimensions) or '无'}）"
    )


def compile_query(
    request: QueryRequest,
    manifest: SemanticManifest | None = None,
    *,
    role: str = "analyst",
) -> tuple[str, dict[str, Any]]:
    """把结构化查询编译为 (sql, params)。任何越权/未知引用都会抛 SemanticError。"""
    from app.semantic.loader import load_manifest

    manifest = manifest or load_manifest()
    report = _require_report(manifest, request, role)
    metrics = _resolve_metrics(manifest, report, request)
    dimensions = _resolve_dimensions(manifest, report, request)
    params: dict[str, Any] = {}

    # ---- WHERE：日期范围 + 行级权限（强制） + 请求过滤 ----
    conditions: list[str] = []
    if request.date_start:
        params["date_start"] = _require_date(request.date_start, "开始")
        conditions.append(f"{report.date_column} >= :date_start")
    if request.date_end:
        params["date_end"] = _require_date(request.date_end, "结束")
        conditions.append(f"{report.date_column} <= :date_end")

    forced_columns = {
        item.dimension for item in (manifest.role_filters.get(role) or [])
    }
    for item in (manifest.role_filters.get(role) or []):
        fragment = _bind_filter(
            manifest, report, item.dimension, item.op, item.values, params, len(conditions), forced=True
        )
        if fragment:
            conditions.append(fragment)

    for dimension, op, value in request.filter_items():
        # 与行级权限同维度的请求过滤视为越权尝试：直接拒绝而不是合并
        if dimension in forced_columns:
            raise SemanticError(f"维度 {dimension} 受行级权限管控，请求里不允许再过滤")
        fragment = _bind_filter(
            manifest, report, dimension, op, value, params, len(conditions)
        )
        if fragment:
            conditions.append(fragment)

    # ---- SELECT / GROUP BY ----
    select_parts = [_dimension_column(manifest, d) for d in dimensions]
    select_parts += [_metric_expression(manifest, m) for m in metrics]
    if not select_parts:
        raise SemanticError("至少需要一个指标或维度")

    sql = f"SELECT {', '.join(select_parts)}\nFROM {report.from_clause}"
    if conditions:
        sql += "\nWHERE " + "\n  AND ".join(conditions)
    if dimensions:
        group_parts = [_dimension_column(manifest, d) for d in dimensions]
        sql += "\nGROUP BY " + ", ".join(group_parts)
    order = _resolve_order(manifest, report, request, metrics, dimensions)
    if order:
        sql += f"\nORDER BY {order}"

    limit = max(1, min(int(request.limit or 100), report.max_limit, get_settings().sql_max_rows))
    sql += f"\nLIMIT {int(limit)}"
    return sql, params
