"""会话域路由：会话列表 / 回收站 / 轮次 / 分享链接。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api_common import (
    org_scope_ids as _org_scope_ids,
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
from app.core import context as context_store
from app.core import (
    shares,
)
from app.core.api_auth import (
    current_user,
    memory_user,
    require_api_token,
)

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


class SessionMetaPatch(BaseModel):
    """会话元信息：重命名、置顶；留空字段表示不修改。"""

    title: str | None = Field(default=None, max_length=128)
    pinned: bool | None = None


class TurnDeleteRequest(BaseModel):
    """删除对话轮次：按追踪码或轮次序号定位，至少提供一个。"""

    request_ids: list[str] = Field(default_factory=list, max_length=20)
    seqs: list[int] = Field(default_factory=list, max_length=20)


class ShareRequest(BaseModel):
    expires_days: int = Field(default=7, ge=1, le=30)
    title: str | None = Field(default=None, max_length=120)
    # 选填访问密码：设置后访客需输入正确密码才能查看快照
    password: str = Field(default="", max_length=32)


@router.get("/sessions", dependencies=[Depends(require_api_token)])
def list_sessions(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100000),
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """会话列表（chat_session 表，按最近活跃排序）；管理员可传 scope=all 看全部账号。"""
    owner: str | None = user.id
    org_scope = _org_scope_ids(user) if scope == "all" else None
    if scope == "all":
        if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        owner = None
    try:
        if org_scope is not None:
            items = context_store.list_sessions(limit, owner_id=None, owner_ids=org_scope, offset=offset)
        else:
            items = context_store.list_sessions(limit, owner_id=owner, offset=offset)
    except Exception as exc:
        logger.exception("sessions list failed")
        raise HTTPException(status_code=503, detail="会话列表读取失败，请稍后重试") from exc
    if scope == "all":
        names = _user_names()
        roles = _user_roles()
        for item in items:
            owner_id = str(item.get("owner_id") or "")
            item["owner_name"] = names.get(owner_id, "")
            item["owner_role"] = roles.get(owner_id, "")
    return {"items": items, "has_more": len(items) >= limit}


@router.get("/sessions/trash", dependencies=[Depends(require_api_token)])
def list_session_trash(
    limit: int = Query(default=100, ge=1, le=200),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """回收站会话（保留 30 天，仅元信息；只返回当前账号的会话）。"""
    try:
        return {"items": context_store.list_trash_sessions(limit, owner_id=user_id)}
    except Exception as exc:
        logger.exception("session trash list failed")
        raise HTTPException(status_code=503, detail="回收站读取失败，请稍后重试") from exc


@router.delete("/sessions/trash", dependencies=[Depends(require_api_token)])
def clear_session_trash(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """清空回收站（物理删除当前账号已标记删除的会话）。"""
    try:
        return {"removed": context_store.empty_trash_sessions(owner_id=user_id)}
    except Exception as exc:
        logger.exception("session trash clear failed")
        raise HTTPException(status_code=503, detail="清空回收站失败，请稍后重试") from exc


@router.delete("/sessions/trash/{session_id}", dependencies=[Depends(require_api_token)])
def purge_session_permanently(
    session_id: str, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """彻底删除单个会话（不可恢复，仅限当前账号的会话）。"""
    try:
        return {"ok": context_store.purge_session(session_id, owner_id=user_id)}
    except Exception as exc:
        logger.exception("session delete failed")
        raise HTTPException(status_code=503, detail="删除会话失败，请稍后重试") from exc


@router.patch("/sessions/{session_id}", dependencies=[Depends(require_api_token)])
def patch_session(
    session_id: str,
    payload: SessionMetaPatch,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """更新会话标题 / 置顶状态（服务端持久化，换浏览器不丢）。"""
    try:
        ok = context_store.update_session_meta(
            session_id,
            title=payload.title,
            pinned=payload.pinned,
            owner_id=user_id,
        )
    except Exception as exc:
        logger.exception("session patch failed")
        raise HTTPException(status_code=503, detail="会话更新失败，请稍后重试") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在或没有可更新字段")
    return {"ok": True}


@router.delete("/sessions/{session_id}", dependencies=[Depends(require_api_token)])
def delete_session(session_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """移入回收站（软删除，30 天内可恢复）。"""
    try:
        ok = context_store.soft_delete_session(session_id, owner_id=user_id)
    except Exception as exc:
        logger.exception("session delete failed")
        raise HTTPException(status_code=503, detail="删除会话失败，请稍后重试") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在或已在回收站")
    return {"ok": True}


@router.post("/sessions/{session_id}/restore", dependencies=[Depends(require_api_token)])
def restore_session(session_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """从回收站恢复会话。"""
    try:
        ok = context_store.restore_session(session_id, owner_id=user_id)
    except Exception as exc:
        logger.exception("session restore failed")
        raise HTTPException(status_code=503, detail="恢复会话失败，请稍后重试") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="会话不在回收站")
    return {"ok": True}


@router.get("/sessions/search", dependencies=[Depends(require_api_token)])
def search_sessions(
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """跨会话搜索历史问题/回答（chat_turn LIKE 匹配，只搜当前账号的会话）。"""
    keyword = q.strip()
    if not keyword:
        return {"items": []}
    try:
        return {"items": context_store.search_turns(keyword, limit, owner_id=user_id)}
    except Exception as exc:
        logger.exception("session search failed")
        raise HTTPException(status_code=503, detail="会话搜索失败，请稍后重试") from exc


@router.get("/sessions/{session_id}/turns", dependencies=[Depends(require_api_token)])
def session_turns(
    session_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """单个会话的轮次记录（数据库为准，用于前端恢复历史；管理员可读任意账号）。"""
    owner: str | None = user.id
    if scope == "all":
        if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        org_scope = _org_scope_ids(user)
        if org_scope is not None:
            # 普通管理员仅可查看本组织成员的会话（未归属会话也不放行）
            ctx = context_store._db_load(session_id)
            if ctx is None or str(ctx.owner_id or "") not in org_scope:
                raise HTTPException(status_code=404, detail="会话不存在")
        owner = None
    try:
        turns = context_store.load_turns(session_id, limit, owner_id=owner)
    except Exception as exc:
        logger.exception("session turns load failed")
        raise HTTPException(status_code=503, detail="会话记录读取失败，请稍后重试") from exc
    if turns is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    if scope == "all":
        # 管理员「全部会话」只读查看问题与回答，不向前端返回 SQL/改写语句
        safe_response_fields = {
            "question",
            "report",
            "intent",
            "intent_reason",
            "intent_title",
            "invalid_question",
            "clarify_question",
            "general_answer",
            "attachments",
            "follow_up",
            "suggestions",
            "timed_out",
            "thinking_mode",
            "correction_learned",
            "corrections_applied",
            "request_id",
            "created_at",
        }

        def _strip_sensitive(turn: dict[str, Any]) -> dict[str, Any]:
            cleaned = {key: value for key, value in turn.items() if key not in {"sql", "rewritten"}}
            response = cleaned.get("response")
            if isinstance(response, dict):
                # 完整响应里含结果行、SQL、思考过程与上下文元数据，管理员视图只需要问题与回答本身
                cleaned["response"] = {
                    key: value
                    for key, value in response.items()
                    if key in safe_response_fields
                }
            return cleaned

        turns = [_strip_sensitive(turn) for turn in turns]
    return {"session_id": session_id, "turns": turns}


@router.delete("/sessions/{session_id}/turns", dependencies=[Depends(require_api_token)])
def delete_session_turns(
    session_id: str,
    payload: TurnDeleteRequest | None = None,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """删除当前账号会话里的指定轮次（编辑重发、删除问答、重新生成时保持数据库一致）。"""
    body = payload or TurnDeleteRequest()
    if not body.request_ids and not body.seqs:
        raise HTTPException(status_code=400, detail="请指定要删除的问答轮次")
    try:
        removed = context_store.delete_turns(
            session_id,
            request_ids=body.request_ids,
            seqs=body.seqs,
            owner_id=user_id,
        )
    except Exception as exc:
        logger.exception("session turns delete failed")
        raise HTTPException(status_code=503, detail="删除对话记录失败，请稍后重试") from exc
    if not removed:
        raise HTTPException(status_code=404, detail="会话或对应问答记录不存在")
    return {"removed": removed}


@router.post("/sessions/{session_id}/share", dependencies=[Depends(require_api_token)])
def create_session_share(
    session_id: str,
    payload: ShareRequest | None = None,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """为会话生成只读分享链接（快照当前轮次，默认 7 天有效）。"""
    body = payload or ShareRequest()
    auth_on = _settings().auth_enabled
    global_admin = (not auth_on) or auth_store.is_super_admin(user.role)
    # 读取会话快照时的归属过滤：普通用户只能读自己的；超管/单机不限
    turn_owner: str | None = None if global_admin else user.id
    org_scope = _org_scope_ids(user) if auth_on and auth_store.is_admin_role(user.role) else None
    if org_scope is not None:
        # 普通管理员只能分享本组织成员的会话，不能越权分享其他组织的数据
        ctx = context_store._db_load(session_id)
        if ctx is None or str(ctx.owner_id or "") not in org_scope:
            raise HTTPException(status_code=404, detail="会话不存在")
        turn_owner = None
    try:
        turns = context_store.load_turns(session_id, 100, owner_id=turn_owner)
    except Exception as exc:
        logger.exception("session turns load failed")
        raise HTTPException(status_code=503, detail="会话记录读取失败，请稍后重试") from exc
    if turns is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    title = (body.title or "").strip()
    if not title:
        try:
            sessions = context_store.list_sessions(200, owner_id=turn_owner)
            meta = next((item for item in sessions if item.get("session_id") == session_id), None)
            title = str((meta or {}).get("title") or "投放分析报告")
        except Exception:
            title = "投放分析报告"
    owner_name = _user_names().get(user.id, user.username)
    try:
        meta = shares.create_share(
            # 分享记录的归属始终是创建者本人，保证“我的分享”能看到且可撤销
            owner_id=user.id,
            owner_name=owner_name,
            session_id=session_id,
            title=title,
            turns=list(turns),
            expires_days=body.expires_days,
            password=body.password,
        )
    except shares.ShareError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"share": meta}


@router.get("/shares", dependencies=[Depends(require_api_token)])
def read_shares(
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """分享链接列表；管理员传 scope=all 可查看全部账号创建的分享（普通管理员仅限本组织）。"""
    auth_on = _settings().auth_enabled
    if scope == "all" and auth_on and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    if not auth_on:
        items = shares.list_shares(user.id, is_admin=True)
    elif scope == "all":
        org_scope = _org_scope_ids(user)
        if org_scope is None:
            items = shares.list_shares(user.id, is_admin=True)
        else:
            items = shares.list_shares(user.id, owner_ids=org_scope)
    else:
        items = shares.list_shares(user.id)
    return {"items": items}


@router.delete("/shares/{token}", dependencies=[Depends(require_api_token)])
def revoke_share_link(token: str, user: auth_store.User = Depends(current_user)) -> dict[str, Any]:
    """撤销分享链接；创建人或管理员可操作（普通管理员仅限本组织成员创建的分享）。"""
    auth_on = _settings().auth_enabled
    global_admin = (not auth_on) or auth_store.is_super_admin(user.role)
    allowed_owner_ids: set[str] | None = None
    if auth_on and not global_admin and auth_store.is_admin_role(user.role):
        allowed_owner_ids = _org_scope_ids(user)
    try:
        ok = shares.revoke_share(
            token,
            owner_id=user.id,
            is_admin=global_admin,
            allowed_owner_ids=allowed_owner_ids,
        )
    except shares.ShareError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="分享链接不存在")
    return {"ok": True}
