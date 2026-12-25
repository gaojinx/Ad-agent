"""语义层执行器：编译产物只走只读引擎落库执行。

数仓访问约束（架构最底层）：
- 只读副本：DSN 由 mysql_ro_host / mysql_ro_port 指向副本（未配置时回退主库地址，
  但账号始终是只读服务账号）；
- 最小权限：建立连接前调用 db.assert_readonly_user()，root/特权/空账号直接拒绝；
- 行数与超时沿用 db.execute_select 的统一保护（自动截断标记 + MAX_EXECUTION_TIME）。
"""

from __future__ import annotations

import time
from typing import Any

from app.core import db
from app.semantic.compiler import SemanticError, compile_query
from app.semantic.models import QueryRequest, SemanticManifest


def execute_query(
    request: QueryRequest,
    manifest: SemanticManifest | None = None,
    *,
    role: str = "analyst",
) -> dict[str, Any]:
    """编译并执行一次报表查询，返回 {sql, params, columns, rows, truncated, elapsed_ms}。"""
    started = time.perf_counter()
    sql, params = compile_query(request, manifest, role=role)
    # root 守卫在执行前独立触发：配置级错误（RuntimeError）不吞成业务拒绝
    db.assert_readonly_user()
    try:
        columns, rows = db.execute_select(sql, None, params)
    except SemanticError:
        raise
    except Exception as exc:
        raise SemanticError(f"查询执行失败：{str(exc)[:300]}") from exc
    return {
        "sql": sql,
        "params": params,
        "columns": list(columns),
        "rows": list(rows),
        "truncated": bool(getattr(rows, "truncated", False)),
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
