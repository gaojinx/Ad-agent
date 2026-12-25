"""评估域路由：评估报告与评测用例库。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api_common import (
    settings as _settings,
)
from app.core import auth as auth_store
from app.core import (
    eval_report,
)
from app.core.api_auth import (
    current_user,
    require_admin,
    require_api_token,
)

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


class EvalCaseRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    case_type: str = Field(default="normal", max_length=16)
    expected_check: str = Field(default="row_count>0", max_length=255)
    expected_sql: str = Field(default="", max_length=4000)


@router.get("/eval/summary", dependencies=[Depends(require_api_token), Depends(require_admin)])
def eval_summary() -> dict[str, Any]:
    """评估报告：Markdown 报告 + 结构化指标 + 最新运行记录。"""
    try:
        return eval_report.load_summary()
    except Exception as exc:  # pragma: no cover - 兜底
        logger.exception("eval summary load failed")
        raise HTTPException(status_code=500, detail="评估报告读取失败，请稍后重试") from exc


@router.get("/eval/cases/suggestion", dependencies=[Depends(require_api_token)])
def eval_case_suggestion(
    question: str = Query(default="", max_length=500),
    reason: str = Query(default="", max_length=200),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """根据点踩问题与原因，给出评测用例的默认类型和断言（管理员可用）。"""
    from app.core import eval_cases

    if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    return eval_cases.suggest_case(question, reason)


@router.get("/eval/cases", dependencies=[Depends(require_api_token)])
def eval_case_list(
    limit: int = Query(default=200, ge=1, le=500),
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """列出评测用例库（管理员可用），用于反馈页判断是否已沉淀。"""
    from app.core import eval_cases

    if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        items = eval_cases.list_cases(limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval cases list failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    return {"items": items, "total": len(items)}


@router.post("/eval/cases/from-feedback", dependencies=[Depends(require_api_token)])
def eval_case_from_feedback(
    payload: EvalCaseRequest,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """把一条点踩反馈沉淀为评测集用例：相同问题去重更新，不重复新增。"""
    from app.core import eval_cases

    if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        saved = eval_cases.save_case(
            payload.question,
            case_type=payload.case_type,
            expected_check=payload.expected_check,
            expected_sql=payload.expected_sql,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval case save failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    return {"ok": True, "case": saved, "created": saved["created"], "updated": saved["updated"]}


@router.put("/eval/cases/{case_id}", dependencies=[Depends(require_api_token)])
def eval_case_update(
    case_id: int,
    payload: EvalCaseRequest,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """编辑评测用例（管理员）；问题改成与其他用例重复时返回 400。"""
    from app.core import eval_cases

    if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        saved = eval_cases.update_case(
            case_id,
            payload.question,
            case_type=payload.case_type,
            expected_check=payload.expected_check,
            expected_sql=payload.expected_sql,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval case update failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    return {"ok": True, "case": saved}


@router.delete("/eval/cases/{case_id}", dependencies=[Depends(require_api_token)])
def eval_case_delete(
    case_id: int,
    user: auth_store.User = Depends(current_user),
) -> dict[str, Any]:
    """删除评测用例（管理员）；如删除的是脚本内置基线用例，下次评估运行会重新写入基线。"""
    from app.core import eval_cases

    if _settings().auth_enabled and not auth_store.is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="该操作仅管理员可用")
    try:
        deleted = eval_cases.delete_case(case_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval case delete failed: %s", exc)
        raise HTTPException(status_code=503, detail="评测用例库暂时不可用，请确认数据库已初始化") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="评测用例不存在或已删除")
    return {"ok": True, "case_id": case_id}
