"""定时任务域路由：任务增删改 / 执行 / 回收站 / 脚本通道 / AI 修复。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api_common import (
    org_scope_ids as _org_scope_ids,
)
from app.api_common import (
    sees_all_tasks as _sees_all_tasks,
)
from app.api_common import (
    settings as _settings,
)
from app.api_common import (
    user_names as _user_names,
)
from app.api_common import (
    user_roles as _user_roles,
)
from app.core import auth as auth_store
from app.core import (
    scheduler,
    task_repair,
)
from app.core.api_auth import (
    current_user,
    require_api_token,
)

router = APIRouter()


class ScheduledTaskPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    question: str = Field(default="生成昨日投放日报", min_length=1, max_length=500)
    frequency: str = Field(default="daily", pattern="^(daily|weekdays|weekly)$")
    # 每周任务的执行星期（0=周一 … 6=周日），与 scheduler.FREQUENCIES 的 weekly 对齐
    weekday: int = Field(default=0, ge=0, le=6)
    time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    enabled: bool = True
    # 数据同步任务（execution_mode=sync）：数据源/目标表/展示名/回看天数
    sync: dict[str, Any] | None = Field(default=None)


class TaskRunRequest(BaseModel):
    """手动运行数据同步任务时可选传入补数区间；不传则按原有水位窗口运行。"""

    date_start: str | None = Field(default=None, max_length=10)
    date_end: str | None = Field(default=None, max_length=10)


TaskRunPayload = TaskRunRequest


def _task_payload(task: dict[str, Any], users: dict[str, str] | None = None) -> dict[str, Any]:
    owner_id = str(task.get("owner_id") or "")
    if users is None:
        users = _user_names()
    roles = _user_roles()
    return {
        "id": task.get("id", ""),
        "code": scheduler.task_code(task),
        "name": task.get("name", ""),
        "question": task.get("question", ""),
        "frequency": task.get("frequency", "daily"),
        "weekday": int(task.get("weekday") or 0),
        "time": task.get("time", "09:00"),
        "enabled": bool(task.get("enabled")),
        "next_run_at": task.get("next_run_at", ""),
        "last_run_at": task.get("last_run_at", ""),
        "last_request_id": task.get("last_request_id", ""),
        "last_status": task.get("last_status", ""),
        "last_error": task.get("last_error", ""),
        "last_report": task.get("last_report", ""),
        "last_latency_ms": int(task.get("last_latency_ms") or 0),
        "last_execution": task.get("last_execution", ""),
        "execution_mode": task.get("execution_mode", "smart"),
        "sync": task.get("sync"),
        "sync_last_date": task.get("sync_last_date", ""),
        "script": task.get("script"),
        "script_status": task.get("script_status", ""),
        "script_error": task.get("script_error", ""),
        "deleted_at": task.get("deleted_at", ""),
        "owner_id": owner_id,
        "owner_name": users.get(owner_id, ""),
        "owner_role": roles.get(owner_id, ""),
    }


def _task_visible(task: dict[str, Any], user: auth_store.User) -> bool:
    """任务归属校验（含回收站）：超管/单机全部；普通管理员仅本组织；普通用户仅本人。"""
    if not _settings().auth_enabled or auth_store.is_super_admin(user.role):
        return True
    owner = scheduler.task_owner(task)
    if auth_store.is_admin_role(user.role):
        org_scope = _org_scope_ids(user)
        return org_scope is None or owner in org_scope
    return owner == user.id


def _task_for_user(task_id: str, user: auth_store.User) -> dict[str, Any]:
    """取任务并校验归属：普通用户只能看自己，管理员仅限本组织，超管全部；越权一律 404。"""
    owner = None if _sees_all_tasks(user) else user.id
    task = scheduler.get_task(task_id, owner_id=owner)
    if task is None or not _task_visible(task, user):
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


class TaskModePayload(BaseModel):
    mode: Literal["smart", "script", "sync", "demo"]


@router.get("/tasks", dependencies=[Depends(require_api_token)])
def read_tasks(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    users = _user_names()
    items = scheduler.list_tasks(owner)
    org_scope = _org_scope_ids(user)
    if org_scope is not None:
        items = [item for item in items if str(item.get("owner_id") or "") in org_scope]
    return {"items": [_task_payload(item, users) for item in items]}


@router.post("/tasks", dependencies=[Depends(require_api_token)])
def create_task(
    payload: ScheduledTaskPayload, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    body = payload.model_dump()
    body["owner_id"] = user.id
    try:
        task = scheduler.upsert_task(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 同名同频任务已存在时不再新建，直接回已有任务并标记，前端可提示「已存在」
    duplicate = bool(task.pop("_duplicate", False))
    return {**_task_payload(task), "duplicate": duplicate}


@router.put("/tasks/{task_id}", dependencies=[Depends(require_api_token)])
def update_task(
    task_id: str,
    payload: ScheduledTaskPayload,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    _task_for_user(task_id, user)
    try:
        # exclude_unset：只覆盖前端显式传入的字段，避免省略 sync / weekday 时被默认值清空
        updated = scheduler.upsert_task(payload.model_dump(exclude_unset=True), task_id=task_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _task_payload(updated)


@router.post("/tasks/{task_id}/script", dependencies=[Depends(require_api_token)])
def create_task_script(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """把任务最近一次成功 SQL 固化成脚本草稿；不会自动切换执行通道。

    script 通道会在服务端执行 Python 代码，仅超级管理员可用（降低多用户场景的滥用面）；
    未启用账号体系的单机模式视为本机管理员，与 ai-fix 的豁免口径保持一致。
    """
    if _settings().auth_enabled and not auth_store.is_super_admin(user.role):
        raise HTTPException(status_code=403, detail="任务脚本通道仅超级管理员可用")
    _task_for_user(task_id, user)
    try:
        return _task_payload(scheduler.build_task_script(task_id, user_id=user.id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/tasks/{task_id}/mode", dependencies=[Depends(require_api_token)])
def update_task_mode(
    task_id: str,
    payload: TaskModePayload,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """人工确认后切换智能 / 脚本通道（脚本通道仅超级管理员可用；单机模式豁免）。

    demo 模式会重建 ad_* 演示数据（清空现有数据），与数据管理同属管理员操作，仅超管可用。
    """
    if _settings().auth_enabled:
        if payload.mode == "script" and not auth_store.is_super_admin(user.role):
            raise HTTPException(status_code=403, detail="任务脚本通道仅超级管理员可用")
        if payload.mode == "demo" and not auth_store.is_super_admin(user.role):
            raise HTTPException(status_code=403, detail="演示数据重建仅超级管理员可用")
    _task_for_user(task_id, user)
    try:
        return _task_payload(scheduler.set_task_mode(task_id, payload.mode))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tasks/trash", dependencies=[Depends(require_api_token)])
def read_task_trash(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    owner = None if _sees_all_tasks(user) else user.id
    items = scheduler.list_trashed_tasks(owner)
    org_scope = _org_scope_ids(user)
    if org_scope is not None:
        items = [item for item in items if str(item.get("owner_id") or "") in org_scope]
    return {"items": [_task_payload(item) for item in items]}


@router.post("/tasks/trash/{task_id}/restore", dependencies=[Depends(require_api_token)])
def restore_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """从回收站恢复任务：先校验归属再恢复，避免越权状态变更。"""
    candidate = scheduler.get_trashed_task(task_id)
    if candidate is None or not _task_visible(candidate, user):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    task = scheduler.restore_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return _task_payload(task)


@router.delete("/tasks/trash", dependencies=[Depends(require_api_token)])
def empty_task_trash(user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """清空任务回收站：超管/单机清全部，普通管理员只清本组织，普通用户只清自己。"""
    auth_on = _settings().auth_enabled
    if not auth_on or auth_store.is_super_admin(user.role):
        removed = scheduler.empty_trash()
    elif auth_store.is_admin_role(user.role):
        org_scope = _org_scope_ids(user)
        removed = scheduler.empty_trash() if org_scope is None else scheduler.empty_trash(owner_ids=org_scope)
    else:
        removed = scheduler.empty_trash(owner_ids={user.id})
    return {"ok": True, "removed": removed}


@router.delete("/tasks/trash/{task_id}", dependencies=[Depends(require_api_token)])
def purge_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """彻底删除回收站里的任务；get_task 不包含回收站任务，这里必须按回收站记录校验。"""
    candidate = scheduler.get_trashed_task(task_id)
    if candidate is None or not _task_visible(candidate, user):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    if not scheduler.purge_task(task_id):
        raise HTTPException(status_code=404, detail="回收站中没有该任务")
    return {"ok": True}


@router.delete("/tasks/{task_id}", dependencies=[Depends(require_api_token)])
def remove_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """删除任务：移入回收站保留 30 天，期间可恢复。"""
    _task_for_user(task_id, user)
    if not scheduler.delete_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@router.post("/tasks/{task_id}/run", dependencies=[Depends(require_api_token)])
def run_task_now(
    task_id: str,
    payload: TaskRunRequest | None = None,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    _task_for_user(task_id, user)
    sync_range: tuple[str, str] | None = None
    if payload and (payload.date_start or payload.date_end):
        if not (payload.date_start and payload.date_end):
            raise HTTPException(status_code=400, detail="补数需要同时填写开始日期和结束日期")
        try:
            start = date.fromisoformat(payload.date_start[:10])
            end = date.fromisoformat(payload.date_end[:10])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="补数日期格式应为 YYYY-MM-DD") from exc
        if start > end:
            raise HTTPException(status_code=400, detail="补数开始日期不能晚于结束日期")
        if end > date.today():
            raise HTTPException(status_code=400, detail="补数结束日期不能晚于今天")
        if (end - start).days > 90:
            raise HTTPException(status_code=400, detail="单次补数范围不能超过 90 天，请分段补数")
        current = scheduler.get_task(task_id)
        if current is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if not current.get("sync"):
            raise HTTPException(status_code=400, detail="该任务未配置数据源同步，不能按日期补数")
        sync_range = (start.isoformat(), end.isoformat())
    task = scheduler.execute_task(task_id, sync_range=sync_range)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_payload(task)


@router.post("/tasks/{task_id}/ai-fix", dependencies=[Depends(require_api_token)])
def ai_fix_task(
    task_id: str, user: auth_store.User = Depends(current_user)
) -> dict[str, Any]:
    """AI 读取任务报错并尝试安全修复；脚本修复仅超级管理员/单机模式可用。"""
    _task_for_user(task_id, user)
    allow_script_fix = not _settings().auth_enabled or auth_store.is_super_admin(user.role)
    try:
        result = task_repair.repair_task(
            task_id, user_id=user.id, allow_script_fix=allow_script_fix
        )
    except task_repair.TaskRepairError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    task = result.get("task")
    if not isinstance(task, dict):
        task = scheduler.get_task(task_id) or {}
    return {**{key: value for key, value in result.items() if key != "task"}, "task": _task_payload(task)}


@router.get("/tasks/{task_id}/runs", dependencies=[Depends(require_api_token)])
def task_runs(
    task_id: str,
    limit: int = Query(20, ge=1, le=100),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """任务执行历史（最近 N 次，含重试次数与错误）。"""
    _task_for_user(task_id, user)
    return {"items": scheduler.list_runs(task_id, limit)}
