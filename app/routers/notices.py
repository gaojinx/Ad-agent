"""通知中心域路由：列表 / 创建 / 已读 / 动作（稍后提醒、忽略）/ 清理。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core import notices as notice_store
from app.core.api_auth import (
    memory_user,
    require_api_token,
)

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


class NoticeCreate(BaseModel):
    """通知落库请求；id/ts 可由前端补传，用于迁移历史本地通知。"""

    id: str | None = Field(default=None, max_length=64)
    type: Literal["anomaly", "error", "skill", "digest"] = "error"
    title: str = Field(..., min_length=1, max_length=200)
    detail: str = Field(default="", max_length=500)
    ts: int | None = Field(default=None, ge=0)
    # 跳转与动作（M06）：点击通知直达对象（任务报告/简报正文）
    entity_type: str = Field(default="", max_length=32)
    entity_id: str = Field(default="", max_length=128)
    route: str = Field(default="", max_length=255)
    actions: list[dict[str, str]] | None = Field(default=None, max_length=5)


class NoticeActionRequest(BaseModel):
    """通知动作（M06）：snooze=稍后提醒 / dismiss=忽略 / handle=立即处理。"""

    action: Literal["snooze", "dismiss", "handle"]
    minutes: int = Field(default=60, ge=5, le=7 * 24 * 60)


@router.get("/notices", dependencies=[Depends(require_api_token)])
def list_notices(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """通知中心列表（按账号落库，换浏览器 / 清缓存不丢）。"""
    try:
        return {"items": notice_store.list_notices(user_id, limit)}
    except Exception as exc:
        logger.exception("notices list failed")
        raise HTTPException(status_code=503, detail="通知读取失败，请稍后重试") from exc


@router.post("/notices", dependencies=[Depends(require_api_token)], status_code=201)
def create_notice(payload: NoticeCreate, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """写入一条通知（失败提醒、异常提醒、技能学习提醒）。"""
    try:
        item = notice_store.add_notice(
            user_id,
            payload.type,
            payload.title,
            payload.detail,
            payload.id,
            payload.ts,
            entity_type=payload.entity_type,
            entity_id=payload.entity_id,
            route=payload.route,
            actions=payload.actions,
        )
    except Exception as exc:
        logger.exception("notice create failed")
        raise HTTPException(status_code=503, detail="通知写入失败，请稍后重试") from exc
    return {"item": item}


@router.post("/notices/read", dependencies=[Depends(require_api_token)])
def mark_notices_read(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """全部标记已读。"""
    return {"updated": notice_store.mark_read(user_id)}


@router.patch("/notices/{notice_id}", dependencies=[Depends(require_api_token)])
def mark_notice_read(notice_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """单条标记已读。"""
    return {"updated": notice_store.mark_read(user_id, notice_id), "id": notice_id}


@router.post("/notices/{notice_id}/action", dependencies=[Depends(require_api_token)])
def notice_action(
    notice_id: str,
    payload: NoticeActionRequest,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """通知动作（M06）：立即处理（标记已读）/ 稍后提醒（延后未读）/ 忽略（不再提醒）。"""
    if payload.action == "snooze":
        return notice_store.snooze_notice(user_id, notice_id, payload.minutes)
    if payload.action == "dismiss":
        ok = notice_store.dismiss_notice(user_id, notice_id)
        return {"ok": ok}
    # handle：点击「立即处理」视为已读，前端按 route 跳转
    return {"ok": True, "updated": notice_store.mark_read(user_id, notice_id)}


@router.delete("/notices/{notice_id}", dependencies=[Depends(require_api_token)])
def delete_notice(notice_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    return {"ok": notice_store.remove_notice(user_id, notice_id)}


@router.delete("/notices", dependencies=[Depends(require_api_token)])
def clear_notices(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """清空通知。"""
    return {"removed": notice_store.clear_notices(user_id)}
