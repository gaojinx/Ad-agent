"""管理员运营看板：按用户 / 模型聚合积分消耗、Token 用量、活跃会话与点踩率。

数据来源：
- logs/trace-YYYYMMDD.jsonl：每轮请求的 user_id、session_id、model、usage、latency_ms；
- app_credit_log：已结算扣费流水（user_id / model / delta_tokens / prompt / completion / created_at）；
- suggestion_feedback：好评 / 点踩记录；
- app_user：用户名与角色（仅用于展示）。

所有统计按最近 N 天过滤；管理员（非超管）传入 allowed_user_ids 时只统计本组织账号。
数据库不可用时积分/反馈部分优雅降级为 0，不影响 trace 部分统计。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import get_settings
from app.core import auth as auth_store
from app.core import credits as credits_store
from app.core import db, followup_events
from app.core import usage as usage_stats

logger = logging.getLogger(__name__)

MAX_TRACE_RECORDS = 50000


def _scan_trace_records(days: int) -> list[tuple[str, dict[str, Any]]]:
    """返回 [(YYYY-MM-DD, record)]，只扫描最近 days 天的 trace 日志。"""
    today = date.today()
    wanted = {(today - timedelta(days=offset)).isoformat() for offset in range(days)}
    log_dir = Path(get_settings().log_dir)
    records: list[tuple[str, dict[str, Any]]] = []
    if not log_dir.is_dir():
        return records
    for path in sorted(log_dir.glob("trace-*.jsonl")):
        try:
            day = datetime.strptime(path.stem.removeprefix("trace-"), "%Y%m%d").date().isoformat()
        except ValueError:
            continue
        if day not in wanted:
            continue
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(item, dict):
                        records.append((day, item))
                        if len(records) >= MAX_TRACE_RECORDS:
                            return records
        except OSError:
            continue
    return records


def _credit_rows(since: str) -> list[dict[str, Any]]:
    """从积分流水表读取窗口期内按 (用户, 模型, 日期) 聚合的扣费数据。"""
    if not credits_store.ensure_schema():
        return []
    sql = text(
        f"SELECT user_id, model, DATE(created_at) AS day, "
        f"SUM(-delta_tokens) AS spent_tokens, COUNT(*) AS calls, "
        f"SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens "
        f"FROM {credits_store._LOG_TABLE} WHERE kind = 'deduct' AND created_at >= :since "
        f"GROUP BY user_id, model, DATE(created_at)"
    )
    with credits_store._ro_engine().connect() as conn:
        rows = conn.execute(sql, {"since": since}).mappings().all()
    result: list[dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "user_id": str(row.get("user_id") or "").strip(),
                "model": str(row.get("model") or "").strip() or "未知模型",
                "day": str(row.get("day") or "")[:10],
                "spent_tokens": max(0, int(row.get("spent_tokens") or 0)),
                "calls": int(row.get("calls") or 0),
                "prompt_tokens": max(0, int(row.get("prompt_tokens") or 0)),
                "completion_tokens": max(0, int(row.get("completion_tokens") or 0)),
            }
        )
    return result


def _feedback_rows(since: str) -> list[dict[str, Any]]:
    """从反馈表读取窗口期内按用户聚合的好评 / 点踩数。"""
    from app.core import feedback as feedback_store

    if not feedback_store._ensure_table():
        return []
    sql = text(
        "SELECT owner_id, "
        "SUM(CASE WHEN rating = 'good' THEN 1 ELSE 0 END) AS good, "
        "SUM(CASE WHEN rating = 'bad' THEN 1 ELSE 0 END) AS bad "
        "FROM suggestion_feedback WHERE created_at >= :since GROUP BY owner_id"
    )
    with db.get_read_engine().connect() as conn:
        rows = conn.execute(sql, {"since": since}).mappings().all()
    return [
        {
            "owner_id": str(row.get("owner_id") or "").strip(),
            "good": int(row.get("good") or 0),
            "bad": int(row.get("bad") or 0),
        }
        for row in rows
    ]


def _users_directory() -> dict[str, dict[str, str]]:
    directory: dict[str, dict[str, str]] = {}
    try:
        for user in auth_store.list_users():
            directory[user.id] = {
                "username": user.username,
                "role": user.role,
                "status": user.status,
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops users directory failed: %s", exc)
    return directory


def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


def overview(days: int = 7, allowed_user_ids: set[str] | None = None) -> dict[str, Any]:
    """近 N 天运营看板聚合数据（days 1~90）。"""
    days = max(1, min(int(days or 7), 90))
    today = date.today()
    day_list = [(today - timedelta(days=offset)).isoformat() for offset in reversed(range(days))]
    since = f"{day_list[0]} 00:00:00"
    allowed = (
        {str(item).strip() for item in allowed_user_ids if str(item).strip()}
        if allowed_user_ids is not None
        else None
    )

    users: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "turns": 0,
            "tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "sessions": set(),
            "latencies": [],
            "last_active": "",
            "spent_tokens": 0,
            "credit_calls": 0,
            "good": 0,
            "bad": 0,
            "followup_clicks": 0,
        }
    )
    models: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "turns": 0,
            "tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "latencies": [],
            "spent_tokens": 0,
            "credit_calls": 0,
        }
    )
    daily: dict[str, dict[str, Any]] = {
        day: {"date": day, "turns": 0, "tokens": 0, "credits_spent": 0.0, "users": set(), "followup_clicks": 0}
        for day in day_list
    }
    all_sessions: set[str] = set()
    all_latencies: list[float] = []

    def _visible(uid: str) -> bool:
        if allowed is None:
            return True
        return uid in allowed

    trace_records = _scan_trace_records(days)
    for day, record in trace_records:
        uid = str(record.get("user_id") or "").strip() or "__local__"
        if not _visible(uid):
            continue
        usage = usage_stats._request_usage(record) or {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        tokens = int(usage.get("total_tokens") or 0)
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        model = str(record.get("model") or "").strip()
        if not model:
            for entry in record.get("trace") or []:
                if isinstance(entry, dict) and entry.get("model_name"):
                    model = str(entry.get("model_name")).strip()
                    if model:
                        break
        model = model or "未知模型"
        latency = 0.0
        try:
            latency = float(record.get("latency_ms") or 0)
        except (TypeError, ValueError):
            latency = 0.0

        u = users[uid]
        u["turns"] += 1
        u["tokens"] += tokens
        u["prompt_tokens"] += prompt
        u["completion_tokens"] += completion
        session_id = str(record.get("session_id") or "").strip()
        if session_id:
            u["sessions"].add(session_id)
            all_sessions.add(session_id)
        if latency > 0:
            u["latencies"].append(latency)
            all_latencies.append(latency)
        if day > u["last_active"]:
            u["last_active"] = day

        m = models[model]
        m["turns"] += 1
        m["tokens"] += tokens
        m["prompt_tokens"] += prompt
        m["completion_tokens"] += completion
        if latency > 0:
            m["latencies"].append(latency)

        bucket = daily.get(day)
        if bucket is None:
            bucket = {"date": day, "turns": 0, "tokens": 0, "credits_spent": 0.0, "users": set(), "followup_clicks": 0}
            daily[day] = bucket
        bucket["turns"] += 1
        bucket["tokens"] += tokens
        bucket["users"].add(uid)

    credits_available = True
    try:
        for row in _credit_rows(since):
            uid = str(row.get("user_id") or "").strip() or "__local__"
            if not _visible(uid):
                continue
            spent = int(row.get("spent_tokens") or 0)
            calls = int(row.get("calls") or 0)
            model = str(row.get("model") or "").strip() or "未知模型"
            u = users[uid]
            u["spent_tokens"] += spent
            u["credit_calls"] += calls
            m = models[model]
            m["spent_tokens"] += spent
            m["credit_calls"] += calls
            if not m["prompt_tokens"] and not m["completion_tokens"]:
                m["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
                m["completion_tokens"] += int(row.get("completion_tokens") or 0)
                if not m["turns"]:
                    m["tokens"] += int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0)
            day = str(row.get("day") or "")
            bucket = daily.get(day)
            if bucket is not None:
                bucket["credits_spent"] = round(
                    float(bucket["credits_spent"]) + credits_store.credits_from_tokens(spent), 4
                )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops credits aggregation failed: %s", exc)
        credits_available = False

    feedback_available = True
    try:
        for row in _feedback_rows(since):
            uid = str(row.get("owner_id") or "").strip() or "__local__"
            if not _visible(uid):
                continue
            u = users[uid]
            u["good"] += int(row.get("good") or 0)
            u["bad"] += int(row.get("bad") or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops feedback aggregation failed: %s", exc)
        feedback_available = False

    followups_available = True
    ops_followups: dict[str, Any] = {"clicks": 0, "top_labels": [], "top_questions": []}
    try:
        event_stats = followup_events.aggregate_for_ops(days, allowed)
        for uid, count in (event_stats.get("by_user") or {}).items():
            users[str(uid)]["followup_clicks"] += int(count or 0)
        for day, count in (event_stats.get("daily") or {}).items():
            bucket = daily.get(str(day))
            if bucket is not None:
                bucket["followup_clicks"] += int(count or 0)
        ops_followups = {
            "clicks": int(event_stats.get("clicks") or 0),
            "top_labels": event_stats.get("top_labels") or [],
            "top_questions": event_stats.get("top_questions") or [],
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops followup aggregation failed: %s", exc)
        followups_available = False

    directory = _users_directory()
    user_rows: list[dict[str, Any]] = []
    total_good = total_bad = total_spent_tokens = total_credit_calls = 0
    total_turns = total_tokens = total_followup_clicks = 0
    for uid, stats in users.items():
        meta = directory.get(uid, {})
        good = stats["good"]
        bad = stats["bad"]
        total_good += good
        total_bad += bad
        total_spent_tokens += stats["spent_tokens"]
        total_credit_calls += stats["credit_calls"]
        total_turns += stats["turns"]
        total_tokens += stats["tokens"]
        total_followup_clicks += stats["followup_clicks"]
        rated = good + bad
        if uid == "__local__":
            username = "本机用户"
            role = meta.get("role", "local")
        else:
            username = meta.get("username") or "已删除账号"
            role = meta.get("role") or ""
        user_rows.append(
            {
                "user_id": uid if uid != "__local__" else "",
                "username": username,
                "role": role,
                "turns": stats["turns"],
                "tokens": stats["tokens"],
                "prompt_tokens": stats["prompt_tokens"],
                "completion_tokens": stats["completion_tokens"],
                "credits_spent": round(credits_store.credits_from_tokens(stats["spent_tokens"]), 4),
                "spent_tokens": stats["spent_tokens"],
                "credit_calls": stats["credit_calls"],
                "active_sessions": len(stats["sessions"]),
                "avg_latency_ms": _avg([float(v) for v in stats["latencies"]]),
                "good": good,
                "bad": bad,
                "bad_rate": round(bad / rated, 4) if rated else None,
                "followup_clicks": stats["followup_clicks"],
                "last_active": stats["last_active"],
            }
        )
    user_rows.sort(key=lambda item: (-item["credits_spent"], -item["tokens"], -item["turns"], item["username"]))

    total_model_tokens = sum(int(item["tokens"] or 0) for item in models.values())
    model_rows: list[dict[str, Any]] = []
    for name, stats in models.items():
        model_rows.append(
            {
                "model": name,
                "turns": stats["turns"],
                "tokens": stats["tokens"],
                "prompt_tokens": stats["prompt_tokens"],
                "completion_tokens": stats["completion_tokens"],
                "avg_latency_ms": _avg([float(v) for v in stats["latencies"]]),
                "spent_tokens": stats["spent_tokens"],
                "credits_spent": round(credits_store.credits_from_tokens(stats["spent_tokens"]), 4),
                "credit_calls": stats["credit_calls"],
                "token_share": round(stats["tokens"] / total_model_tokens, 4) if total_model_tokens else 0.0,
            }
        )
    model_rows.sort(key=lambda item: (-item["tokens"], -item["spent_tokens"], item["model"]))

    rated_total = total_good + total_bad
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "days": days,
        "credits_available": credits_available,
        "feedback_available": feedback_available,
        "followups_available": followups_available,
        "followups": ops_followups,
        "summary": {
            "active_users": len(user_rows),
            "active_sessions": len(all_sessions),
            "turns": total_turns,
            "tokens": total_tokens,
            "credits_spent": round(credits_store.credits_from_tokens(total_spent_tokens), 4),
            "spent_tokens": total_spent_tokens,
            "credit_calls": total_credit_calls,
            "good": total_good,
            "bad": total_bad,
            "bad_rate": round(total_bad / rated_total, 4) if rated_total else None,
            "followup_clicks": total_followup_clicks,
            "followup_per_turn": round(total_followup_clicks / total_turns, 4) if total_turns else None,
            "avg_latency_ms": _avg(all_latencies),
            "model_count": len(model_rows),
        },
        "users": user_rows[:100],
        "models": model_rows[:50],
        "daily": [
            {
                "date": item["date"],
                "turns": item["turns"],
                "tokens": item["tokens"],
                "credits_spent": round(float(item["credits_spent"]), 4),
                "active_users": len(item["users"]),
                "followup_clicks": int(item.get("followup_clicks") or 0),
            }
            for _, item in sorted(daily.items())
        ],
    }
