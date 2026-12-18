"""附件解析：文本、表格、PDF、Word 与图片。

图片通过 OpenAI 兼容的视觉模型解析；解析结果（不含原始文件字节）内存缓存
+ 落盘到 config/attachments/，进程重启后按 file_id 仍可读取，TTL 到期清理。
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import mimetypes
import os
import re
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from docx import Document
from openai import OpenAI
from pypdf import PdfReader

from app.config import BASE_DIR, active_context_window, get_settings, vision_model_profile
from app.core import llm_budget
from app.core.llm_budget import TurnBudgetExceeded

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 20000
MAX_CONTEXT_CHARS = 24000
MAX_PREVIEW_ROWS = 50
# 默认交给模型的表格行数：超出部分不放上下文，由提示引导用户回复「读取全部 / 读取 N 行」按需展开。
MAX_TABLE_TEXT_ROWS = 1000
# 单份附件默认预览文本上限（字符）；按需展开时不受此限制，改由 token 预算控制。
MAX_TABLE_PREVIEW_CHARS = 120000
# 上传解析防护：限制表格行数、PDF 页数与 Office（zip）解压后体积，防畸形文件 / zip 炸弹
MAX_TABLE_ROWS = 50000
MAX_PDF_PAGES = 200
MAX_OFFICE_ENTRIES = 2000
MAX_OFFICE_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
# 默认 / 按需展开时附件上下文占模型窗口的 token 预算上限
DEFAULT_ATTACHMENT_TOKENS_CAP = 32000
EXPANDED_ATTACHMENT_TOKENS_CAP = 60000
# 附件解析结果供同一会话的追问复用，不应按“半小时临时文件”处理；
# 默认保留 7 天，可用环境变量 ATTACHMENT_TTL_SEC 覆盖（设为 0 表示不按时间过期）。
ATTACHMENT_TTL_SEC = max(int(os.getenv("ATTACHMENT_TTL_SEC", str(7 * 24 * 3600))), 0)
# 解析后的 JSON 很小（单份最多约 24KB），容量上限比 TTL 更早触发会误删旧附件。
MAX_ATTACHMENTS = max(int(os.getenv("ATTACHMENT_MAX_FILES", "500")), 1)

TABLE_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".xls"}
TEXT_EXTENSIONS = {".txt", ".md", ".json", ".log"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_lock = threading.Lock()

# 解析结果的落盘目录：位于 agent_config 卷内，容器重建后附件仍可用
STORE_DIR = BASE_DIR / "config" / "attachments"


class AttachmentError(ValueError):
    pass


def _store_path(file_id: str) -> Path:
    return STORE_DIR / f"{file_id}.json"


def _record_age_sec(record: dict[str, Any], now: float) -> float:
    try:
        created = datetime.fromisoformat(str(record.get("created_at", "")))
        return max(now - created.timestamp(), 0.0)
    except ValueError:
        return float("inf")


def _expired(age_sec: float) -> bool:
    return ATTACHMENT_TTL_SEC > 0 and age_sec > ATTACHMENT_TTL_SEC


def _write_store(record: dict[str, Any]) -> None:
    """落盘失败不影响本次会话，仅损失重启后的可恢复性。"""
    try:
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = _store_path(record["file_id"]).with_suffix(".tmp")
        tmp_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(_store_path(record["file_id"]))
    except OSError:
        pass


def _read_store(file_id: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(_store_path(file_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) and payload.get("file_id") == file_id else None


def _table_sidecar_path(file_id: str) -> Path:
    """表格原始全量 CSV（gzip）旁路文件：只用于用户按需读取更多/全部行。"""
    return STORE_DIR / f"{file_id}.table.gz"


def _write_table_sidecar(file_id: str, csv_text: str) -> None:
    try:
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        target = _table_sidecar_path(file_id)
        tmp_path = target.with_suffix(".tmp")
        with gzip.open(tmp_path, "wt", encoding="utf-8") as handle:
            handle.write(csv_text)
        tmp_path.replace(target)
    except OSError:
        pass


def _read_table_sidecar(file_id: str) -> str | None:
    try:
        with gzip.open(_table_sidecar_path(file_id), "rt", encoding="utf-8") as handle:
            return handle.read()
    except (OSError, EOFError):
        return None


def _remove_attachment_files(file_id: str) -> None:
    _store_path(file_id).unlink(missing_ok=True)
    _table_sidecar_path(file_id).unlink(missing_ok=True)


def _purge_store_locked(now: float) -> None:
    """清掉过期与超额的落盘附件；目录不可访问时静默跳过。"""
    if not STORE_DIR.exists():
        return
    kept: list[tuple[float, Path]] = []
    live_ids: set[str] = set()
    for path in STORE_DIR.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if not isinstance(record, dict) or _expired(_record_age_sec(record, now)):
            path.unlink(missing_ok=True)
            continue
        live_ids.add(path.stem)
        kept.append((now - _record_age_sec(record, now), path))
    for _, path in sorted(kept, reverse=True)[MAX_ATTACHMENTS:]:
        live_ids.discard(path.stem)
        path.unlink(missing_ok=True)
    # 清理没有对应 json 的孤儿旁路文件（过期/超额记录被删后的残留）
    for sidecar in STORE_DIR.glob("*.table.gz"):
        if sidecar.name.removesuffix(".table.gz") not in live_ids:
            sidecar.unlink(missing_ok=True)


def live_file_ids(now: float | None = None) -> set[str]:
    """返回当前仍有效的附件 id 集合（用于清理已过期附件对应的 imp_att_ 临时表）。"""
    now = now or time.time()
    ids: set[str] = set()
    with _lock:
        for file_id, (created_at, record) in _cache.items():
            if not _expired(now - created_at):
                ids.add(file_id)
    if STORE_DIR.exists():
        for path in STORE_DIR.glob("*.json"):
            if path.stem in ids:
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if (
                isinstance(record, dict)
                and record.get("file_id") == path.stem
                and not _expired(_record_age_sec(record, now))
            ):
                ids.add(path.stem)
    return ids


def _cleanup(now: float) -> None:
    for file_id, (created_at, _) in list(_cache.items()):
        if _expired(now - created_at):
            _cache.pop(file_id, None)
    while len(_cache) > MAX_ATTACHMENTS:
        _cache.popitem(last=False)
    _purge_store_locked(now)


def put_attachment(record: dict[str, Any]) -> None:
    with _lock:
        now = time.time()
        _cache[record["file_id"]] = (now, record)
        _cleanup(now)
    _write_store(record)


def get_attachment(file_id: str) -> dict[str, Any] | None:
    with _lock:
        item = _cache.get(file_id)
        if item:
            created_at, record = item
            if _expired(time.time() - created_at):
                _cache.pop(file_id, None)
                _remove_attachment_files(file_id)
                return None
            return record
    # 内存未命中（如进程重启）：从落盘记录恢复，同样受 TTL 约束
    record = _read_store(file_id)
    if not record:
        return None
    if _expired(_record_age_sec(record, time.time())):
        _remove_attachment_files(file_id)
        return None
    with _lock:
        _cache[file_id] = (time.time(), record)
        _cleanup(time.time())
    return record


def clear() -> None:
    with _lock:
        _cache.clear()
    for path in STORE_DIR.glob("*.json"):
        path.unlink(missing_ok=True)
    for path in STORE_DIR.glob("*.table.gz"):
        path.unlink(missing_ok=True)


def _truncate(text: str, limit: int = MAX_TEXT_CHARS) -> tuple[str, bool]:
    text = text or ""
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n\n_（内容过长，已截断）_", True


def _decode_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _jsonable(value: Any) -> Any:
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        try:
            return value.item()
        except (TypeError, ValueError):
            pass
    return value


def _guard_zip_bomb(filename: str, content: bytes) -> None:
    """xlsx/docx 本质是 zip：限制条目数与解压后总大小，防 zip 炸弹耗尽内存。"""
    try:
        if not zipfile.is_zipfile(io.BytesIO(content)):
            raise AttachmentError(f"文件不是有效的 Office 文档：{filename}")
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_OFFICE_ENTRIES:
                raise AttachmentError("文件内部条目过多，已拒绝解析")
            total = sum(int(info.file_size or 0) for info in infos)
            if total > MAX_OFFICE_UNCOMPRESSED_BYTES:
                raise AttachmentError("文件解压后体积超过 200MB 限制，已拒绝解析")
    except AttachmentError:
        raise
    except zipfile.BadZipFile as exc:
        raise AttachmentError(f"文件不是有效的 Office 文档：{filename}") from exc


def _parse_table(filename: str, content: bytes) -> dict[str, Any]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".xlsx":
        _guard_zip_bomb(filename, content)
    if suffix in {".xlsx", ".xls"}:
        # 只读入上限 + 1 行，超限直接拒绝，避免超大表格把内存吃满
        dataframe = pd.read_excel(io.BytesIO(content), nrows=MAX_TABLE_ROWS + 1)
    else:
        text = _decode_text(content)
        separator = "\t" if suffix == ".tsv" else None
        dataframe = pd.read_csv(
            io.StringIO(text), sep=separator, engine="python", nrows=MAX_TABLE_ROWS + 1
        )

    dataframe = dataframe.dropna(how="all")
    if len(dataframe) > MAX_TABLE_ROWS:
        raise AttachmentError(f"表格超过 {MAX_TABLE_ROWS} 行限制，请拆分后上传")
    columns = [str(column) for column in dataframe.columns]
    preview = dataframe.head(MAX_PREVIEW_ROWS).astype(object)
    rows = [
        {str(key): _jsonable(value) for key, value in row.items()}
        for row in preview.to_dict(orient="records")
    ]
    csv_full = dataframe.to_csv(index=False)
    text, visible, over_limit = _build_table_text_from_csv(
        columns,
        len(dataframe),
        csv_full,
        row_limit=MAX_TABLE_TEXT_ROWS,
        token_budget=None,
    )
    text, truncated = _truncate(text, MAX_TABLE_PREVIEW_CHARS)
    return {
        "kind": "table",
        "columns": columns,
        "rows": rows,
        "row_count": int(len(dataframe)),
        "text": text,
        "truncated": truncated or over_limit or visible < len(dataframe),
        "_table_csv": csv_full,
    }


def _parse_pdf(content: bytes) -> dict[str, Any]:
    reader = PdfReader(io.BytesIO(content))
    if len(reader.pages) > MAX_PDF_PAGES:
        raise AttachmentError(f"PDF 超过 {MAX_PDF_PAGES} 页限制，请拆分后上传")
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    text, truncated = _truncate("\n\n".join(page for page in pages if page))
    return {
        "kind": "text",
        "columns": [],
        "rows": [],
        "row_count": 0,
        "text": text,
        "truncated": truncated,
    }


def _parse_docx(content: bytes, filename: str = "") -> dict[str, Any]:
    _guard_zip_bomb(filename or "document.docx", content)
    document = Document(io.BytesIO(content))
    parts = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    text, truncated = _truncate("\n".join(parts))
    return {
        "kind": "text",
        "columns": [],
        "rows": [],
        "row_count": 0,
        "text": text,
        "truncated": truncated,
    }


# 视觉解析的图片 token 预估（实际以网关返回 usage 为准；缺失时用于预算截断与计费兜底）
VISION_IMAGE_EST_TOKENS = 1200


def _vision_usage_dict(usage: Any) -> dict[str, int]:
    prompt = max(0, int(getattr(usage, "prompt_tokens", 0) or 0)) if usage is not None else 0
    completion = (
        max(0, int(getattr(usage, "completion_tokens", 0) or 0)) if usage is not None else 0
    )
    total = max(0, int(getattr(usage, "total_tokens", 0) or 0)) if usage is not None else 0
    if total <= 0:
        total = prompt + completion
    elif prompt + completion < total:
        # 部分网关只给 total_tokens：差额归入 completion，保证 prompt+completion 可核对
        completion += total - (prompt + completion)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def _vision_extract(
    content: bytes, mime_type: str, usage_sink: dict[str, Any] | None = None
) -> str:
    settings = get_settings()
    profile = vision_model_profile(settings)
    base_url = str((profile or {}).get("base_url") or "").strip()
    api_key = str((profile or {}).get("api_key") or "").strip()
    model = str((profile or {}).get("model") or "").strip()
    if not (base_url and api_key and model):
        raise AttachmentError(
            "未配置视觉模型：请在「AI 模型配置 - 模型角色」中选择视觉模型，"
            "或设置 VISION_MODEL 环境变量"
        )

    from app.core.credits import clamp_credit_weight

    weight = clamp_credit_weight((profile or {}).get("credit_weight"))
    raw_name = str((profile or {}).get("name") or "").strip()
    model_label = raw_name if raw_name and raw_name != "vision-env" else model

    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=int((profile or {}).get("timeout_sec") or settings.vision_timeout_sec or 60),
        max_retries=1,
    )
    mime = mime_type or "image/png"
    data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
    prompt_text = (
        "请提取图片中的文字和关键数据，保留表格结构，用 Markdown 输出。"
        "只输出图片中真实存在的信息，不要编造。"
    )
    # 预算估算不要把 base64 算进 prompt 文本 token，用「指令文本 + 图片固定预估」代替
    messages_est = [{"role": "user", "content": prompt_text}]
    # LongCat 等思考模型默认会把 max_tokens 全部耗在 reasoning 上，正文返回 null；
    # 视觉抽取是纯转写任务，关闭思考并留足正文预算，否则宽表格图片必然解析失败。
    thinking_off = "longcat" in str(model).lower()
    text = ""
    for max_tokens in (3000, 6000):
        capped = llm_budget.cap_max_tokens(
            messages_est,
            weight,
            max_tokens,
            extra_prompt_tokens=VISION_IMAGE_EST_TOKENS,
        )
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "temperature": 0,
            "max_tokens": int(capped or max_tokens),
        }
        if thinking_off:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        response = client.chat.completions.create(**kwargs)
        text = (response.choices[0].message.content or "").strip()
        usage = _vision_usage_dict(getattr(response, "usage", None))
        if usage["total_tokens"] <= 0:
            # 网关未返回 usage：按指令 + 图片固定预估 + 实际输出估算，避免整次解析零扣费
            usage["prompt_tokens"] = (
                llm_budget.estimate_text_tokens(prompt_text) + VISION_IMAGE_EST_TOKENS
            )
            usage["completion_tokens"] = (
                max(0, llm_budget.estimate_text_tokens(text) - 1) if text else 0
            )
            usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        llm_budget.record_turn_usage(usage, weight)
        if usage_sink is not None:
            usage_sink["prompt_tokens"] = (
                int(usage_sink.get("prompt_tokens", 0) or 0) + usage["prompt_tokens"]
            )
            usage_sink["completion_tokens"] = (
                int(usage_sink.get("completion_tokens", 0) or 0) + usage["completion_tokens"]
            )
            usage_sink["total_tokens"] = (
                int(usage_sink.get("total_tokens", 0) or 0) + usage["total_tokens"]
            )
            usage_sink["model"] = model_label
            usage_sink["model_id"] = model
            usage_sink["weight"] = weight
        if text:
            break
        # 非思考模型可能是输出预算不足；思考模型关闭后仍为空则不再重复烧 token
        if thinking_off:
            break
    if not text:
        raise AttachmentError("视觉模型返回空内容")
    return text


def _parse_image(
    content: bytes,
    mime_type: str,
    filename: str = "",
    usage_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mime = mime_type if mime_type.startswith("image/") else ""
    if not mime:
        mime = mimetypes.guess_type(filename)[0] or "image/png"
    if usage_sink is None:
        text, truncated = _truncate(_vision_extract(content, mime))
    else:
        text, truncated = _truncate(_vision_extract(content, mime, usage_sink))
    return {
        "kind": "image",
        "columns": [],
        "rows": [],
        "row_count": 0,
        "text": text,
        "truncated": truncated,
    }


def promote_to_table(file_id: str, owner_id: str = "") -> dict[str, Any]:
    """把已上传的表格附件（全量 CSV 旁路）一键导入为可 SQL 查询的 imp_ 数据表。

    仅限 kind=table 且带旁路文件的附件；校验上传者归属；重复导入覆盖同表。
    """
    record = get_attachment(file_id)
    if not record:
        raise AttachmentError("附件不存在或已过期，请重新上传")
    record_owner = str(record.get("owner_id") or "")
    if record_owner and owner_id and record_owner != owner_id:
        raise AttachmentError("无权操作该附件")
    if record.get("kind") != "table" or not record.get("table_sidecar"):
        raise AttachmentError("仅表格附件支持导入为数据表")
    csv_text = _read_table_sidecar(file_id)
    if not csv_text:
        raise AttachmentError("附件全量数据已过期，请重新上传表格")
    from app.core import data_import

    filename = str(record.get("filename") or "attachment.csv")
    result = data_import.import_table(
        filename,
        csv_text.encode("utf-8"),
        table_name=f"imp_att_{file_id}",
        display_name=f"{filename}（附件表）"[:128],
        replace=True,
    )
    return {
        "file_id": file_id,
        "filename": filename,
        "table_name": result["table_name"],
        "display_name": result["display_name"],
        "row_count": result["row_count"],
        "columns": result.get("columns", []),
    }


def parse_upload(
    filename: str,
    content: bytes,
    mime_type: str = "",
    owner_id: str = "",
    usage_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """解析上传文件并登记附件；owner_id 为上传者（登录用户 ID），用于后续访问校验。

    usage_sink 不为空时，图片视觉解析会把累计 usage（prompt/completion/total、model、weight）
    写入该字典，供调用方按实际用量结算积分。
    """
    if not content:
        raise AttachmentError("文件内容为空")
    if len(content) > MAX_FILE_BYTES:
        raise AttachmentError(f"文件超过 {MAX_FILE_BYTES // (1024 * 1024)}MB 限制")

    suffix = Path(filename or "").suffix.lower()
    try:
        if suffix in TABLE_EXTENSIONS:
            parsed = _parse_table(filename, content)
        elif suffix in TEXT_EXTENSIONS:
            text, truncated = _truncate(_decode_text(content))
            parsed = {
                "kind": "text",
                "columns": [],
                "rows": [],
                "row_count": 0,
                "text": text,
                "truncated": truncated,
            }
        elif suffix == ".pdf":
            parsed = _parse_pdf(content)
        elif suffix == ".docx":
            parsed = _parse_docx(content, filename)
        elif suffix in IMAGE_EXTENSIONS:
            parsed = _parse_image(content, mime_type, filename, usage_sink=usage_sink)
        else:
            raise AttachmentError(f"暂不支持的文件类型：{suffix or filename}")
    except (AttachmentError, TurnBudgetExceeded):
        raise
    except Exception as exc:
        raise AttachmentError(f"文件解析失败：{exc}") from exc

    record = {
        "file_id": f"f_{uuid.uuid4().hex[:12]}",
        "filename": filename or "unnamed",
        "size": len(content),
        "owner_id": str(owner_id or ""),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        **parsed,
    }
    table_csv = record.pop("_table_csv", None)
    if table_csv is not None:
        record["table_sidecar"] = True
    # 先登记记录再写旁路文件：put_attachment 内部会清理无主旁路文件，顺序反了会把刚落盘的表格删掉
    put_attachment(record)
    if table_csv is not None:
        # 全量表格另存 gzip 旁路文件：正文只带前 1000 行，用户要求时再按需读取更多/全部行
        _write_table_sidecar(record["file_id"], table_csv)
    return record


def _truncate_to_tokens(
    text: str, max_tokens: int, suffix: str = "\n\n_（内容过长，已截断）_"
) -> tuple[str, bool]:
    """按 token 预算截断文本（中文按 1 token/字、ASCII 按 4 字符/token 保守估算）。"""
    text = text or ""
    max_tokens = max(1, int(max_tokens))
    if llm_budget.estimate_text_tokens(text) <= max_tokens:
        return text, False
    reserve = llm_budget.estimate_text_tokens(suffix)
    budget = max(1, max_tokens - reserve)
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if llm_budget.estimate_text_tokens(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + suffix, True


def _build_table_text_from_csv(
    columns: list[str],
    total: int,
    csv_text: str,
    *,
    row_limit: int,
    offset: int = 0,
    token_budget: int | None = None,
    default_limit: int = MAX_TABLE_TEXT_ROWS,
) -> tuple[str, int, bool]:
    """按起始行 / 行数上限 / token 预算裁剪表格 CSV，返回 (文本, 实际提供行数, 是否没给全)。

    文本开头的说明行会明确告知「本次提供第几行到第几行 / 是否受限 / 如何继续读取」，模型据此提醒用户。
    """
    csv_text = (csv_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line for line in csv_text.split("\n") if line != ""]
    data_lines = lines[1:]
    total = max(total, len(data_lines))
    offset = max(0, min(int(offset), len(data_lines)))
    take = max(0, min(len(data_lines) - offset, int(row_limit), MAX_TABLE_ROWS))
    included: list[str] = []
    if token_budget is None:
        included = data_lines[offset : offset + take]
    else:
        header_estimate = llm_budget.estimate_text_tokens(
            f"列：{', '.join(columns)}\n总行数：{total}\n说明："
        ) + 200  # 给说明行预留
        used = header_estimate
        for line in data_lines[offset : offset + take]:
            cost = llm_budget.estimate_text_tokens(line) + 1
            if used + cost > token_budget:
                break
            included.append(line)
            used += cost
    visible = len(included)
    covered_all = offset == 0 and visible >= total
    clamped_rows = visible < take
    if covered_all:
        note = f"本次提供全部 {total} 行。"
    else:
        if offset == 0:
            head = f"本次提供前 {visible} 行"
        else:
            head = f"本次提供第 {offset + 1}-{offset + visible} 行"
        if clamped_rows:
            reason = "受单次上下文长度限制"
        elif take == default_limit and offset == 0:
            reason = f"默认每次最多读取前 {default_limit} 行"
        else:
            reason = "已按要求读取"
        note = f"{head}（{reason}），共 {total} 行；结论只基于可见行。"
        next_start = offset + visible + 1
        if next_start <= total:
            next_end = min(total, offset + visible + max(visible, default_limit))
            note += f"如需继续读取，请回复「读取全部」或「读取 {next_start}-{next_end} 行」。"
    body = "\n".join(included)
    text = f"列：{', '.join(columns)}\n总行数：{total}\n说明：{note}\n\n{body}".rstrip()
    return text, visible, not covered_all


_ROW_RANGE_RE = re.compile(r"第?\s*(\d{1,6})\s*(?:到|至|-|~|—)\s*(\d{1,6})\s*(?:行|条)")
_ROW_NUM_RE = re.compile(r"(?<!第)(\d{1,6})\s*(?:行|条)")
_ALL_ROWS_RE = re.compile(
    r"(全部|所有|全量|完整|整个)\s*(行|数据|记录|表格|表|内容|明细)"
    r"|(读取|读|看|展示|提供|分析|打开)\s*(全部|所有|全量|完整)"
    r"|全表|所有行|全部行|读取全部|读全部|看全部"
)
_MORE_ROWS_RE = re.compile(
    r"(读取|读|看|展示|提供|分析|展开)\s*(更多|剩余|后续|后面)"
    r"|更多(行|数据|记录|明细|内容)|继续(读|看|往下)|接着(读|看)|往后读"
)


def _requested_row_window(question: str) -> tuple[int, int | None, bool]:
    """从用户问题里识别读取行数意图，返回 (起始行 offset, 读取行数 limit, 是否扩展预算)。

    未提到时返回 (0, None, False)，按默认前 1000 行读取；
    「读取全部 / 更多」返回 (0, MAX_TABLE_ROWS, True)；
    「读取 N 行」返回 (0, N, True)；
    「读取 1001-2000 行」返回 (1000, 1000, True)。
    """
    q = (question or "").strip()
    if not q:
        return 0, None, False
    range_match = _ROW_RANGE_RE.search(q)
    if range_match:
        start, end = int(range_match.group(1)), int(range_match.group(2))
        if start > 0 and end >= start:
            offset = start - 1
            limit = min(end - start + 1, MAX_TABLE_ROWS)
            return offset, max(1, limit), True
    match = _ROW_NUM_RE.search(q)
    if match:
        requested = int(match.group(1))
        if requested > 0:
            return 0, max(1, min(requested, MAX_TABLE_ROWS)), True
    if _ALL_ROWS_RE.search(q) or _MORE_ROWS_RE.search(q):
        return 0, MAX_TABLE_ROWS, True
    return 0, None, False


def _context_token_budget(expanded: bool) -> int:
    window = max(2048, active_context_window(get_settings()))
    if expanded:
        return max(4000, min(EXPANDED_ATTACHMENT_TOKENS_CAP, int(window * 0.42)))
    return max(3000, min(DEFAULT_ATTACHMENT_TOKENS_CAP, int(window * 0.20)))


def build_attachment_context(
    attachment_ids: list[str], owner_id: str = "", question: str = ""
) -> tuple[str, list[str]]:
    """把缓存的附件拼成一段上下文，返回 (context, 文件名列表)。

    附件绑定了上传者（owner_id）时，只允许上传者本人引用；历史无 owner 的附件保持兼容。
    表格默认带前 MAX_TABLE_TEXT_ROWS（1000）行；用户在问题中要求「读取全部 / 更多 / 读取 N 行」
    时放宽到全量行数与更大的上下文 token 预算（实际仍受模型上下文窗口限制，并明确告知读取范围）。
    """
    requested_offset, requested_rows, expanded = _requested_row_window(question)
    total_budget = _context_token_budget(expanded)
    share = max(1500, total_budget // max(1, len(attachment_ids)))
    items: list[str] = []
    names: list[str] = []
    for file_id in attachment_ids:
        record = get_attachment(file_id)
        if not record:
            raise AttachmentError(f"附件不存在或已过期：{file_id}")
        record_owner = str(record.get("owner_id") or "")
        if record_owner and owner_id and record_owner != owner_id:
            # 不区分「不存在」与「无权限」，避免探测他人附件 ID
            raise AttachmentError(f"附件不存在或已过期：{file_id}")
        names.append(str(record["filename"]))
        row_count = int(record.get("row_count") or 0)
        table_csv = (
            _read_table_sidecar(file_id)
            if record.get("kind") == "table" and record.get("table_sidecar")
            else None
        )
        if table_csv:
            table_text, _visible, _limited = _build_table_text_from_csv(
                list(record.get("columns") or []),
                row_count,
                table_csv,
                row_limit=requested_rows or MAX_TABLE_TEXT_ROWS,
                offset=requested_offset,
                token_budget=share,
                default_limit=MAX_TABLE_TEXT_ROWS,
            )
            items.append(f"### {record['filename']}（table，共 {row_count} 行）\n{table_text}")
        else:
            row_info = f"，{row_count} 行" if row_count else ""
            item = f"### {record['filename']}（{record['kind']}{row_info}）\n{record['text']}"
            item, _ = _truncate_to_tokens(item, share)
            items.append(item)
    context, _ = _truncate_to_tokens(
        "\n\n".join(items), total_budget, "\n\n_（附件总内容过长，已截断）_"
    )
    return context, names
