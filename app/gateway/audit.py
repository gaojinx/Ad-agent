"""网关审计日志：每次工具调用一行 JSONL。

与 app.core.audit（落库的管理审计）互补：MCP 数据面审计必须在数仓不可用时也
可靠落盘，因此独立写 logs/mcp_audit-YYYYMMDD.jsonl（遵循 LOG_DIR / 保留天数）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def _log_dir() -> str:
    from app.config import get_settings

    return str(get_settings().log_dir or "logs")


def log_tool_call(
    *,
    session: str,
    role: str,
    tool: str,
    ok: bool,
    latency_ms: int,
    error: str = "",
    semantic_version: int | None = None,
    args_digest: str = "",
    row_count: int | None = None,
) -> None:
    """记录一次工具调用。审计写失败只告警，绝不影响业务调用本身。"""
    entry = {
        "ts": dt.datetime.now().isoformat(timespec="milliseconds"),
        "kind": "mcp_tool_call",
        "session": str(session or "unknown"),
        "role": str(role or "unknown"),
        "tool": str(tool or "unknown"),
        "ok": bool(ok),
        "latency_ms": int(latency_ms),
        "semantic_version": semantic_version,
        "args_digest": str(args_digest or "")[:200],
    }
    if row_count is not None:
        entry["row_count"] = int(row_count)
    if error:
        entry["error"] = str(error)[:300]
    try:
        directory = _log_dir()
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"mcp_audit-{dt.date.today():%Y%m%d}.jsonl")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:  # pragma: no cover - 审计落盘失败不影响主链路
        logger.warning("MCP 网关审计写入失败：%s", exc)


def prune_old_audit(keep_days: int | None = None) -> int:
    """按保留天数清理过期的 mcp_audit-*.jsonl，返回删除的文件数。

    与 trace 日志同一套保留策略（LOG_RETENTION_DAYS，0 = 不清理），
    在 Web/调度进程启动时调用，防止审计文件无限增长。
    """
    if keep_days is None:
        from app.config import get_settings

        keep_days = int(get_settings().log_retention_days or 0)
    if keep_days <= 0:
        return 0
    cutoff = dt.date.today() - dt.timedelta(days=keep_days)
    removed = 0
    try:
        directory = _log_dir()
        for name in os.listdir(directory):
            if not name.startswith("mcp_audit-"):
                continue
            stamp = name[len("mcp_audit-"):].split(".", 1)[0]
            try:
                if dt.date.fromisoformat(f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}") < cutoff:
                    os.remove(os.path.join(directory, name))
                    removed += 1
            except ValueError:
                continue  # 文件名不带合法日期，跳过
    except OSError:
        return removed
    return removed


def read_recent(limit: int = 100) -> list[dict[str, Any]]:
    """读取最近 audit 记录（管理接口展示用，倒序）。"""
    directory = _log_dir()
    rows: list[dict[str, Any]] = []
    try:
        files = sorted(
            (item for item in os.listdir(directory) if item.startswith("mcp_audit-")),
            reverse=True,
        )
        for name in files:
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if line:
                        try:
                            rows.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            if len(rows) >= limit:
                break
    except OSError:
        return []
    return list(reversed(rows))[:limit]
