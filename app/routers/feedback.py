"""反馈域路由：回答反馈 / 建议级采纳动作 / 追问点击 / 质量看板。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api_common import (
    settings as _settings,
)
from app.core import auth as auth_store
from app.core import (
    feedback,
    suggestion_track,
)
from app.core.api_auth import (
    current_user,
    memory_user,
    require_admin,
    require_api_token,
)

router = APIRouter()


class FeedbackRequest(BaseModel):
    request_id: str = Field(default="", max_length=64)
    question: str = Field(default="", max_length=2000)
    report: str = Field(default="", max_length=50000)
    rating: str = Field(..., pattern="^(good|bad)$")
    reason: str = Field(default="", max_length=200)


class FeedbackPatchRequest(BaseModel):
    advice_quality: str | None = Field(default=None, max_length=16)
    adopted: str | None = Field(default=None, max_length=16)
    outcome: str | None = Field(default=None, max_length=16)


class FollowupClickRequest(BaseModel):
    request_id: str = Field(default="", max_length=64)
    question: str = Field(..., min_length=1, max_length=300)
    label: str = Field(default="", max_length=40)
    index: int = Field(default=0, ge=0, le=50)
    total: int = Field(default=0, ge=0, le=50)


@router.post("/feedback", dependencies=[Depends(require_api_token)])
def submit_feedback(
    payload: FeedbackRequest, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """记录回答反馈：好评建议回流为生成正例，点踩回流为负例。"""
    suggestions = feedback.extract_suggestions(payload.report)
    ok = feedback.save_feedback(
        request_id=payload.request_id,
        question=payload.question,
        answer=payload.report,
        suggestions=suggestions,
        rating=payload.rating,
        reason=payload.reason,
        owner_id=user_id,
    )
    return {"ok": ok, "recorded_suggestions": len(suggestions)}


class SuggestionActionRequest(BaseModel):
    """建议级动作（M02）：采纳 / 忽略 / 设为跟踪任务。"""

    suggestion_id: str = Field(default="", max_length=48, description="稳定建议标识（缺省按内容哈希生成）")
    request_id: str = Field(default="", max_length=64, description="回答追踪码")
    question: str = Field(default="", max_length=500, description="产生建议的原问题")
    label: str = Field(default="", max_length=120, description="建议标签")
    suggestion_text: str = Field(default="", max_length=500, description="建议问题全文")
    origin: str = Field(default="chat", max_length=16, description="来源：chat=回答建议 / dashboard=看板预算建议")
    status: str = Field(default="adopted", max_length=16, description="adopted / ignored / tracked")
    target_object: str = Field(default="", max_length=128, description="目标对象（计划名等），回访按它核对指标")
    metric: str = Field(default="", max_length=32, description="验证指标（cpl/roi/cost…），缺省按建议文本猜")
    date_start: str = Field(default="", max_length=10, description="基线窗口开始（YYYY-MM-DD）")
    date_end: str = Field(default="", max_length=10, description="基线窗口结束（YYYY-MM-DD）")
    revisit_days: int = Field(default=0, ge=0, le=30, description="回访天数：0=不回访，3/7=到期自动核对指标")


@router.post("/suggestion-actions", dependencies=[Depends(require_api_token)])
def submit_suggestion_action(
    payload: SuggestionActionRequest,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """记录建议动作（M02）：每条建议独立采纳 / 忽略 / 设为跟踪任务。

    采纳与跟踪会记录采纳人、时间、目标对象与验证指标基线；
    tracked + revisit_days 由调度器到期自动重算指标并回填前后变化。
    """
    result = suggestion_track.record_action(
        payload.model_dump(),
        owner_id=user.id,
        adopter=user.username,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=503, detail=str(result.get("reason") or "建议动作记录失败"))
    return result


@router.get("/suggestion-actions", dependencies=[Depends(require_api_token)])
def list_suggestion_actions(
    limit: int = Query(default=100, ge=1, le=500),
    scope: Literal["mine", "all"] = Query(default="mine"),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """建议动作明细（M02）：反馈页按建议维度展示采纳 / 忽略 / 回访结果。

    scope=all 仅管理员：查看全部账号的建议采纳情况。
    """
    owner: str | None = user.id
    if scope == "all":
        if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
            raise HTTPException(status_code=403, detail="该操作仅管理员可用")
        owner = None
    return {"items": suggestion_track.list_actions(owner, limit=limit)}


@router.get("/feedback/stats", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_stats() -> dict[str, Any]:
    """反馈规模统计（好/差评条数与回流状态），仅管理员可用。"""
    return feedback.stats()


@router.get("/feedback/records", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_records(
    rating: str = Query(default="", max_length=8, description="good / bad / 留空=全部"),
    q: str = Query(default="", max_length=120, description="追踪码或问题片段"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """反馈明细：设置页「回答反馈」用，返回全量统计 + 当前页记录 + 是否还有下一页。"""
    return feedback.list_records(rating=rating, limit=limit, offset=offset, keyword=q)


@router.get("/feedback/quality", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_quality(
    days: int = Query(default=7, ge=1, le=31, description="统计最近 N 天"),
) -> dict[str, Any]:
    """回答质量看板：好评/点踩率、点踩原因分类、P50/P95 耗时、降级率、重试率、缓存命中率。"""
    from app.core import quality

    return quality.quality_report(days)


@router.get("/feedback/trace/{request_id}", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_trace(request_id: str) -> dict[str, Any]:
    """按追踪码查看该轮回答的各节点耗时与降级/缓存命中情况。"""
    from app.core import quality

    return quality.trace_detail(request_id[:64])


@router.post("/followups/click", dependencies=[Depends(require_api_token)])
def followup_click(payload: FollowupClickRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """记录一条追问推荐点击事件，用于按点击率优化推荐排序与质量看板。"""
    from app.core import followup_events

    recorded = followup_events.record_click(
        user_id=user_id,
        request_id=payload.request_id,
        question=payload.question,
        label=payload.label,
        index=payload.index,
        total=payload.total,
    )
    return {"ok": bool(recorded)}


@router.patch("/feedback/records/{record_id}", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_update(record_id: int, payload: FeedbackPatchRequest) -> dict[str, Any]:
    """回填建议评价 / 是否照做 / 实际效果，供反馈页逐条标注（空串=清除）。"""
    try:
        ok = feedback.update_record(
            record_id,
            advice_quality=payload.advice_quality,
            adopted=payload.adopted,
            outcome=payload.outcome,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="反馈不存在、已删除或没有可更新字段")
    return {"ok": True, "id": record_id, **feedback.stats()}


@router.delete("/feedback/records", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_clear(rating: str = Query(..., max_length=8, description="good / bad")) -> dict[str, Any]:
    """按评分清空反馈（如清空历史点踩负例）。"""
    if rating not in {"good", "bad"}:
        raise HTTPException(status_code=400, detail="rating 只支持 good / bad")
    deleted = feedback.clear_records(rating=rating)
    return {"ok": True, "deleted": deleted}


@router.delete("/feedback/records/{record_id}", dependencies=[Depends(require_api_token), Depends(require_admin)])
def feedback_delete(record_id: int) -> dict[str, Any]:
    """删除单条反馈，同时解除它的回流作用（好评正例 / 点踩负例）。"""
    if not feedback.delete_record(record_id):
        raise HTTPException(status_code=404, detail="反馈不存在或已删除")
    return {"ok": True, "id": record_id}


@router.delete("/feedback/request/{request_id}", dependencies=[Depends(require_api_token)])
def feedback_cancel(request_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """撤回答反馈（取消点赞/点踩），只删当前账号在该轮的评分。"""
    return {"removed": feedback.delete_by_request(request_id, owner_id=user_id)}
