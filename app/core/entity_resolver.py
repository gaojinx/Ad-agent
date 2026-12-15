"""识别问题里的账号/客户数字 ID，并解析它在导入表中的归属关系。

背景：运营常把「客户ID」当成「账号ID」来问（例如客户 3065291 名下有三个账号）。
如果直接按账号字段过滤，会得到 0 行，回答却变成「没有这个账号的数据」。
这里在生成 SQL 前先查一次 ID 归属：

- 命中客户ID：说明它是什么、列出名下账号，并按客户字段过滤、按账号拆分取数；
- 命中账号ID：说明它属于哪个客户，正常按账号取数；
- 同时命中/未命中：也给出明确解释，不让模型凭空判断。

只查询 imported_table 登记的导入表，且表名/字段名来自登记信息，
用户输入只作为参数值绑定，不拼接 SQL。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from sqlalchemy import text

from app.core import db

# 5~12 位数字才视为业务 ID；日期、金额、百分比等排除在外
_ID_RE = re.compile(r"(?<![\d.])(\d{5,12})(?![\d.])")
_DATE_LIKE_RE = re.compile(r"^(?:19|20)\d{6}$")
_ORIGINAL_NAME_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s+\S+.*（原列名：(.+)）\s*$"
)

_MAX_ACCOUNTS = 100
_RESOLVE_ROWS = 500
_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _safe_ident(name: Any) -> str:
    """表名/字段名只允许导入层生成的合法标识符，避免拼 SQL 时被注入。"""
    value = str(name or "").strip()
    return value if _IDENT_RE.match(value) else ""


@dataclass
class EntityColumns:
    """一张导入表里与账号/客户相关的字段映射。"""

    table_name: str
    display_name: str = ""
    account_id: str = ""
    account_name: str = ""
    customer_id: str = ""
    customer_name: str = ""
    stat_date: str = ""
    cost: str = ""
    impression: str = ""
    click: str = ""
    revenue: str = ""
    # 结果列别名：订单提交金额优先用 order_amount（展示为「下单金额」），
    # 其他表仍用 revenue（展示为「成交金额」）
    revenue_alias: str = "revenue"
    # 其他常用指标：别名 -> 物理列名
    metrics: dict[str, str] = field(default_factory=dict)

    def has_entity(self) -> bool:
        return bool(self.account_id or self.customer_id)


@dataclass
class EntityResolution:
    """一个数字 ID 的解析结果。"""

    value: str
    kind: str  # customer / account / both / unknown
    table_name: str = ""
    display_name: str = ""
    account_id: str = ""
    account_name: str = ""
    customer_id: str = ""
    customer_name: str = ""
    accounts: list[dict[str, str]] = field(default_factory=list)
    columns: EntityColumns | None = None
    note: str = ""

    @property
    def is_customer(self) -> bool:
        return self.kind == "customer"


def extract_identifiers(text: str) -> list[str]:
    """从问题里提取可能的业务 ID；过滤 20261208 这类日期数字。"""
    cleaned = str(text or "")
    # 去掉完整日期写法，避免把 20261208 当成 ID
    cleaned = re.sub(r"(?:19|20)\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?", " ", cleaned)
    result: list[str] = []
    for match in _ID_RE.finditer(cleaned):
        value = match.group(1)
        if _DATE_LIKE_RE.match(value):
            continue
        # 数字后面紧跟「元/%/万/条/天/日/月/年」时更像数值，不是 ID
        tail = cleaned[match.end() : match.end() + 1]
        if tail in {"元", "%", "万", "条", "天", "日", "月", "年", "次", "个"}:
            continue
        if value not in result:
            result.append(value)
    return result


_DATA_HINTS = (
    "数据",
    "消耗",
    "花费",
    "曝光",
    "展示",
    "点击",
    "播放",
    "互动",
    "涨粉",
    "粉丝",
    "预约",
    "直播",
    "成本",
    "roi",
    "投产比",
    "转化",
    "成交",
    "下单",
    "金额",
    "多少",
    "排名",
    "趋势",
    "日报",
    "报表",
    "情况",
    "分析",
    "表现",
    "12/",
    "12月",
    "昨天",
    "今天",
    "最近",
    "上周",
    "本周",
)


def is_identity_question(text: str) -> bool:
    """判断用户是不是只在问“这个数字是什么/是谁”，而不是要取数。"""
    value = str(text or "").strip()
    if not value:
        return False
    if re.fullmatch(r"[\s:：,，。.!！?？]*\d{5,12}[\s:：,，。.!！?？]*", value):
        return True
    lowered = value.lower()
    if any(word in lowered for word in _DATA_HINTS):
        return False
    return any(
        phrase in value
        for phrase in (
            "是什么",
            "是谁",
            "哪个账号",
            "哪个客户",
            "属于谁",
            "属于哪个",
            "是账号还是客户",
            "是客户还是账号",
            "什么id",
            "什么ID",
            "有哪些账号",
            "有哪些账户",
            "哪些账号",
            "哪些账户",
            "名下账号",
            "下面有哪些",
        )
    )


def _norm(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _parse_columns_json(value: Any) -> dict[str, str]:
    if not value:
        return {}
    try:
        items = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return {}
    if not isinstance(items, list):
        return {}
    mapping: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        original = str(item.get("original") or "").strip()
        if name:
            mapping[name] = original or name
    return mapping


def _parse_description(value: Any) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in str(value or "").splitlines():
        match = _ORIGINAL_NAME_RE.match(line)
        if match:
            mapping[match.group(1)] = match.group(2)
    return mapping


def column_originals(row: dict[str, Any]) -> dict[str, str]:
    """物理列名 -> 原始中文表头；columns_json 优先，旧表从描述解析。"""
    mapping = _parse_columns_json(row.get("columns_json"))
    if mapping:
        return mapping
    return _parse_description(row.get("description"))


def _first(mapping: dict[str, str], predicates: Iterable[Any], default: str = "") -> str:
    for name, original in mapping.items():
        if any(predicate(name, original) for predicate in predicates):
            return name
    return default


def entity_columns(row: dict[str, Any]) -> EntityColumns:
    """从导入表登记行解析账号/客户/指标字段。"""
    mapping = column_originals(row)
    table_name = str(row.get("table_name") or "")
    display_name = str(row.get("display_name") or table_name)
    lowered = {name.lower(): name for name in mapping}

    def pick(*needles: str, exclude: tuple[str, ...] = ()) -> str:
        for name, original in mapping.items():
            text_value = _norm(original)
            if any(word in text_value for word in needles) and not any(
                word in text_value for word in exclude
            ):
                return name
        return ""

    account_id = pick("账号id", "账户id", "账号编号", "账户编号", exclude=("客户", "广告主"))
    customer_id = pick("客户id", "客户编号", "广告主id", "广告主编号")
    account_name = pick("账号名称", "账户名称", exclude=("客户", "广告主"))
    customer_name = pick("客户名称", "广告主名称")
    stat_date = lowered.get("stat_date") or pick("日期")
    cost = lowered.get("cost") or pick("消耗", "花费")
    impression = lowered.get("impression") or pick("展示量", "曝光量")
    click = lowered.get("click") or pick("点击量")
    revenue = (
        lowered.get("revenue")
        or lowered.get("order_amount")
        or pick("订单提交金额", "成交金额", "支付金额")
    )
    revenue_original = _norm(mapping.get(revenue, "")) if revenue else ""
    revenue_alias = (
        "order_amount"
        if any(word in revenue_original for word in ("订单", "下单"))
        else "revenue"
    )

    # 其他高频指标：只在字段存在时加入，报告/表格可以按需展示
    metric_specs = {
        "play_count": ("播放量",),
        "interaction_count": ("互动量",),
        "follower_gain": ("涨粉数",),
        "live_reservation": ("直播间预约数",),
        "play_cost": ("播放成本",),
        "fans_cost": ("涨粉成本",),
        "comment_click": ("评论点击数",),
        "comment_click_cost": ("评论点击成本",),
        "live_reservation_cost": ("直播间预约成本",),
    }
    metrics: dict[str, str] = {}
    used = {cost, impression, click, revenue}
    for alias, needles in metric_specs.items():
        column = pick(*needles)
        # 「播放互动量」也包含「互动量」，优先精确匹配，避免串列
        if alias == "interaction_count" and column:
            for name, original in mapping.items():
                if _norm(original) == "互动量":
                    column = name
                    break
        if column and column not in used:
            metrics[alias] = column
            used.add(column)

    return EntityColumns(
        table_name=_safe_ident(table_name),
        display_name=display_name,
        account_id=_safe_ident(account_id),
        account_name=_safe_ident(account_name),
        customer_id=_safe_ident(customer_id),
        customer_name=_safe_ident(customer_name),
        stat_date=_safe_ident(stat_date),
        cost=_safe_ident(cost),
        impression=_safe_ident(impression),
        click=_safe_ident(click),
        revenue=_safe_ident(revenue),
        revenue_alias=revenue_alias,
        metrics={
            alias: column
            for alias, column in ((a, _safe_ident(c)) for a, c in metrics.items())
            if column
        },
    )


def load_imported_tables(engine=None) -> list[dict[str, Any]]:
    """读取导入表登记；数据库不可用时返回空列表。"""
    try:
        conn_engine = engine or db.get_read_engine()
        with conn_engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT table_name, display_name, description, columns_json, created_at "
                    "FROM imported_table ORDER BY created_at DESC"
                )
            ).mappings()
            return [dict(row) for row in rows]
    except Exception:
        return []


def _query_matches(
    table: dict[str, Any],
    columns: EntityColumns,
    value: str,
    engine=None,
) -> list[dict[str, Any]]:
    select_parts: list[str] = []
    if columns.account_id:
        select_parts.append(f"`{columns.account_id}` AS account_id")
    else:
        select_parts.append("NULL AS account_id")
    if columns.account_name:
        select_parts.append(f"`{columns.account_name}` AS account_name")
    else:
        select_parts.append("NULL AS account_name")
    if columns.customer_id:
        select_parts.append(f"`{columns.customer_id}` AS customer_id")
    else:
        select_parts.append("NULL AS customer_id")
    if columns.customer_name:
        select_parts.append(f"`{columns.customer_name}` AS customer_name")
    else:
        select_parts.append("NULL AS customer_name")

    where_parts: list[str] = []
    if columns.account_id:
        where_parts.append(f"`{columns.account_id}` = :value")
    if columns.customer_id:
        where_parts.append(f"`{columns.customer_id}` = :value")
    if not where_parts:
        return []

    sql = (
        f"SELECT DISTINCT {', '.join(select_parts)} "
        f"FROM `{columns.table_name}` WHERE {' OR '.join(where_parts)} "
        f"LIMIT {_RESOLVE_ROWS}"
    )
    try:
        _cols, rows = db.execute_select(
            sql,
            _RESOLVE_ROWS,
            {"value": value},
        )
        return [dict(row) for row in rows]
    except Exception:
        # 解析失败不阻断主链路，交给正常 SQL 生成
        return []


def _same_id(left: Any, right: str) -> bool:
    if left is None:
        return False
    text_value = str(left).strip()
    if text_value.endswith(".0"):
        text_value = text_value[:-2]
    return text_value == str(right)


def _dedupe_accounts(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    accounts: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        account_id = str(row.get("account_id") or "").strip()
        if not account_id or account_id in seen:
            continue
        seen.add(account_id)
        accounts.append(
            {
                "account_id": account_id,
                "account_name": str(row.get("account_name") or "").strip(),
            }
        )
    accounts.sort(key=lambda item: item["account_id"])
    return accounts[:_MAX_ACCOUNTS]


def _account_list_text(accounts: list[dict[str, str]], limit: int = 20) -> str:
    parts = []
    for item in accounts[:limit]:
        name = item.get("account_name") or "未命名账号"
        parts.append(f"{item['account_id']}（{name}）")
    text_value = "、".join(parts)
    if len(accounts) > limit:
        text_value += f" 等 {len(accounts)} 个账号"
    return text_value


def _build_resolution(
    value: str,
    table: dict[str, Any],
    columns: EntityColumns,
    rows: list[dict[str, Any]],
    question: str,
) -> EntityResolution:
    account_rows = [row for row in rows if _same_id(row.get("account_id"), value)]
    customer_rows = [row for row in rows if _same_id(row.get("customer_id"), value)]
    accounts = _dedupe_accounts(rows)

    if account_rows and customer_rows:
        kind = "both"
        if "客户" in question:
            kind = "customer"
        elif any(word in question for word in ("账号", "账户")):
            kind = "account"
    elif customer_rows:
        kind = "customer"
    elif account_rows:
        kind = "account"
    else:
        kind = "unknown"

    sample = (customer_rows or account_rows or rows or [{}])[0]
    account_id = str(sample.get("account_id") or "")
    account_name = str(sample.get("account_name") or "")
    customer_id = str(sample.get("customer_id") or "")
    customer_name = str(sample.get("customer_name") or "")

    resolution = EntityResolution(
        value=value,
        kind=kind,
        table_name=columns.table_name,
        display_name=columns.display_name,
        account_id=account_id,
        account_name=account_name,
        customer_id=customer_id,
        customer_name=customer_name,
        accounts=accounts,
        columns=columns,
    )

    if kind == "customer":
        owner = f"（客户名称：{customer_name}）" if customer_name else ""
        parts = [f"{value} 是**客户ID**{owner}，不是账号ID。"]
        if accounts:
            parts.append(f"该客户名下账号ID：{_account_list_text(accounts)}。")
        else:
            parts.append("该客户名下暂时没有查到账号。")
        resolution.note = "".join(parts)
    elif kind == "account":
        owner = ""
        if customer_id:
            owner = f"，所属客户ID：{customer_id}"
            if customer_name:
                owner += f"（{customer_name}）"
        account_label = f"（账号名称：{account_name}）" if account_name else ""
        resolution.note = f"{value} 是**账号ID**{account_label}{owner}。"
    elif kind == "both":
        resolution.note = (
            f"{value} 同时命中**账号ID**和**客户ID**。"
            "为避免混淆，下面按当前问题里的对象类型取数；如果不对，请说明要查账号还是客户。"
        )
    else:
        resolution.note = (
            f"未在导入表中识别到 {value} 对应的账号或客户。"
            "它可能是其他系统的ID，或该账号尚未导入当前数据表。"
        )
    return resolution


def resolve(question: str, engine=None) -> EntityResolution | None:
    """解析问题里第一个业务 ID 的归属；没有 ID 时返回 None。"""
    identifiers = extract_identifiers(question)
    if not identifiers:
        return None
    value = identifiers[0]
    tables = load_imported_tables(engine)
    if not tables:
        return EntityResolution(
            value=value,
            kind="unknown",
            note=f"未连接到导入表，暂时无法判断 {value} 是账号ID还是客户ID。",
        )

    # 先看问题名称匹配的表，再看其余表；避免「巨量」问题误查三连表
    preferred: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    lowered_question = (question or "").lower()
    for table in tables:
        display = str(table.get("display_name") or "").lower()
        table_name = str(table.get("table_name") or "").lower()
        if display and display in lowered_question or table_name in lowered_question:
            preferred.append(table)
        else:
            others.append(table)

    for table in [*preferred, *others]:
        columns = entity_columns(table)
        if not columns.has_entity():
            continue
        rows = _query_matches(table, columns, value, engine)
        if rows:
            return _build_resolution(value, table, columns, rows, question)

    # 没有命中任何表：仍返回 unknown，便于报告层解释而不是只说“没有数据”
    return EntityResolution(
        value=value,
        kind="unknown",
        note=(
            f"未在导入表中识别到 {value} 对应的账号或客户。"
            "它可能是其他系统的ID，或该账号尚未导入当前数据表。"
        ),
    )


def _sum_expr(column: str, alias: str, precision: int = 2) -> str:
    return f"ROUND(SUM(`{column}`), {precision}) AS {alias}"


def build_customer_sql(
    resolution: EntityResolution,
    start: str,
    end: str,
    limit: int = 600,
    question: str = "",
) -> str:
    """客户ID：按客户字段过滤，按账号拆分，返回该客户名下全部账号的数据。"""
    columns = resolution.columns
    if not columns or not columns.customer_id or not columns.account_id:
        return ""
    if not re.fullmatch(r"\d{1,20}", resolution.value):
        return ""

    dims: list[str] = []
    text = (question or "").lower()
    include_date = start == end or any(
        word in text for word in ("每天", "按日", "逐日", "趋势", "日期")
    )
    if columns.stat_date and include_date:
        dims.append(f"`{columns.stat_date}` AS stat_date")
    dims.append(f"`{columns.customer_id}` AS customer_id")
    if columns.customer_name:
        dims.append(f"`{columns.customer_name}` AS customer_name")
    dims.append(f"`{columns.account_id}` AS account_id")
    if columns.account_name:
        dims.append(f"`{columns.account_name}` AS account_name")

    # 默认只返回核心指标，避免客户名下多账号时表格过宽；
    # 用户点名播放/互动/涨粉/预约/点击率等指标时再补充对应列。
    metrics: list[str] = []
    if columns.cost:
        metrics.append(_sum_expr(columns.cost, "cost"))
    if columns.impression:
        metrics.append(f"SUM(`{columns.impression}`) AS impression")
    if columns.click:
        metrics.append(f"SUM(`{columns.click}`) AS click")
    if columns.revenue:
        metrics.append(_sum_expr(columns.revenue, columns.revenue_alias))
    optional_words = {
        "play_count": ("播放量", "播放数"),
        "interaction_count": ("互动量", "互动数"),
        "follower_gain": ("涨粉数", "涨粉"),
        "live_reservation": ("预约数", "直播预约"),
        "play_cost": ("播放成本",),
        "fans_cost": ("涨粉成本",),
        "comment_click": ("评论点击数",),
        "comment_click_cost": ("评论点击成本",),
        "live_reservation_cost": ("预约成本",),
    }
    for alias, column in columns.metrics.items():
        words = optional_words.get(alias, ())
        if words and any(word in text for word in words):
            precision = 2 if "cost" in alias else 0
            metrics.append(_sum_expr(column, alias, precision))

    if columns.click and columns.impression and (
        "点击率" in text or "ctr" in text
    ):
        metrics.append(
            f"ROUND(SUM(`{columns.click}`) / NULLIF(SUM(`{columns.impression}`), 0), 4) AS ctr"
        )
    if columns.cost and columns.impression and (
        "cpm" in text or "千次" in text
    ):
        metrics.append(
            f"ROUND(SUM(`{columns.cost}`) / NULLIF(SUM(`{columns.impression}`), 0) * 1000, 2) AS cpm"
        )
    if columns.cost and columns.click and (
        "cpc" in text or "单次点击" in text
    ):
        metrics.append(
            f"ROUND(SUM(`{columns.cost}`) / NULLIF(SUM(`{columns.click}`), 0), 2) AS cpc"
        )
    if columns.cost and columns.revenue:
        metrics.append(
            f"ROUND(SUM(`{columns.revenue}`) / NULLIF(SUM(`{columns.cost}`), 0), 2) AS roi"
        )

    group_dims = [
        f"`{columns.stat_date}`" if (columns.stat_date and include_date) else "",
        f"`{columns.customer_id}`",
        f"`{columns.customer_name}`" if columns.customer_name else "",
        f"`{columns.account_id}`",
        f"`{columns.account_name}`" if columns.account_name else "",
    ]
    group_dims = [item for item in group_dims if item]
    order_by = "cost DESC, account_id" if columns.cost else "account_id"
    where = [f"`{columns.customer_id}` = {resolution.value}"]
    if columns.stat_date:
        where.insert(0, f"`{columns.stat_date}` BETWEEN '{start}' AND '{end}'")

    return (
        f"SELECT {', '.join(dims + metrics)} "
        f"FROM `{columns.table_name}` "
        f"WHERE {' AND '.join(where)} "
        f"GROUP BY {', '.join(group_dims)} "
        f"ORDER BY {order_by} LIMIT {limit}"
    )
