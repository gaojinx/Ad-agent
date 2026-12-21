"""附件解析：文本、表格、PDF、Word、图片与短视频。

图片与短视频通过 OpenAI 兼容的视觉模型解析；解析结果与视觉缓存落盘到
config/attachments/，进程重启后按 file_id 仍可读取，TTL 到期自动清理。
原始视频文件不会落盘；为支持多轮追问按新问题重新识别，图片会压缩为长边不超过
2048px 的 JPEG 旁路缓存，视频关键帧会压缩为 gzip JSON 旁路缓存，随附件保存并受
同一 TTL、数量上限与总容量 LRU 上限约束。首次完整识别保留在 visual_base_text，
后续追问的补充观察按问题去重追加到 visual_notes（最多保留 4 条）。
"""

from __future__ import annotations

import base64
import contextvars
import gzip
import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from docx import Document
from openai import OpenAI
from PIL import Image
from pypdf import PdfReader

from app.config import BASE_DIR, active_context_window, get_settings, vision_model_profile
from app.core import llm_budget
from app.core.llm_budget import TurnBudgetExceeded
from app.core.video_reader import (
    MAX_VIDEO_FILE_BYTES,
    VIDEO_EXTENSIONS,
    VideoError,
    analyze_video,
    format_duration,
    select_frames_for_question,
    summarize_video_frames,
)
from app.core.vision_prompt import build_vision_focus

logger = logging.getLogger(__name__)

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
# 附件目录总容量上限（含表格旁路、图片/视频视觉缓存）；超出按最近使用时间 LRU 淘汰。
MAX_STORE_BYTES = max(int(os.getenv("ATTACHMENT_MAX_BYTES", str(512 * 1024 * 1024))), 1)
# 图片视觉缓存长边上限（压缩为 JPEG，减少磁盘与重识别 token 开销）。
MAX_VISUAL_IMAGE_SIDE = 2048
# 每个附件最多保留几条「按追问补充识别」笔记（首次完整识别另存，不覆盖）。
MAX_VISUAL_NOTES = 4
MAX_VISUAL_NOTE_CHARS = 1600
VISUAL_RECHECK_WORKERS = 3

