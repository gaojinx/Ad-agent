"""自定义流程（Playbook）域路由。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api_common import (
    require_credits as _require_credits,
)
from app.api_common import (
    settings as _settings,
)
from app.core import auth as auth_store
from app.core import (
    playbooks,
)
from app.core.api_auth import (
    current_user,
    memory_user,
    require_api_token,
)
from app.core.credits import CreditStorageError, InsufficientCreditsError
from app.core.graph import (
    public_response,
)

router = APIRouter()


class PlaybookCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    steps: list[str] = Field(..., min_length=1, max_length=10)
    keywords: list[str] | None = Field(default=None, max_length=12)


class PlaybookUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    steps: list[str] | None = Field(default=None, min_length=1, max_length=10)
    keywords: list[str] | None = Field(default=None, max_length=12)
    enabled: bool | None = None


@router.get("/playbooks", dependencies=[Depends(require_api_token)])
def read_playbooks(
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """流程列表；管理员传 scope=all 可查看全部账号的流程。"""
    include_all = scope == "all" and (
        not _settings().auth_enabled or auth_store.is_admin_role(user.role)
    )
    return {"items": playbooks.list_playbooks(user.id, include_all=include_all)}


@router.post("/playbooks", dependencies=[Depends(require_api_token)], status_code=201)
def create_playbook_route(
    payload: PlaybookCreateRequest, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """新建/同名覆盖一个自定义流程。"""
    try:
        item = playbooks.create_playbook(
            payload.name,
            payload.steps,
            keywords=payload.keywords or [],
            owner_id=user_id,
            source="api",
        )
    except playbooks.PlaybookError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@router.put("/playbooks/{playbook_id}", dependencies=[Depends(require_api_token)])
def update_playbook_route(
    playbook_id: str,
    payload: PlaybookUpdateRequest,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    try:
        item = playbooks.update_playbook(
            playbook_id,
            name=payload.name,
            steps=payload.steps,
            keywords=payload.keywords,
            enabled=payload.enabled,
            owner_id=user_id,
        )
    except playbooks.PlaybookError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="流程不存在")
    return {"item": item}


@router.delete("/playbooks/{playbook_id}", dependencies=[Depends(require_api_token)])
def delete_playbook_route(
    playbook_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    if not playbooks.delete_playbook(playbook_id, owner_id=user_id):
        raise HTTPException(status_code=404, detail="流程不存在")
    return {"ok": True, "id": playbook_id}


@router.post("/playbooks/{playbook_id}/run", dependencies=[Depends(require_api_token)])
def run_playbook_route(
    playbook_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """手动执行一个流程：逐步跑完并返回合成报告（同步接口，耗时随步骤数增长）。"""
    _require_credits(user_id)
    item = playbooks.get_playbook(playbook_id, owner_id=user_id)
    if item is None:
        raise HTTPException(status_code=404, detail="流程不存在")
    if not item.get("enabled", True):
        raise HTTPException(status_code=400, detail="流程已停用")
    try:
        result = playbooks.run_playbook(item, user_id=user_id)
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return public_response(result)
