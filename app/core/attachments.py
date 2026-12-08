"""附件解析：文本、表格、PDF、Word 与图片。

图片通过 OpenAI 兼容的视觉模型解析；文件只在内存中短暂缓存，不落盘。
"""

from __future__ import annotations

import base64
import io
import mimetypes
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

from app.config import get_settings

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 20000
MAX_CONTEXT_CHARS = 24000
MAX_PREVIEW_ROWS = 50
MAX_ATTACHMENTS = 100
ATTACHMENT_TTL_SEC = 1800

TABLE_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".xls"}
TEXT_EXTENSIONS = {".txt", ".md", ".json", ".log"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_lock = threading.Lock()


class AttachmentError(ValueError):
    pass


def _cleanup(now: float) -> None:
    for file_id, (created_at, _) in list(_cache.items()):
        if now - created_at > ATTACHMENT_TTL_SEC:
            _cache.pop(file_id, None)
    while len(_cache) > MAX_ATTACHMENTS:
        _cache.popitem(last=False)


def put_attachment(record: dict[str, Any]) -> None:
    with _lock:
        now = time.time()
        _cache[record["file_id"]] = (now, record)
        _cleanup(now)


def get_attachment(file_id: str) -> dict[str, Any] | None:
    with _lock:
        item = _cache.get(file_id)
        if not item:
            return None
        created_at, record = item
        if time.time() - created_at > ATTACHMENT_TTL_SEC:
            _cache.pop(file_id, None)
            return None
        return record


def clear() -> None:
    with _lock:
        _cache.clear()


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
    csv_preview = dataframe.head(MAX_PREVIEW_ROWS).to_csv(index=False)
    preview_note = ""
    if len(dataframe) > MAX_PREVIEW_ROWS:
        preview_note = (
            f"（仅包含前 {MAX_PREVIEW_ROWS} 行预览，共 {len(dataframe)} 行；"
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
        "truncated": truncated or len(dataframe) > MAX_PREVIEW_ROWS,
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
    base_url = settings.vision_base_url or settings.llm_base_url
    api_key = settings.vision_api_key or settings.llm_api_key
    model = settings.vision_model
    if not (base_url and api_key and model):
        raise AttachmentError(
            "未配置视觉模型：请设置 VISION_MODEL；"
            "VISION_BASE_URL / VISION_API_KEY 留空时复用 LLM 配置"
        )

    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=settings.vision_timeout_sec,
        max_retries=1,
    )
    mime = mime_type or "image/png"
    data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
    response = client.chat.completions.create(
        model=model,
        messages=[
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
        temperature=0,
        max_tokens=1200,
    )
    text = (response.choices[0].message.content or "").strip()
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
