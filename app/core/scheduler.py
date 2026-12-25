"""定时任务调度：按天/工作日定时生成投放日报。

任务保存在 `config/scheduled_tasks.json`，调度器是进程内 asyncio 后台循环，
不引入额外依赖；单进程部署即可工作。
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import text

from app.config import BASE_DIR, get_settings
from app.core import (
    data_alerts,
    db,
    metric_alerts,
    notifier,
    report_digest,
    suggestion_track,
    targets,
)
from app.core.notifier import build_payload

logger = logging.getLogger("ad_agent.scheduler")

TASKS_FILE = BASE_DIR / "config" / "scheduled_tasks.json"
RUNS_FILE = BASE_DIR / "config" / "task_runs.json"
TASK_SCRIPTS_DIR = BASE_DIR / "config" / "task_scripts"
FREQUENCIES = {"daily", "weekdays", "weekly"}
DEFAULT_QUESTION = "生成昨日投放日报"
# 删除的任务在回收站保留天数，到期自动清理
TRASH_RETENTION_DAYS = 30
# 单次执行最多尝试次数与执行历史保留条数
MAX_ATTEMPTS = 3
MAX_RUNS = 200
SCRIPT_VERSION = 2
EXECUTION_MODES = {"smart", "script", "sync", "demo"}
MAX_SCRIPT_CHARS = 40000
_FORBIDDEN_SCRIPT_NAMES = {
    "__import__",
    "breakpoint",
    "compile",
    "delattr",
    "dir",
    "eval",
    "exec",
    "exit",
    "getattr",
    "globals",
    "help",
    "input",
    "locals",
    "memoryview",
    "object",
    "open",
    "quit",
    "setattr",
    "super",
    "type",
    "vars",
}
_FORBIDDEN_SCRIPT_ATTRS = {"format", "format_map", "mro"}

_LOCK = threading.Lock()
_LOOP_TASK: asyncio.Task | None = None
_RUNNING: set[str] = set()
# 每个在途执行对应的完成事件：stop 时等线程真正退出再释放分布式锁
_RUNNING_DONE: dict[str, threading.Event] = {}
# 调度循环派出的后台执行任务：保留引用防被 GC 回收（异常也会被吞），stop() 时统一取消/等待
_BACKGROUND: set[asyncio.Task] = set()
_INSTANCE_LOCK: Any = None
# 多主机互斥：MySQL GET_LOCK 绑定在专用连接上，连接断开锁自动释放
_SCHED_LOCK_NAME = "ad_agent_scheduler"
_DB_LOCK_CONN: Any = None


def _now() -> datetime:
    return datetime.now()


def _parse_hhmm(value: str) -> tuple[int, int]:
    hour, minute = str(value).split(":")
    hour, minute = int(hour), int(minute)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("时间不合法")
    return hour, minute


def _read_all_locked() -> list[dict[str, Any]]:
    try:
        data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("id")]


def _read_locked() -> list[dict[str, Any]]:
    """仅返回未删除的任务；回收站中的任务不参与调度。"""
    return [item for item in _read_all_locked() if not item.get("deleted_at")]


def _write_locked(tasks: list[dict[str, Any]]) -> None:
    TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_path = TASKS_FILE.with_suffix(".tmp")
    temp_path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(TASKS_FILE)


def load_tasks() -> list[dict[str, Any]]:
    with _LOCK:
        return _read_locked()


def save_tasks(tasks: list[dict[str, Any]]) -> None:
    """保存活跃任务列表；回收站里的任务必须原样保留，避免创建/编辑/改期时把回收站清空。"""
    with _LOCK:
        _save_tasks_locked(tasks)


def _save_tasks_locked(tasks: list[dict[str, Any]]) -> None:
    active_ids = {item.get("id") for item in tasks if isinstance(item, dict)}
    trashed = [
        item
        for item in _read_all_locked()
        if item.get("deleted_at") and item.get("id") not in active_ids
    ]
    _write_locked([*tasks, *trashed])


def compute_next_run(task: dict[str, Any], now: datetime | None = None) -> str:
    """计算下一次执行时间；关闭状态下返回空字符串。"""
    if not task.get("enabled", True):
        return ""
    now = now or _now()
    try:
        hour, minute = _parse_hhmm(task.get("time", "09:00"))
    except (ValueError, TypeError):
        hour, minute = 9, 0
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    if task.get("frequency") == "weekly":
        try:
            weekday = int(task.get("weekday", 0))
        except (TypeError, ValueError):
            weekday = 0
        while candidate.weekday() != weekday:
            candidate += timedelta(days=1)
    elif task.get("frequency") == "weekdays":
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
    return candidate.isoformat(timespec="seconds")


def _script_path(task_id: str):
    return TASK_SCRIPTS_DIR / f"{task_id}.py"


def _script_rel_path(task_id: str) -> str:
    return f"config/task_scripts/{task_id}.py"


def _read_script_file(task_id: str) -> str:
    path = _script_path(task_id)
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _write_script_file(task_id: str, code: str) -> None:
    TASK_SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    path = _script_path(task_id)
    temp_path = path.with_name(f"{path.name}.tmp")
    temp_path.write_text(code, encoding="utf-8")
    temp_path.replace(path)


def _normalize_script(raw: Any, task_id: str = "") -> dict[str, Any] | None:
    """任务脚本：模型生成的 Python run(ctx)，不是任意可执行文件。"""
    if not isinstance(raw, dict):
        return None
    code = str(raw.get("code") or "").strip()
    if not code and task_id:
        code = _read_script_file(task_id).strip()
    if not code:
        return None
    date_rule = str(raw.get("date_rule") or "question").strip().lower()
    if date_rule not in {"question", "fixed"}:
        date_rule = "question"
    columns = [str(item) for item in (raw.get("columns") or []) if str(item).strip()]
    return {
        "version": int(raw.get("version") or SCRIPT_VERSION),
        "language": "python",
        "code": code[:MAX_SCRIPT_CHARS],
        "file": _script_rel_path(task_id) if task_id else str(raw.get("file") or "")[:200],
        "date_rule": date_rule,
        "date_start": str(raw.get("date_start") or "")[:10],
        "date_end": str(raw.get("date_end") or "")[:10],
        "columns": columns[:60],
        "source_question": str(raw.get("source_question") or "")[:500],
        "created_at": str(raw.get("created_at") or "")[:32],
        "validated_at": str(raw.get("validated_at") or "")[:32],
        "sample_rows": int(raw.get("sample_rows") or 0),
        "sample_report": str(raw.get("sample_report") or "")[:2000],
    }


def _normalize_sync(raw: Any) -> dict[str, Any] | None:
    """收敛数据同步配置：{source, table_name, display_name, lookback_days}。

    source 必须是已注册的数据源（app/core/data_sources.PROVIDERS），
    缺失或未知返回 None（调用方把任务回落 smart 模式）。
    """
    if not isinstance(raw, dict):
        return None
    from app.core import data_sources

    source = str(raw.get("source") or "").strip()
    if source not in data_sources.PROVIDERS:
        return None
    try:
        lookback = max(1, min(int(raw.get("lookback_days", 7)), 30))
    except (TypeError, ValueError):
        lookback = 7
    return {
        "source": source,
        "table_name": str(raw.get("table_name") or "").strip()[:60],
        "display_name": str(raw.get("display_name") or "").strip()[:64],
        "lookback_days": lookback,
    }


def looks_like_sync_question(question: str) -> bool:
    """问句是不是「拉数据」而不是「看数据」：同步/拉取/对接平台这类意图。"""
    text = (question or "").strip().lower()
    if not text or len(text) > 40:
        return False
    if any(word in text for word in ("拉取", "数据同步", "同步数据", "同步一下", "定时同步")):
        return True
    if not text.startswith(("同步", "拉一下", "拉取", "更新数据", "对接")):
        return False
    return not any(word in text for word in ("多少", "最高", "最低", "排名", "异常", "成本", "消耗"))


def find_duplicate_task(tasks: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any] | None:
    """同名 + 同频次 + 同时间点 + 同归属的任务视为重复，避免一次操作建出三条一样的同步任务。"""
    name = str(payload.get("name") or "").strip()
    if not name:
        return None
    # 只比对调用方明确给出的字段：没传频次/时间时按「同名即重复」处理
    frequency = payload.get("frequency")
    when = payload.get("time")
    weekday = payload.get("weekday")
    # 显式带 owner_id 时只在同账号内去重，防止不同用户同名任务互相命中并泄露对方任务
    scope_owner = "owner_id" in payload
    owner = str(payload.get("owner_id") or "").strip()[:64]
    for task in tasks:
        if task.get("deleted_at"):
            continue
        if scope_owner and task_owner(task) != owner:
            continue
        if str(task.get("name") or "").strip() != name:
            continue
        if frequency and str(task.get("frequency") or "") != str(frequency):
            continue
        if when and str(task.get("time") or "") != str(when):
            continue
        if weekday is not None and task.get("weekday") not in (None, weekday):
            continue
        return task
    return None


def normalize_task(
    payload: dict[str, Any], existing: dict[str, Any] | None = None
) -> dict[str, Any]:
    base = dict(existing or {})
    frequency = str(payload.get("frequency") or base.get("frequency") or "daily")
    if frequency not in FREQUENCIES:
        frequency = "daily"
    time_text = str(payload.get("time") or base.get("time") or "09:00")
    try:
        _parse_hhmm(time_text)
    except (ValueError, TypeError):
        time_text = "09:00"
    try:
        weekday = int(payload.get("weekday", base.get("weekday", 0)))
    except (TypeError, ValueError):
        weekday = 0
    script = _normalize_script(
        payload.get("script") if "script" in payload else base.get("script"),
        task_id=str(base.get("id") or ""),
    )
    question_text = str(
        payload.get("question") or base.get("question") or DEFAULT_QUESTION
    ).strip()[:500]
    question_changed = bool(existing) and question_text != str(base.get("question") or "")
    execution_mode = str(
        payload.get("execution_mode") or base.get("execution_mode") or "smart"
    ).strip().lower()
    if execution_mode not in EXECUTION_MODES:
        execution_mode = "smart"
    if execution_mode == "script" and script is None:
        execution_mode = "smart"
    # 数据同步任务：sync 配置缺失时回落 smart（配置结构见 _normalize_sync）
    sync_config = _normalize_sync(
        payload.get("sync") if "sync" in payload else base.get("sync")
    )
    if execution_mode == "sync" and sync_config is None:
        execution_mode = "smart"
    # 任务问题变了，旧脚本和旧 SQL 不再代表同一口径，强制回到智能模式重新生成
    # （sync 模式不依赖 question 口径，豁免重置）
    if question_changed and execution_mode != "sync":
        script = None
        execution_mode = "smart"
    task = {
        "id": base.get("id") or uuid.uuid4().hex[:12],
        "seq": base.get("seq"),
        "name": str(payload.get("name") or base.get("name") or "未命名任务").strip()[:64],
        "question": question_text,
        "frequency": frequency,
        "weekday": weekday if 0 <= weekday <= 6 else 0,
        "time": time_text,
        "enabled": bool(payload.get("enabled", base.get("enabled", True))),
        "last_run_at": base.get("last_run_at", ""),
        # 每次任务运行的追踪码，与 trace 日志 / 运行记录使用同一个 ID
        "last_request_id": str(base.get("last_request_id") or "")[:64],
        "last_status": base.get("last_status", ""),
        "last_error": base.get("last_error", ""),
        "last_report": base.get("last_report", ""),
        "last_latency_ms": base.get("last_latency_ms", 0),
        "last_sql": "" if question_changed else str(base.get("last_sql") or "")[:20000],
        "last_columns": []
        if question_changed
        else [str(item) for item in (base.get("last_columns") or []) if str(item)][:60],
        "last_date_start": "" if question_changed else str(base.get("last_date_start") or "")[:10],
        "last_date_end": "" if question_changed else str(base.get("last_date_end") or "")[:10],
        "last_execution": base.get("last_execution", ""),
        "execution_mode": execution_mode,
        "script": script,
        "script_status": ""
        if question_changed
        else str(base.get("script_status") or "")[:16],
        "script_error": ""
        if question_changed
        else str(base.get("script_error") or "")[:300],
        # 数据同步配置（execution_mode=sync 时使用）
        "sync": sync_config,
        # 单任务 webhook 优先于全局 TASK_WEBHOOK_URL
        "webhook": _clean_webhook(payload.get("webhook") or base.get("webhook") or ""),
        # 任务归属：登录后按账号隔离，管理员可见全部
        "owner_id": str(payload.get("owner_id") or base.get("owner_id") or "").strip()[:64],
    }
    task["next_run_at"] = compute_next_run(task)
    return task


def _assign_task_numbers(tasks: list[dict[str, Any]]) -> bool:
    """为任务补齐稳定的顺序号，对话里展示为 #1、#2。"""
    used: set[int] = set()
    pending: list[dict[str, Any]] = []
    for task in tasks:
        try:
            seq = int(task.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq > 0 and seq not in used:
            used.add(seq)
            task["seq"] = seq
        else:
            pending.append(task)

    next_no = max(used, default=0) + 1
    for task in pending:
        while next_no in used:
            next_no += 1
        task["seq"] = next_no
        used.add(next_no)
        next_no += 1
    return bool(pending)


def _backfill_request_ids(tasks: list[dict[str, Any]]) -> bool:
    """为历史任务补追踪码：优先用旧运行记录里的 request_id / run id。"""
    targets = [
        task
        for task in tasks
        if not task.get("last_request_id")
        and task.get("last_status") in {"success", "failed"}
        and (task.get("last_report") or task.get("last_status") == "failed")
    ]
    if not targets:
        return False
    try:
        data = json.loads(RUNS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, list):
        return False
    runs = [item for item in data if isinstance(item, dict) and item.get("task_id")]
    changed = False
    for task in targets:
        task_runs = [item for item in runs if item.get("task_id") == task.get("id")]
        if not task_runs:
            continue
        last_run_at = str(task.get("last_run_at") or "")
        matched = next(
            (
                item
                for item in reversed(task_runs)
                if last_run_at and str(item.get("finished_at") or "") == last_run_at
            ),
            None,
        )
        chosen = matched or task_runs[-1]
        trace_id = str(chosen.get("request_id") or chosen.get("id") or "")[:64]
        if trace_id:
            task["last_request_id"] = trace_id
            changed = True
    return changed


def task_owner(task: dict[str, Any]) -> str:
    """任务归属账号；老任务没有 owner_id 时为空（由管理员认领）。"""
    return str(task.get("owner_id") or "").strip()[:64]


def _owned_only(tasks: list[dict[str, Any]], owner_id: str | None) -> list[dict[str, Any]]:
    """按账号过滤；owner_id 为空表示不做过滤（调度器内部 / 管理员）。"""
    owner = (owner_id or "").strip()[:64]
    if not owner:
        return tasks
    return [task for task in tasks if task_owner(task) in ("", owner)]


def list_tasks(owner_id: str | None = None) -> list[dict[str, Any]]:
    # 读-改-写全程持锁：补编号/回填追踪码期间并发 upsert/update 保存的旧快照会互相覆盖
    with _LOCK:
        tasks = _read_locked()
        changed = _assign_task_numbers(tasks)
        if _backfill_request_ids(tasks):
            changed = True
        for task in tasks:
            if task.get("enabled") and not task.get("next_run_at"):
                task["next_run_at"] = compute_next_run(task)
                changed = True
        if changed:
            _save_tasks_locked(tasks)
        return _owned_only(tasks, owner_id)


def get_task(task_id: str, owner_id: str | None = None) -> dict[str, Any] | None:
    return next(
        (item for item in list_tasks(owner_id) if item.get("id") == task_id), None
    )


def claim_legacy_task_owners(owner_id: str) -> int:
    """把没有归属的历史任务一次性划给首个管理员，避免普通用户看到空列表。"""
    owner = (owner_id or "").strip()[:64]
    if not owner:
        return 0
    with _LOCK:
        tasks = _read_all_locked()
        changed = 0
        for task in tasks:
            if task_owner(task):
                continue
            task["owner_id"] = owner
            changed += 1
        if changed:
            _write_locked(tasks)
    return changed


def task_code(task_or_id: dict[str, Any] | str) -> str:
    """任务在对话里使用的稳定短标识，例如 #1、#2。

    顺序号在任务创建时分配并落盘，删除、重启、改名都不会变化。
    """
    if isinstance(task_or_id, dict):
        try:
            seq = int(task_or_id.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq > 0:
            return f"#{seq}"
        raw = str(task_or_id.get("id", ""))
    else:
        raw = str(task_or_id or "")
    clean = "".join(ch for ch in raw if ch.isalnum())
    return f"T-{clean[:6].upper()}" if clean else "T-000000"


def find_task_by_code(code: str, owner_id: str | None = None) -> dict[str, Any] | None:
    """按用户输入的标识查找任务，兼容 #1 / 任务1 / T-8F3A2C / 完整 id；可按账号范围过滤。"""
    raw = str(code or "").strip().upper().replace("＃", "#")
    raw = raw.replace("#", "").strip()
    for prefix in ("任务编号", "任务标识", "任务码", "任务", "编号", "标识", "码", "NO.", "NO"):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :].strip()
            break
    tasks = list_tasks(owner_id)
    if raw.isdigit() and 0 < int(raw) <= 999:
        seq = int(raw)
        return next((item for item in tasks if int(item.get("seq") or 0) == seq), None)

    clean = "".join(ch for ch in raw if ch.isalnum())
    if len(clean) < 4:
        return None
    for task in tasks:
        if str(task.get("id", "")).upper().startswith(clean):
            return task
    return None


def upsert_task(payload: dict[str, Any], task_id: str | None = None) -> dict[str, Any]:
    # 读-改-写全程持锁：避免并发保存互相覆盖（丢任务编辑或丢执行状态回写）
    with _LOCK:
        tasks = _read_locked()
        if task_id is None:
            duplicate = find_duplicate_task(tasks, payload)
            if duplicate is not None:
                # 同名的同频任务已经存在：不再堆一条，但把这次给的执行方式/同步源补进去，
                # 让「用同步方式重建同名任务」能把旧的 smart 任务修成真同步
                wanted_sync = _normalize_sync(payload.get("sync"))
                wanted_mode = str(payload.get("execution_mode") or "")
                if wanted_sync and wanted_mode == "sync" and duplicate.get("execution_mode") != "sync":
                    duplicate["execution_mode"] = "sync"
                    duplicate["sync"] = wanted_sync
                    _save_tasks_locked(tasks)
                return {**duplicate, "_duplicate": True}
        index = next((i for i, item in enumerate(tasks) if item.get("id") == task_id), -1)
        existing = tasks[index] if index >= 0 else None
        task = normalize_task(payload, existing)
        if index >= 0:
            tasks[index] = task
        else:
            all_numbers = []
            for item in _read_all_locked():
                try:
                    all_numbers.append(int(item.get("seq") or 0))
                except (TypeError, ValueError):
                    continue
            task["seq"] = max(all_numbers, default=0) + 1
            tasks.append(task)
        _assign_task_numbers(tasks)
        _save_tasks_locked(tasks)
        return task


def delete_task(task_id: str) -> bool:
    """把任务移入回收站：保留原启用状态，30 天内可恢复。"""
    with _LOCK:
        tasks = _read_all_locked()
        for task in tasks:
            if task.get("id") != task_id or task.get("deleted_at"):
                continue
            task["trash_enabled"] = bool(task.get("enabled", True))
            task["enabled"] = False
            task["next_run_at"] = ""
            task["deleted_at"] = _now().isoformat(timespec="seconds")
            _write_locked(tasks)
            return True
    return False


def _drop_expired_trash(tasks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    deadline = _now() - timedelta(days=TRASH_RETENTION_DAYS)
    kept: list[dict[str, Any]] = []
    removed = 0
    for task in tasks:
        deleted_at = task.get("deleted_at")
        if deleted_at:
            try:
                expired = datetime.fromisoformat(str(deleted_at)) < deadline
            except ValueError:
                expired = True
            if expired:
                removed += 1
                continue
        kept.append(task)
    return kept, removed


def list_trashed_tasks(owner_id: str | None = None) -> list[dict[str, Any]]:
    """回收站任务列表；读取时顺带清理超过保留期的记录。"""
    with _LOCK:
        tasks, removed = _drop_expired_trash(_read_all_locked())
        changed = _assign_task_numbers(tasks) or removed > 0
        if changed:
            _write_locked(tasks)
        trashed = [item for item in tasks if item.get("deleted_at")]
    trashed = _owned_only(trashed, owner_id)
    return sorted(trashed, key=lambda item: str(item.get("deleted_at")), reverse=True)


def get_trashed_task(task_id: str) -> dict[str, Any] | None:
    """从回收站按 id 取任务（只读校验用；get_task 不包含已删除任务）。"""
    return next(
        (item for item in list_trashed_tasks() if item.get("id") == task_id), None
    )


def restore_task(task_id: str) -> dict[str, Any] | None:
    """从回收站恢复任务，并恢复删除前的启用状态与下次运行时间。"""
    with _LOCK:
        tasks = _read_all_locked()
        target: dict[str, Any] | None = None
        for task in tasks:
            if task.get("id") != task_id or not task.get("deleted_at"):
                continue
            task.pop("deleted_at", None)
            task["enabled"] = bool(task.pop("trash_enabled", True))
            task["next_run_at"] = compute_next_run(task)
            target = task
            break
        if target is not None:
            _write_locked(tasks)
    return target


def purge_task(task_id: str) -> bool:
    """彻底删除回收站中的任务。"""
    with _LOCK:
        tasks = _read_all_locked()
        remaining = [
            item for item in tasks if not (item.get("id") == task_id and item.get("deleted_at"))
        ]
        if len(remaining) == len(tasks):
            return False
        _write_locked(remaining)
    _script_path(task_id).unlink(missing_ok=True)
    return True


def empty_trash(
    owner_id: str | None = None, *, owner_ids: set[str] | None = None
) -> int:
    """清空任务回收站，返回清理数量。

    owner_id 非空时只清自己的（兼容旧调用）；owner_ids 非空时只清指定归属账号集合；
    两者都为空表示清空全部。
    """
    owner = (owner_id or "").strip()[:64]
    allowed_owners: set[str] | None = None
    if owner_ids is not None:
        allowed_owners = {str(item).strip()[:64] for item in owner_ids if str(item).strip()}
    with _LOCK:
        tasks = _read_all_locked()
        remaining: list[dict[str, Any]] = []
        removed_ids: list[str] = []
        for item in tasks:
            if item.get("deleted_at"):
                if allowed_owners is not None:
                    should_remove = task_owner(item) in allowed_owners
                else:
                    should_remove = not owner or task_owner(item) in ("", owner)
                if should_remove:
                    removed_ids.append(str(item.get("id") or ""))
                    continue
            remaining.append(item)
        removed = len(tasks) - len(remaining)
        if removed:
            _write_locked(remaining)
    for task_id in removed_ids:
        if task_id:
            _script_path(task_id).unlink(missing_ok=True)
    return removed


def _update_task(task_id: str, **fields: Any) -> dict[str, Any] | None:
    with _LOCK:
        tasks = _read_locked()
        updated: dict[str, Any] | None = None
        for task in tasks:
            if task.get("id") != task_id:
                continue
            task.update(fields)
            task["next_run_at"] = compute_next_run(task)
            updated = task
            break
        if updated is not None:
            _save_tasks_locked(tasks)
        return updated


def _latest_stat_date() -> date:
    """数据表最新统计日；脚本按相对日期执行时以它为基准，兼容 T+1。"""
    try:
        _columns, rows = db.execute_select("SELECT MAX(stat_date) AS latest FROM ad_stat", 1)
        if rows:
            raw = rows[0].get("latest")
            if raw:
                return date.fromisoformat(str(raw)[:10])
    except Exception:
        pass
    return date.today()


def _script_range(task: dict[str, Any], script: dict[str, Any]) -> tuple[date, date]:
    if script.get("date_rule") == "fixed":
        try:
            start = date.fromisoformat(str(script.get("date_start") or ""))
            end = date.fromisoformat(str(script.get("date_end") or "") or start.isoformat())
        except ValueError as exc:
            raise ValueError("脚本固定日期不合法") from exc
        return start, end
    from app.core.time_range import resolve_date_range_detail

    start, end, _matched = resolve_date_range_detail(
        str(task.get("question") or ""), _latest_stat_date()
    )
    return start, end


def _validate_python_code(code: str) -> None:
    """静态限制模型脚本：不能 import、读写文件、联网或使用反射逃逸。"""
    if len(code) > MAX_SCRIPT_CHARS:
        raise ValueError("脚本过长，请精简到 4 万字符以内")
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise ValueError(f"脚本语法错误：{exc.msg}") from exc

    if not any(isinstance(node, ast.FunctionDef) and node.name == "run" for node in tree.body):
        raise ValueError("脚本必须定义顶层 run(ctx) 函数")

    forbidden_nodes = (
        ast.Import,
        ast.ImportFrom,
        ast.ClassDef,
        ast.AsyncFunctionDef,
        ast.AsyncFor,
        ast.AsyncWith,
        ast.Await,
        ast.Yield,
        ast.YieldFrom,
        ast.Global,
        ast.Nonlocal,
        ast.Delete,
        ast.With,
    )
    count = 0
    for node in ast.walk(tree):
        count += 1
        if count > 5000:
            raise ValueError("脚本结构过于复杂")
        if isinstance(node, forbidden_nodes):
            raise ValueError(f"脚本不允许使用 {type(node).__name__}")
        if isinstance(node, ast.Attribute):
            attr = str(node.attr)
            if attr.startswith("_") or attr in _FORBIDDEN_SCRIPT_ATTRS:
                raise ValueError(f"脚本不允许访问属性 {attr}")
        if isinstance(node, ast.Name):
            name = str(node.id)
            if name.startswith("__") or name in _FORBIDDEN_SCRIPT_NAMES:
                raise ValueError(f"脚本不允许使用 {name}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_SCRIPT_NAMES:
                raise ValueError(f"脚本不允许调用 {node.func.id}")


def _sample_source(
    task: dict[str, Any], source: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """取最近 SQL 的少量样例行，给脚本生成提供真实字段和值。"""
    rows = source.get("rows")
    if isinstance(rows, list) and rows:
        return [dict(item) for item in rows[:5] if isinstance(item, dict)], [
            str(item) for item in (source.get("columns") or [])
        ]
    sql = str(source.get("sql") or "").strip()
    if not sql:
        return [], [str(item) for item in (source.get("columns") or [])]
    try:
        start, end = _script_range(task, {"date_rule": "question"})
        _columns, sample = db.execute_select(
            sql,
            min(5, get_settings().sql_max_rows),
            params={"start": start.isoformat(), "end": end.isoformat()},
        )
        return [dict(item) for item in sample], [
            str(item) for item in (source.get("columns") or [])
        ]
    except Exception as exc:  # noqa: BLE001 - 取样失败不阻塞脚本生成
        logger.warning("task %s sample query failed: %s", task.get("id", ""), exc)
        return [], [str(item) for item in (source.get("columns") or [])]


def _parse_generated_script(raw: str) -> dict[str, Any]:
    import re

    from app.core.llm import extract_json_any

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I | re.S)
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            data = extract_json_any(raw)
    if not isinstance(data, dict):
        raise ValueError("模型没有返回脚本 JSON")
    return data


def _generate_python_script(
    task: dict[str, Any],
    source: dict[str, Any],
    user_id: str = "",
    previous_code: str = "",
    previous_error: str = "",
) -> dict[str, Any]:
    """让模型根据任务问题和最近 SQL 生成 run(ctx) Python 脚本。

    脚本只负责通过 ctx["query"] 取数并输出 rows/columns；分析结论由运行时 AI 根据数据生成。
    previous_code / previous_error 用于实跑校验失败后的纠错重试。
    """
    from app.core.llm import llm_client

    if not llm_client.available:
        raise ValueError("模型未配置，无法生成 Python 脚本")

    owner = (user_id or "").strip()
    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 余额不足/存储异常统一转成中文业务错误
            raise ValueError(str(exc) or "积分不足，请联系超级管理员分配积分") from exc

    start, end = _script_range(task, {"date_rule": "question"})
    sample_rows, columns = _sample_source(task, source)
    sample_text = json.dumps(sample_rows, ensure_ascii=False, default=str)[:5000]
    sql_text = str(source.get("sql") or "")[:12000]
    system = (
        "你是 Ad-agent 的定时任务脚本工程师。"
        "把中文投放分析任务固化成可重复执行的 Python 脚本。"
        "只输出一个 JSON 对象，不要 Markdown 或解释。"
    )
    user = f"""任务名称：{task.get("name", "")}
任务问题：{task.get("question", "")}
本次执行日期：{start.isoformat()} 至 {end.isoformat()}
最近一次成功 SQL：
{sql_text or "（无，请根据问题和输出列自行写 SQL）"}

输出列：{", ".join(columns) or "（未记录）"}
样例行（最多 5 行）：
{sample_text}

请写一个 Python 3 脚本，必须定义顶层函数：
def run(ctx):
    sql = "..."  # 复用最近一次成功 SQL，日期参数写成 :start / :end
    rows = ctx["query"](sql, {{"start": ctx["start"], "end": ctx["end"]}})
    columns = ["输出列"]
    return {{
        "columns": columns,
        "rows": rows[:200],
        "truncated": len(rows) > 200,
        "date_start": ctx["start"],
        "date_end": ctx["end"],
    }}

ctx 可用字段：
- ctx["start"] / ctx["end"]：本次统计日期，YYYY-MM-DD
- ctx["question"]：任务问题
- ctx["query"](sql, params=None)：只允许单条 SELECT，返回 list[dict]；SQL 参数用 :start / :end，params 传 {{"start": ctx["start"], "end": ctx["end"]}}

职责边界（重要）：
- 脚本只负责取数并原样输出 rows / columns，**不要生成 report、不要拼 Markdown 报告、不要写分析结论**；报告由 AI 在运行时根据脚本返回的 rows 做分析判断。

硬性要求：
1. 不能 import；不能读写文件、访问网络、调用 eval/exec/open/getattr/type/globals/locals；不能使用 __ 开头的名称或属性；不要使用 .format() / .format_map()，字符串拼接用 f-string 或 +；不能使用 datetime/re/json/math 等未注入模块。
2. 不能依赖当前时间、CURDATE() 或数据库当前日期，必须用 ctx["start"]/ctx["end"]，SQL 日期条件写成 :start / :end。
3. 如果提供了“最近一次成功 SQL”，必须原样复用它的查询口径、表、字段、聚合与排序（只把日期参数改成 :start / :end，并确保有 LIMIT 或保留原 LIMIT），不要臆造不存在的列或表；只有在没有历史 SQL 时才自行编写，且只查 ad_plan / ad_creative / ad_stat 等白名单表，不要 SELECT *。
4. 只需顶层 run(ctx) 一个函数，不要定义类；代码简洁可读，最多 100 行；不要 print；不要写测试。
5. rows 最多返回 200 行；columns 必须和 rows 字段一致；查询结果为空时直接返回空 rows，不要报错。

只输出：
{{"code": "完整 Python 代码", "columns": ["输出列"]}}"""
    if previous_error:
        user += f"""

上一次生成的脚本实跑校验失败：{previous_error}
上一次的脚本代码：
{previous_code[:5000]}

请定位并修正该问题（例如非法内置函数、禁用语法、SQL 校验或字段错误），重新输出完整可运行的新脚本 JSON。"""
    raw = llm_client.chat(
        system,
        user,
        json_mode=True,
        temperature=0.1,
        max_tokens=4500,
    )
    if owner:
        try:
            from app.core import credits

            credits.bill_ai_usage(
                owner,
                getattr(llm_client, "last_usage", None),
                model_info=getattr(llm_client, "last_call_model", None),
                note="定时任务脚本生成",
            )
        except Exception as exc:  # noqa: BLE001 - 计费失败不打断脚本草稿生成
            logger.warning("定时任务脚本生成计费失败 user=%s task=%s：%s", owner, task.get("id", ""), exc)
    data = _parse_generated_script(raw)
    code = str(data.get("code") or "").strip()
    if not code:
        import re

        fenced = re.search(r"```(?:python)?\s*(.*?)```", raw, flags=re.S | re.I)
        code = fenced.group(1).strip() if fenced else ""
    if not code:
        raise ValueError("模型没有返回 Python 代码")
    _validate_python_code(code)
    generated_columns = [
        str(item) for item in (data.get("columns") or []) if str(item).strip()
    ] or columns
    return {
        "version": SCRIPT_VERSION,
        "language": "python",
        "code": code,
        "date_rule": "question",
        "date_start": start.isoformat(),
        "date_end": end.isoformat(),
        "columns": generated_columns[:60],
        "source_question": str(task.get("question") or "")[:500],
        "created_at": _now().isoformat(timespec="seconds"),
        "validated_at": "",
        "sample_rows": 0,
        "sample_report": "",
    }


def _clean_webhook(raw: Any) -> str:
    """任务级 webhook：保存前做 SSRF 校验，拒绝本机/内网/云元数据地址。"""
    value = str(raw or "").strip()[:500]
    if not value:
        return ""
    from app.core import security

    return security.validate_webhook_url(value, field="任务 Webhook 地址")


def _script_child_env(settings: Any) -> dict[str, str]:
    """脚本子进程的最小环境变量：只带只读数据库连接与 SQL 约束。

    LLM Key、写库密码、AUTH_SECRET、SETTINGS_TOKEN 等一律不传入，配合 AST 校验与
    审计钩子形成多层隔离——即便脚本逃逸也拿不到核心密钥。
    """
    env = {
        "PATH": os.environ.get("PATH", ""),
        "TZ": os.environ.get("TZ", "Asia/Shanghai"),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "AD_AGENT_SCRIPT_CHILD": "1",
        "MYSQL_HOST": str(settings.mysql_host),
        "MYSQL_PORT": str(settings.mysql_port),
        "MYSQL_DB": str(settings.mysql_db),
        "MYSQL_USER_RO": str(settings.mysql_user_ro),
        "MYSQL_PASSWORD_RO": str(settings.mysql_password_ro),
        "MYSQL_USER_RW": "",
        "MYSQL_PASSWORD_RW": "",
        "SQL_TIMEOUT_SEC": str(settings.sql_timeout_sec),
        "SQL_MAX_ROWS": str(settings.sql_max_rows),
        "SQL_MAX_RETRY": str(settings.sql_max_retry),
        "EMBEDDING_ENABLED": "false",
        "LOG_DIR": "/tmp",
    }
    # Windows 下 Winsock / 临时目录依赖这些系统变量，缺失会导致连接数据库报 WinError 10106
    for key in ("SystemRoot", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
        value = os.environ.get(key)
        if value and key.upper() not in {k.upper() for k in env}:
            env[key] = value
    return env


def _fallback_script_report(
    task: dict[str, Any],
    columns: list[str],
    rows: list[dict[str, Any]],
    start: date,
    end: date,
) -> str:
    """AI 不可用或分析失败时的兜底报告：只客观汇总脚本返回的数据。"""
    name = str(task.get("name") or "定时任务")
    head = f"# {name}（{start.isoformat()} 至 {end.isoformat()}）"
    if not rows:
        return f"{head}\n\n所选日期范围内无数据。"
    cols = [str(c) for c in columns][:8] or list(rows[0].keys())[:8]
    lines = [
        head,
        "",
        f"脚本取数完成，共返回 {len(rows)} 行数据（AI 分析暂不可用，以下为原始数据摘要）。",
        "",
        "| " + " | ".join(cols) + " |",
        "| " + " | ".join(["---"] * len(cols)) + " |",
    ]
    for row in rows[:20]:
        lines.append("| " + " | ".join(str(row.get(c, "")) for c in cols) + " |")
    if len(rows) > 20:
        lines += ["", f"（仅展示前 20 行，共 {len(rows)} 行）"]
    return "\n".join(lines)


def _analyze_script_output(
    task: dict[str, Any],
    script: dict[str, Any],
    rows: list[dict[str, Any]],
    columns: list[str],
    start: date,
    end: date,
    truncated: bool = False,
    user_id: str = "",
) -> str:
    """脚本通道只负责取数；AI 只做分析判断，根据脚本返回的 rows 生成中文 Markdown 报告。"""
    from app.core.llm import llm_client

    name = str(task.get("name") or "定时任务")
    date_text = f"{start.isoformat()} 至 {end.isoformat()}"
    if not rows:
        return (
            f"# {name}（{date_text}）\n\n所选日期范围内无数据。\n\n"
            "## 结论\n\n无数据，无法分析。\n\n"
            "## 建议\n\n请确认数据是否已回传或投放计划是否暂停。"
        )
    if not llm_client.available:
        return ""
    owner = (user_id or "").strip()
    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 分析不可用由调用方兜底
            logger.warning("task %s script analysis skipped: %s", task.get("id", ""), exc)
            return ""
    cols = [str(c) for c in (columns or [])] or [str(key) for key in rows[0].keys()]
    sample_json = json.dumps(rows[:200], ensure_ascii=False, default=str)[:12000]
    system = (
        "你是 Ad-agent 的投放数据分析师。脚本已经完成取数，你只负责基于脚本返回的数据"
        "做分析判断并输出中文 Markdown 报告；不要写 SQL、不要生成或修改代码。"
    )
    user = f"""任务名称：{name}
任务问题：{task.get("question", "")}
统计日期：{date_text}
返回行数：{len(rows)}{"（已截断，仅前 200 行参与分析）" if truncated else ""}
字段：{", ".join(cols)}
脚本返回数据（JSON）：
{sample_json}

请只基于以上数据做分析判断，输出中文 Markdown 报告，固定包含以下小节：
## 结论
## 关键指标
## 异常或风险
## 建议

要求：
1. 所有数字必须与给定数据一致，不得编造未提供的数据、同比或行业基准。
2. 结论先行、建议具体可执行；数据正常时也要给出明确的投放判断。
3. 没有发现异常时写“暂无明显异常”；数据为空时写“无数据”。
4. 不要输出 SQL、Python 代码块或 JSON。"""
    try:
        report = str(
            llm_client.chat(system, user, temperature=0.2, max_tokens=1800) or ""
        ).strip()
    except Exception as exc:  # noqa: BLE001 - AI 分析失败时回退到脚本自带报告/数据摘要
        logger.warning("task %s script analysis failed: %s", task.get("id", ""), exc)
        return ""
    if report.startswith("```"):
        report = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", report, flags=re.S).strip()
    if owner and report:
        try:
            from app.core import credits

            credits.bill_ai_usage(
                owner,
                getattr(llm_client, "last_usage", None),
                model_info=getattr(llm_client, "last_call_model", None),
                note="定时任务脚本结果分析",
            )
        except Exception as exc:  # noqa: BLE001 - 计费失败不打断任务产出
            logger.warning(
                "定时任务脚本分析计费失败 user=%s task=%s：%s",
                owner,
                task.get("id", ""),
                exc,
            )
    return report[:12000]


def _execute_script(
    task: dict[str, Any], script: dict[str, Any]
) -> tuple[str, list[str], list[dict[str, Any]], bool, date, date]:
    """在独立受限进程里执行 Python 脚本；任何口径问题都抛错，由调用方决定回退。

    脚本通道以落盘的脚本文件 config/task_scripts/{task_id}.py 为准，文件缺失时才回退
    任务配置里的 code。脚本只需返回 rows/columns（report 可选，兼容旧脚本）。
    """
    task_id = str(task.get("id") or "").strip()
    code = _read_script_file(task_id).strip() if task_id else ""
    if not code:
        code = str(script.get("code") or "").strip()
    if not code:
        raise ValueError("脚本代码为空")
    _validate_python_code(code)

    start, end = _script_range(task, script)
    settings = get_settings()
    runner = BASE_DIR / "app" / "core" / "task_script_runner.py"
    payload = {
        "code": code,
        "context": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "question": str(task.get("question") or ""),
            "max_rows": settings.sql_max_rows,
        },
    }
    timeout = max(10, int(settings.sql_timeout_sec or 30) + 10)
    child_env = _script_child_env(settings)
    with tempfile.TemporaryDirectory(prefix="task-script-") as workdir:
        # 工作目录指向临时目录：即便脚本尝试写相对路径文件，也落不到 /app/config 卷
        try:
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-I", str(runner)],
                input=json.dumps(payload, ensure_ascii=False),
                text=True,
                encoding="utf-8",
                capture_output=True,
                cwd=workdir,
                env=child_env,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f"脚本执行超时（>{timeout}s）") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:500]
        raise ValueError(f"脚本进程异常退出：{detail}")
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    if not lines:
        raise ValueError("脚本没有返回结果")
    try:
        data = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise ValueError("脚本返回结果不是合法 JSON") from exc
    if not data.get("ok"):
        raise ValueError(str(data.get("error") or "脚本执行失败")[:500])
    result = data.get("result")
    if not isinstance(result, dict):
        raise ValueError("脚本结果格式不合法")
    report = str(result.get("report") or "").strip()
    columns = [str(item) for item in (result.get("columns") or []) if str(item).strip()]
    rows = [item for item in (result.get("rows") or []) if isinstance(item, dict)]
    if not report and not rows and not columns:
        raise ValueError("脚本没有返回 rows / columns")
    return (
        report[:20000],
        columns[:60],
        rows[: settings.sql_max_rows],
        bool(result.get("truncated")),
        date.fromisoformat(str(result.get("date_start") or start.isoformat())[:10]),
        date.fromisoformat(str(result.get("date_end") or end.isoformat())[:10]),
    )


def build_task_script(task_id: str, user_id: str = "") -> dict[str, Any]:
    """让模型把任务固化成 Python 脚本草稿，不自动切换执行通道。"""
    task = get_task(task_id)
    if task is None:
        raise ValueError("定时任务不存在")

    owner = (user_id or task_owner(task) or "").strip()
    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 余额不足/存储异常统一转成中文业务错误
            raise ValueError(str(exc) or "积分不足，请联系超级管理员分配积分") from exc

    last_sql = str(task.get("last_sql") or "").strip()
    if last_sql and task.get("last_status") == "success":
        source = {
            "sql": last_sql,
            "columns": task.get("last_columns") or [],
            "date_start": task.get("last_date_start") or "",
            "date_end": task.get("last_date_end") or "",
            "exec_error": False,
        }
    else:
        from app.core.graph import run_agent

        source = run_agent(
            str(task.get("question") or DEFAULT_QUESTION), user_id=owner
        )

    # 生成 → 实跑校验；校验失败把错误回传给模型纠错重试一次，尽量保证生成即通过
    script: dict[str, Any] | None = None
    report = ""
    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    truncated = False
    start = end = _now().date()
    previous_code = ""
    previous_error = ""
    last_exc: Exception | None = None
    for attempt in range(1, 3):
        try:
            script = _generate_python_script(
                task,
                source,
                user_id=owner,
                previous_code=previous_code,
                previous_error=previous_error,
            )
            _write_script_file(task_id, str(script["code"]))
            report, columns, rows, truncated, start, end = _execute_script(task, script)
            last_exc = None
            break
        except Exception as exc:  # noqa: BLE001 - 失败原因回传模型修正后重试
            last_exc = exc
            previous_code = str((script or {}).get("code") or previous_code)
            previous_error = str(exc)[:600]
            logger.warning(
                "task %s script generation attempt %s failed: %s", task_id, attempt, exc
            )
    if last_exc is not None or script is None:
        raise ValueError(f"脚本生成校验失败：{str(last_exc)[:300]}") from last_exc

    # 实跑校验通过后：AI 只做一次样例分析（失败时回退脚本自带 report 或数据摘要）
    sample_report = (
        _analyze_script_output(
            task, script, rows, columns, start, end, truncated, user_id=owner
        )
        or report
        or _fallback_script_report(task, columns, rows, start, end)
    )
    script.update(
        {
            "columns": columns or script.get("columns") or [],
            "validated_at": _now().isoformat(timespec="seconds"),
            "sample_rows": len(rows),
            "sample_report": sample_report[:1600],
            "date_start": start.isoformat(),
            "date_end": end.isoformat(),
        }
    )
    _write_script_file(task_id, str(script["code"]))
    updated = _update_task(
        task_id,
        script=script,
        script_status="ready",
        script_error="",
        execution_mode=task.get("execution_mode") or "smart",
        last_sql=str(source.get("sql") or "")[:20000],
        last_columns=[str(item) for item in (source.get("columns") or [])][:60],
        last_date_start=str(source.get("date_start") or "")[:10],
        last_date_end=str(source.get("date_end") or "")[:10],
    )
    if updated is None:
        raise ValueError("脚本保存失败")
    logger.info("任务 Python 脚本已生成：%s rows=%s", task_id, len(rows))
    return updated


def set_task_mode(task_id: str, mode: str) -> dict[str, Any]:
    """切换执行通道；脚本模式必须先有已校验的脚本。"""
    if mode not in EXECUTION_MODES:
        raise ValueError("执行通道不合法")
    task = get_task(task_id)
    if task is None:
        raise ValueError("定时任务不存在")
    if mode == "script" and not _normalize_script(
        task.get("script"), task_id=task_id
    ):
        raise ValueError("该任务还没有脚本，请先在对话里脚本化")
    if mode == "sync" and not _normalize_sync(task.get("sync")):
        raise ValueError("该任务缺少数据同步配置（数据源/目标表）")
    script = _normalize_script(task.get("script"), task_id=task_id)
    if mode == "script" and script is not None:
        if task.get("script_status") != "ready":
            raise ValueError("脚本尚未通过校验，请重新生成")
        _validate_python_code(str(script.get("code") or ""))
        # 切换后以落盘脚本文件为准执行，确保文件与校验通过的代码一致
        _write_script_file(task_id, str(script.get("code") or ""))
    updated = _update_task(task_id, execution_mode=mode)
    if updated is None:
        raise ValueError("任务不存在")
    return updated


def _execute_locked(
    task_id: str,
    trigger: str = "manual",
    sync_range: tuple[str, str] | None = None,
) -> dict[str, Any] | None:
    from app.core.graph import run_agent  # 延迟导入，避免循环依赖

    task = get_task(task_id)
    if task is None:
        return None
    _update_task(task_id, last_status="running", last_error="")
    started = time.perf_counter()
    request_id = uuid.uuid4().hex[:12]
    last_error = ""
    script_fallback = False

    script = _normalize_script(task.get("script"), task_id=task_id)
    mode = str(task.get("execution_mode") or "smart")
    sync_config = _normalize_sync(task.get("sync"))
    # 配了同步源、问句又是「同步数据」时，即使模式停在 smart 也真的去拉数，
    # 否则任务只会把「同步巨量数据」当成一句问答，库里永远没有新数据
    run_sync_now = bool(sync_config) and (
        mode == "sync" or (mode == "smart" and looks_like_sync_question(task.get("question", "")))
    )
    if mode == "demo":
        # 模拟数据生成：重建演示数据集并失效查询缓存，失败走任务级重试
        from app.core import demo_data

        try:
            result = demo_data.generate_demo_data()
            demo_data.reset_query_caches()
            report = (
                f"# 模拟数据已生成\n\n"
                f"- 计划 {result['plans']} 个 / 创意 {result['creatives']} 条 / "
                f"日统计 {result['stats']} 行\n"
                f"- 覆盖 {result['date_start']} ~ {result['date_end']}\n"
                f"- 已埋异常：{result['anomalies']}\n"
                f"- 仅重建 ad_* 核心表，导入的 imp_* 表不受影响"
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            updated = _update_task(
                task_id,
                last_status="success",
                last_report=report[:8000],
                last_error="",
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_execution="demo",
            )
            _record_run(
                task, trigger, "success", latency_ms, 1, report, "",
                execution="demo", request_id=request_id,
            )
            _notify(updated or task, "success", report, "")
            return updated
        except Exception as exc:  # noqa: BLE001 - 生成失败走任务级重试链路
            last_error = f"模拟数据生成失败：{str(exc)[:260]}"
            logger.warning("task %s demo-gen failed: %s", task_id, exc)
            latency_ms = int((time.perf_counter() - started) * 1000)
            updated = _update_task(
                task_id,
                last_status="failed",
                last_report="",
                last_error=last_error,
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_execution="demo",
            )
            _record_run(
                task, trigger, "failed", latency_ms, 1, "", last_error,
                execution="demo", request_id=request_id,
            )
            _notify(updated or task, "failed", "", last_error)
            return updated
    if run_sync_now:
        # 数据同步：拉一个水位窗口并幂等写回，失败照常走任务级重试与告警
        from app.core import data_sources

        sync_cfg = sync_config
        previous_watermark = str(task.get("sync_last_date") or "")[:10]
        try:
            result, watermark = data_sources.run_sync(
                sync_cfg["source"],
                sync_cfg.get("table_name") or "",
                display_name=sync_cfg.get("display_name", ""),
                lookback_days=int(sync_cfg.get("lookback_days", 7)),
                last_synced=previous_watermark or None,
                date_start=sync_range[0] if sync_range else None,
                date_end=sync_range[1] if sync_range else None,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            # 空窗口不推进水位，避免一次异常空响应跳过中间日期；手动补数也不改变原水位
            next_watermark = previous_watermark
            if not result.empty_window and not result.manual:
                next_watermark = watermark or previous_watermark
            updated = _update_task(
                task_id,
                last_status="success",
                last_report=result.as_markdown()[:8000],
                last_error="",
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_execution="sync",
                sync_last_date=next_watermark,
            )
            _record_run(
                task,
                trigger,
                "success",
                latency_ms,
                1,
                result.as_markdown(),
                "",
                execution="sync",
                request_id=request_id,
            )
            _notify(updated or task, "success", result.as_markdown(), "")
            return updated
        except Exception as exc:  # noqa: BLE001 - 同步失败走任务级重试链路
            last_error = f"数据同步失败：{str(exc)[:260]}"
            logger.warning("task %s sync failed: %s", task_id, exc)
            # 同步失败不回退 agent（数据问题不是问答问题），直接进重试循环的失败收尾
            latency_ms = int((time.perf_counter() - started) * 1000)
            updated = _update_task(
                task_id,
                last_status="failed",
                last_report="",
                last_error=last_error,
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_execution="sync",
            )
            _record_run(
                task, trigger, "failed", latency_ms, 1, "", last_error,
                execution="sync", request_id=request_id,
            )
            _notify(updated or task, "failed", "", last_error)
            return updated

    if task.get("execution_mode") == "script" and script is not None:
        try:
            # 脚本文件只负责取数输出 rows/columns；AI 只做分析判断生成报告
            script_report, columns, rows, truncated, start, end = _execute_script(task, script)
            report = (
                _analyze_script_output(
                    task,
                    script,
                    rows,
                    columns,
                    start,
                    end,
                    truncated,
                    user_id=task_owner(task),
                )
                or script_report
                or _fallback_script_report(task, columns, rows, start, end)
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            updated = _update_task(
                task_id,
                last_status="success",
                last_report=report[:8000],
                last_error="",
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_execution="script",
                last_columns=columns[:60],
                last_date_start=start.isoformat(),
                last_date_end=end.isoformat(),
                script_status="ready",
                script_error="",
            )
            _record_run(
                task,
                trigger,
                "success",
                latency_ms,
                1,
                report,
                "",
                execution="script",
                request_id=request_id,
            )
            _notify(updated or task, "success", report, "")
            return updated
        except Exception as exc:  # noqa: BLE001 - 脚本失败要回退并留下原因
            script_fallback = True
            last_error = f"脚本执行失败：{str(exc)[:260]}"
            _update_task(task_id, script_status="failed", script_error=str(exc)[:300])
            logger.warning("task %s script failed, fallback to agent: %s", task_id, exc)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result = run_agent(
                str(task.get("question") or DEFAULT_QUESTION),
                request_id=request_id,
                # 任务归属谁，落库的会话与记忆就记到谁名下
                user_id=task_owner(task),
            )
            report = str(result.get("report") or "")
            if result.get("exec_error"):
                last_error = str(result.get("validate_msg") or "查询执行失败")
                raise RuntimeError(last_error)
            latency_ms = int((time.perf_counter() - started) * 1000)
            execution = "script_fallback" if script_fallback else "agent"
            updated = _update_task(
                task_id,
                last_status="success",
                last_report=report[:8000],
                last_error="",
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_sql=str(result.get("sql") or "")[:20000],
                last_columns=[str(item) for item in (result.get("columns") or [])][:60],
                last_date_start=str(result.get("date_start") or "")[:10],
                last_date_end=str(result.get("date_end") or "")[:10],
                last_execution=execution,
            )
            _record_run(
                task,
                trigger,
                "success",
                latency_ms,
                attempt,
                report,
                "",
                execution,
                request_id,
            )
            _notify(updated or task, "success", report, "")
            return updated
        except Exception as exc:  # noqa: BLE001 - 执行失败需要落历史并通知
            last_error = str(exc)[:300]
            from app.core.credits import InsufficientCreditsError

            if isinstance(exc, InsufficientCreditsError):
                # 积分不足重试也不会成功，直接收口为失败
                attempt = MAX_ATTEMPTS
            if attempt < MAX_ATTEMPTS:
                time.sleep(min(2**attempt, 8))
                continue
            latency_ms = int((time.perf_counter() - started) * 1000)
            updated = _update_task(
                task_id,
                last_status="failed",
                last_error=last_error,
                last_request_id=request_id,
                last_latency_ms=latency_ms,
                last_run_at=_now().isoformat(timespec="seconds"),
                last_execution="script_fallback" if script_fallback else "agent",
            )
            _record_run(
                task,
                trigger,
                "failed",
                latency_ms,
                attempt,
                "",
                last_error,
                execution="script_fallback" if script_fallback else "agent",
                request_id=request_id,
            )
            _notify(updated or task, "failed", "", last_error)
            return updated
    return None


def _record_run(
    task: dict[str, Any],
    trigger: str,
    status: str,
    latency_ms: int,
    attempts: int,
    report: str,
    error: str,
    execution: str = "agent",
    request_id: str = "",
) -> None:
    record = {
        "id": uuid.uuid4().hex[:12],
        "task_id": task.get("id", ""),
        "task_name": task.get("name", ""),
        "trigger": trigger,
        "execution": execution,
        "request_id": request_id,
        "status": status,
        "attempts": attempts,
        "latency_ms": latency_ms,
        "report_preview": report[:500],
        "error": error[:300],
        "finished_at": _now().isoformat(timespec="seconds"),
    }
    with _LOCK:
        try:
            data = json.loads(RUNS_FILE.read_text(encoding="utf-8"))
            runs = data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            runs = []
        runs.append(record)
        RUNS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = RUNS_FILE.with_suffix(".tmp")
        temp_path.write_text(
            json.dumps(runs[-MAX_RUNS:], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temp_path.replace(RUNS_FILE)


def list_runs(task_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    try:
        data = json.loads(RUNS_FILE.read_text(encoding="utf-8"))
        runs = data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []
    items = [item for item in runs if isinstance(item, dict)]
    if task_id:
        items = [item for item in items if item.get("task_id") == task_id]
    return items[-max(1, min(limit, 100)) :][::-1]


def _notify(task: dict[str, Any], status: str, report: str, error: str) -> None:
    """把执行结果推到 webhook；失败只记日志，不影响任务状态。

    支持三种 webhook：企业微信（qyapi.weixin.qq.com，markdown 格式）、
    飞书（text 格式）、通用 JSON（自建接收端）。
    """
    url = str(task.get("webhook") or get_settings().task_webhook_url or "").strip()
    if not url:
        return
    label = "执行成功" if status == "success" else "执行失败"
    text = (
        f"【投放分析任务】{task.get('name', '未命名任务')} {label}\n"
        f"时间：{_now().isoformat(timespec='seconds')}\n"
    )
    text += report[:800] if status == "success" else f"错误：{error[:300]}"
    # payload 结构统一由 notifier 决定，和通知中心的外发保持同一套平台识别
    payload = build_payload(
        url,
        text,
        event="scheduled_task",
        extra={
            "status": status,
            "task_id": task.get("id", ""),
            "task_name": task.get("name", ""),
            "report": report[:4000],
            "error": error,
        },
    )
    ok, reason = notifier.send(url, payload, timeout=8)
    if not ok:
        logger.warning("task webhook failed: %s", reason)


def execute_task(
    task_id: str,
    trigger: str = "manual",
    sync_range: tuple[str, str] | None = None,
) -> dict[str, Any] | None:
    """同步执行一次任务，供 API 立即执行与调度线程复用。"""
    done = threading.Event()
    with _LOCK:
        if task_id in _RUNNING:
            # 已在执行：返回当前任务快照。注意这里仍持有不可重入的 _LOCK，
            # 不能调用 get_task/list_tasks（它们会再次加锁导致自死锁）。
            return next(
                (dict(item) for item in _read_locked() if item.get("id") == task_id),
                None,
            )
        _RUNNING.add(task_id)
        _RUNNING_DONE[task_id] = done
    try:
        return _execute_locked(task_id, trigger, sync_range=sync_range)
    finally:
        with _LOCK:
            _RUNNING.discard(task_id)
            _RUNNING_DONE.pop(task_id, None)
        done.set()


def _daily_routines() -> list[tuple[str, Callable[[], Any]]]:
    """每日例行检查注册表：新增巡检模块在此登记一行即可接入每日调度。

    每个 callable 自行负责「同日只跑一次」的去重（幂等），循环只负责
    到点触发与异常隔离；单项失败记 warning，不影响其它项。
    """
    return [
        # 数据质量告警：每天首轮检查一次，结果写入管理员站内通知并外发 webhook
        ("数据质量告警", data_alerts.maybe_run_daily),
        # 业务指标巡检：每天首轮按规则扫描 ad_stat，超标写通知并外发 webhook
        ("业务指标巡检", metric_alerts.maybe_run_daily),
        # 目标达成风险：周期尾声（月最后 3 天 / 周最后 2 天）仍未达成写通知，同一周期只提醒一次
        ("目标达成风险", targets.maybe_run_daily),
        # 投放简报订阅：到点且当天未发送时生成日报/周报 → 管理员站内通知 + webhook 外发
        ("投放简报", report_digest.maybe_run),
        # 建议回访（M02）：采纳建议设了 3/7 天回访的，到期自动重算指标并回填前后变化
        ("建议回访", suggestion_track.maybe_run_daily),
    ]


async def _loop() -> None:
    while True:
        try:
            for task in load_tasks():
                if not task.get("enabled"):
                    continue
                next_run = task.get("next_run_at") or compute_next_run(task)
                try:
                    due = datetime.fromisoformat(next_run) <= _now()
                except ValueError:
                    due = True
                if due and task["id"] not in _RUNNING:
                    child = asyncio.create_task(
                        asyncio.to_thread(execute_task, task["id"], "schedule")
                    )
                    _BACKGROUND.add(child)
                    child.add_done_callback(_BACKGROUND.discard)
        except Exception:  # pragma: no cover - 调度循环不应中断
            pass
        # 每日例行检查统一走注册表：单项失败互不影响，新增巡检模块在 _daily_routines 登记即可
        for label, routine in _daily_routines():
            try:
                await asyncio.to_thread(routine)
            except Exception:  # pragma: no cover - 单项巡检失败不影响其它项
                logger.warning("每日例行检查「%s」执行失败", label, exc_info=True)
        await asyncio.sleep(20)


def _roll_forward() -> None:
    """启动时把已过期任务推到下一个周期，避免服务重启后立即补跑历史任务。"""
    # 读-改-写全程持锁，与 list_tasks/upsert_task 同口径，防止并发保存丢更新
    with _LOCK:
        tasks = _read_locked()
        changed = False
        for task in tasks:
            if not task.get("enabled"):
                continue
            raw = task.get("next_run_at")
            try:
                stale = not raw or datetime.fromisoformat(raw) < _now()
            except ValueError:
                stale = True
            if stale:
                task["next_run_at"] = compute_next_run(task)
                changed = True
        if changed:
            _save_tasks_locked(tasks)


def _acquire_db_lock() -> bool:
    """MySQL GET_LOCK 分布式锁：多主机部署时只有一个实例能启动调度。

    锁绑定在专用连接的会话上，连接断开（进程退出/崩溃）即自动释放；
    数据库不可用时返回 False，由调用方降级为单机文件锁。
    """
    global _DB_LOCK_CONN
    try:
        conn = db.get_rw_engine().connect()
        got = conn.execute(
            text("SELECT GET_LOCK(:name, 0)"), {"name": _SCHED_LOCK_NAME}
        ).scalar()
    except Exception as exc:
        logger.info("调度分布式锁不可用，降级单机文件锁：%s", exc)
        return False
    if got != 1:
        conn.close()
        return False
    _DB_LOCK_CONN = conn
    logger.info("调度分布式锁已获取（MySQL GET_LOCK %s）", _SCHED_LOCK_NAME)
    return True


def _acquire_instance_lock() -> bool:
    """多副本部署时只允许一个实例跑调度，避免重复推送。"""
    global _INSTANCE_LOCK
    if _INSTANCE_LOCK is not None or _DB_LOCK_CONN is not None:
        return True
    if _acquire_db_lock():
        return True
    lock_path = BASE_DIR / "config" / "scheduler.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = open(lock_path, "a+b")  # noqa: SIM115 - 句柄需跨调用持有
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        logger.warning("scheduler lock is held by another instance, skip start")
        return False
    _INSTANCE_LOCK = handle
    return True


def _release_instance_lock() -> None:
    global _INSTANCE_LOCK, _DB_LOCK_CONN
    handle = _INSTANCE_LOCK
    _INSTANCE_LOCK = None
    conn = _DB_LOCK_CONN
    _DB_LOCK_CONN = None
    if conn is not None:
        try:
            conn.execute(
                text("SELECT RELEASE_LOCK(:name)"), {"name": _SCHED_LOCK_NAME}
            )
        except Exception:
            pass  # 连接已断开时，锁已被服务端随会话释放
        try:
            # 不归还连接池：close 才真正断开会话，避免锁被池化连接继续持有
            conn.detach()
            conn.close()
        except Exception:
            pass
    if handle is None:
        return
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()


def start() -> bool:
    """启动调度循环；返回是否真正取得实例锁并开始调度（false 表示其他实例在跑）。"""
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return True
    if not _acquire_instance_lock():
        return False
    _roll_forward()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover - 非事件循环环境
        return False
    _LOOP_TASK = loop.create_task(_loop())
    return True


async def stop() -> None:
    global _LOOP_TASK
    if _LOOP_TASK is None:
        _release_instance_lock()
        return
    _LOOP_TASK.cancel()
    try:
        await _LOOP_TASK
    except asyncio.CancelledError:
        pass
    _LOOP_TASK = None
    # 等调度派出的在途执行收尾，再释放实例锁，避免新实例重复执行同一任务。
    # 取消 asyncio 包装任务不会停止底层线程，必须等线程自己的完成事件
    pending = [task for task in _BACKGROUND if not task.done()]
    if pending:
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=10)
        except Exception:  # noqa: BLE001 - 超时也继续等线程事件
            for task in pending:
                task.cancel()
    with _LOCK:
        events = list(_RUNNING_DONE.values())
    deadline = time.monotonic() + 30
    for event in events:
        remaining = max(0.0, deadline - time.monotonic())
        event.wait(remaining)
    _release_instance_lock()
