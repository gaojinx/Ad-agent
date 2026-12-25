"""知识与技能域路由：知识库 / 自动学习 / 技能管理 / 待审核 / 回收站。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api_common import (
    require_credits as _require_credits,
)
from app.api_common import (
    settings as _settings,
)
from app.core import (
    knowledge,
)
from app.core.api_auth import (
    _request_user,
    require_api_token,
    require_settings_token,
)
from app.skills import (
    approve_pending_skill,
    empty_skill_trash,
    list_pending_skills,
    list_skill_versions,
    list_skills,
    list_trashed_skills,
    purge_skill,
    reject_pending_skill,
    reload_skills,
    restore_skill,
    restore_skill_version,
    save_skill,
    trash_skill,
)

router = APIRouter()


class SkillUpdate(BaseModel):
    enabled: bool | None = None
    title: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    keywords: list[str] | None = None
    priority: int | None = Field(default=None, ge=-100, le=1000)
    guidance: str | None = Field(default=None, max_length=20000)


class SkillCreate(SkillUpdate):
    name: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_]{1,63}$")


@router.get("/skills", dependencies=[Depends(require_api_token)])
def read_skills() -> dict[str, Any]:
    """技能注册表：标题、关键词、优先级、启停状态与指引正文。"""
    return {"items": list_skills()}


@router.get("/knowledge", dependencies=[Depends(require_api_token)])
def read_knowledge() -> dict[str, Any]:
    """行业知识库清单（含自动学习条目），供输入框引用后强制注入报告阶段。"""
    if not _settings().knowledge_enabled:
        return {"items": []}
    items = []
    for doc in knowledge.load_knowledge():
        summary = " ".join(doc.body.split())
        items.append(
            {
                "name": doc.name,
                "title": doc.title,
                "keywords": list(doc.keywords),
                "summary": summary[:80],
                "auto": doc.auto,
                "enabled": doc.name not in knowledge.disabled_names(),
            }
        )
    return {"items": items}


def _knowledge_payload(doc: knowledge.KnowledgeDoc) -> dict[str, Any]:
    return {
        "name": doc.name,
        "title": doc.title,
        "keywords": list(doc.keywords),
        "summary": " ".join(doc.body.split())[:80],
        "body": doc.body,
        "auto": doc.auto,
        "enabled": doc.name not in knowledge.disabled_names(),
        "created_at": doc.created_at,
        "sources": list(doc.sources),
    }


class KnowledgeEnabledRequest(BaseModel):
    enabled: bool = True


@router.get("/knowledge/pending", dependencies=[Depends(require_settings_token)])
def read_pending_knowledge() -> dict[str, Any]:
    """自动学习生成、尚未审核的知识；默认不参与报告检索。"""
    return {"items": [_knowledge_payload(doc) for doc in knowledge.list_pending()]}


def _audit_knowledge(request: Request, action: str, detail: dict[str, Any]) -> None:
    """给知识库写操作挂上审计动作与详情，响应结束后由中间件统一落库。"""
    request.state.audit_action = action
    request.state.audit_detail = detail


@router.post("/knowledge/pending/{name}/approve", dependencies=[Depends(require_settings_token)])
def approve_pending_knowledge(name: str, request: Request) -> dict[str, Any]:
    """审核通过：移入正式知识库，之后才会被 select_knowledge 选中。"""
    from app.core import knowledge_consolidate

    detail: dict[str, Any] = {
        "operation": "通过待审核知识",
        "name": name,
        "summary": f"通过待审核知识「{name}」",
    }
    _audit_knowledge(request, "knowledge_manage", detail)
    if knowledge_consolidate.is_running():
        detail["summary"] = f"通过待审核知识「{name}」失败：AI 整合进行中"
        raise HTTPException(
            status_code=409,
            detail="AI 整合进行中，暂不能通过待审核知识，请等待整合完成后再试",
        )
    try:
        doc = knowledge.approve_pending(name)
    except FileNotFoundError as exc:
        detail["summary"] = f"通过待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        detail["summary"] = f"通过待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        detail["summary"] = f"通过待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    detail.update({"title": doc.title, "auto": bool(doc.auto), "summary": f"通过待审核知识「{doc.title}」"})
    return {"ok": True, "item": _knowledge_payload(doc)}


@router.delete("/knowledge/pending/{name}", dependencies=[Depends(require_settings_token)])
def reject_pending_knowledge(name: str, request: Request) -> dict[str, Any]:
    """丢弃待审核知识，不进入正式库。"""
    detail: dict[str, Any] = {
        "operation": "丢弃待审核知识",
        "name": name,
        "summary": f"丢弃待审核知识「{name}」",
    }
    _audit_knowledge(request, "knowledge_manage", detail)
    try:
        knowledge.delete_pending(name)
    except FileNotFoundError as exc:
        detail["summary"] = f"丢弃待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        detail["summary"] = f"丢弃待审核知识「{name}」失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@router.delete("/knowledge/{name}", dependencies=[Depends(require_settings_token)])
def delete_auto_knowledge(name: str, request: Request) -> dict[str, Any]:
    """删除已启用的自动知识；静态行业知识不可通过接口删除。"""
    title = next(
        (doc.title for doc in knowledge.load_knowledge() if doc.name == name),
        name,
    )
    detail: dict[str, Any] = {
        "operation": "删除自动知识",
        "name": name,
        "title": title,
        "summary": f"删除自动知识「{title}」",
    }
    _audit_knowledge(request, "knowledge_manage", detail)
    try:
        knowledge.delete_auto(name)
    except FileNotFoundError as exc:
        detail["summary"] = f"删除自动知识「{title}」失败：{exc}"
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        detail["summary"] = f"删除自动知识「{title}」失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@router.get("/knowledge/{name}/versions", dependencies=[Depends(require_settings_token)])
def read_knowledge_versions(name: str) -> dict[str, Any]:
    """自动知识历史版本（M11 回滚）：删除 / 变更前自动归档。"""
    return {"items": knowledge.list_auto_versions(name)}


@router.post("/knowledge/{name}/versions/{version}/restore", dependencies=[Depends(require_settings_token)])
def restore_knowledge_version(name: str, version: str) -> dict[str, Any]:
    """回滚自动知识到指定历史版本。"""
    try:
        doc = knowledge.restore_auto_version(name, version)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": _knowledge_payload(doc)}


@router.put("/knowledge/{name}/enabled", dependencies=[Depends(require_settings_token)])
def set_knowledge_enabled(name: str, payload: KnowledgeEnabledRequest) -> dict[str, Any]:
    """启用 / 停用自动知识（M11）：停用后保留在库中但不参与问答引用。"""
    try:
        doc = knowledge.set_enabled(name, bool(payload.enabled))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": _knowledge_payload(doc)}


@router.get("/knowledge/web-learn/status", dependencies=[Depends(require_settings_token)])
def read_knowledge_web_learn_status() -> dict[str, Any]:
    """AI 外部学习额度与方式：每 7 天 1 次、每月最多 3 次；online=true 用联网检索，false 用 AI 推荐链接。"""
    from app.core import knowledge_web_learn

    return knowledge_web_learn.status()


class KnowledgeWebLearnMode(BaseModel):
    online: bool = False


@router.post("/knowledge/web-learn/mode", dependencies=[Depends(require_settings_token)])
def set_knowledge_web_learn_mode(payload: KnowledgeWebLearnMode, request: Request) -> dict[str, Any]:
    """切换 AI 学习获取外部数据的方式：联网检索 / AI 自身推荐链接（不消耗学习次数）。"""
    from app.core import knowledge_web_learn

    mode_label = "联网检索" if payload.online else "AI 能力推荐链接"
    detail: dict[str, Any] = {
        "operation": "切换 AI 学习方式",
        "online": bool(payload.online),
        "mode": mode_label,
        "summary": f"AI 学习方式切换为「{mode_label}」",
    }
    _audit_knowledge(request, "knowledge_learn_mode", detail)
    result = knowledge_web_learn.set_online(payload.online)
    detail["ready"] = bool(result.get("ready", False)) if isinstance(result, dict) else False
    return result


@router.post("/knowledge/web-learn/run", dependencies=[Depends(require_settings_token)])
def run_knowledge_web_learn(request: Request) -> dict[str, Any]:
    """触发一次 AI 外部学习：AI 自动检索网站、筛选较新的新媒体电商知识并写入已启用知识库。"""
    from app.core import knowledge_web_learn

    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    before = knowledge_web_learn.status()
    mode_label = "联网检索" if before.get("online") else "AI 能力推荐链接"
    detail: dict[str, Any] = {
        "operation": "触发 AI 学习",
        "mode": mode_label,
        "status": "running",
        "summary": f"触发 AI 学习（{mode_label}）",
    }
    _audit_knowledge(request, "knowledge_learn", detail)
    if owner:
        try:
            _require_credits(owner)
        except HTTPException as exc:
            detail.update(
                {
                    "status": "failed",
                    "code": "insufficient_credits",
                    "error": str(exc.detail),
                    "summary": f"触发 AI 学习失败：{exc.detail}",
                }
            )
            raise
    try:
        result = knowledge_web_learn.learn(owner=owner)
    except knowledge_web_learn.WebLearnError as exc:
        detail.update(
            {
                "status": "failed",
                "code": exc.code,
                "error": str(exc),
                "summary": f"触发 AI 学习失败：{exc}",
            }
        )
        status_code = {"rate_limited": 429, "busy": 409}.get(exc.code, 400)
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    quota = result.get("quota") if isinstance(result.get("quota"), dict) else {}
    items = result.get("items") if isinstance(result.get("items"), list) else []
    titles = [str(item.get("title") or "").strip() for item in items if isinstance(item, dict)]
    titles = [title for title in titles if title]
    learned = int(result.get("learned") or 0)
    if result.get("cancelled"):
        cancelled_reason = str(result.get("cancelled_reason") or "")
        if cancelled_reason == "timeout":
            status_text = "timeout"
            summary = "AI 学习超过 1 小时，已强制退出暂停（本次未写入知识，点击额度已消耗）"
        else:
            status_text = "cancelled"
            summary = "AI 学习已手动暂停（本次未写入知识，点击额度已消耗）"
    elif learned > 0:
        status_text = "success"
        summary = f"AI 学习完成：新增 {learned} 条已启用知识（{'、'.join(titles)}）"
    else:
        status_text = "no_result"
        summary = f"AI 学习完成：未新增知识（{result.get('message') or '无可用新资料'}）"
    remaining_bits = []
    if quota:
        remaining_bits.append(
            f"本周剩余 {quota.get('weekly_remaining', quota.get('weekly_remaining_after', '—'))} 次"
        )
        remaining_bits.append(
            f"本月剩余 {quota.get('monthly_remaining', quota.get('monthly_remaining_after', '—'))} 次"
        )
    if remaining_bits:
        summary += "；" + "，".join(remaining_bits)
    detail.update(
        {
            "status": status_text,
            "result": "cancelled" if result.get("cancelled") else ("learned" if learned else "no_result"),
            "cancelled": bool(result.get("cancelled")),
            "cancelled_reason": str(result.get("cancelled_reason") or ""),
            "learned": learned,
            "titles": titles,
            "items": [
                {"name": str(item.get("name") or ""), "title": str(item.get("title") or "")}
                for item in items
                if isinstance(item, dict)
            ],
            "mode": mode_label,
            "queries": [str(q) for q in (result.get("queries") or [])][:5]
            if isinstance(result.get("queries"), list)
            else [],
            "links": [str(u) for u in (result.get("links") or [])][:5]
            if isinstance(result.get("links"), list)
            else [],
            "sources_found": int(result.get("sources_found") or 0),
            "pages_read": int(result.get("pages_read") or 0),
            "message": str(result.get("message") or ""),
            "weekly_remaining": quota.get("weekly_remaining"),
            "monthly_remaining": quota.get("monthly_remaining"),
            "summary": summary,
        }
    )
    return result


@router.post("/knowledge/web-learn/cancel", dependencies=[Depends(require_settings_token)])
def cancel_knowledge_web_learn(request: Request) -> dict[str, Any]:
    """手动暂停正在执行的 AI 学习；已消耗的点击额度不退回。"""
    from app.core import knowledge_web_learn

    before = knowledge_web_learn.status()
    detail: dict[str, Any] = {
        "operation": "手动暂停 AI 学习",
        "running_before": bool(before.get("running")),
        "summary": "请求手动暂停 AI 学习",
    }
    _audit_knowledge(request, "knowledge_learn_pause", detail)
    result = knowledge_web_learn.request_cancel()
    paused = bool(result.get("ok"))
    detail.update(
        {
            "paused": paused,
            "message": str(result.get("message") or ""),
            "summary": (
                f"已发出手动暂停请求：{result.get('message')}"
                if paused
                else f"暂停请求未生效：{result.get('message')}"
            ),
        }
    )
    return result


class KnowledgeConsolidateItem(BaseModel):
    name: str
    title: str
    keywords: list[str] = []
    body: str
    source_names: list[str] = []


class KnowledgeConsolidateApply(BaseModel):
    items: list[KnowledgeConsolidateItem] = []


@router.post("/knowledge/consolidate/preview", dependencies=[Depends(require_settings_token)])
def preview_knowledge_consolidate(request: Request) -> dict[str, Any]:
    """调用大模型生成自动知识整合方案（只预览，不改动知识库）。"""
    from app.core import knowledge_consolidate

    detail: dict[str, Any] = {
        "operation": "AI 整合知识预览",
        "summary": "发起 AI 整合知识预览",
    }
    _audit_knowledge(request, "knowledge_consolidate", detail)
    actor = _request_user(request)
    owner = actor.id if actor is not None else ""
    if owner:
        _require_credits(owner)
    try:
        result = knowledge_consolidate.preview(owner=owner)
    except knowledge_consolidate.ConsolidateError as exc:
        detail["summary"] = f"AI 整合知识预览失败：{exc}"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    before = result.get("before_count") if isinstance(result, dict) else None
    after = result.get("after_count") if isinstance(result, dict) else None
    detail.update(
        {
            "before_count": before,
            "after_count": after,
            "summary": f"AI 整合知识预览完成：{before} 条合并为 {after} 条（仅预览，未改动）",
        }
    )
    return result


@router.post("/knowledge/consolidate/apply", dependencies=[Depends(require_settings_token)])
def apply_knowledge_consolidate(payload: KnowledgeConsolidateApply, request: Request) -> dict[str, Any]:
    """应用确认后的整合方案：改写合并后的自动知识并删除被合并的冗余条目（改动前自动备份）。"""
    from app.core import knowledge_consolidate

    names = [item.name for item in payload.items]
    detail: dict[str, Any] = {
        "operation": "应用 AI 整合方案",
        "items": names[:30],
        "summary": f"应用 AI 整合方案：{len(names)} 条",
    }
    _audit_knowledge(request, "knowledge_consolidate", detail)
    try:
        result = knowledge_consolidate.apply([item.model_dump() for item in payload.items])
    except knowledge_consolidate.ConsolidateError as exc:
        detail["summary"] = f"应用 AI 整合方案失败：{exc}"
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(result, dict):
        detail.update(
            {
                "removed": result.get("removed"),
                "updated": result.get("updated"),
                "unchanged": result.get("unchanged"),
                "backup": result.get("backup"),
                "summary": (
                    f"应用 AI 整合方案完成：更新 {result.get('updated', 0)} 条、"
                    f"删除 {result.get('removed', 0)} 条、未变 {result.get('unchanged', 0)} 条"
                ),
            }
        )
    return result


@router.post("/skills", dependencies=[Depends(require_settings_token)])
def create_skill(payload: SkillCreate) -> dict[str, Any]:
    """在线新建技能：写入 SKILL.md front matter 与指引正文并立即生效。"""
    try:
        item = save_skill(
            payload.name,
            title=payload.title,
            description=payload.description,
            keywords=payload.keywords,
            priority=payload.priority,
            guidance=payload.guidance,
            enabled=True if payload.enabled is None else payload.enabled,
            create=True,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item, "items": list_skills()}


@router.put("/skills/{name}", dependencies=[Depends(require_settings_token)])
def update_skill(name: str, payload: SkillUpdate) -> dict[str, Any]:
    """编辑技能内容与启停状态；内容变更自动备份上一版本，可回滚。"""
    if not any(item["name"] == name for item in list_skills()):
        raise HTTPException(status_code=404, detail="技能不存在")
    content_fields = ("title", "description", "keywords", "priority", "guidance")
    if any(getattr(payload, field) is not None for field in content_fields):
        try:
            save_skill(
                name,
                title=payload.title,
                description=payload.description,
                keywords=payload.keywords,
                priority=payload.priority,
                guidance=payload.guidance,
                enabled=payload.enabled,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif payload.enabled is not None:
        save_skill(name, enabled=payload.enabled)
    return {"items": list_skills()}


@router.get("/skills/{name}/versions", dependencies=[Depends(require_settings_token)])
def read_skill_versions(name: str) -> dict[str, Any]:
    """技能历史版本列表（最新在前）。"""
    if not any(item["name"] == name for item in list_skills()):
        raise HTTPException(status_code=404, detail="技能不存在")
    return {"items": list_skill_versions(name)}


@router.post("/skills/{name}/versions/{version}/restore", dependencies=[Depends(require_settings_token)])
def rollback_skill(name: str, version: str) -> dict[str, Any]:
    """回滚技能到指定历史版本；当前内容会先备份，可再次回滚。"""
    try:
        item = restore_skill_version(name, version)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item, "items": list_skills()}


@router.post("/skills/reload", dependencies=[Depends(require_settings_token)])
def refresh_skills() -> dict[str, Any]:
    """重新扫描 app/skills/library，新增或修改 SKILL.md 后无需重启服务。"""
    reload_skills()
    return {"items": list_skills()}


@router.get("/skills/pending", dependencies=[Depends(require_settings_token)])
def read_pending_skills() -> dict[str, Any]:
    return {"items": list_pending_skills()}


@router.post("/skills/pending/{dir_name}/approve", dependencies=[Depends(require_settings_token)])
def approve_pending_skill_endpoint(dir_name: str) -> dict[str, Any]:
    try:
        item = approve_pending_skill(dir_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item, "items": list_skills()}


@router.delete("/skills/pending/{dir_name}", dependencies=[Depends(require_settings_token)])
def reject_pending_skill_endpoint(dir_name: str) -> dict[str, Any]:
    try:
        removed = reject_pending_skill(dir_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="待审核技能不存在")
    return {"ok": True}


@router.get("/skills/trash", dependencies=[Depends(require_settings_token)])
def read_skill_trash() -> dict[str, Any]:
    """技能回收站：删除的技能目录保留 30 天。"""
    return {"items": list_trashed_skills()}


@router.post("/skills/trash/{name}/restore", dependencies=[Depends(require_settings_token)])
def restore_skill_from_trash(name: str) -> dict[str, Any]:
    item = restore_skill(name)
    if item is None:
        raise HTTPException(status_code=404, detail="回收站中没有该技能")
    return item


@router.delete("/skills/trash", dependencies=[Depends(require_settings_token)])
def empty_skill_trash_endpoint() -> dict[str, Any]:
    return {"ok": True, "removed": empty_skill_trash()}


@router.delete("/skills/trash/{name}", dependencies=[Depends(require_settings_token)])
def purge_skill_from_trash(name: str) -> dict[str, Any]:
    if not purge_skill(name):
        raise HTTPException(status_code=404, detail="回收站中没有该技能")
    return {"ok": True}


@router.delete("/skills/{name}", dependencies=[Depends(require_settings_token)])
def delete_skill(name: str) -> dict[str, Any]:
    """删除技能：目录移入回收站保留 30 天，期间可恢复。"""
    if not trash_skill(name):
        raise HTTPException(status_code=404, detail="技能不存在")
    return {"items": list_skills()}
