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
    if isinstance(result, str):
        result = {"report": result}
    if not isinstance(result, dict):
        raise TypeError("run(ctx) 必须返回 dict 或 Markdown 字符串")

    report = str(result.get("report") or result.get("answer") or "").strip()
    if not report:
        raise ValueError("run(ctx) 没有返回 report")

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
        "open",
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

    # 在安装审计钩子之前预加载查询依赖（避免钩子影响惰性 import）
    try:
        from app.config import get_settings as _child_settings
        from app.core import db as _child_db  # noqa: F401
        from app.core import sql_guard as _child_guard  # noqa: F401

        _child_settings()
    except Exception:  # 依赖预载失败不影响后续按 Query 报错
        pass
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
