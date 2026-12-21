"""定时任务 Python 脚本的受限执行器。

脚本由模型生成，只允许在独立的 Python 进程里运行。这里提供最小命名空间：
脚本不能 import、读写文件、访问网络或使用 eval/exec/open/getattr 等逃逸入口；
需要数据时只能调用 `ctx["query"](sql, params)`，该函数内部仍走 SQL 白名单校验。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 运行时只读放行目录在安装钩子前固定下来（放行目录仅 Python 运行时，不含项目业务目录）
_RUNTIME_READ_PREFIXES = ()


def _warmup_runtime() -> None:
    """在安装审计钩子前完成所有惰性 import 与引擎初始化。

    sqlglot 的 MySQL 方言/生成器、SQLAlchemy 的 pymysql 方言、pymysql 驱动与连接期模块
    都是在首次真正解析 SQL / 连接数据库时才加载；若不预热，首次 ctx["query"] 触发的
    importlib 读文件会被审计钩子的 open 拦截，报「SQL 解析失败：脚本禁止执行该操作：open」。
    """
    try:
        from app.config import get_settings

        settings = get_settings()
        import pymysql as _pymysql  # noqa: F401
        from sqlalchemy import text
        from sqlalchemy.dialects.mysql import pymysql as _sa_mysql_pymysql  # noqa: F401

        from app.core import db, sql_guard

        sql_guard.validate_sql(
            "SELECT s.stat_date, SUM(s.cost) AS cost FROM ad_stat AS s "
            "WHERE s.stat_date BETWEEN :start AND :end GROUP BY s.stat_date LIMIT 1",
            max_rows=settings.sql_max_rows,
            allowed_db=settings.mysql_db,
            table_whitelist=frozenset({"ad_stat"}),
        )
        # 只在 DB 可达时建立并预热连接；不可达时由脚本内的真实查询给出明确报错
        try:
            engine = db.get_read_engine()
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:
            pass
    except Exception:
        pass

MAX_ROWS = 500
MAX_REPORT_CHARS = 20000

_SAFE_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "Exception": Exception,
    "float": float,
    "filter": filter,
    "int": int,
    "isinstance": isinstance,
    "iter": iter,
    "KeyError": KeyError,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "next": next,
    "range": range,
    "reversed": reversed,
    "round": round,
    "RuntimeError": RuntimeError,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "TypeError": TypeError,
    "ValueError": ValueError,
    "ZeroDivisionError": ZeroDivisionError,
    "zip": zip,
}


def _query_factory(state: dict[str, Any]):
    from app.config import get_settings
    from app.core import db, sql_guard

    settings = get_settings()

    def query(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("query 的 SQL 不能为空")
        if params is not None and not isinstance(params, dict):
            raise TypeError("query 的 params 必须是 dict")
        guarded = sql_guard.validate_sql(sql, max_rows=settings.sql_max_rows)
        if not guarded.ok:
            raise ValueError(f"SQL 校验失败：{guarded.message}")
        _columns, rows = db.execute_select(
            guarded.sql,
            settings.sql_max_rows,
            params={str(key): value for key, value in (params or {}).items()},
        )
        if getattr(rows, "truncated", False):
            state["truncated"] = True
        return [dict(row) for row in rows]

    return query


def _normalize_result(result: Any, ctx: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """脚本只负责取数并输出 rows/columns（report 可选，用于兼容旧脚本）。

    新契约下脚本不拼 Markdown 报告，分析结论交给 AI 在运行时根据 rows 生成。
    """
    if isinstance(result, str):
        result = {"report": result}
    if not isinstance(result, dict):
        raise TypeError("run(ctx) 必须返回 dict 或 Markdown 字符串")

    raw_rows = result.get("rows") or []
    if not isinstance(raw_rows, list):
        raise TypeError("rows 必须是 list[dict]")
    rows = [item for item in raw_rows[:MAX_ROWS] if isinstance(item, dict)]
    columns = [
        str(item)
        for item in (result.get("columns") or [])
        if str(item).strip()
    ]
    if not columns and rows:
        columns = [str(key) for key in rows[0].keys()]
    report = str(result.get("report") or result.get("answer") or "").strip()
    if not report and not rows and not columns:
        raise ValueError("run(ctx) 没有返回 rows / columns（或旧版 report）")

    return {
        "report": report[:MAX_REPORT_CHARS],
        "columns": columns[:60],
        "rows": rows,
        "truncated": bool(result.get("truncated") or state.get("truncated")),
        "date_start": str(result.get("date_start") or ctx.get("start") or "")[:10],
        "date_end": str(result.get("date_end") or ctx.get("end") or "")[:10],
    }


_BLOCKED_AUDIT_EVENTS = frozenset(
    {
        "os.system",
        "os.popen",
        "os.remove",
        "os.unlink",
        "os.rename",
        "os.replace",
        "os.mkdir",
        "os.rmdir",
        "os.chmod",
        "os.chown",
        "os.truncate",
        "os.link",
        "os.symlink",
        "os.exec",
        "os.spawn",
        "os.fork",
        "os.posix_spawn",
        "subprocess.Popen",
        "ctypes.dlopen",
        "ctypes.dlsym",
        "socket.gethostbyname",
        "socket.gethostbyname_ex",
        "webbrowser.open",
    }
)


def _runtime_read_prefixes() -> tuple[str, ...]:
    """允许只读打开的 Python 运行时目录（惰性 import / 编解码模块加载）。

    业务目录（/app/config、项目根目录等）不在此列，脚本仍无法读取其中的密钥与数据文件。
    """
    prefixes: set[str] = set()
    # 只放行 Python 运行时自身（标准库 + site-packages）；sys.path 里的项目目录一律不放行
    for raw in (sys.prefix, sys.base_prefix):
        if not raw:
            continue
        try:
            real = os.path.realpath(raw)
        except OSError:
            continue
        if real and os.path.isdir(real):
            prefixes.add(real if os.name != "nt" else real.lower())
    return tuple(sorted(prefixes, key=len, reverse=True))


def _is_runtime_readonly_open(args: tuple[Any, ...]) -> bool:
    """判断 open 审计事件是否属于 Python 运行时内部的只读加载（非脚本读写文件）。"""
    if not args:
        return False
    path = args[0]
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else None
    if isinstance(path, int) or path is None:
        return False
    writable = False
    if isinstance(mode, str):
        writable = any(ch in mode for ch in ("w", "a", "x", "+"))
    elif isinstance(flags, int):
        writable = bool(
            flags
            & (
                getattr(os, "O_WRONLY", 1)
                | getattr(os, "O_RDWR", 2)
                | getattr(os, "O_CREAT", 64)
                | getattr(os, "O_TRUNC", 512)
                | getattr(os, "O_APPEND", 1024)
            )
        )
    if writable:
        return False
    try:
        real = os.path.realpath(os.fspath(path))
    except (TypeError, ValueError, OSError):
        return False
    if os.name == "nt":
        real = real.lower()
    return any(real == prefix or real.startswith(prefix + os.sep) for prefix in _RUNTIME_READ_PREFIXES)


def _install_audit_hook() -> None:
    """最后一道运行时防线：拦截文件读写、子进程、系统调用与数据库以外的网络连接。

    第一道门是 scheduler._validate_python_code 的 AST 白名单；即便有人绕过静态检查，
    这里的审计钩子也会阻止读取 /app/config 下的密钥文件、起子进程或向外网发请求，
    只允许通过 ctx["query"] 连接配置的 MySQL 端口。
    """
    allowed_port = int(os.environ.get("MYSQL_PORT") or 3306)
    allowed_hosts = {
        str(os.environ.get("MYSQL_HOST") or "").strip().lower(),
        "localhost",
        "127.0.0.1",
        "::1",
    }

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "open":
            # 惰性 import 会触发 importlib 只读打开 site-packages / 标准库文件（审计事件同为 open），
            # 放行 Python 运行时目录的只读打开；业务目录读写仍一律拦截。
            if _is_runtime_readonly_open(args):
                return
            raise PermissionError("脚本禁止执行该操作：open")
        if event in _BLOCKED_AUDIT_EVENTS:
            raise PermissionError(f"脚本禁止执行该操作：{event}")
        if event == "socket.connect":
            address = args[1] if len(args) > 1 else None
            port = (
                address[1]
                if isinstance(address, tuple) and len(address) >= 2
                else None
            )
            if port != allowed_port:
                raise PermissionError("脚本仅允许连接业务数据库")
        if event == "socket.getaddrinfo":
            # 容器里 MYSQL_HOST 是服务名（如 mysql），需要允许解析数据库主机名；
            # 其他域名解析一律拦截，防止通过 DNS 外带数据
            host = str(args[0]).strip().lower() if args and args[0] is not None else ""
            port = args[1] if len(args) > 1 else None
            if host not in allowed_hosts or port not in (allowed_port, None):
                raise PermissionError("脚本仅允许解析业务数据库地址")

    sys.addaudithook(hook)


def execute(payload: dict[str, Any]) -> dict[str, Any]:
    code = payload.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("脚本代码为空")
    raw_ctx = payload.get("context")
    if not isinstance(raw_ctx, dict):
        raise TypeError("脚本上下文不合法")

    global _RUNTIME_READ_PREFIXES
    # 在安装审计钩子之前预加载查询依赖并预热引擎（避免钩子拦截惰性 import 的只读 open）
    _warmup_runtime()
    _RUNTIME_READ_PREFIXES = _runtime_read_prefixes()
    _install_audit_hook()

    state: dict[str, Any] = {"truncated": False}
    ctx = dict(raw_ctx)
    ctx["query"] = _query_factory(state)

    namespace: dict[str, Any] = {
        "__builtins__": _SAFE_BUILTINS,
        "__name__": "task_script",
    }
    compiled = compile(code, "<task-script>", "exec")
    exec(compiled, namespace)  # noqa: S102 - 已通过 AST 白名单 + 子进程最小环境 + 审计钩子
    run = namespace.get("run")
    if not callable(run):
        raise ValueError("脚本必须定义 run(ctx) 函数")

    result = run(ctx)
    return _normalize_result(result, ctx, state)


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            raise TypeError("执行参数必须是 JSON 对象")
        result = execute(payload)
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str))
    except Exception as exc:  # noqa: BLE001 - 子进程要把失败原因回传主进程
        print(
            json.dumps(
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
