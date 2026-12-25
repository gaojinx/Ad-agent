"""长期记忆域路由：记忆列表 / 新增 / 删除 / 清空。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core import memory as memory_store
from app.core.api_auth import (
    memory_user,
    require_api_token,
)

router = APIRouter()


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., min_length=4, max_length=500)
    kind: Literal["preference", "profile", "instruction", "fact"] | None = None
    importance: float | None = Field(default=None, ge=0, le=1)
    ttl_days: int | None = Field(default=None, ge=1, le=3650)


def _public_memory(item: dict[str, Any]) -> dict[str, Any]:
    """不把向量和归一化哈希暴露给前端。"""
    return {
        key: value
        for key, value in item.items()
        if key not in {"embedding", "normalized_hash"}
    }


@router.get("/memory", dependencies=[Depends(require_api_token)])
def list_memory(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    items = [_public_memory(item) for item in memory_store.list_memories(user_id)]
    return {"items": items, "count": len(items), "user_id": user_id}


@router.post("/memory", dependencies=[Depends(require_api_token)], status_code=201)
def create_memory(
    payload: MemoryCreateRequest,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    item = memory_store.remember(
        user_id,
        payload.content,
        kind=payload.kind,
        importance=payload.importance,
        ttl_days=payload.ttl_days,
    )
    if not item:
        raise HTTPException(
            status_code=422,
            detail="内容太短、含敏感信息，或重要度未达到记忆阈值",
        )
    return _public_memory(item)


@router.delete("/memory/{memory_id}", dependencies=[Depends(require_api_token)])
def remove_memory(memory_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    if not memory_store.delete_memory(user_id, memory_id):
        raise HTTPException(status_code=404, detail="记忆不存在")
    return {"deleted": True, "id": memory_id}


@router.delete("/memory", dependencies=[Depends(require_api_token)])
def clear_memory(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    return {"deleted": memory_store.clear_memories(user_id)}
