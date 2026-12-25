"""数据库 MCP 工具实现：按数据域拆分的只读工具。

与 report_tools（语义报表瘦工具）并列，本模块面向「数据库表」本身：
- list_data_sources_tool        数据目录（投放事实 / 计划 / 创意 / 导入表 / 指标口径）
- get_data_schema_tool          查看某一类数据/某张表的字段与可用维度、指标
- query_ad_stat_tool            投放事实数据（ad_stat，支持聚合、维度、筛选、日期范围）
- query_ad_plan_tool            计划维表（ad_plan）
- query_ad_creative_tool        创意维表（ad_creative）
- query_imported_data_tool      用户导入数据（imported_table 登记的 imp_* 表）
- get_metric_definitions_tool   指标口径（显示名 / 定义 / 公式 / 单位 / 阈值）

纯函数、无 MCP 依赖：gateway facade（进程内调用）与 report_server（MCP 协议）
共用同一实现。所有标识符都来自白名单/登记元数据，过滤值全部参数绑定，
只走 app.core.db 只读引擎（db.assert_readonly_user 强制守卫）。
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from app.core import db
from app.semantic import SemanticError
from app.semantic.loader import load_manifest

DEFAULT_ROLE = "analyst"

TOOL_NAMES = (
    "list_data_sources_tool",
    "get_data_schema_tool",
    "query_ad_stat_tool",
    "query_ad_plan_tool",
    "query_ad_creative_tool",
    "query_imported_data_tool",
    "get_metric_definitions_tool",
)

QUERY_TOOL_NAMES = (
    "query_ad_stat_tool",
    "query_ad_plan_tool",
    "query_ad_creative_tool",
    "query_imported_data_tool",
)

TOOL_DESCRIPTIONS = {
    "list_data_sources_tool": "列出可访问的数据域：投放事实、计划、创意、已导入数据表和指标口径",
    "get_data_schema_tool": (
        "查看某一类数据的字段、可用维度与指标：data_type ∈ ad_stat/ad_plan/ad_creative/imported/metrics；"
        "imported 需要同时传 table_name"
    ),
    "query_ad_stat_tool": (
        "查询投放事实数据（ad_stat）：metrics 如 cost/leads/cpl/ctr/cvr/roi；"
        "dimensions 如 stat_date/channel/plan_id/plan_name/creative_id/creative_title/video_type；"
        "filters 为 [{dimension, op, value}]（op ∈ eq/ne/in/not_in/gte/lte/like/not_like）；"
        "date_start/date_end 为 YYYY-MM-DD；order_by 如 'cost desc'；limit ≤ 500"
    ),
    "query_ad_plan_tool": (
        "查询投放计划维表（ad_plan）：fields 可用 plan_id/plan_name/channel/budget/status/start_date/end_date；"
        "filters 为 [{field, op, value}]；order_by 如 'plan_id asc'；limit ≤ 500"
    ),
    "query_ad_creative_tool": (
        "查询投放创意维表（ad_creative，含所属计划与渠道）：fields 可用 creative_id/plan_id/plan_name/channel/"
        "title/video_type/duration_sec；filters 为 [{field, op, value}]；limit ≤ 500"
    ),
    "query_imported_data_tool": (
        "查询用户导入表（imported_table 中登记的 imp_* 表）：table_name 必填；支持 columns（默认全部列）、"
        "group_by、aggregations=[{column, op(sum/avg/min/max/count), alias}]、"
        "filters（[{field, op, value}]，或 {fields:[字段1,字段2], op:'like', value:'关键词'} 做多字段 OR 模糊匹配）、"
        "date_column+date_start/date_end、order_by、limit ≤ 500"
    ),
    "get_metric_definitions_tool": "查看指标口径：显示名、业务定义、计算公式、单位、告警阈值与别名",
}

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
_IDENT_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_AGG_OPS = {"sum", "avg", "min", "max", "count"}

# 计划 / 创意维表可查询字段（SQL 表达式只来自本白名单）
_PLAN_FIELDS = {
    "plan_id": "plan_id",
    "plan_name": "plan_name",
    "channel": "channel",
    "budget": "budget",
    "status": "status",
    "start_date": "start_date",
    "end_date": "end_date",
}
_CREATIVE_FIELDS = {
    "creative_id": "c.creative_id",
    "plan_id": "c.plan_id",
    "plan_name": "p.plan_name",
    "channel": "p.channel",
    "title": "c.title",
    "video_type": "c.video_type",
    "duration_sec": "c.duration_sec",
}
_IMPORTED_DEFAULT_LIMIT = 100


class DataToolError(Exception):
    """数据 MCP 工具的业务拒绝（未知数据域/字段/非法参数等，AI 可读可重试）。"""


# ---------------------------------------------------------------- 通用参数解析
def _as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _as_str_list(value: Any) -> list[str]:
    return [str(item).strip() for item in _as_list(value) if str(item).strip()]


def _as_dict_list(value: Any) -> list[dict[str, Any]]:
    return [item for item in _as_list(value) if isinstance(item, dict)]


def _safe_limit(value: Any, default: int = 100) -> int:
    try:
        return max(1, min(int(value or default), 500))
    except (TypeError, ValueError):
        return default


def _require_date(value: str, label: str) -> str:
    text = str(value or "").strip()
    try:
        dt.date.fromisoformat(text)
    except ValueError as exc:
        raise DataToolError(f"{label}日期非法：{value!r}（需 YYYY-MM-DD）") from exc
    return text


def _metric_expression(metric) -> str:
    if metric.agg == "sum":
        expr = f"SUM({metric.column})"
        if metric.decimals:
            return f"ROUND({expr}, {metric.decimals}) AS {metric.name}"
        return f"{expr} AS {metric.name}"
    numerator = f"SUM({metric.numerator})"
    denominator = f"NULLIF(SUM({metric.denominator}), 0)"
    expr = f"{numerator} / {denominator}"
    if metric.factor and metric.factor != 1.0:
        expr = f"({expr} * {metric.factor})"
    return f"ROUND({expr}, {metric.decimals}) AS {metric.name}"


def _bind_filter(
    fields: dict[str, str],
    field: str,
    op: str,
    value: Any,
    params: dict[str, Any],
    index: int,
    *,
    label: str = "过滤",
    enum_values: dict[str, list[str]] | None = None,
) -> str | None:
    if field not in fields:
        raise DataToolError(f"{label}字段 {field!r} 不存在，可用：{'、'.join(fields)}")
    op = str(op or "eq").strip().lower()
    if op not in _ALLOWED_OPS:
        raise DataToolError(f"不支持的操作符 {op!r}，可用：{'、'.join(sorted(_ALLOWED_OPS))}")
    expr = fields[field]
    if op in {"in", "not_in"}:
        values = value if isinstance(value, list) else [value]
        values = [item for item in values if str(item).strip() != ""]
        if not values:
            return None
        names = []
        for offset, item in enumerate(values):
            param = f"f{index}_{offset}"
            params[param] = item
            names.append(f":{param}")
        keyword = "IN" if op == "in" else "NOT IN"
        return f"{expr} {keyword} ({', '.join(names)})"
    text = str(value)
    if op in {"like", "not_like"}:
        text = f"%{text.strip('%')}%"
    if op in {"eq", "ne"} and enum_values and field in enum_values and enum_values[field]:
        legal = enum_values[field]
        if text not in legal:
            raise DataToolError(
                f"{label}字段 {field} 取值 {text!r} 不在合法枚举内：{'、'.join(legal)}"
            )
    param = f"f{index}"
    params[param] = text
    return f"{expr} {_SQL_OP[op]} :{param}"


def _apply_filters(
    fields: dict[str, str],
    raw_filters: Any,
    params: dict[str, Any],
    *,
    start_index: int = 0,
    enum_values: dict[str, list[str]] | None = None,
) -> list[str]:
    conditions: list[str] = []
    index_cursor = start_index * 10
    for item in _as_dict_list(raw_filters):
        op = str(item.get("op") or "eq").strip().lower()
        value = item.get("value", item.get("values"))
        # filters 项可传 fields 数组：同一操作符作用在多个字段上按 OR 组合，
        # 用于「品牌/客户名可能落在 customer_name / account_name / plan_name 任一名称列」的模糊匹配。
        raw_fields = item.get("fields")
        if isinstance(raw_fields, list) and raw_fields:
            fragments: list[str] = []
            for name in raw_fields:
                field = str(name or "").strip()
                if not field or value is None:
                    continue
                fragment = _bind_filter(
                    fields,
                    field,
                    op,
                    value,
                    params,
                    index_cursor,
                    enum_values=enum_values,
                )
                index_cursor += 1
                if fragment:
                    fragments.append(fragment)
            if fragments:
                conditions.append(
                    fragments[0] if len(fragments) == 1 else "(" + " OR ".join(fragments) + ")"
                )
            continue
        field = str(item.get("dimension") or item.get("field") or "").strip()
        if not field or value is None:
            continue
        fragment = _bind_filter(
            fields,
            field,
            op,
            value,
            params,
            index_cursor,
            enum_values=enum_values,
        )
        index_cursor += 1
        if fragment:
            conditions.append(fragment)
    return conditions


def _order_clause(raw: str, allowed_outputs: set[str], expr_map: dict[str, str] | None = None) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    matched = _ORDER_PATTERN.match(text)
    if not matched:
        raise DataToolError(f"排序表达式非法：{text!r}（示例：cost desc）")
    field = matched.group(1)
    direction = (matched.group(2) or "desc").lower()
    if field not in allowed_outputs:
        raise DataToolError(
            f"排序字段 {field} 不在本次输出范围内，可用：{'、'.join(sorted(allowed_outputs))}"
        )
    if expr_map and field in expr_map:
        return f"{expr_map[field]} {direction}"
    return f"{field} {direction}"


def _run_select(
    sql: str,
    params: dict[str, Any],
    limit: int,
    *,
    dry_run: bool,
    tables: list[str],
) -> dict[str, Any]:
    if dry_run:
        return {
            "sql": sql,
            "columns": [],
            "rows": [],
            "truncated": False,
            "tables": sorted(set(tables)),
        }
    db.assert_readonly_user()
    try:
        columns, rows = db.execute_select(sql, max_rows=limit, params=params)
    except Exception as exc:  # noqa: BLE001 - 统一收敛为 AI 可读业务错误
        raise DataToolError(f"查询执行失败：{str(exc)[:300]}") from exc
    return {
        "sql": sql,
        "columns": list(columns),
        "rows": list(rows),
        "truncated": bool(getattr(rows, "truncated", False)),
        "tables": sorted(set(tables)),
    }


# ---------------------------------------------------------------- 元数据 / 目录
def _columns_meta(table_name: str) -> list[dict[str, str]]:
    from app.core import meta_store

    table = (meta_store.load_tables_config().get(table_name) or {})
    columns = table.get("columns") or {}
    items: list[dict[str, str]] = []
    for name, desc in columns.items():
        text = str(desc or "").strip()
        type_name = ""
        parts = text.split(" ", 1)
        if parts and re.match(r"^[A-Za-z]+(\([^)]*\))?$", parts[0]):
            type_name = parts[0]
            text = parts[1].strip() if len(parts) > 1 else ""
        if name == "embedding":
            continue
        items.append({"name": str(name), "type": type_name, "description": text})
    return items


def _imported_columns(row: dict[str, Any]) -> list[dict[str, str]]:
    raw = row.get("columns_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = []
    items: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        items.append(
            {
                "name": name,
                "type": str(item.get("type") or ""),
                "description": str(item.get("original") or ""),
            }
        )
    return items


def _imported_rows(engine=None) -> list[dict[str, Any]]:
    from sqlalchemy import text

    engine = engine or db.get_read_engine()
    with engine.connect() as conn:
        result = conn.execute(
            text(
                "SELECT table_name, display_name, description, source_file, row_count, "
                "platform, last_import_at, columns_json FROM imported_table ORDER BY table_name"
            )
        )
        rows = [dict(row) for row in result.mappings().all()]
    return [row for row in rows if str(row.get("table_name") or "").lower().startswith("imp_")]


def _imported_row(table_name: str, engine=None) -> dict[str, Any]:
    name = str(table_name or "").strip().lower()
    if not _IDENT_PATTERN.match(name) or not name.startswith("imp_"):
        raise DataToolError(f"非法导入表名：{table_name!r}（仅允许 imp_ 前缀的登记表）")
    for row in _imported_rows(engine):
        if str(row.get("table_name") or "").lower() == name:
            return row
    raise DataToolError(
        f"导入表 {name} 不存在或未登记，可用：{'、'.join(str(r['table_name']) for r in _imported_rows(engine)) or '无'}"
    )


def list_data_sources_impl(role: str = DEFAULT_ROLE) -> dict[str, Any]:
    manifest = load_manifest()
    imported_rows = _imported_rows()
    tables = []
    for row in imported_rows:
        columns = _imported_columns(row)
        tables.append(
            {
                "table_name": row.get("table_name"),
                "display_name": row.get("display_name") or row.get("table_name"),
                "description": str(row.get("description") or "")[:200],
                "platform": row.get("platform") or "",
                "row_count": row.get("row_count") or 0,
                "columns": [item["name"] for item in columns],
                "column_details": columns,
            }
        )
    return {
        "data_types": [
            {
                "data_type": "ad_stat",
                "display_name": "投放事实数据",
                "description": "投放日统计事实表：消耗、曝光、点击、线索、转化、成交金额，支持按日期/渠道/计划/创意聚合",
                "tool": "query_ad_stat_tool",
                "dimensions": list(manifest.dimensions),
                "metrics": list(manifest.metrics),
            },
            {
                "data_type": "ad_plan",
                "display_name": "投放计划",
                "description": "投放计划维表：计划名称、渠道、预算、状态与投放周期",
                "tool": "query_ad_plan_tool",
                "fields": list(_PLAN_FIELDS),
            },
            {
                "data_type": "ad_creative",
                "display_name": "投放创意",
                "description": "投放创意维表：创意标题、类型、时长及所属计划/渠道",
                "tool": "query_ad_creative_tool",
                "fields": list(_CREATIVE_FIELDS),
            },
            {
                "data_type": "imported",
                "display_name": "导入数据",
                "description": "用户上传的 CSV/Excel/截图解析后登记的 imp_* 数据表",
                "tool": "query_imported_data_tool",
                "tables": tables,
            },
        ],
        "metric_tool": "get_metric_definitions_tool",
    }


def get_data_schema_impl(data_type: str = "", table_name: str = "", role: str = DEFAULT_ROLE) -> dict[str, Any]:
    kind = str(data_type or "").strip().lower()
    if kind == "ad_stat":
        manifest = load_manifest()
        columns = _columns_meta("ad_stat")
        return {
            "data_type": "ad_stat",
            "display_name": "投放事实数据",
            "description": "投放日统计事实表",
            "tool": "query_ad_stat_tool",
            "columns": columns,
            "dimensions": [
                {
                    "name": name,
                    "display_name": dim.display_name,
                    "data_type": dim.data_type,
                    "values": dim.values,
                }
                for name, dim in manifest.dimensions.items()
            ],
            "metrics": [
                {
                    "name": name,
                    "display_name": metric.display_name,
                    "definition": metric.definition,
                    "unit": metric.unit,
                }
                for name, metric in manifest.metrics.items()
            ],
        }
    if kind in {"ad_plan", "ad_creative"}:
        fields = _PLAN_FIELDS if kind == "ad_plan" else _CREATIVE_FIELDS
        return {
            "data_type": kind,
            "display_name": "投放计划" if kind == "ad_plan" else "投放创意",
            "tool": f"query_{kind}_tool",
            "columns": _columns_meta(kind),
            "fields": list(fields),
        }
    if kind == "imported":
        if not table_name:
            raise DataToolError("查看导入表结构需要同时传 table_name，可先调用 list_data_sources_tool")
        row = _imported_row(table_name)
        return {
            "data_type": "imported",
            "table_name": row.get("table_name"),
            "display_name": row.get("display_name") or row.get("table_name"),
            "description": str(row.get("description") or ""),
            "platform": row.get("platform") or "",
            "row_count": row.get("row_count") or 0,
            "tool": "query_imported_data_tool",
            "columns": _imported_columns(row),
        }
    if kind == "metrics":
        return {"data_type": "metrics", "metrics": get_metric_definitions_impl()["metrics"]}
    raise DataToolError(
        f"未知数据域 {data_type!r}，可用：ad_stat、ad_plan、ad_creative、imported、metrics"
    )


def get_metric_definitions_impl(metric_names: Any = None) -> dict[str, Any]:
    from app.core import meta_store

    config = meta_store.load_metrics_config()
    wanted = _as_str_list(metric_names)
    metrics = []
    for name, item in config.items():
        if wanted and str(name) not in wanted:
            continue
        metrics.append(
            {
                "name": str(name),
                "display_name": item.get("display_name", name),
                "definition": item.get("definition", ""),
                "formula": item.get("formula", ""),
                "unit": item.get("unit", ""),
                "threshold": item.get("threshold"),
                "threshold_op": item.get("threshold_op", ""),
                "aliases": item.get("aliases") or [],
            }
        )
    unknown = [name for name in wanted if name not in config]
    if unknown:
        raise DataToolError(f"未知指标 {unknown}，可用：{'、'.join(config)}")
    return {"metrics": metrics}


# ---------------------------------------------------------------- 投放事实
def _manifest_metric_names() -> list[str]:
    return list(load_manifest().metrics)


def query_ad_stat_impl(
    metrics: Any = None,
    dimensions: Any = None,
    filters: Any = None,
    date_start: str = "",
    date_end: str = "",
    order_by: str = "",
    limit: int = 100,
    *,
    role: str = DEFAULT_ROLE,
    dry_run: bool = False,
) -> dict[str, Any]:
    manifest = load_manifest()
    metric_names = _as_str_list(metrics)
    dim_names = _as_str_list(dimensions)
    if not metric_names:
        metric_names = ["cost", "leads", "cpl"]
    unknown_metrics = [name for name in metric_names if name not in manifest.metrics]
    if unknown_metrics:
        raise DataToolError(
            f"未知指标 {unknown_metrics}，可用：{'、'.join(manifest.metrics)}"
        )
    unknown_dims = [name for name in dim_names if name not in manifest.dimensions]
    if unknown_dims:
        raise DataToolError(
            f"未知维度 {unknown_dims}，可用：{'、'.join(manifest.dimensions)}"
        )
    metric_names = list(dict.fromkeys(metric_names))
    dim_names = list(dict.fromkeys(dim_names))

    dim_columns = {name: manifest.dimensions[name].column for name in manifest.dimensions}
    enum_values = {
        name: list(manifest.dimensions[name].values)
        for name in manifest.dimensions
        if manifest.dimensions[name].values
    }
    params: dict[str, Any] = {}
    conditions: list[str] = []
    used_exprs: list[str] = [dim_columns[name] for name in dim_names]
    if date_start:
        params["date_start"] = _require_date(date_start, "开始")
        conditions.append(f"{dim_columns['stat_date']} >= :date_start")
    if date_end:
        params["date_end"] = _require_date(date_end, "结束")
        conditions.append(f"{dim_columns['stat_date']} <= :date_end")
    for item in manifest.role_filters.get(role) or []:
        if item.dimension not in dim_columns:
            continue
        fragment = _bind_filter(
            dim_columns,
            item.dimension,
            item.op,
            item.values,
            params,
            len(conditions),
            label="行级权限",
            enum_values=enum_values,
        )
        if fragment:
            conditions.append(fragment)
            used_exprs.append(dim_columns[item.dimension])
    filter_items = _as_dict_list(filters)
    for offset, item in enumerate(filter_items):
        field = str(item.get("dimension") or item.get("field") or "").strip()
        op = str(item.get("op") or "eq").strip().lower()
        value = item.get("value", item.get("values"))
        if not field or value is None:
            continue
        fragment = _bind_filter(
            dim_columns,
            field,
            op,
            value,
            params,
            100 + offset,
            enum_values=enum_values,
        )
        if fragment:
            conditions.append(fragment)
            used_exprs.append(dim_columns[field])

    joins: list[str] = []
    if any("p." in expr for expr in used_exprs):
        joins.append("JOIN ad_plan p ON p.plan_id = s.plan_id")
    if any("c." in expr for expr in used_exprs):
        joins.append("JOIN ad_creative c ON c.creative_id = s.creative_id")
    select_parts = [dim_columns[name] for name in dim_names]
    select_parts += [_metric_expression(manifest.metrics[name]) for name in metric_names]
    if not select_parts:
        raise DataToolError("至少需要一个指标或维度")
    sql = f"SELECT {', '.join(select_parts)}\nFROM ad_stat s"
    if joins:
        sql += "\n" + "\n".join(joins)
    if conditions:
        sql += "\nWHERE " + "\n  AND ".join(conditions)
    if dim_names:
        sql += "\nGROUP BY " + ", ".join(dim_columns[name] for name in dim_names)
    outputs = set(metric_names) | set(dim_names)
    order = str(order_by or "").strip()
    if not order and "stat_date" in dim_names:
        order = "stat_date asc"
    if order:
        order_exprs = {name: dim_columns[name] for name in dim_names}
        sql += "\nORDER BY " + _order_clause(order, outputs, order_exprs)
    safe_limit = _safe_limit(limit)
    sql += f"\nLIMIT {safe_limit}"
    tables = ["ad_stat"] + (["ad_plan"] if "p." in sql else []) + (
        ["ad_creative"] if "c." in sql else []
    )
    return _run_select(sql, params, safe_limit, dry_run=dry_run, tables=tables)


# ---------------------------------------------------------------- 计划 / 创意维表
def query_ad_plan_impl(
    fields: Any = None,
    filters: Any = None,
    order_by: str = "",
    limit: int = 100,
    *,
    role: str = DEFAULT_ROLE,
    dry_run: bool = False,
) -> dict[str, Any]:
    wanted = _as_str_list(fields) or list(_PLAN_FIELDS)
    unknown = [name for name in wanted if name not in _PLAN_FIELDS]
    if unknown:
        raise DataToolError(f"未知字段 {unknown}，可用：{'、'.join(_PLAN_FIELDS)}")
    wanted = list(dict.fromkeys(wanted))
    params: dict[str, Any] = {}
    conditions = _apply_filters(_PLAN_FIELDS, filters, params)
    select_parts = [_PLAN_FIELDS[name] for name in wanted]
    sql = f"SELECT {', '.join(select_parts)}\nFROM ad_plan"
    if conditions:
        sql += "\nWHERE " + "\n  AND ".join(conditions)
    order = _order_clause(
        order_by or "plan_id asc", set(wanted), {name: _PLAN_FIELDS[name] for name in wanted}
    )
    if order:
        sql += f"\nORDER BY {order}"
    safe_limit = _safe_limit(limit)
    sql += f"\nLIMIT {safe_limit}"
    return _run_select(sql, params, safe_limit, dry_run=dry_run, tables=["ad_plan"])


def query_ad_creative_impl(
    fields: Any = None,
    filters: Any = None,
    order_by: str = "",
    limit: int = 100,
    *,
    role: str = DEFAULT_ROLE,
    dry_run: bool = False,
) -> dict[str, Any]:
    wanted = _as_str_list(fields) or list(_CREATIVE_FIELDS)
    unknown = [name for name in wanted if name not in _CREATIVE_FIELDS]
    if unknown:
        raise DataToolError(f"未知字段 {unknown}，可用：{'、'.join(_CREATIVE_FIELDS)}")
    wanted = list(dict.fromkeys(wanted))
    params: dict[str, Any] = {}
    conditions = _apply_filters(_CREATIVE_FIELDS, filters, params)
    select_parts = [_CREATIVE_FIELDS[name] for name in wanted]
    sql = f"SELECT {', '.join(select_parts)}\nFROM ad_creative c\nJOIN ad_plan p ON p.plan_id = c.plan_id"
    if conditions:
        sql += "\nWHERE " + "\n  AND ".join(conditions)
    order = _order_clause(
        order_by or "creative_id asc",
        set(wanted),
        {name: _CREATIVE_FIELDS[name] for name in wanted},
    )
    if order:
        sql += f"\nORDER BY {order}"
    safe_limit = _safe_limit(limit)
    sql += f"\nLIMIT {safe_limit}"
    return _run_select(
        sql, params, safe_limit, dry_run=dry_run, tables=["ad_creative", "ad_plan"]
    )


# ---------------------------------------------------------------- 导入数据
def _parse_aggregations(raw: Any, columns: set[str]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    aliases: set[str] = set()
    for index, item in enumerate(_as_dict_list(raw)):
        column = str(item.get("column") or "").strip()
        op = str(item.get("op") or "sum").strip().lower()
        if op not in _AGG_OPS:
            raise DataToolError(f"不支持的聚合操作 {op!r}，可用：{'、'.join(sorted(_AGG_OPS))}")
        if op == "count" and column in {"", "*"}:
            column = "*"
        elif column not in columns:
            raise DataToolError(f"聚合字段 {column!r} 不在表字段内：{'、'.join(sorted(columns))}")
        alias = str(item.get("alias") or "").strip()
        if not alias:
            alias = f"{op}_{'all' if column == '*' else column}"
        if not _IDENT_PATTERN.match(alias) or alias in aliases:
            alias = f"{alias or 'agg'}_{index}"
        aliases.add(alias)
        result.append({"column": column, "op": op, "alias": alias})
    return result


def query_imported_data_impl(
    table_name: str,
    columns: Any = None,
    group_by: Any = None,
    aggregations: Any = None,
    filters: Any = None,
    date_column: str = "",
    date_start: str = "",
    date_end: str = "",
    order_by: str = "",
    limit: int = _IMPORTED_DEFAULT_LIMIT,
    *,
    role: str = DEFAULT_ROLE,
    dry_run: bool = False,
) -> dict[str, Any]:
    row = _imported_row(table_name)
    table = str(row.get("table_name")).lower()
    meta_columns = _imported_columns(row)
    available = {item["name"]: item["name"] for item in meta_columns}
    if not available:
        raise DataToolError(f"导入表 {table} 缺少字段元数据，无法查询")
    selected = _as_str_list(columns) or list(available)
    unknown = [name for name in selected if name not in available]
    if unknown:
        raise DataToolError(
            f"字段 {unknown} 不在表 {table} 内，可用：{'、'.join(available)}"
        )
    selected = list(dict.fromkeys(selected))
    group_fields = _as_str_list(group_by)
    unknown_groups = [name for name in group_fields if name not in available]
    if unknown_groups:
        raise DataToolError(
            f"分组字段 {unknown_groups} 不在表 {table} 内，可用：{'、'.join(available)}"
        )
    group_fields = list(dict.fromkeys(group_fields))
    agg_items = _parse_aggregations(aggregations, set(available))

    params: dict[str, Any] = {}
    conditions: list[str] = []
    if date_start or date_end:
        if not date_column:
            raise DataToolError("使用日期范围过滤时必须同时提供 date_column")
        if date_column not in available:
            raise DataToolError(
                f"日期字段 {date_column!r} 不在表 {table} 内，可用：{'、'.join(available)}"
            )
        if date_start:
            params["date_start"] = _require_date(date_start, "开始")
            conditions.append(f"{available[date_column]} >= :date_start")
        if date_end:
            params["date_end"] = _require_date(date_end, "结束")
            conditions.append(f"{available[date_column]} <= :date_end")
    conditions.extend(_apply_filters(available, filters, params, start_index=10))

    if agg_items or group_fields:
        select_parts: list[str] = [available[name] for name in group_fields]
        outer_fields: set[str] = set(group_fields)
        order_exprs = {name: available[name] for name in group_fields}
        for name in selected:
            if name not in group_fields and not agg_items:
                raise DataToolError(
                    f"分组聚合查询的 columns 只能包含 group_by 字段，当前多出：{name!r}"
                )
        for agg in agg_items:
            column_expr = "*" if agg["column"] == "*" else available[agg["column"]]
            select_parts.append(f"{agg['op'].upper()}({column_expr}) AS {agg['alias']}")
            outer_fields.add(agg["alias"])
            order_exprs[agg["alias"]] = agg["alias"]
        if not select_parts:
            raise DataToolError("至少需要一个分组字段或聚合指标")
        sql = f"SELECT {', '.join(select_parts)}\nFROM {table}"
        if conditions:
            sql += "\nWHERE " + "\n  AND ".join(conditions)
        if group_fields:
            sql += "\nGROUP BY " + ", ".join(available[name] for name in group_fields)
        order = _order_clause(order_by, outer_fields, order_exprs)
    else:
        sql = f"SELECT {', '.join(available[name] for name in selected)}\nFROM {table}"
        if conditions:
            sql += "\nWHERE " + "\n  AND ".join(conditions)
        order = _order_clause(order_by, set(selected), available)
    if order:
        sql += f"\nORDER BY {order}"
    safe_limit = _safe_limit(limit, _IMPORTED_DEFAULT_LIMIT)
    sql += f"\nLIMIT {safe_limit}"
    return _run_select(sql, params, safe_limit, dry_run=dry_run, tables=[table])


# ---------------------------------------------------------------- facade dispatch
def call_data_tool(tool: str, args: dict[str, Any] | None, *, role: str = DEFAULT_ROLE) -> dict[str, Any]:
    params = dict(args or {})
    try:
        if tool == "list_data_sources_tool":
            return list_data_sources_impl(role=role)
        if tool == "get_data_schema_tool":
            return get_data_schema_impl(
                str(params.get("data_type") or ""),
                str(params.get("table_name") or ""),
                role=role,
            )
        if tool == "get_metric_definitions_tool":
            return get_metric_definitions_impl(params.get("metrics") or params.get("metric_names"))
        if tool == "query_ad_stat_tool":
            return query_ad_stat_impl(
                metrics=params.get("metrics"),
                dimensions=params.get("dimensions"),
                filters=params.get("filters"),
                date_start=str(params.get("date_start") or ""),
                date_end=str(params.get("date_end") or ""),
                order_by=str(params.get("order_by") or ""),
                limit=_safe_limit(params.get("limit")),
                role=role,
                dry_run=bool(params.get("dry_run")),
            )
        if tool == "query_ad_plan_tool":
            return query_ad_plan_impl(
                fields=params.get("fields"),
                filters=params.get("filters"),
                order_by=str(params.get("order_by") or ""),
                limit=_safe_limit(params.get("limit")),
                role=role,
                dry_run=bool(params.get("dry_run")),
            )
        if tool == "query_ad_creative_tool":
            return query_ad_creative_impl(
                fields=params.get("fields"),
                filters=params.get("filters"),
                order_by=str(params.get("order_by") or ""),
                limit=_safe_limit(params.get("limit")),
                role=role,
                dry_run=bool(params.get("dry_run")),
            )
        if tool == "query_imported_data_tool":
            return query_imported_data_impl(
                table_name=str(params.get("table_name") or ""),
                columns=params.get("columns"),
                group_by=params.get("group_by"),
                aggregations=params.get("aggregations"),
                filters=params.get("filters"),
                date_column=str(params.get("date_column") or ""),
                date_start=str(params.get("date_start") or ""),
                date_end=str(params.get("date_end") or ""),
                order_by=str(params.get("order_by") or ""),
                limit=_safe_limit(params.get("limit"), _IMPORTED_DEFAULT_LIMIT),
                role=role,
                dry_run=bool(params.get("dry_run")),
            )
    except DataToolError:
        raise
    except SemanticError as exc:
        raise DataToolError(str(exc)) from exc
    raise DataToolError(f"未知数据工具：{tool}")
