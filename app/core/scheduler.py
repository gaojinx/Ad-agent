"""定时任务调度：按天/工作日定时生成投放日报。

任务保存在 `config/scheduled_tasks.json`，调度器是进程内 asyncio 后台循环，
不引入额外依赖；单进程部署即可工作。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from app.config import BASE_DIR

TASKS_FILE = BASE_DIR / "config" / "scheduled_tasks.json"
FREQUENCIES = {"daily", "weekdays"}
DEFAULT_QUESTION = "生成昨日投放日报"
# 删除的任务在回收站保留天数，到期自动清理
TRASH_RETENTION_DAYS = 30

_LOCK = threading.Lock()
_LOOP_TASK: asyncio.Task | None = None
_RUNNING: set[str] = set()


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
    with _LOCK:
        _write_locked(tasks)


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
    if task.get("frequency") == "weekdays":
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
    return candidate.isoformat(timespec="seconds")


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
    task = {
        "id": base.get("id") or uuid.uuid4().hex[:12],
        "name": str(payload.get("name") or base.get("name") or "未命名任务").strip()[:64],
        "question": str(payload.get("question") or base.get("question") or DEFAULT_QUESTION).strip()[:500],
        "frequency": frequency,
        "time": time_text,
        "enabled": bool(payload.get("enabled", base.get("enabled", True))),
        "last_run_at": base.get("last_run_at", ""),
        "last_status": base.get("last_status", ""),
        "last_error": base.get("last_error", ""),
        "last_report": base.get("last_report", ""),
        "last_latency_ms": base.get("last_latency_ms", 0),
    }
    task["next_run_at"] = compute_next_run(task)
    return task


def list_tasks() -> list[dict[str, Any]]:
    tasks = load_tasks()
    changed = False
    for task in tasks:
        if task.get("enabled") and not task.get("next_run_at"):
            task["next_run_at"] = compute_next_run(task)
            changed = True
    if changed:
        save_tasks(tasks)
    return tasks


def get_task(task_id: str) -> dict[str, Any] | None:
    return next((item for item in load_tasks() if item.get("id") == task_id), None)


def upsert_task(payload: dict[str, Any], task_id: str | None = None) -> dict[str, Any]:
    tasks = load_tasks()
    index = next((i for i, item in enumerate(tasks) if item.get("id") == task_id), -1)
    existing = tasks[index] if index >= 0 else None
    task = normalize_task(payload, existing)
    if index >= 0:
        tasks[index] = task
    else:
        tasks.append(task)
    save_tasks(tasks)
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


def list_trashed_tasks() -> list[dict[str, Any]]:
    """回收站任务列表；读取时顺带清理超过保留期的记录。"""
    with _LOCK:
        tasks, removed = _drop_expired_trash(_read_all_locked())
        if removed:
            _write_locked(tasks)
        trashed = [item for item in tasks if item.get("deleted_at")]
    return sorted(trashed, key=lambda item: str(item.get("deleted_at")), reverse=True)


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
    return True


def empty_trash() -> int:
    """清空任务回收站，返回清理数量。"""
    with _LOCK:
        tasks = _read_all_locked()
        remaining = [item for item in tasks if not item.get("deleted_at")]
        removed = len(tasks) - len(remaining)
        if removed:
            _write_locked(remaining)
    return removed


def _update_task(task_id: str, **fields: Any) -> dict[str, Any] | None:
    tasks = load_tasks()
    updated: dict[str, Any] | None = None
    for task in tasks:
        if task.get("id") != task_id:
            continue
        task.update(fields)
        task["next_run_at"] = compute_next_run(task)
        updated = task
        break
    if updated is not None:
        save_tasks(tasks)
    return updated


def _execute_locked(task_id: str) -> dict[str, Any] | None:
    from app.core.graph import run_agent  # 延迟导入，避免循环依赖

    task = get_task(task_id)
    if task is None:
        return None
    _update_task(task_id, last_status="running", last_error="")
    started = time.perf_counter()
    try:
        result = run_agent(str(task.get("question") or DEFAULT_QUESTION))
        report = str(result.get("report") or "")
        return _update_task(
            task_id,
            last_status="success",
            last_report=report[:8000],
            last_error="",
            last_latency_ms=int((time.perf_counter() - started) * 1000),
            last_run_at=_now().isoformat(timespec="seconds"),
        )
    except Exception as exc:
        return _update_task(
            task_id,
            last_status="failed",
            last_error=str(exc)[:300],
            last_latency_ms=int((time.perf_counter() - started) * 1000),
            last_run_at=_now().isoformat(timespec="seconds"),
        )


def execute_task(task_id: str) -> dict[str, Any] | None:
    """同步执行一次任务，供 API 立即执行与调度线程复用。"""
    if task_id in _RUNNING:
        return get_task(task_id)
    _RUNNING.add(task_id)
    try:
        return _execute_locked(task_id)
    finally:
        _RUNNING.discard(task_id)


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
                    asyncio.create_task(asyncio.to_thread(execute_task, task["id"]))
        except Exception:  # pragma: no cover - 调度循环不应中断
            pass
        await asyncio.sleep(20)


def _roll_forward() -> None:
    """启动时把已过期任务推到下一个周期，避免服务重启后立即补跑历史任务。"""
    tasks = load_tasks()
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
        save_tasks(tasks)


def start() -> None:
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return
    _roll_forward()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover - 非事件循环环境
        return
    _LOOP_TASK = loop.create_task(_loop())


async def stop() -> None:
    global _LOOP_TASK
    if _LOOP_TASK is None:
        return
    _LOOP_TASK.cancel()
    try:
        await _LOOP_TASK
    except asyncio.CancelledError:
        pass
    _LOOP_TASK = None
