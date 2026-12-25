"""对话域路由：问数 / 流式问数 / 上下文压缩 / 导出 / 实时对话状态。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from app.api_common import (
    compat_llm_client,
    compat_stream_agent,
)
from app.api_common import (
    require_credits as _require_credits,
)
from app.api_common import (
    settings as _settings,
)
from app.core import context as context_store
from app.core import credits as credit_store
from app.core import (
    exporter,
    stream_bus,
)
from app.core import live_chat as live_chat_store
from app.core.api_auth import (
    memory_user,
    require_api_token,
)
from app.core.credits import CreditStorageError, InsufficientCreditsError
from app.core.graph import (
    AgentBusyError,
    public_response,
    run_agent,
    timeout_result,
)
from app.core.stream_sessions import stream_registry

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


class ChatReference(BaseModel):
    """输入框显式引用的上下文项，仅用于提示词，不参与 SQL 拼接。"""

    type: Literal["skill", "metric", "table", "knowledge", "task"]
    label: str = Field(..., min_length=1, max_length=32)
    value: str = Field(..., min_length=1, max_length=64)


class AnalysisContextRequest(BaseModel):
    """看板下钻等场景携带的分析上下文（统计范围与当前筛选）。"""

    date_start: str | None = Field(default=None, max_length=10, description="统计开始 YYYY-MM-DD")
    date_end: str | None = Field(default=None, max_length=10, description="统计结束 YYYY-MM-DD")
    data_source: str | None = Field(default=None, max_length=32, description="数据源（如 ad_stat）")
    channel: str | None = Field(default=None, max_length=16, description="看板当前渠道筛选")
    plan: str | None = Field(default=None, max_length=128, description="看板当前关注的计划名")


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500, description="自然语言投放问题")
    request_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64, description="多轮会话标识")
    attachment_ids: list[str] | None = Field(
        default=None, max_length=5, description="先调用 /files/parse 获得附件 ID"
    )
    skill: str | None = Field(default=None, max_length=64, description="显式引用的技能名")
    references: list[ChatReference] | None = Field(
        default=None, max_length=6, description="显式引用的指标 / 数据表 / 技能 / 任务"
    )
    context_seed: str | None = Field(
        default=None,
        max_length=2000,
        description="从上一段任务对话带入的最近上下文摘要",
    )
    source: str | None = Field(
        default=None, max_length=16, description="问题来源：app=软件内跳转（下钻/试问）"
    )
    thinking_mode: str = Field(
        default="fast",
        max_length=8,
        description=(
            "回答模式：fast=快速（默认，不开启深度思考），deep=深度思考，auto=按问句难度与"
            "异常/环比/行数自行判断，必要时中途升级"
        ),
    )
    analysis_context: AnalysisContextRequest | None = Field(
        default=None,
        description=(
            "看板下钻携带的分析上下文：{date_start, date_end, data_source, channel, plan}，"
            "问题本身没有时间表达时按该区间统计，channel/plan 作为提示词范围提示"
        ),
    )


class ReportRequest(BaseModel):
    question: str = Field(default="生成昨日投放日报", min_length=1, max_length=500)
    attachment_ids: list[str] | None = Field(default=None, max_length=5)


class ContextMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(default="", max_length=8000)


class ContextCompactRequest(BaseModel):
    messages: list[ContextMessage] = Field(default_factory=list, max_length=20)
    task_name: str = Field(default="", max_length=64)
    task_code: str = Field(default="", max_length=16)
    max_chars: int = Field(default=1800, ge=400, le=4000)


class ExportRequest(BaseModel):
    format: str = Field(..., pattern="^(csv|xlsx|docx|pdf)$")
    filename: str = Field(default="ad-agent-export", max_length=100)
    title: str = Field(default="投放数据", max_length=120)
    question: str = Field(default="", max_length=500)
    report: str = Field(default="", max_length=30000)
    date_start: str = Field(default="", max_length=20)
    date_end: str = Field(default="", max_length=20)
    source_note: str = Field(default="", max_length=1000)
    columns: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)


class ChatLiveStatePayload(BaseModel):
    """当前账号正在回复/排队的对话状态快照（结构由 live_chat 模块清洗校验）。"""

    state: dict[str, Any] = Field(default_factory=dict)


@router.post("/context/compact", dependencies=[Depends(require_api_token)])
def compact_context(
    payload: ContextCompactRequest, user_id: str = Depends(memory_user)
) -> dict[str, Any]:
    """用当前模型压缩任务对话的最近消息，供新对话续开使用。"""
    _require_credits(user_id)
    rid = f"compact_{uuid.uuid4().hex[:12]}"
    try:
        reserve = credit_store.reserve_turn(user_id, request_id=rid)
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    settled = False
    try:
        from app.core import llm_budget

        title = " ".join(part for part in (payload.task_code, payload.task_name) if part).strip()
        with llm_budget.turn_budget(int((reserve or {}).get("budget_tokens") or 0)):
            result = context_store.compact_messages(
                [item.model_dump() for item in payload.messages],
                task_name=title,
                max_chars=payload.max_chars,
            )
        if result.get("compressed"):
            usage = dict(compat_llm_client.last_usage or {})
            used_raw = int(usage.get("total_tokens", 0) or 0)
            model_info = dict(compat_llm_client.last_call_model or {})
            model_name = str(model_info.get("name") or "")
            weight = credit_store.model_credit_weight(
                model_name, str(model_info.get("model") or "")
            )
            billed = int(round(used_raw * weight))
            charge = credit_store.settle_turn(
                user_id,
                billed,
                request_id=rid,
                note=f"上下文压缩消耗 {billed:,} tokens",
                model=model_name,
                prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
                completion_tokens=int(usage.get("completion_tokens", 0) or 0),
                weight=weight,
            )
            settled = True
            if charge and not charge.get("exempt"):
                result["credit"] = charge
        return result
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        if not settled:
            # 未压缩 / 异常中断：退回预扣额度
            credit_store.release_turn(user_id, request_id=rid)


@router.post("/chat", dependencies=[Depends(require_api_token)])
def chat(request: ChatRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    _require_credits(user_id)
    try:
        result = run_agent(
            request.question,
            request_id=request.request_id,
            session_id=request.session_id,
            attachment_ids=request.attachment_ids,
            skill=request.skill,
            references=[item.model_dump() for item in request.references or []],
            source=request.source,
            context_seed=request.context_seed or "",
            user_id=user_id,
            thinking_mode=request.thinking_mode,
            analysis_context=(
                request.analysis_context.model_dump() if request.analysis_context else None
            ),
        )
    except AgentBusyError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - 兜底
        logger.exception("chat failed request_id=%s", request.request_id or "-")
        raise HTTPException(status_code=500, detail="Agent 执行失败，请稍后重试") from exc

    return public_response(result)


@router.post("/chat/stream", dependencies=[Depends(require_api_token)])
def chat_stream(
    request: ChatRequest,
    last_event_id: int = Header(default=0, alias="Last-Event-ID"),
    user_id: str = Depends(memory_user),
) -> StreamingResponse:
    """流式对话：Agent 在后台线程执行，连接断开后可用同一 request_id 续传。

    客户端重连时带上 ``Last-Event-ID``，只补发缺失事件；执行本身不会重跑。
    """
    stream_id = (request.request_id or "").strip() or uuid.uuid4().hex
    # 断线重连：同 request_id 的会话已存在时不重复扣积分检查——首轮预扣可能已把
    # 余额扣到 0，重连若再走 402 拦截会让用户永远接不上已经在跑的回答
    existing_session = stream_registry.get(stream_id)
    existing_owner = str(getattr(existing_session, "owner_id", "") or "") if existing_session else ""
    is_resume = bool(
        existing_session is not None
        and not existing_session.done
        and (not existing_owner or existing_owner == user_id)
    )
    if not is_resume:
        # 积分余额为 0 直接 402 拦截：不进入流式队列、不发起任何 LLM 调用
        _require_credits(user_id)
    # 先落一条入口日志：即使请求在 trace_log 节点前失败，也能用追踪码反查会话；
    # 不再打印问句原文（日志文件可能被运维或第三方看到，问句属业务敏感内容）
    logger.info(
        "chat stream start request_id=%s session_id=%s question_len=%s",
        stream_id,
        request.session_id or "-",
        len(request.question or ""),
    )
    fingerprint = hashlib.sha256(
        json.dumps(request.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]

    # 单轮硬超时（默认 30 分钟）：到点先由看门狗给出「已完成 / 未完成 / 预计耗时」收尾，
    # 让客户端立即拿到结果，后台线程随节点边界止损退出
    timeout_sec = max(0, int(_settings().reply_timeout_sec or 0))
    progress: dict[str, Any] = {}

    def producer(_session):
        # 节点产出的 thinking / content / tool 事件直接写进会话缓冲，
        # 与图节点的进度事件共用同一个 seq 序列，断线后仍可从 Last-Event-ID 续传
        def sink(event: dict[str, Any]) -> None:
            if _session.cancelled:
                return
            _session.append(event)

        token = stream_bus.bind(sink)
        try:
            yield from compat_stream_agent(
                request.question,
                request_id=stream_id,
                session_id=request.session_id,
                attachment_ids=request.attachment_ids,
                skill=request.skill,
                references=[item.model_dump() for item in request.references or []],
                source=request.source,
                context_seed=request.context_seed or "",
                user_id=user_id,
                thinking_mode=request.thinking_mode,
                analysis_context=(
                    request.analysis_context.model_dump() if request.analysis_context else None
                ),
                timeout_sec=timeout_sec,
                progress=progress,
            )
        except AgentBusyError as exc:
            yield {"type": "error", "message": str(exc)}
        except InsufficientCreditsError as exc:
            yield {"type": "error", "message": str(exc)}
        except CreditStorageError as exc:
            yield {"type": "error", "message": str(exc)}
        except ValueError as exc:
            yield {"type": "error", "message": str(exc)}
        except TimeoutError:
            # 已到截止时间：由看门狗统一收口并回传超时说明，这里不再重复报错
            return
        finally:
            stream_bus.unbind(token)

    def on_timeout(_session) -> dict[str, Any]:
        result = timeout_result(
            question=request.question,
            request_id=stream_id,
            session_id=request.session_id,
            started=progress.get("started") or time.perf_counter(),
            timeout_sec=timeout_sec,
            snapshot=progress.get("snapshot") or {},
            current_node=str(progress.get("current_node") or ""),
            resolved=progress.get("resolved"),
            user_id=user_id,
        )
        return {"type": "done", "response": public_response(result)}

    try:
        session = stream_registry.get_or_start(
            stream_id,
            fingerprint,
            producer,
            timeout_sec=timeout_sec,
            on_timeout=on_timeout,
            owner_id=user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    def event_stream():
        seq = max(0, int(last_event_id or 0))
        if seq > session.count:
            seq = 0
        while True:
            batch, done = session.wait_after(seq, timeout=10.0)
            if batch:
                for item_seq, event in batch:
                    seq = item_seq
                    payload = json.dumps(event, ensure_ascii=False, default=str)
                    yield f"id: {item_seq}\ndata: {payload}\n\n"
            elif not done:
                # SSE 注释帧：保持连接，同时让代理知道连接仍活着
                yield ": keep-alive\n\n"
            if done and seq >= session.count:
                break

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Stream-Id": stream_id,
        },
    )


@router.post("/chat/stream/{stream_id}/cancel", dependencies=[Depends(require_api_token)])
def cancel_chat_stream(
    stream_id: str, user_id: str = Depends(memory_user)
) -> dict[str, bool]:
    """停止后台生成；会话会保留“已停止生成”事件供重连方读取。只能取消自己的会话。"""
    return {"cancelled": stream_registry.cancel(stream_id, owner_id=user_id)}


@router.get("/chat/stream/{stream_id}/status", dependencies=[Depends(require_api_token)])
def chat_stream_status(
    stream_id: str, user_id: str = Depends(memory_user)
) -> dict[str, bool]:
    """查询流式会话是否仍在后端：页面刷新后据此判断原回答能否续传（仅本人会话）。"""
    session = stream_registry.get(stream_id)
    session_owner = str(getattr(session, "owner_id", "") or "") if session is not None else ""
    if session is None or (session_owner and session_owner != user_id):
        return {"exists": False, "done": False, "cancelled": False, "timed_out": False}
    return {
        "exists": True,
        "done": bool(session.done),
        "cancelled": bool(session.cancelled),
        "timed_out": bool(getattr(session, "timed_out", False)),
    }


@router.get("/chat/live-state", dependencies=[Depends(require_api_token)])
def read_chat_live_state(user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """当前账号进行中的回答与排队追问（按账号落库，刷新/换标签后可恢复）。"""
    return {"state": live_chat_store.get_state(user_id)}


@router.put("/chat/live-state", dependencies=[Depends(require_api_token)])
def save_chat_live_state(
    payload: ChatLiveStatePayload,
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """覆盖保存当前账号的对话实时状态；空状态等价于清空。"""
    try:
        state = live_chat_store.save_state(user_id, payload.state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"state": state}


@router.delete("/chat/live-state", dependencies=[Depends(require_api_token)])
def clear_chat_live_state(user_id: str = Depends(memory_user)) -> dict[str, bool]:
    """清空当前账号的对话实时状态（退出登录 / 主动放弃恢复时调用）。"""
    live_chat_store.clear_state(user_id)
    return {"cleared": True}


@router.post("/report", dependencies=[Depends(require_api_token)])
def report(request: ReportRequest, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    _require_credits(user_id)
    try:
        result = run_agent(
            request.question, attachment_ids=request.attachment_ids, user_id=user_id
        )
    except AgentBusyError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except CreditStorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "request_id": result.get("request_id"),
        "question": result.get("question"),
        "attachments": result.get("attachment_names", []),
        "report": result.get("report", ""),
        "anomaly_count": len(result.get("anomalies", [])),
        "row_count": len(result.get("rows", [])),
        "latency_ms": result.get("latency_ms"),
        "credit": result.get("credit"),
    }


@router.post("/export", dependencies=[Depends(require_api_token)])
def export_result(payload: ExportRequest) -> Response:
    """把当前表格导出为 CSV / Excel / Word / PDF；也支持纯报告导出。"""
    if not payload.rows and not payload.report.strip():
        raise HTTPException(status_code=400, detail="没有可导出的数据或报告")
    # 文件名缺省或仍是通用占位时，按问句/列头/统计区间推导贴合内容的名字
    name = payload.filename.strip()
    if not name or name == "ad-agent-export":
        name = exporter.derive_filename(
            payload.question,
            payload.date_start,
            payload.date_end,
            payload.columns,
        )
    try:
        content, media_type, ext = exporter.build_export(
            payload.format,
            title=payload.title,
            question=payload.question,
            report=payload.report,
            date_start=payload.date_start,
            date_end=payload.date_end,
            columns=payload.columns,
            rows=payload.rows,
            source_note=payload.source_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": exporter.content_disposition(name, ext),
            "Content-Length": str(len(content)),
            "Cache-Control": "no-store",
        },
    )
