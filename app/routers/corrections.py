"""纠错规则域路由：列表 / 新增 / 修改 / 删除。

用户级规则仅本人可见可管；全局规则所有用户都可见（参与提示词约束），
但只有管理员可创建、修改、删除。未启用登录时 current_user 返回本机管理员。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core import corrections as correction_store
from app.core.api_auth import current_user, require_api_token
from app.core.auth import User, is_admin_role

router = APIRouter()

_TargetNode = Literal[
    "all",
    "understand",
    "gen_sql",
    "gen_report",
    "general_answer",
    "config_answer",
]


class CorrectionCreateRequest(BaseModel):
    trigger: str = Field(default="", max_length=300)
    wrong_behavior: str = Field(default="", max_length=500)
    correct_behavior: str = Field(..., min_length=2, max_length=500)
    examples: str = Field(default="", max_length=800)
    target_node: _TargetNode = "all"
    priority: int = Field(default=50, ge=0, le=100)
    enabled: bool = True
    scope: Literal["user", "global"] = "user"


class CorrectionUpdateRequest(BaseModel):
    trigger: str | None = Field(default=None, max_length=300)
    wrong_behavior: str | None = Field(default=None, max_length=500)
    correct_behavior: str | None = Field(default=None, min_length=2, max_length=500)
    examples: str | None = Field(default=None, max_length=800)
    target_node: _TargetNode | None = None
    priority: int | None = Field(default=None, ge=0, le=100)
    enabled: bool | None = None


def _public_rule(item: dict[str, Any], *, editable: bool) -> dict[str, Any]:
    data = {
        key: value
        for key, value in item.items()
        if key not in {"normalized_hash", "deleted_at"}
    }
    data["target_node"] = correction_store.normalize_target_node(str(data.get("target_node") or ""))
    data["target_node_label"] = correction_store.NODE_LABELS.get(
        data["target_node"], data["target_node"]
    )
    data["editable"] = editable
    return data


def _can_edit(item: dict[str, Any], user: User, uid: str) -> bool:
    if str(item.get("scope") or "user") == "global":
        return is_admin_role(user.role)
    return str(item.get("user_id") or "") == uid


@router.get("/corrections", dependencies=[Depends(require_api_token)])
def list_corrections(
    include_disabled: bool = True,
    user: User = Depends(current_user),
) -> dict[str, Any]:
    uid = correction_store.normalize_user_id(user.id)
    items = correction_store.list_rules(
        uid,
        include_disabled=include_disabled,
        include_global=True,
    )
    public_items = [_public_rule(item, editable=_can_edit(item, user, uid)) for item in items]
    return {
        "items": public_items,
        "count": len(public_items),
        "user_id": uid,
        "can_manage_global": is_admin_role(user.role),
        "nodes": [
            {"value": node, "label": correction_store.NODE_LABELS[node]}
            for node in correction_store.SUPPORTED_NODES
        ],
    }


@router.post("/corrections", dependencies=[Depends(require_api_token)], status_code=201)
def create_correction(
    payload: CorrectionCreateRequest,
    user: User = Depends(current_user),
) -> dict[str, Any]:
    uid = correction_store.normalize_user_id(user.id)
    scope = payload.scope
    if scope == "global" and not is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="全局纠错规则仅管理员可创建")
    try:
        item = correction_store.create_rule(
            uid,
            trigger=payload.trigger,
            wrong_behavior=payload.wrong_behavior,
            correct_behavior=payload.correct_behavior,
            examples=payload.examples,
            target_node=payload.target_node,
            priority=payload.priority,
            enabled=payload.enabled,
            scope=scope,
            source="manual",
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not item:
        raise HTTPException(
            status_code=422,
            detail="正确做法太短、含敏感信息，或纠错规则功能未启用",
        )
    return _public_rule(item, editable=True)


@router.patch("/corrections/{rule_id}", dependencies=[Depends(require_api_token)])
def update_correction(
    rule_id: str,
    payload: CorrectionUpdateRequest,
    user: User = Depends(current_user),
) -> dict[str, Any]:
    uid = correction_store.normalize_user_id(user.id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        item = correction_store.update_rule(
            uid,
            rule_id,
            changes,
            allow_global=is_admin_role(user.role),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not item:
        raise HTTPException(status_code=404, detail="纠错规则不存在或无可修改内容")
    return _public_rule(item, editable=_can_edit(item, user, uid))


@router.delete("/corrections/{rule_id}", dependencies=[Depends(require_api_token)])
def remove_correction(
    rule_id: str,
    user: User = Depends(current_user),
) -> dict[str, Any]:
    uid = correction_store.normalize_user_id(user.id)
    if not correction_store.delete_rule(
        uid,
        rule_id,
        allow_global=is_admin_role(user.role),
    ):
        raise HTTPException(status_code=404, detail="纠错规则不存在")
    return {"deleted": True, "id": rule_id}
