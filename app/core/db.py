"""只读数据库访问层。

Agent 运行时只使用只读账号（权限层兜底），这里再做自动 LIMIT 与查询超时。
"""

from __future__ import annotations

import datetime as dt
import decimal
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.config import get_settings

_READ_ENGINE: Engine | None = None
_RW_ENGINE: Engine | None = None

# 数仓查询绝不允许的账号：语义层 / 网关 / Agent 取数全部走只读引擎，
# 这里在连接建立前做最后一道硬校验（误把只读账号配成 root 时直接拒绝启动查询）
_FORBIDDEN_RO_USERS = {"root", "admin", "superuser", ""}


def assert_readonly_user() -> None:
    """数仓只读账号最小权限守卫：空账号或特权账号一律拒绝。"""
    user = str(get_settings().mysql_user_ro or "").strip().lower()
    if user in _FORBIDDEN_RO_USERS:
        raise RuntimeError(
            f"数仓只读账号配置非法（mysql_user_ro={user!r}）："
            "查询通道绝不允许使用 root/特权账号，请为只读副本分配最小权限服务账号"
        )


def get_read_engine() -> Engine:
    global _READ_ENGINE
    if _READ_ENGINE is None:
        settings = get_settings()
        assert_readonly_user()
        _READ_ENGINE = create_engine(
            settings.dsn(readonly=True),
            pool_pre_ping=True,
            pool_recycle=1800,
            connect_args={"connect_timeout": 5, "read_timeout": settings.sql_timeout_sec + 5},
        )
    return _READ_ENGINE


def get_rw_engine() -> Engine:
    global _RW_ENGINE
    if _RW_ENGINE is None:
        _RW_ENGINE = create_engine(
            get_settings().dsn(readonly=False),
            pool_pre_ping=True,
            pool_recycle=1800,
        )
    return _RW_ENGINE


def reset_engines() -> None:
    """测试或配置变更后清理连接池。"""
    global _READ_ENGINE, _RW_ENGINE
    for engine in (_READ_ENGINE, _RW_ENGINE):
        if engine is not None:
            engine.dispose()
    _READ_ENGINE = None
    _RW_ENGINE = None


def _jsonable(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


class SelectRows(list[dict[str, Any]]):
    """查询结果行；附带是否被行数上限截断的标记。"""

    truncated: bool = False


def execute_select(
    sql: str,
    max_rows: int | None = None,
    params: dict[str, Any] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """以只读连接执行 SELECT，返回列名与行数据。

    多取一行仅用于判断是否截断，超出部分不返回。``params`` 供脚本化任务
    绑定 :start / :end 等参数。
    """
    settings = get_settings()
    limit = max_rows or settings.sql_max_rows
    engine = get_read_engine()

    with engine.connect() as conn:
        if engine.dialect.name == "mysql":
            conn.execute(text(f"SET SESSION MAX_EXECUTION_TIME={settings.sql_timeout_sec * 1000}"))
        result = conn.execute(text(sql), params or {})
        columns = list(result.keys())
        raw_rows = result.fetchmany(limit + 1)

    truncated = len(raw_rows) > limit
    rows = SelectRows(
        {column: _jsonable(value) for column, value in zip(columns, raw)}
        for raw in raw_rows[:limit]
    )
    rows.truncated = truncated
    return columns, rows


def fetch_schema_columns() -> dict[str, set[str]] | None:
    """从 information_schema 取字段清单；数据库不可用时返回 None，由调用方降级到 yaml。"""
    settings = get_settings()
    try:
        engine = get_read_engine()
        with engine.connect() as conn:
            result = conn.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = :db"
                ),
                {"db": settings.mysql_db},
            )
            schema: dict[str, set[str]] = {}
            for table_name, column_name in result:
                schema.setdefault(str(table_name).lower(), set()).add(str(column_name).lower())
            return schema or None
    except Exception:
        return None


def ping() -> tuple[bool, str]:
    try:
        engine = get_read_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:  # pragma: no cover - 依赖真实环境
        return False, str(exc)[:200]