TABLE_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".xls"}
TEXT_EXTENSIONS = {".txt", ".md", ".json", ".log"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_lock = threading.Lock()

# 解析结果的落盘目录：位于 agent_config 卷内，容器重建后附件仍可用
STORE_DIR = BASE_DIR / "config" / "attachments"


class AttachmentError(ValueError):
    pass


_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _valid_file_id(file_id: str) -> bool:
    return bool(_FILE_ID_RE.fullmatch(str(file_id or "")))


def _store_path(file_id: str) -> Path:
    return STORE_DIR / f"{file_id}.json"


def _record_age_sec(record: dict[str, Any], now: float) -> float:
    try:
        created = datetime.fromisoformat(str(record.get("created_at", "")))
        return max(now - created.timestamp(), 0.0)
    except ValueError:
        return float("inf")


def _last_used_ts(record: dict[str, Any]) -> float:
    """LRU 排序用的最近使用时间：优先访问时间，其次重识别/创建时间。"""
    for key in ("last_accessed_at", "vision_updated_at", "created_at"):
        raw = str(record.get(key) or "").strip()
        if not raw:
            continue
        try:
            return datetime.fromisoformat(raw).timestamp()
        except ValueError:
            continue
    return 0.0


def _touch_record(record: dict[str, Any]) -> None:
    record["last_accessed_at"] = datetime.now().isoformat(timespec="seconds")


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


def _visual_image_path(file_id: str) -> Path:
    """图片视觉缓存：仅用于多轮追问时按新问题重新识别，随附件 TTL 清理。"""
    return STORE_DIR / f"{file_id}.img"


def _visual_frames_path(file_id: str) -> Path:
    """视频关键帧视觉缓存（gzip JSON）：原始视频不落盘，只保留压缩关键帧。"""
    return STORE_DIR / f"{file_id}.frames.gz"


def _write_visual_image(file_id: str, content: bytes) -> bool:
    try:
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        target = _visual_image_path(file_id)
        tmp_path = target.with_suffix(".tmp")
        tmp_path.write_bytes(content)
        tmp_path.replace(target)
        return True
    except OSError:
        return False


def _compress_visual_image(content: bytes, mime_type: str) -> tuple[bytes, str]:
    """把缓存原图规范成 JPEG 并限制长边，减少磁盘占用与后续重识别 token。"""
    fallback_mime = mime_type or "image/png"
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.seek(0)
            if image.mode in ("RGBA", "LA", "P"):
                rgba = image.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                normalized = canvas
            else:
                normalized = image.convert("RGB")
            width, height = normalized.size
            longest = max(width, height)
            if longest > MAX_VISUAL_IMAGE_SIDE:
                scale = MAX_VISUAL_IMAGE_SIDE / float(longest)
                normalized = normalized.resize(
                    (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
                    Image.Resampling.LANCZOS,
                )
            buffer = io.BytesIO()
            normalized.save(buffer, format="JPEG", quality=85, optimize=True)
            compressed = buffer.getvalue()
            return (compressed, "image/jpeg") if compressed else (content, fallback_mime)
    except Exception as exc:  # noqa: BLE001 - 异常图片保留原图，交给视觉模型处理
        logger.warning("图片视觉缓存压缩失败，保留原图：%s", exc)
        return content, fallback_mime


def _read_visual_image(file_id: str) -> bytes | None:
    try:
        return _visual_image_path(file_id).read_bytes()
    except OSError:
        return None


def _write_visual_frames(file_id: str, frames: list[tuple[float, bytes]]) -> bool:
    if not frames:
        return False
    try:
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        target = _visual_frames_path(file_id)
        tmp_path = target.with_suffix(".tmp")
        payload = {
            "frames": [
                {"t": round(float(ts), 3), "b64": base64.b64encode(jpeg).decode("ascii")}
                for ts, jpeg in frames
            ]
        }
        with gzip.open(tmp_path, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        tmp_path.replace(target)
        return True
    except OSError:
        return False


def _read_visual_frames(file_id: str) -> list[tuple[float, bytes]] | None:
    try:
        with gzip.open(_visual_frames_path(file_id), "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        frames: list[tuple[float, bytes]] = []
        for item in payload.get("frames") or []:
            raw = base64.b64decode(str(item.get("b64") or ""), validate=False)
            if raw:
                frames.append((float(item.get("t") or 0.0), raw))
        return frames or None
    except (OSError, EOFError, ValueError, json.JSONDecodeError, TypeError):
        return None


def _question_hash(question: str) -> str:
    normalized = " ".join(str(question or "").split()).lower()[:800]
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()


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
    _visual_image_path(file_id).unlink(missing_ok=True)
    _visual_frames_path(file_id).unlink(missing_ok=True)


def _attachment_bytes(file_id: str) -> int:
    total = 0
    for path in (
        _store_path(file_id),
        _table_sidecar_path(file_id),
        _visual_image_path(file_id),
        _visual_frames_path(file_id),
    ):
        try:
            total += path.stat().st_size
        except OSError:
            continue
    return total


def _purge_store_locked(now: float) -> None:
    """清掉过期、超额或超过总容量的落盘附件；目录不可访问时静默跳过。"""
    if not STORE_DIR.exists():
        return
    kept: list[tuple[float, str, Path]] = []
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
        cached = _cache.get(path.stem)
        lru_record = cached[1] if cached else record
        kept.append((_last_used_ts(lru_record), path.stem, path))
    # 最近使用的排在前面，超过数量上限时淘汰最久未使用的
    kept.sort(key=lambda item: item[0], reverse=True)
    for _, file_id, path in kept[MAX_ATTACHMENTS:]:
        live_ids.discard(file_id)
        _cache.pop(file_id, None)
        path.unlink(missing_ok=True)
    kept = kept[:MAX_ATTACHMENTS]
    # 总容量上限：按 LRU 淘汰最久未使用的附件（至少保留最新 1 份）
    total_bytes = sum(_attachment_bytes(file_id) for _, file_id, _ in kept)
    while total_bytes > MAX_STORE_BYTES and len(kept) > 1:
        _, file_id, path = kept.pop()
        total_bytes -= _attachment_bytes(file_id)
        live_ids.discard(file_id)
        _cache.pop(file_id, None)
        path.unlink(missing_ok=True)
    # 清理没有对应 json 的孤儿旁路文件（过期/超额记录被删后的残留）
    for sidecar in STORE_DIR.glob("*.table.gz"):
        if sidecar.name.removesuffix(".table.gz") not in live_ids:
            sidecar.unlink(missing_ok=True)
    for sidecar in STORE_DIR.glob("*.img"):
        if sidecar.name.removesuffix(".img") not in live_ids:
            sidecar.unlink(missing_ok=True)
    for sidecar in STORE_DIR.glob("*.frames.gz"):
        if sidecar.name.removesuffix(".frames.gz") not in live_ids:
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
    _touch_record(record)
    with _lock:
        now = time.time()
        _cache[record["file_id"]] = (now, record)
        _cache.move_to_end(record["file_id"])
        _cleanup(now)
    _write_store(record)


def get_attachment(file_id: str) -> dict[str, Any] | None:
    clean_id = str(file_id or "").strip()
    if not _valid_file_id(clean_id):
        return None
    file_id = clean_id
    with _lock:
        item = _cache.get(file_id)
        if item:
            created_at, record = item
            if _expired(time.time() - created_at):
                _cache.pop(file_id, None)
                _remove_attachment_files(file_id)
                return None
            _touch_record(record)
            _cache.move_to_end(file_id)
            return record
    # 内存未命中（如进程重启）：从落盘记录恢复，同样受 TTL 约束
    record = _read_store(file_id)
    if not record:
        return None
    if _expired(_record_age_sec(record, time.time())):
        _remove_attachment_files(file_id)
        return None
    _touch_record(record)
    with _lock:
        _cache[file_id] = (time.time(), record)
        _cache.move_to_end(file_id)
        _cleanup(time.time())
    return record


def clear() -> None:
    with _lock:
        _cache.clear()
    for pattern in ("*.json", "*.table.gz", "*.img", "*.frames.gz"):
        for path in STORE_DIR.glob(pattern):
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
    content: bytes,
    mime_type: str,
    usage_sink: dict[str, Any] | None = None,
    question: str = "",
    conversation_context: str = "",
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
    focus = build_vision_focus(question, conversation_context)
    prompt_text = (
        (f"{focus}\n\n" if focus else "")
        + "请提取图片中的文字和关键数据，保留表格结构，用 Markdown 输出。"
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
        try:
            response = client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 上游异常统一转为可展示中文提示，避免透出内部信息
            raise AttachmentError(
                "视觉模型调用失败，请检查模型配置、额度或稍后重试"
            ) from exc
        try:
            text = (response.choices[0].message.content or "").strip()
        except Exception as exc:  # noqa: BLE001 - 部分网关返回空 choices
            raise AttachmentError("视觉模型返回格式异常，请稍后重试") from exc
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
    question: str = "",
    conversation_context: str = "",
) -> dict[str, Any]:
    mime = mime_type if mime_type.startswith("image/") else ""
    if not mime:
        mime = mimetypes.guess_type(filename)[0] or "image/png"
    if usage_sink is None:
        text, truncated = _truncate(
            _vision_extract(
                content,
                mime,
                question=question,
                conversation_context=conversation_context,
            )
        )
    else:
        text, truncated = _truncate(
            _vision_extract(
                content,
                mime,
                usage_sink,
                question=question,
                conversation_context=conversation_context,
            )
        )
    return {
        "kind": "image",
        "columns": [],
        "rows": [],
        "row_count": 0,
        "text": text,
        "truncated": truncated,
        "_visual_image": content,
        "_visual_mime": mime,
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


def _register_parsed(
    filename: str,
    size: int,
    owner_id: str,
    parsed: dict[str, Any],
    vision_question: str = "",
) -> dict[str, Any]:
    record = {
        "file_id": f"f_{uuid.uuid4().hex[:12]}",
        "filename": filename or "unnamed",
        "size": size,
        "owner_id": str(owner_id or ""),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        **parsed,
    }
    table_csv = record.pop("_table_csv", None)
    if table_csv is not None:
        record["table_sidecar"] = True
    visual_image = record.pop("_visual_image", None)
    visual_mime = str(record.pop("_visual_mime", "") or "")
    visual_frames = record.pop("_visual_frames", None)
    # 先登记记录再写旁路文件：put_attachment 内部会清理无主旁路文件，顺序反了会把刚落盘的表格删掉
    put_attachment(record)
    file_id = record["file_id"]
    if table_csv is not None:
        # 全量表格另存 gzip 旁路文件：正文只带前 1000 行，用户要求时再按需读取更多/全部行
        _write_table_sidecar(file_id, table_csv)
    visual_cached = False
    if isinstance(visual_image, bytes) and visual_image:
        cached_image, cached_mime = _compress_visual_image(visual_image, visual_mime or "image/png")
        visual_cached = _write_visual_image(file_id, cached_image)
        if visual_cached:
            record["visual_cache"] = "image"
            if cached_mime:
                record["mime_type"] = cached_mime
            if visual_mime:
                record["original_mime_type"] = visual_mime
    elif visual_frames:
        visual_cached = _write_visual_frames(file_id, visual_frames)
        if visual_cached:
            record["visual_cache"] = "frames"
    if visual_cached:
        record["visual_base_text"] = str(record.get("text") or "")
        record["visual_notes"] = []
        record["vision_question_hash"] = _question_hash(vision_question)
        record["vision_rounds"] = 1
        put_attachment(record)
    return record


def parse_video_file(
    filename: str,
    path: Path,
    size: int,
    owner_id: str = "",
    usage_sink: dict[str, Any] | None = None,
    question: str = "",
    conversation_context: str = "",
) -> dict[str, Any]:
    """解析已落临时文件的本地短视频，校验时长后登记附件（不保留原视频）。"""
    if size <= 0:
        raise AttachmentError("文件内容为空")
    if size > MAX_VIDEO_FILE_BYTES:
        raise AttachmentError(f"视频超过 {MAX_VIDEO_FILE_BYTES // (1024 * 1024)}MB 限制")
    frames: list[tuple[float, bytes]] = []
    try:
        parsed = analyze_video(
            filename,
            path,
            usage_sink=usage_sink,
            question=question,
            conversation_context=conversation_context,
            frames_out=frames,
        )
    except VideoError as exc:
        raise AttachmentError(str(exc)) from exc
    except TurnBudgetExceeded:
        raise
    except Exception as exc:
        raise AttachmentError(f"视频解析失败：{exc}") from exc
    if frames:
        parsed["_visual_frames"] = frames
    return _register_parsed(
        filename, size, owner_id, parsed, vision_question=question
    )


def parse_upload(
    filename: str,
    content: bytes,
    mime_type: str = "",
    owner_id: str = "",
    usage_sink: dict[str, Any] | None = None,
    question: str = "",
    conversation_context: str = "",
) -> dict[str, Any]:
    """解析上传文件并登记附件；owner_id 为上传者（登录用户 ID），用于后续访问校验。

    usage_sink 不为空时，图片/视频视觉解析会把累计 usage（prompt/completion/total、model、weight）
    写入该字典，供调用方按实际用量结算积分。
    """
    if not content:
        raise AttachmentError("文件内容为空")
    suffix = Path(filename or "").suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        if len(content) > MAX_VIDEO_FILE_BYTES:
            raise AttachmentError(
                f"视频超过 {MAX_VIDEO_FILE_BYTES // (1024 * 1024)}MB 限制"
            )
        import tempfile

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="adagent_video_", suffix=suffix, delete=False
            ) as handle:
                handle.write(content)
                tmp_path = Path(handle.name)
            return parse_video_file(
                filename,
                tmp_path,
                len(content),
                owner_id=owner_id,
                usage_sink=usage_sink,
                question=question,
                conversation_context=conversation_context,
            )
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    if len(content) > MAX_FILE_BYTES:
        raise AttachmentError(f"文件超过 {MAX_FILE_BYTES // (1024 * 1024)}MB 限制")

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
            parsed = _parse_image(
                content,
                mime_type,
                filename,
                usage_sink=usage_sink,
                question=question,
                conversation_context=conversation_context,
            )
        else:
            raise AttachmentError(f"暂不支持的文件类型：{suffix or filename}")
    except (AttachmentError, TurnBudgetExceeded):
        raise
    except Exception as exc:
        raise AttachmentError(f"文件解析失败：{exc}") from exc

    return _register_parsed(
        filename, len(content), owner_id, parsed, vision_question=question
    )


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


# 明确视觉指向（动作 / 位置 / 字幕 / 画面属性）：命中即触发重识别；
# 弱视觉词（图里 / 文字 / 背景等）遇到数据类问题时会被排除，避免「图里消耗最高」误触发。
_VISUAL_RECHECK_STRONG = re.compile(
    r"放大|重新看|再看看|再看|仔细看|看清|重新识别|识别一下|读一下|念一下|"
    r"字幕|按钮|贴纸|图标|logo|标志|水印|二维码|"
    r"画面|镜头|关键帧|帧|第\s*[0-9一二三四五六七八九十百]+\s*(?:秒|s|帧|张|个)|"
    r"左上|右上|左下|右下|左侧|右侧|顶部|底部|封面|"
    r"颜色|色差|配色|人物|模特|表情|动作|穿搭|服装|发型|"
    r"写(?:了|的)?什么|是什么字|构图|画质",
    re.IGNORECASE,
)
_VISUAL_RECHECK_WEAK = re.compile(
    r"图里|图上|图片中|图片里|视频里|视频中|视频画面|截图|"
    r"文字|标题|背景|场景|开头|结尾|中间|产品|显示",
    re.IGNORECASE,
)
_DATA_QUESTION_RE = re.compile(
    r"消耗|花费|成本|点击|曝光|展示|播放量|转化|线索|ROI|CTR|CVR|CPM|CPL|GMV|销量|收入|"
    r"预算|达成率|环比|同比|占比|排名|最高|最低|多少|哪个计划|哪个渠道|哪条计划|哪个素材|"
    r"总计|合计|平均|均值|总数|明细|报表|数据",
    re.IGNORECASE,
)


def _is_visual_question(question: str) -> bool:
    normalized = " ".join(str(question or "").split()).lower()[:800]
    if not normalized:
        return False
    if _VISUAL_RECHECK_STRONG.search(normalized):
        return True
    if _VISUAL_RECHECK_WEAK.search(normalized) and not _DATA_QUESTION_RE.search(normalized):
        return True
    return False


def _build_visual_history_context(
    history: list[dict[str, Any]] | None, context_summary: str = ""
) -> str:
    parts: list[str] = []
    summary = re.sub(r"\s+", " ", str(context_summary or "")).strip()[:300]
    if summary:
        parts.append(f"更早对话摘要：{summary}")
    lines: list[str] = []
    for item in (history or [])[-4:]:
        if not isinstance(item, dict):
            continue
        role = "用户" if item.get("role") == "user" else "助手"
        content = re.sub(r"\s+", " ", str(item.get("content") or "")).strip()[:220]
        if content:
            lines.append(f"{role}：{content}")
    if lines:
        parts.append("\n".join(lines))
    return "\n".join(parts)[:1600]


def _question_seen_visual(record: dict[str, Any], question: str) -> bool:
    """该问题是否已经识别过（首轮上传问题或历史分轮笔记命中）。"""
    q_hash = _question_hash(question)
    if record.get("vision_question_hash") == q_hash:
        return True
    for note in record.get("visual_notes") or []:
        if isinstance(note, dict) and note.get("question_hash") == q_hash:
            return True
    return False


def _record_has_visual_cache(record: dict[str, Any], file_id: str) -> bool:
    if record.get("kind") == "image" and record.get("visual_cache") == "image":
        return _visual_image_path(file_id).is_file()
    if record.get("kind") == "video" and record.get("visual_cache") == "frames":
        return _visual_frames_path(file_id).is_file()
    return False


def _should_recheck_visual(record: dict[str, Any], question: str) -> bool:
    normalized = " ".join(str(question or "").split()).lower()[:800]
    if not normalized or not _is_visual_question(normalized):
        return False
    if record.get("kind") not in {"image", "video"}:
        return False
    if record.get("visual_cache") not in {"image", "frames"}:
        return False
    # 与首轮或历史某一轮使用的问题相同：直接复用已保留的识别笔记，不重复调用模型
    if _question_seen_visual(record, normalized):
        return False
    return True


def has_pending_visual_recheck(
    file_ids: list[str] | None, owner_id: str = "", question: str = ""
) -> bool:
    """只判断本轮是否会调用视觉重识别（不调用模型），用于流式先推送状态事件。"""
    normalized = " ".join(str(question or "").split()).lower()[:800]
    if not file_ids or not normalized or not _is_visual_question(normalized):
        return False
    for file_id in list(file_ids)[:5]:
        record = get_attachment(file_id)
        if not record:
            continue
        record_owner = str(record.get("owner_id") or "")
        if record_owner and owner_id and record_owner != owner_id:
            continue
        if not _should_recheck_visual(record, normalized):
            continue
        if not _record_has_visual_cache(record, file_id):
            continue
        return True
    return False


def _compose_visual_text(
    base_text: str, notes: list[dict[str, Any]]
) -> tuple[str, bool]:
    """首次完整识别摘要在前，后续按问题补充的观察在后；笔记优先保留，过长时截断首段。"""
    base = str(base_text or "").strip()
    blocks: list[str] = []
    for index, note in enumerate(notes, 1):
        if not isinstance(note, dict):
            continue
        text = str(note.get("text") or "").strip()
        if not text:
            continue
        question = str(note.get("question") or "").strip()
        frames = note.get("frame_times") if isinstance(note.get("frame_times"), list) else []
        frame_part = f"；重点帧：{'、'.join(str(item) for item in frames)}" if frames else ""
        blocks.append(f"补充 {index}（问题：{question}{frame_part}）\n{text}")
    if not blocks:
        return base, False
    tail = "【后续追问补充识别】\n\n" + "\n\n".join(blocks)
    truncated = False
    available = max(1000, MAX_TEXT_CHARS - len(tail) - 4)
    if len(base) > available:
        base = base[:available].rstrip() + "\n\n_（首次识别内容过长，已截断）_"
        truncated = True
    composed = f"{base}\n\n{tail}" if base else tail
    if len(composed) > MAX_TEXT_CHARS:
        composed = composed[:MAX_TEXT_CHARS] + "\n\n_（内容过长，已截断）_"
        truncated = True
    return composed, truncated


def _apply_visual_note(
    record: dict[str, Any],
    question: str,
    question_hash: str,
    note_text: str,
    note_truncated: bool,
    frame_times: list[str] | None = None,
) -> int:
    base = record.get("visual_base_text")
    if base is None:
        base = str(record.get("text") or "")
        record["visual_base_text"] = base
    notes = [dict(item) for item in record.get("visual_notes") or [] if isinstance(item, dict)]
    round_no = int(record.get("vision_rounds") or 1) + 1
    now_iso = datetime.now().isoformat(timespec="seconds")
    note: dict[str, Any] = {
        "question": question,
        "question_hash": question_hash,
        "text": note_text,
        "truncated": bool(note_truncated),
        "round": round_no,
        "updated_at": now_iso,
    }
    if frame_times:
        note["frame_times"] = list(frame_times)
    notes = [item for item in notes if item.get("question_hash") != question_hash] + [note]
    notes = notes[-MAX_VISUAL_NOTES:]
    record["visual_notes"] = notes
    composed, composed_truncated = _compose_visual_text(str(base or ""), notes)
    record["text"] = composed
    record["truncated"] = bool(record.get("truncated")) or composed_truncated or bool(note_truncated)
    record["vision_question_hash"] = question_hash
    record["vision_rounds"] = round_no
    record["vision_updated_at"] = now_iso
    return round_no


def _sink_usage(sink: dict[str, Any]) -> dict[str, Any] | None:
    total = int(sink.get("total_tokens") or 0)
    if total <= 0:
        return None
    return {
        "prompt_tokens": int(sink.get("prompt_tokens") or 0),
        "completion_tokens": int(sink.get("completion_tokens") or 0),
        "total_tokens": total,
        "model": str(sink.get("model") or ""),
        "model_id": str(sink.get("model_id") or ""),
        "weight": float(sink.get("weight") or 0.0),
    }


def _recheck_one_visual(
    file_id: str,
    owner_id: str,
    normalized: str,
    context: str,
) -> dict[str, Any]:
    record = get_attachment(file_id)
    if not record:
        return {"file_id": file_id, "ok": False}
    filename = str(record.get("filename") or file_id)
    kind = str(record.get("kind") or "")
    record_owner = str(record.get("owner_id") or "")
    if record_owner and owner_id and record_owner != owner_id:
        return {"file_id": file_id, "ok": False}
    if not _should_recheck_visual(record, normalized):
        return {"file_id": file_id, "ok": False}
    sink: dict[str, Any] = {}
    frame_times: list[str] = []
    try:
        if kind == "image":
            content = _read_visual_image(file_id)
            if not content:
                return {"file_id": file_id, "ok": False}
            mime = str(record.get("mime_type") or "") or (
                mimetypes.guess_type(filename)[0] or "image/png"
            )
            raw_text = _vision_extract(
                content,
                mime,
                sink,
                question=normalized,
                conversation_context=context,
            )
            note_text, note_truncated = _truncate(raw_text, MAX_VISUAL_NOTE_CHARS)
        elif kind == "video":
            frames = _read_visual_frames(file_id)
            if not frames:
                return {"file_id": file_id, "ok": False}
            selected = select_frames_for_question(frames, normalized)
            parsed = summarize_video_frames(
                filename,
                selected,
                record.get("video") or {},
                usage_sink=sink,
                question=normalized,
                conversation_context=context,
            )
            summary_text = str(parsed.get("summary") or parsed.get("text") or "")
            note_text, note_truncated = _truncate(summary_text, MAX_VISUAL_NOTE_CHARS)
            frame_times = [format_duration(ts) for ts, _ in selected]
            record["video"] = {
                **(record.get("video") or {}),
                **(parsed.get("video") or {}),
            }
        else:
            return {"file_id": file_id, "ok": False}
        if not note_text.strip():
            return {
                "file_id": file_id,
                "filename": filename,
                "kind": kind,
                "ok": False,
                "failed": True,
                "error": "视觉模型返回空内容",
            }
        question_hash = _question_hash(normalized)
        rounds = _apply_visual_note(
            record, normalized, question_hash, note_text, note_truncated, frame_times
        )
        put_attachment(record)
        return {
            "file_id": file_id,
            "filename": filename,
            "kind": kind,
            "ok": True,
            "rounds": rounds,
            "updated_at": record.get("vision_updated_at") or "",
            "usage": _sink_usage(sink),
            "frame_times": frame_times,
        }
    except Exception as exc:  # noqa: BLE001 - 重识别失败回退原识别结果，不打断对话
        logger.warning("附件视觉重识别失败 file_id=%s：%s", file_id, exc)
        return {
            "file_id": file_id,
            "filename": filename,
            "kind": kind,
            "ok": False,
            "failed": True,
            "error": str(exc)[:200],
        }


def recheck_visual_attachments(
    file_ids: list[str] | None,
    owner_id: str = "",
    question: str = "",
    history: list[dict[str, Any]] | None = None,
    context_summary: str = "",
) -> dict[str, Any]:
    """多轮追问时按新问题重新理解图片 / 视频关键帧，并追加到附件识别笔记。

    - 仅命中视觉线索、问题未识别过且附件有视觉缓存时调用模型；同一问题复用历史笔记。
    - 首次完整识别保留在 visual_base_text，补充观察追加到 visual_notes（最多 4 条）。
    - 视频按问题里的时间点/位置线索只挑选最相关关键帧（最多 4 帧）。
    - 多个附件并行识别（最多 3 并发），失败时保留原识别结果，不影响正常作答。
    """
    result: dict[str, Any] = {
        "attempted": False,
        "triggered": 0,
        "updated": 0,
        "failed": 0,
        "reused": 0,
        "names": [],
        "updates": [],
        "usage": None,
        "elapsed_ms": 0.0,
    }
    if not file_ids:
        return result
    normalized = " ".join(str(question or "").split())[:800]
    if not normalized:
        return result
    started = time.perf_counter()
    context = _build_visual_history_context(history, context_summary)
    candidates: list[str] = []
    reused = 0
    visual_question = _is_visual_question(normalized)
    for file_id in list(file_ids)[:5]:
        record = get_attachment(file_id)
        if not record:
            continue
        record_owner = str(record.get("owner_id") or "")
        if record_owner and owner_id and record_owner != owner_id:
            continue
        if (
            visual_question
            and record.get("visual_cache") in {"image", "frames"}
            and _question_seen_visual(record, normalized)
        ):
            reused += 1
            continue
        if not _should_recheck_visual(record, normalized):
            continue
        if not _record_has_visual_cache(record, file_id):
            continue
        candidates.append(file_id)
    result["triggered"] = len(candidates)
    result["reused"] = reused
    if not candidates:
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return result

    if len(candidates) > 1:
        # 每个线程独立复制当前 context：既能看到外层 turn_budget 的 TurnBudget 对象，
        # 又避免多个线程同时 enter 同一个 Context 报错。
        contexts = [contextvars.copy_context() for _ in candidates]
        with ThreadPoolExecutor(
            max_workers=min(VISUAL_RECHECK_WORKERS, len(candidates))
        ) as pool:
            futures = [
                pool.submit(ctx.run, _recheck_one_visual, file_id, owner_id, normalized, context)
                for file_id, ctx in zip(candidates, contexts)
            ]
            outcomes = [future.result() for future in futures]
    else:
        outcomes = [_recheck_one_visual(candidates[0], owner_id, normalized, context)]

    names: list[str] = []
    updates: list[dict[str, Any]] = []
    failed = 0
    usage_total: dict[str, Any] = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "model": "",
        "model_id": "",
        "weight": 0.0,
    }
    for outcome in outcomes:
        if outcome.get("ok"):
            filename = str(outcome.get("filename") or outcome.get("file_id") or "")
            names.append(filename)
            updates.append(
                {
                    "file_id": str(outcome.get("file_id") or ""),
                    "filename": filename,
                    "kind": str(outcome.get("kind") or ""),
                    "vision_rounds": int(outcome.get("rounds") or 0),
                    "vision_updated_at": str(outcome.get("updated_at") or ""),
                    "frame_times": outcome.get("frame_times") or [],
                }
            )
            usage = outcome.get("usage") or {}
            if int(usage.get("total_tokens") or 0) > 0:
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    usage_total[key] += int(usage.get(key) or 0)
                if not usage_total["model"]:
                    usage_total["model"] = str(usage.get("model") or "")
                    usage_total["model_id"] = str(usage.get("model_id") or "")
                    usage_total["weight"] = float(usage.get("weight") or 0.0)
        elif outcome.get("failed"):
            failed += 1

    result.update(
        {
            "attempted": bool(updates),
            "updated": len(updates),
            "failed": failed,
            "names": names,
            "updates": updates,
            "usage": usage_total if int(usage_total.get("total_tokens") or 0) > 0 else None,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }
    )
    return result


def describe_attachment(file_id: str, owner_id: str = "") -> dict[str, Any]:
    """返回附件当前识别文本、分轮补充笔记与视觉元信息（供前端查看识别摘要）。"""
    record = get_attachment(file_id)
    if not record:
        raise AttachmentError("附件不存在或已过期，请重新上传")
    record_owner = str(record.get("owner_id") or "")
    if record_owner and owner_id and record_owner != owner_id:
        raise AttachmentError("无权查看该附件")
    notes: list[dict[str, Any]] = []
    for index, note in enumerate(record.get("visual_notes") or [], 1):
        if not isinstance(note, dict):
            continue
        notes.append(
            {
                "question": str(note.get("question") or ""),
                "text": str(note.get("text") or ""),
                "updated_at": str(note.get("updated_at") or ""),
                "round": int(note.get("round") or index + 1),
                "frame_times": (
                    note.get("frame_times")
                    if isinstance(note.get("frame_times"), list)
                    else []
                ),
            }
        )
    return {
        "file_id": str(record.get("file_id") or file_id),
        "filename": str(record.get("filename") or ""),
        "kind": str(record.get("kind") or ""),
        "text": str(record.get("text") or ""),
        "truncated": bool(record.get("truncated")),
        "visual_cache": str(record.get("visual_cache") or ""),
        "vision_rounds": int(record.get("vision_rounds") or 0),
        "vision_updated_at": str(record.get("vision_updated_at") or ""),
        "visual_notes": notes,
        "video": record.get("video") or None,
    }
