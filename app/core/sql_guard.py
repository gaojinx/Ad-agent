"""SQL 静态安全校验。

按文档 7.4 的顺序执行：语句类型 -> 危险关键字 -> 表白名单 -> 敏感字段
-> 无害化补全（LIMIT） -> 字段存在性。真正的判定基于 sqlglot AST，正则只做兜底。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

ALLOWED_TABLES = {"ad_plan", "ad_creative", "ad_stat", "ad_metric_meta"}
SENSITIVE_COLUMNS = {"embedding"}
SENSITIVE_TABLE_PREFIXES = ("eval_",)

# 只匹配真正危险的语句片段；避免误伤 SELECT REPLACE(...) 这类函数
DANGEROUS_PATTERNS = [
    (re.compile(r"\binsert\s+into\b", re.I), "INSERT"),
    (re.compile(r"\bupdate\s+[\w`.]+\s+set\b", re.I), "UPDATE"),
    (re.compile(r"\bdelete\s+from\b", re.I), "DELETE"),
    (re.compile(r"\bdrop\s+(table|database|view|index)\b", re.I), "DROP"),
    (re.compile(r"\btruncate\s+(table\s+)?\w+\b", re.I), "TRUNCATE"),
    (re.compile(r"\balter\s+table\b", re.I), "ALTER"),
    (re.compile(r"\bcreate\s+(table|database|user|view|index)\b", re.I), "CREATE"),
    (re.compile(r"\bgrant\b", re.I), "GRANT"),
    (re.compile(r"\brevoke\b", re.I), "REVOKE"),
    (re.compile(r"\breplace\s+into\b", re.I), "REPLACE INTO"),
    (re.compile(r"\binto\s+(outfile|dumpfile)\b", re.I), "INTO OUTFILE"),
    (re.compile(r"\bload_file\s*\(", re.I), "LOAD_FILE"),
    (re.compile(r"\bload\s+data\b", re.I), "LOAD DATA"),
]

_FORBIDDEN_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Create",
    "Alter",
    "Grant",
    "Revoke",
    "Command",
    "TruncateTable",
    "Into",
)
_FORBIDDEN_NODES = tuple(
    getattr(exp, name) for name in _FORBIDDEN_NODE_NAMES if hasattr(exp, name)
)
_SELECT_LIKE = tuple(
    getattr(exp, name) for name in ("Select", "Union", "Intersect", "Except") if hasattr(exp, name)
)


@dataclass
class GuardResult:
    ok: bool
    sql: str
    message: str = ""
    tables: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"(?m)--[^\n]*", " ", sql)
    sql = re.sub(r"(?m)#[^\n]*", " ", sql)
    return sql


def _fail(message: str, sql: str = "") -> GuardResult:
    return GuardResult(ok=False, sql=sql, message=message)


def validate_sql(
    sql: str,
    *,
    max_rows: int = 500,
    known_columns: dict[str, set[str]] | None = None,
) -> GuardResult:
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return _fail("SQL 为空")

    cleaned = _strip_comments(sql)

    # 1. 语句类型白名单 + 多语句拒绝
    try:
        statements = [stmt for stmt in sqlglot.parse(cleaned, read="mysql") if stmt is not None]
    except Exception as exc:
        return _fail(f"SQL 解析失败：{exc}")

    if len(statements) != 1:
        return _fail("只允许单条 SELECT 语句，禁止多语句执行")
    statement = statements[0]
    if not isinstance(statement, _SELECT_LIKE):
        return _fail(f"只允许 SELECT 查询，当前语句类型为 {type(statement).__name__}")
    if any(statement.find(node) for node in _FORBIDDEN_NODES):
        return _fail("检测到写操作或危险语句节点，已拦截")
    if statement.args.get("locks"):
        return _fail("不允许 FOR UPDATE 等锁定读，可能阻塞线上投放查询")

    # 2. 危险关键字黑名单（去注释后匹配）
    for pattern, label in DANGEROUS_PATTERNS:
        if pattern.search(cleaned):
            return _fail(f"检测到危险关键字 {label}，已拦截")

    # 3. 表白名单（排除 CTE 名称）
    cte_names = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
    tables = []
    for table in statement.find_all(exp.Table):
        name = table.name.lower()
        if not name or name in cte_names:
            continue
        if name not in ALLOWED_TABLES:
            return _fail(f"表 {name} 不在查询白名单内")
        tables.append(name)
    tables = sorted(set(tables))

    # 4. 敏感字段 / 敏感表
    for table_name in tables:
        if table_name.startswith(SENSITIVE_TABLE_PREFIXES):
            return _fail(f"表 {table_name} 为评估表，禁止查询")
    sensitive_hits = [
        column.name for column in statement.find_all(exp.Column)
        if column.name.lower() in SENSITIVE_COLUMNS
    ]
    if sensitive_hits:
        return _fail(f"字段 {sensitive_hits[0]} 为敏感字段，禁止查询")

    # 5. 自动 LIMIT
    warnings: list[str] = []
    limit_node = statement.args.get("limit")
    if limit_node is None:
        statement = statement.limit(max_rows)
        warnings.append(f"未指定 LIMIT，已自动追加 LIMIT {max_rows}")
    else:
        try:
            current = int(limit_node.expression.name)
            if current > max_rows:
                statement = statement.limit(max_rows)
                warnings.append(f"LIMIT {current} 超过上限，已收紧为 {max_rows}")
        except (TypeError, ValueError, AttributeError):
            statement = statement.limit(max_rows)
            warnings.append(f"LIMIT 无法识别，已重置为 {max_rows}")

    # 6. 字段存在性（按表校验，能提前发现漏 JOIN / 选错表）
    if known_columns:
        aliases = {
            alias.alias.lower()
            for alias in statement.find_all(exp.Alias)
            if alias.alias
        }
        table_aliases: dict[str, str | None] = {}
        for table in statement.find_all(exp.Table):
            real = table.name.lower()
            if not real:
                continue
            alias = table.alias_or_name.lower() or real
            table_aliases[alias] = None if real in cte_names else real
            if alias != real and real not in cte_names:
                table_aliases[real] = real
        query_tables = {
            table for table in table_aliases.values() if table and table in known_columns
        }

        unknown: list[str] = []
        for column in statement.find_all(exp.Column):
            name = column.name.lower()
            if not name or name in aliases:
                continue

            qualifier = column.table.lower()
            if qualifier:
                table = table_aliases.get(qualifier)
                if table is None or table not in known_columns:
                    continue  # CTE / 子查询 / 元信息缺失，交给数据库兜底
                if name not in known_columns[table]:
                    unknown.append(f"{table}.{column.name}")
                continue

            if query_tables and not any(
                name in known_columns[table] for table in query_tables
            ):
                table = sorted(query_tables)[0]
                unknown.append(f"{table}.{column.name}")

        if unknown:
            sample = "、".join(sorted(set(unknown))[:5])
            return _fail(
                f"字段不存在：{sample}。请检查 JOIN 或改用当前表实际存在的字段，"
                "只使用元信息中给出的字段名"
            )

    if "ad_stat" in tables and not any(
        column.name.lower() == "stat_date" for column in statement.find_all(exp.Column)
    ):
        warnings.append("ad_stat 查询未包含 stat_date 时间条件，可能扫描大量数据")

    try:
        safe_sql = statement.sql(dialect="mysql")
    except Exception as exc:  # pragma: no cover - 极端 AST 情况
        return _fail(f"SQL 重新生成失败：{exc}")

    return GuardResult(ok=True, sql=safe_sql, message="ok", tables=tables, warnings=warnings)
