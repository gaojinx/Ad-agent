"""SQL 静态安全校验。

按文档 7.4 的顺序执行：语句类型 -> 表白名单 -> 敏感字段 -> 无害化补全（LIMIT）
-> 字段存在性。判定基于 sqlglot AST；注释剥离只在原样解析失败时兜底，
避免破坏字符串字面量。

表白名单 = 静态核心表 ∪ imported_table 登记的导入表（强制 imp_ 前缀），
详见 app/core/data_import.py；DB 不可用时回落静态集合（fail-closed）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from app.config import get_settings

# 静态核心表：随代码库发布，不经导入流程
BASE_ALLOWED_TABLES = {"ad_plan", "ad_creative", "ad_stat", "ad_metric_meta"}
# 兼容旧引用（仅本模块内部使用）
ALLOWED_TABLES = BASE_ALLOWED_TABLES

_ALLOWED_CACHE: tuple[float, frozenset[str]] | None = None
_ALLOWED_TTL_SEC = 60


def allowed_tables() -> frozenset[str]:
    """静态核心表 ∪ 导入登记表（带 60s 进程缓存）。

    登记表不可达时回落静态集合——新导入表会暂时被拒（安全方向失败），
    缓存过期或导入后主动失效即恢复。
    """
    global _ALLOWED_CACHE
    now = time.time()
    if _ALLOWED_CACHE and now - _ALLOWED_CACHE[0] < _ALLOWED_TTL_SEC:
        return _ALLOWED_CACHE[1]
    extra: set[str] = set()
    try:
        from sqlalchemy import text

        from app.core import db

        with db.get_read_engine().connect() as conn:
            rows = conn.execute(text("SELECT table_name FROM imported_table")).scalars()
            extra = {
                str(row).lower()
                for row in rows
                if str(row).lower().startswith("imp_")
            }
    except Exception:
        extra = set()
    result = frozenset(BASE_ALLOWED_TABLES | extra)
    _ALLOWED_CACHE = (now, result)
    return result


def reset_allowed_cache() -> None:
    """导入/删除表后主动失效白名单缓存。"""
    global _ALLOWED_CACHE
    _ALLOWED_CACHE = None
SENSITIVE_COLUMNS = {"embedding"}
SENSITIVE_TABLES = {"ad_metric_meta"}
SENSITIVE_TABLE_PREFIXES = ("eval_",)

# 会泄露环境信息、阻塞连接或读写文件的函数
FORBIDDEN_FUNCTIONS = {
    "sleep",
    "benchmark",
    "get_lock",
    "release_lock",
    "load_file",
    "updatexml",
    "extractvalue",
    "user",
    "database",
    "version",
    "connection_id",
    "last_insert_id",
    "current_user",
    "session_user",
    "system_user",
}
FORBIDDEN_FUNCTION_PREFIXES = ("information_schema", "performance_schema", "mysql.", "sys.")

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


def _parse(sql: str) -> list:
    """优先原样解析；失败时再去注释重试，保证 /*x*/ delete 仍被拦截。"""
    try:
        return [stmt for stmt in sqlglot.parse(sql, read="mysql") if stmt is not None]
    except Exception as first_error:
        cleaned = _strip_comments(sql)
        if cleaned == sql:
            raise
        try:
            return [stmt for stmt in sqlglot.parse(cleaned, read="mysql") if stmt is not None]
        except Exception:
            raise first_error


def _fail(message: str, sql: str = "") -> GuardResult:
    return GuardResult(ok=False, sql=sql, message=message)


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).lower()
    try:
        return str(node.sql_name()).lower()
    except Exception:  # pragma: no cover - 极端 AST 节点
        return type(node).__name__.lower()


def _select_stars(statement: exp.Expression) -> list[exp.Expression]:
    """只收集投影列表中的 * / t.*，COUNT(*) 这类聚合内的星号不算。"""
    stars: list[exp.Expression] = []
    for star in statement.find_all(exp.Star):
        if isinstance(star.parent, exp.Select):
            stars.append(star)
    for column in statement.find_all(exp.Column):
        if isinstance(column.this, exp.Star):
            stars.append(column)
    return stars


def _is_alias_reference(column: exp.Column, aliases: set[str]) -> bool:
    """列是否只是在 GROUP BY / ORDER BY / HAVING 中引用 SELECT 输出别名。"""
    if not aliases or column.table or column.name.lower() not in aliases:
        return False
    parent = column.parent
    while parent is not None:
        if isinstance(parent, (exp.Alias, exp.Select)):
            return False
        if isinstance(parent, (exp.Order, exp.Group, exp.Having, exp.Qualify)):
            return True
        parent = parent.parent
    return False


def validate_sql(
    sql: str,
    *,
    max_rows: int = 500,
    known_columns: dict[str, set[str]] | None = None,
    allowed_db: str | None = None,
    table_whitelist: frozenset[str] | set[str] | None = None,
) -> GuardResult:
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return _fail("SQL 为空")

    # 1. 语句类型白名单 + 多语句拒绝（原样解析失败才去注释重试）
    try:
        statements = _parse(sql)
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

    # 2. 表白名单（排除 CTE 名称）+ 库限定符校验
    target_db = (allowed_db if allowed_db is not None else get_settings().mysql_db).lower()
    whitelist = table_whitelist if table_whitelist is not None else allowed_tables()
    cte_names = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
    tables = []
    for table in statement.find_all(exp.Table):
        name = table.name.lower()
        if not name or name in cte_names:
            continue
        if name not in whitelist:
            return _fail(f"表 {name} 不在查询白名单内")
        db_name = (table.db or table.catalog or "").lower()
        if db_name and target_db and db_name != target_db:
            return _fail(f"不允许跨库查询：{db_name}.{name}")
        tables.append(name)
    tables = sorted(set(tables))

    # 3. 敏感表 / 敏感字段 / SELECT * 绕过
    for table_name in tables:
        if table_name.startswith(SENSITIVE_TABLE_PREFIXES):
            return _fail(f"表 {table_name} 为评估表，禁止查询")
    if _select_stars(statement):
        sensitive_tables = {
            table_name
            for table_name in tables
            if table_name in SENSITIVE_TABLES
            or (
                known_columns
                and SENSITIVE_COLUMNS & {column.lower() for column in known_columns.get(table_name, set())}
            )
        }
        if sensitive_tables:
            return _fail(
                f"禁止 SELECT *：表 {sorted(sensitive_tables)[0]} 含敏感字段 embedding，"
                "请显式列出业务字段"
            )
    sensitive_hits = [
        column.name for column in statement.find_all(exp.Column)
        if column.name.lower() in SENSITIVE_COLUMNS
    ]
    if sensitive_hits:
        return _fail(f"字段 {sensitive_hits[0]} 为敏感字段，禁止查询")

    # 4. 危险函数与系统变量
    for node in statement.find_all(exp.Func):
        name = _function_name(node)
        if not name:
            continue
        if name in FORBIDDEN_FUNCTIONS or any(
            name.startswith(prefix) for prefix in FORBIDDEN_FUNCTION_PREFIXES
        ):
            return _fail(f"不允许调用函数 {name}")
    for column in statement.find_all(exp.Column):
        if column.name.startswith("@@"):
            return _fail("不允许读取系统变量（@@）")
    # sqlglot 会把 @@version 解析为 SessionParameter，需要单独拦截
    for node_name in ("SystemVariable", "SessionParameter"):
        node_type = getattr(exp, node_name, None)
        if node_type is not None and statement.find(node_type):
            return _fail("不允许读取系统变量（@@）")

    # 5. 自动 LIMIT + OFFSET 收紧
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

    offset_node = statement.args.get("offset")
    if offset_node is not None:
        try:
            offset = int(offset_node.expression.name)
        except (TypeError, ValueError, AttributeError):
            offset = None
        if offset is None or offset > max_rows:
            return _fail(f"OFFSET {offset} 超过上限，已拒绝")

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
            if not name:
                continue
            # 只有 GROUP BY / ORDER BY / HAVING 中引用 SELECT 别名时才跳过字段校验；
            # 不能因为表达式恰好 `SUM(conversion) AS conversion` 同名就放过不存在的列。
            if _is_alias_reference(column, aliases):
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
