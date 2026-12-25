"""语义层的 Pydantic 声明模型：指标 / 维度 / 报表 / 权限规则 / 查询请求。

所有定义来自 config/semantic/*.yaml（声明式、带版本号），代码只消费这些模型，
不在代码里散落口径——改口径只改 YAML 并提升版本号，网关审计会记录每次调用
命中的语义层版本。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

# 指标聚合类型：sum=可加总量列；ratio=聚合后按公式计算（分母自动 NULLIF 防除零）
AggKind = Literal["sum", "ratio"]
# 过滤操作符（编译层全部走参数绑定，操作符本身是白名单枚举）
FilterOp = Literal["eq", "ne", "in", "not_in", "gte", "lte", "like", "not_like"]


class MetricDef(BaseModel):
    """指标定义：名字是 AI 侧引用的稳定标识（如 cpl / ctr）。"""

    name: str
    display_name: str
    definition: str = ""
    # sum 指标：事实表原始列名；ratio 指标：公式的分子/分母（均为 sum 列名）与倍率
    agg: AggKind = "sum"
    column: str = ""
    numerator: str = ""
    denominator: str = ""
    factor: float = 1.0
    decimals: int = 2
    unit: str = ""
    aliases: list[str] = Field(default_factory=list)
    # 阈值元信息（告警口径随语义层版本一起管理，不写死在代码里）
    threshold: float | None = None
    threshold_op: Literal["gt", "lt"] | None = None


class DimensionDef(BaseModel):
    """维度定义：报表里可 GROUP BY / 过滤 / 排序的字段。"""

    name: str
    display_name: str
    # 物理列：带表别名的 SQL 片段，别名由报表的 from 子句约定（s=事实表 p=计划表 c=创意表）
    column: str
    data_type: Literal["date", "string", "number", "enum"] = "string"
    # enum 维度给出合法取值，AI 侧可直接引用；like 类文本维度允许模糊过滤
    values: list[str] = Field(default_factory=list)
    filterable: bool = True
    sortable: bool = True


class ReportDef(BaseModel):
    """报表定义：一张报表 = 一条取数骨架（FROM/JOIN）+ 可用维度 + 可用指标。"""

    name: str
    display_name: str
    description: str = ""
    # FROM + JOIN 骨架（只允许声明式配置里出现；表别名约定 s/p/c）
    from_clause: str
    date_column: str = "s.stat_date"
    dimensions: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    # 默认输出指标（query_report_tool 未指定 metrics 时使用）
    default_metrics: list[str] = Field(default_factory=list)
    default_order: str = "cost desc"
    # 权限：可访问角色列表；["*"] 或空表示全部角色可访问
    roles: list[str] = Field(default_factory=list)
    # 默认排序兜底指标（结果行数保护由编译器统一 LIMIT）
    max_limit: int = 500

    @property
    def tables(self) -> list[str]:
        """FROM 骨架里引用的物理表名（首表 + 各 JOIN 目标），供新鲜度等下游消费。"""
        import re

        tables: list[str] = []
        for part in re.split(r"\b(?:LEFT\s+|RIGHT\s+|INNER\s+|FULL\s+|CROSS\s+)?JOIN\b", self.from_clause, flags=re.IGNORECASE):
            tokens = part.strip().split()
            if not tokens:
                continue
            name = tokens[0].lower()
            if name and name not in tables and not name.startswith("("):
                tables.append(name)
        return tables


class RowFilter(BaseModel):
    """行级权限：角色 → 强制注入的过滤条件（值走参数绑定）。"""

    dimension: str
    op: FilterOp = "in"
    values: list[Any] = Field(default_factory=list)


class SemanticManifest(BaseModel):
    """语义层清单：一次加载的整体快照，带版本号。"""

    version: int
    updated: str = ""
    metrics: dict[str, MetricDef] = Field(default_factory=dict)
    dimensions: dict[str, DimensionDef] = Field(default_factory=dict)
    reports: dict[str, ReportDef] = Field(default_factory=dict)
    # 角色行级过滤：{role: [RowFilter]}
    role_filters: dict[str, list[RowFilter]] = Field(default_factory=dict)
    # 网关已知角色（白名单校验用）
    roles: list[str] = Field(default_factory=lambda: ["analyst", "viewer", "agent"])


class QueryRequest(BaseModel):
    """query_report_tool 的结构化请求：报表 + 指标 + 维度 + 过滤 + 时间范围。"""

    report: str
    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    filters: list[dict[str, Any]] = Field(default_factory=list)
    date_start: str = ""
    date_end: str = ""
    order_by: str = ""
    limit: int = 100

    def filter_items(self) -> list[tuple[str, str, Any]]:
        """把 filters 收敛为 (dimension, op, value) 三元组，非法结构直接丢弃。"""
        items: list[tuple[str, str, Any]] = []
        for item in self.filters:
            if not isinstance(item, dict):
                continue
            dimension = str(item.get("dimension") or item.get("field") or "").strip()
            op = str(item.get("op") or "eq").strip().lower()
            value = item.get("value", item.get("values"))
            if dimension and value is not None:
                items.append((dimension, op, value))
        return items
