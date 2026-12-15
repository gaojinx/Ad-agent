"""附件解析：文本、表格、PDF、Word 与图片。

图片通过 OpenAI 兼容的视觉模型解析；解析结果（不含原始文件字节）内存缓存
+ 落盘到 config/attachments/，进程重启后按 file_id 仍可读取，TTL 到期清理。
"""

from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from docx import Document
from openai import OpenAI
from pypdf import PdfReader

from app.config import BASE_DIR, get_settings, vision_model_profile

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 20000
MAX_CONTEXT_CHARS = 24000
MAX_PREVIEW_ROWS = 50
# UI 表格预览只取前 50 行；给模型的文本可以多带一些行，避免几十行的表被无谓截断。
MAX_TABLE_TEXT_ROWS = 500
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


def _purge_store_locked(now: float) -> None:
    """清掉过期与超额的落盘附件；目录不可访问时静默跳过。"""
    if not STORE_DIR.exists():
        return
    kept: list[tuple[float, Path]] = []
    for path in STORE_DIR.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if not isinstance(record, dict) or _expired(_record_age_sec(record, now)):
            path.unlink(missing_ok=True)
            continue
        kept.append((now - _record_age_sec(record, now), path))
    for _, path in sorted(kept, reverse=True)[MAX_ATTACHMENTS:]:
        path.unlink(missing_ok=True)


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
                _store_path(file_id).unlink(missing_ok=True)
                return None
            return record
    # 内存未命中（如进程重启）：从落盘记录恢复，同样受 TTL 约束
    record = _read_store(file_id)
    if not record:
        return None
    if _expired(_record_age_sec(record, time.time())):
        _store_path(file_id).unlink(missing_ok=True)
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


def _parse_table(filename: str, content: bytes) -> dict[str, Any]:
    suffix = Path(filename).suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        dataframe = pd.read_excel(io.BytesIO(content))
    else:
        text = _decode_text(content)
        separator = "\t" if suffix == ".tsv" else None
        dataframe = pd.read_csv(io.StringIO(text), sep=separator, engine="python")

    dataframe = dataframe.dropna(how="all")
    columns = [str(column) for column in dataframe.columns]
    preview = dataframe.head(MAX_PREVIEW_ROWS).astype(object)
    rows = [
        {str(key): _jsonable(value) for key, value in row.items()}
        for row in preview.to_dict(orient="records")
    ]
    csv_preview = dataframe.head(MAX_TABLE_TEXT_ROWS).to_csv(index=False)
    preview_note = ""
    if len(dataframe) > MAX_TABLE_TEXT_ROWS:
        preview_note = (
            f"（仅包含前 {MAX_TABLE_TEXT_ROWS} 行，共 {len(dataframe)} 行；"
            "结论只基于可见行）\n"
        )
    full_text = (
        f"列：{', '.join(columns)}\n总行数：{len(dataframe)}\n{preview_note}\n{csv_preview}"
    )
    text, truncated = _truncate(full_text)
    return {
        "kind": "table",
        "columns": columns,
        "rows": rows,
        "row_count": int(len(dataframe)),
        "text": text,
        "truncated": truncated or len(dataframe) > MAX_TABLE_TEXT_ROWS,
    }


def _parse_pdf(content: bytes) -> dict[str, Any]:
    reader = PdfReader(io.BytesIO(content))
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


def _parse_docx(content: bytes) -> dict[str, Any]:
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


def _vision_extract(content: bytes, mime_type: str) -> str:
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

    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=int((profile or {}).get("timeout_sec") or settings.vision_timeout_sec or 60),
        max_retries=1,
    )
    mime = mime_type or "image/png"
    data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
    # LongCat 等思考模型默认会把 max_tokens 全部耗在 reasoning 上，正文返回 null；
    # 视觉抽取是纯转写任务，关闭思考并留足正文预算，否则宽表格图片必然解析失败。
    thinking_off = "longcat" in str(model).lower()
    text = ""
    for max_tokens in (3000, 6000):
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "请提取图片中的文字和关键数据，保留表格结构，用 Markdown 输出。"
                                "只输出图片中真实存在的信息，不要编造。"
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        if thinking_off:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        response = client.chat.completions.create(**kwargs)
        text = (response.choices[0].message.content or "").strip()
        if text:
            break
        # 非思考模型可能是输出预算不足；思考模型关闭后仍为空则不再重复烧 token
        if thinking_off:
            break
    if not text:
        raise AttachmentError("视觉模型返回空内容")
    return text


def _parse_image(content: bytes, mime_type: str, filename: str = "") -> dict[str, Any]:
    mime = mime_type if mime_type.startswith("image/") else ""
    if not mime:
        mime = mimetypes.guess_type(filename)[0] or "image/png"
    text, truncated = _truncate(_vision_extract(content, mime))
    return {
        "kind": "image",
        "columns": [],
        "rows": [],
        "row_count": 0,
        "text": text,
        "truncated": truncated,
    }


def parse_upload(filename: str, content: bytes, mime_type: str = "") -> dict[str, Any]:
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
            parsed = _parse_docx(content)
        elif suffix in IMAGE_EXTENSIONS:
            parsed = _parse_image(content, mime_type, filename)
        else:
            raise AttachmentError(f"暂不支持的文件类型：{suffix or filename}")
    except AttachmentError:
        raise
    except Exception as exc:
        raise AttachmentError(f"文件解析失败：{exc}") from exc

    record = {
        "file_id": f"f_{uuid.uuid4().hex[:12]}",
        "filename": filename or "unnamed",
        "size": len(content),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        **parsed,
    }
    put_attachment(record)
    return record


def build_attachment_context(attachment_ids: list[str]) -> tuple[str, list[str]]:
    """把缓存的附件拼成一段上下文，返回 (context, 文件名列表)。"""
    items: list[str] = []
    names: list[str] = []
    for file_id in attachment_ids:
        record = get_attachment(file_id)
        if not record:
            raise AttachmentError(f"附件不存在或已过期：{file_id}")
        names.append(str(record["filename"]))
        row_info = f"，{record['row_count']} 行" if record.get("row_count") else ""
        items.append(
            f"### {record['filename']}（{record['kind']}{row_info}）\n{record['text']}"
        )
    context, _ = _truncate("\n\n".join(items), MAX_CONTEXT_CHARS)
    return context, names
