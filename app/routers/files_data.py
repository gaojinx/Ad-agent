"""文件与数据域路由：附件解析 / 导入导出数据表 / 演示数据。。

从 main.py 按领域拆分（行为不变）；核心逻辑在 app/core 模块。
"""

from __future__ import annotations

import json
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile

from app.api_common import (
    compat_parse_video_file,
    compat_video_model_profile,
    compat_vision_model_profile,
)
from app.api_common import (
    settings as _settings,
)
from app.core import credits as credit_store
from app.core import (
    data_import,
    llm_budget,
)
from app.core.api_auth import (
    memory_user,
    require_api_token,
    require_settings_super_admin,
    require_settings_token,
)
from app.core.attachments import (
    IMAGE_EXTENSIONS,
    MAX_FILE_BYTES,
    AttachmentError,
    describe_attachment,
    parse_upload,
    promote_to_table,
)
from app.core.credits import CreditStorageError, InsufficientCreditsError
from app.core.data_import import DataImportError
from app.core.llm_budget import TurnBudgetExceeded
from app.core.video_reader import MAX_VIDEO_FILE_BYTES, VIDEO_EXTENSIONS

logger = logging.getLogger("ad_agent.http")

router = APIRouter()


@router.post("/files/parse", dependencies=[Depends(require_api_token)])
def parse_file(
    file: UploadFile = File(...),
    question: str = Form(default=""),
    conversation_context: str = Form(default=""),
    x_request_id: str = Header(default="", alias="X-Request-Id"),
    user_id: str = Depends(memory_user),
) -> dict[str, Any]:
    """解析前端上传的文件、图片或短视频，返回文本/表格预览并缓存（附件绑定上传者）。

    图片与短视频会调用视觉模型，属于用户可见的 AI 调用：先按对应模型权重预扣单轮预算，
    激活 llm_budget 截断 max_tokens，解析完成后按实际 usage 结算/入待结算队列；
    其他类型附件纯本地解析，不占用积分。视频流式落临时文件、解析完立即删除，不保留原视频。
    """
    filename = file.filename or "unnamed"
    question = str(question or "").strip()[:1000]
    conversation_context = str(conversation_context or "").strip()[:3000]
    suffix = Path(filename).suffix.lower()
    is_video = suffix in VIDEO_EXTENSIONS
    is_image = suffix in IMAGE_EXTENSIONS
    max_bytes = MAX_VIDEO_FILE_BYTES if is_video else MAX_FILE_BYTES
    content = b""
    size = 0
    temp_path: Path | None = None
    try:
        if is_video:
            try:
                with tempfile.NamedTemporaryFile(
                    prefix="adagent_upload_", suffix=suffix, delete=False
                ) as handle:
                    temp_path = Path(handle.name)
                    while True:
                        chunk = file.file.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            raise AttachmentError(
                                f"视频超过 {max_bytes // (1024 * 1024)}MB 限制"
                            )
                        handle.write(chunk)
                if size <= 0:
                    raise AttachmentError("文件内容为空")
            except AttachmentError as exc:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except OSError as exc:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
                logger.exception(
                    "video upload save failed request_id=%s filename=%s",
                    x_request_id or "-",
                    filename,
                )
                raise HTTPException(status_code=500, detail="视频上传暂存失败，请稍后重试") from exc
        else:
            content = file.file.read(MAX_FILE_BYTES + 1)
            size = len(content)
    except HTTPException:
        raise

    logger.info(
        "file parse start request_id=%s filename=%s bytes=%s kind=%s",
        x_request_id or "-",
        filename,
        size,
        "video" if is_video else "image" if is_image else "file",
    )
    needs_model = is_image or is_video
    profile = (
        (compat_video_model_profile(_settings()) if is_video else compat_vision_model_profile(_settings()))
        if needs_model
        else None
    )
    model_ready = bool(
        profile
        and str(profile.get("base_url") or "").strip()
        and str(profile.get("api_key") or "").strip()
        and str(profile.get("model") or "").strip()
    )
    if is_video and not model_ready and temp_path is not None:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail="未配置视频读取模型：请在「设置 → AI 模型配置 → 模型角色」中选择视频读取模型，或先配置可用的视觉模型",
        )

    usage_sink: dict[str, Any] = {}
    reserve: dict[str, Any] | None = None
    rid = ""
    if needs_model and model_ready:
        weight = credit_store.clamp_credit_weight((profile or {}).get("credit_weight"))
        budget = max(
            credit_store.MIN_TURN_BUDGET_TOKENS,
            int(round(credit_store.turn_reserve_tokens() * weight)),
        )
        # 不可复用前端传来的 streamId：同一 id 还会用于随后的 /chat 请求，必须独立记账
        rid = f"{'video' if is_video else 'vision'}_{uuid.uuid4().hex[:12]}"
        try:
            reserve = credit_store.reserve_turn(user_id, request_id=rid, tokens=budget)
        except InsufficientCreditsError as exc:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        except CreditStorageError as exc:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    media_label = "视频" if is_video else "图片"

    def _release_reserve() -> None:
        if reserve is None or not rid:
            return
        try:
            credit_store.release_turn(user_id, request_id=rid)
        except Exception as exc:  # noqa: BLE001 - 释放失败只记日志，不覆盖原始错误
            logger.warning(
                "%s解析释放预扣失败 user=%s req=%s：%s", media_label, user_id, rid, exc
            )

    try:
        with llm_budget.turn_budget(int((reserve or {}).get("budget_tokens") or 0)):
            if is_video and temp_path is not None:
                record = compat_parse_video_file(
                    filename,
                    temp_path,
                    size,
                    owner_id=user_id,
                    usage_sink=usage_sink,
                    question=question,
                    conversation_context=conversation_context,
                )
            else:
                record = parse_upload(
                    filename,
                    content,
                    file.content_type or "",
                    owner_id=user_id,
                    usage_sink=usage_sink,
                    question=question,
                    conversation_context=conversation_context,
                )
    except AttachmentError as exc:
        _release_reserve()
        logger.warning(
            "file parse failed request_id=%s filename=%s error=%s",
            x_request_id or "-",
            filename,
            exc,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TurnBudgetExceeded as exc:
        _release_reserve()
        logger.warning(
            "file parse budget exhausted request_id=%s filename=%s error=%s",
            x_request_id or "-",
            filename,
            exc,
        )
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 兜底记录，避免 500 无追踪线索
        _release_reserve()
        logger.exception(
            "file parse crashed request_id=%s filename=%s",
            x_request_id or "-",
            filename,
        )
        raise HTTPException(status_code=500, detail="附件解析失败，请稍后重试") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    charge: dict[str, Any] | None = None
    if reserve is not None:
        raw_tokens = max(0, int(usage_sink.get("total_tokens") or 0))
        weight = credit_store.clamp_credit_weight(usage_sink.get("weight"))
        billed_tokens = int(round(raw_tokens * weight)) if raw_tokens > 0 else 0
        if billed_tokens > 0:
            note = f"{media_label}解析消耗 {billed_tokens:,} tokens"
            if billed_tokens != raw_tokens:
                note += f"（原始 {raw_tokens:,} tokens，按模型计费权重折算）"
            # 记账失败会进入待结算队列并保留预扣，不打断已完成的解析
            charge = credit_store.settle_usage(
                user_id,
                billed_tokens,
                request_id=rid,
                note=note,
                model=str(usage_sink.get("model") or ""),
                prompt_tokens=int(usage_sink.get("prompt_tokens") or 0),
                completion_tokens=int(usage_sink.get("completion_tokens") or 0),
                weight=weight,
            )
        else:
            _release_reserve()

    response = dict(record)
    if charge and not charge.get("exempt"):
        response["credit"] = charge
    return response


@router.get("/files/{file_id}", dependencies=[Depends(require_api_token)])
def get_file_detail(file_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """查看附件当前识别文本与多轮补充笔记（用于前端「已重新识别」摘要弹窗）。"""
    try:
        return describe_attachment(file_id, owner_id=user_id)
    except AttachmentError as exc:
        detail = str(exc)
        status = 403 if "无权" in detail else 404 if "不存在" in detail else 400
        raise HTTPException(status_code=status, detail=detail) from exc


@router.post("/files/{file_id}/promote", dependencies=[Depends(require_api_token)])
def promote_file(file_id: str, user_id: str = Depends(memory_user)) -> dict[str, Any]:
    """把表格附件导入为可 SQL 查询的临时数据表（全量数据，可继续自然语言提问）。"""
    try:
        return promote_to_table(file_id, owner_id=user_id)
    except AttachmentError as exc:
        detail = str(exc)
        status = 404 if "不存在" in detail or "无权" in detail else 400
        raise HTTPException(status_code=status, detail=detail) from exc
    except Exception as exc:  # noqa: BLE001 - 导入失败返回中文提示
        logger.exception("promote attachment failed file_id=%s", file_id)
        raise HTTPException(status_code=400, detail="导入为数据表失败，请稍后重试") from exc


@router.post("/data/import/preview", dependencies=[Depends(require_settings_super_admin)])
def preview_import_data(
    file: UploadFile = File(...),
    sheet_name: str = Form(default=""),
    header_row: int | None = Form(default=None),
    platform: str = Form(default=""),
    table_name: str = Form(default=""),
) -> dict[str, Any]:
    """导入前预览：工作表列表 / 表头行建议 / 列映射建议 / 合计行检测 / 样例数据。"""
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        return data_import.preview_import_file(
            file.filename or "data.csv",
            content,
            sheet_name=sheet_name.strip() or None,
            header_row=header_row,
            platform=platform.strip(),
            table_name=table_name.strip(),
        )
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/data/import", dependencies=[Depends(require_settings_super_admin)])
def import_data(
    file: UploadFile = File(...),
    table_name: str = Form(default=""),
    display_name: str = Form(default=""),
    platform: str = Form(default=""),
    merge: bool = Form(default=False),
    replace: bool = Form(default=False),
    sheet_name: str = Form(default=""),
    header_row: int | None = Form(default=None),
    column_map: str = Form(default=""),
    skip_total_rows: bool = Form(default=True),
    operator: str = Depends(memory_user),
) -> dict[str, Any]:
    """导入真实数据：Excel/CSV → 建表（imp_ 前缀）→ 登记动态白名单并注入元信息。

    platform 非空或 merge=true 时按“平台 + 日期”增量合并：同一天覆盖、不同日期追加。
    replace=true 时同名旧表连同数据、登记与元信息一并替换（仅非合并模式）。
    sheet_name / header_row / column_map / skip_total_rows 来自导入预览确认界面。
    """
    content = file.file.read(MAX_FILE_BYTES + 1)
    parsed_map: dict[str, str] | None = None
    if column_map.strip():
        try:
            loaded_map = json.loads(column_map)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="列映射格式不正确") from exc
        if not isinstance(loaded_map, dict):
            raise HTTPException(status_code=400, detail="列映射格式不正确")
        parsed_map = {str(key): str(value) for key, value in loaded_map.items()}
    try:
        record = data_import.import_table(
            file.filename or "data.csv",
            content,
            table_name=table_name.strip(),
            display_name=display_name.strip(),
            platform=platform.strip(),
            merge=merge,
            replace=replace,
            sheet_name=sheet_name.strip() or None,
            header_row=header_row,
            column_map=parsed_map,
            skip_total_rows=skip_total_rows,
            operator=operator or "",
        )
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info(
        "data import ok table=%s rows=%s file=%s platform=%s merge=%s replace=%s sheet=%s",
        record["table_name"],
        record["row_count"],
        file.filename,
        platform,
        merge,
        replace,
        sheet_name or "-",
    )
    return record


@router.get("/data/tables", dependencies=[Depends(require_settings_token)])
def data_tables() -> dict[str, Any]:
    """已导入表列表（动态白名单来源；加载时顺带清理到期表与过期附件临时表）。"""
    return {"items": data_import.list_imported()}


@router.get("/data/import/history", dependencies=[Depends(require_settings_token)])
def import_history(limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
    """最近的导入批次记录（含能否一键撤销与原因）。"""
    return {"items": data_import.list_import_batches(limit)}


@router.post("/data/import/history/{batch_id}/undo", dependencies=[Depends(require_settings_super_admin)])
def import_history_undo(batch_id: str, operator: str = Depends(memory_user)) -> dict[str, Any]:
    """撤销一个导入批次：新建表批次删表，增量追加批次删本次日期行，并清理分析主表来源行。"""
    try:
        return data_import.undo_import_batch(batch_id, operator=operator or "")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/data/attachment-tables/cleanup",
    dependencies=[Depends(require_settings_super_admin)],
)
def cleanup_attachment_tables() -> dict[str, Any]:
    """立即清理原附件已过期/被清理的 imp_att_ 临时表。"""
    dropped = data_import.purge_orphan_attachment_tables()
    return {"dropped": dropped, "count": len(dropped)}


@router.get("/data/tables/{table_name}/preview", dependencies=[Depends(require_settings_token)])
def preview_data_table(
    table_name: str, limit: int = Query(default=20, ge=1, le=100)
) -> dict[str, Any]:
    """预览导入表前 N 行（仅 imp_ 前缀且已登记）。"""
    try:
        return data_import.preview_imported(table_name, limit)
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/demo-data/generate", dependencies=[Depends(require_settings_super_admin)])
def generate_demo_data(append: bool = Form(default=False)) -> dict[str, Any]:
    """立即重建模拟投放数据（仅 ad_* 核心表；imp_* 导入表不受影响）。"""
    from app.core import demo_data

    result = demo_data.generate_demo_data(append=append)
    demo_data.reset_query_caches()
    logger.info(
        "demo data generated plans=%s creatives=%s stats=%s append=%s",
        result["plans"], result["creatives"], result["stats"], append,
    )
    return result


@router.delete("/data/tables/{table_name}", dependencies=[Depends(require_settings_super_admin)])
def delete_data_table(table_name: str) -> dict[str, Any]:
    """删除导入表（仅 imp_ 前缀且已登记）。"""
    try:
        removed = data_import.drop_imported(table_name)
    except DataImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail=f"导入表 {table_name} 不存在")
    return {"removed": table_name}
