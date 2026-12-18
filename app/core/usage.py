"""LLM 用量统计：按天聚合 logs/trace-*.jsonl 的请求级 usage。

旧记录顶层没有 usage 字段时，回落求 trace[].tokens（与写入端同一口径）。
只读本地 JSONL，不连数据库；日志缺失的天自然不出现。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings


def _request_usage(record: dict[str, Any]) -> dict[str, int] | None:
    usage = record.get("usage")
    if isinstance(usage, dict) and int(usage.get("total_tokens", 0) or 0) > 0:
        return {
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
        }
    # 旧记录：求 trace[].tokens 快照之和
    total_prompt = total_completion = 0
    for entry in record.get("trace", []) or []:
        tokens = entry.get("tokens")
        if isinstance(tokens, dict):
            total_prompt += int(tokens.get("prompt_tokens", 0) or 0)
            total_completion += int(tokens.get("completion_tokens", 0) or 0)
    if total_prompt or total_completion:
        return {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_prompt + total_completion,
        }
    return None


def prune_old_traces(keep_days: int | None = None) -> int:
    """清理超过保留天数的 trace-YYYYMMDD.jsonl；返回删除文件数。

    保留天数取参数或 LOG_RETENTION_DAYS（默认 30），<= 0 表示不清理。
    """
    days = int(get_settings().log_retention_days if keep_days is None else keep_days)
    if days <= 0:
        return 0
    cutoff = date.today() - timedelta(days=max(1, days))
    removed = 0
    log_dir = Path(get_settings().log_dir)
    if not log_dir.is_dir():
        return 0
    for path in log_dir.glob("trace-*.jsonl"):
        try:
            day_text = path.stem.removeprefix("trace-")
            day = datetime.strptime(day_text, "%Y%m%d").date()
        except ValueError:
            continue
        if day < cutoff:
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    return removed


def summary(days: int = 7, user_id: str | None = None) -> dict[str, Any]:
    """近 N 天按天聚合：tokens 与请求数（含 LLM 调用的请求）。

    user_id 为 None 时统计全站（超级管理员 / 单机模式）；
    传入具体用户 ID 时只统计该账号自己的请求（旧日志无 user_id 字段不计入个人）。
    """
    today = date.today()
    by_day: dict[str, dict[str, int]] = {}
    log_dir = Path(get_settings().log_dir)
    for offset in range(days):
        day = today - timedelta(days=offset)
        by_day[day.isoformat()] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        }
    for path in sorted(log_dir.glob("trace-*.jsonl")):
        try:
            day_text = path.stem.removeprefix("trace-")
            day = datetime.strptime(day_text, "%Y%m%d").date().isoformat()
        except ValueError:
            continue
        if day not in by_day:
            continue
        try:
            with path.open("r", encoding="utf-8") as file:
                for line in file:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if user_id is not None and str(record.get("user_id") or "") != user_id:
                        continue
                    usage = _request_usage(record)
                    if usage is None:
                        continue
                    bucket = by_day[day]
                    bucket["prompt_tokens"] += usage["prompt_tokens"]
                    bucket["completion_tokens"] += usage["completion_tokens"]
                    bucket["total_tokens"] += usage["total_tokens"]
                    bucket["requests"] += 1
        except OSError:
            continue

    items = [
        {"date": day, **stats} for day, stats in sorted(by_day.items(), reverse=True)
    ]
    total = sum(item["total_tokens"] for item in items)
    requests = sum(item["requests"] for item in items)
    return {
        "days": days,
        "items": items,
        "today_tokens": by_day[today.isoformat()]["total_tokens"],
        "total_tokens": total,
        "requests": requests,
        # 估算说明：成本 = tokens × 所用模型单价，前端展示口径即可，不做精确计费
        "note": "按请求级 usage 求和；成本请按所用模型单价自行估算",
    }
