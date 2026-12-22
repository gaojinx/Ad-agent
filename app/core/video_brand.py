"""视频工坊品牌包：Logo、主色、水印、免责声明与片尾预设。

预设在 `config/video_render/brands.json` 中持久化；分镜里的 `brand` 字段由视频工坊写入，
渲染层（video_render）按同一结构叠加 Logo / 水印 / 免责声明 / 主色字幕与片尾镜头。
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core import video_render, video_studio

MAX_BRAND_PRESETS = 50
MAX_BRAND_NAME = 40
BRAND_FIELDS = (
    "logo",
    "logo_position",
    "logo_scale",
    "logo_opacity",
    "watermark_text",
    "watermark_opacity",
    "brand_color",
    "disclaimer",
    "outro",
)
_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


class BrandError(ValueError):
    """品牌预设校验或保存错误。"""


class BrandNotFound(BrandError):
    """品牌预设不存在。"""


def brands_path() -> Path:
    return video_render.RENDER_ROOT / "brands.json"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _normalize_hex(raw: Any, label: str = "品牌主色") -> str:
    text = str(raw or "").strip()
    match = _HEX_RE.match(text)
    if not match:
        raise BrandError(f"{label}需为 #RRGGBB 或 #RGB 格式")
    value = match.group(1)
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return f"#{value.upper()}"


def _number(raw: Any, default: float, lo: float, hi: float, label: str) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise BrandError(f"{label}必须是数字") from exc
    if value < lo or value > hi:
        raise BrandError(f"{label}必须在 {lo:g}~{hi:g} 之间")
    return round(value, 4)


def normalize_brand(payload: Any, *, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """校验并规范化品牌包配置，返回可保存 / 可写入分镜的 `brand` 对象。"""
    if not isinstance(payload, dict):
        raise BrandError("品牌包配置必须是对象")
    existing = existing or {}
    name = str(payload.get("name") or existing.get("name") or "").strip()
    if not name:
        raise BrandError("请填写品牌预设名称")
    if len(name) > MAX_BRAND_NAME:
        raise BrandError(f"品牌预设名称不能超过 {MAX_BRAND_NAME} 字")

    logo = str(payload.get("logo") or "").strip()
    if logo:
        if "/" in logo or "\\" in logo or logo != Path(logo).name:
            raise BrandError("Logo 请填写素材库中的图片文件名，不能带路径")
        if video_studio.asset_kind_for_name(logo) != "image":
            raise BrandError("Logo 必须是素材库中的图片文件（png/jpg/webp/bmp）")
        if not (video_render.ASSET_DIR / logo).is_file():
            raise BrandError(f"Logo 素材不存在：{logo}（请先在素材库上传）")

    logo_position = str(payload.get("logo_position") or "top-left").strip().lower()
    if logo_position not in video_render.BRAND_LOGO_POSITIONS:
        raise BrandError(
            "Logo 位置仅支持："
            + " / ".join(video_render.BRAND_LOGO_POSITIONS)
        )
    logo_scale = _number(payload.get("logo_scale", 0.12), 0.12, 0.04, 0.3, "Logo 宽度占比")
    logo_opacity = _number(payload.get("logo_opacity", 1.0), 1.0, 0.1, 1.0, "Logo 不透明度")

    watermark_text = str(payload.get("watermark_text") or "").strip()
    if len(watermark_text) > video_render.MAX_WATERMARK_CHARS:
        raise BrandError(f"水印文字不能超过 {video_render.MAX_WATERMARK_CHARS} 字")
    watermark_opacity = _number(
        payload.get("watermark_opacity", 0.22), 0.22, 0.05, 0.6, "水印不透明度"
    )

    brand_color = _normalize_hex(payload.get("brand_color") or "#2563EB")
    disclaimer = str(payload.get("disclaimer") or "").strip()
    if len(disclaimer) > video_render.MAX_DISCLAIMER_CHARS:
        raise BrandError(f"免责声明不能超过 {video_render.MAX_DISCLAIMER_CHARS} 字")

    raw_outro = payload.get("outro")
    if raw_outro in (None, ""):
        raw_outro = {}
    if not isinstance(raw_outro, dict):
        raise BrandError("片尾配置必须是对象：{title, subtitle, voiceover, duration}")
    outro_title = str(raw_outro.get("title") or "").strip()
    outro_subtitle = str(raw_outro.get("subtitle") or "").strip()
    outro_voiceover = str(raw_outro.get("voiceover") or "").strip()
    if len(outro_title) > video_render.MAX_TITLE_CHARS:
        raise BrandError(f"片尾标题不能超过 {video_render.MAX_TITLE_CHARS} 字")
    if len(outro_subtitle) > video_render.MAX_SUBTITLE_CHARS:
        raise BrandError(f"片尾字幕不能超过 {video_render.MAX_SUBTITLE_CHARS} 字")
    if len(outro_voiceover) > video_render.MAX_VOICEOVER_CHARS:
        raise BrandError(f"片尾口播不能超过 {video_render.MAX_VOICEOVER_CHARS} 字")
    outro_duration = _number(
        raw_outro.get("duration", video_render.DEFAULT_OUTRO_DURATION),
        video_render.DEFAULT_OUTRO_DURATION,
        video_render.MIN_OUTRO_DURATION,
        video_render.MAX_OUTRO_DURATION,
        "片尾时长",
    )

    return {
        "name": name,
        "logo": logo,
        "logo_position": logo_position,
        "logo_scale": logo_scale,
        "logo_opacity": logo_opacity,
        "watermark_text": watermark_text,
        "watermark_opacity": watermark_opacity,
        "brand_color": brand_color,
        "disclaimer": disclaimer,
        "outro": {
            "title": outro_title,
            "subtitle": outro_subtitle,
            "voiceover": outro_voiceover,
            "duration": outro_duration,
        },
    }


def _load_store() -> list[dict[str, Any]]:
    path = brands_path()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and item.get("id")]


def _write_store(items: list[dict[str, Any]]) -> None:
    path = brands_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    temp.write_text(
        json.dumps({"version": 1, "items": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temp.replace(path)


def list_brands() -> list[dict[str, Any]]:
    items = _load_store()
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return items


def get_brand(brand_id: str) -> dict[str, Any] | None:
    wanted = str(brand_id or "").strip()
    for item in _load_store():
        if item.get("id") == wanted:
            return item
    return None


def save_brand(payload: Any) -> dict[str, Any]:
    """新增或更新品牌预设（payload 带 id 时更新）。"""
    if not isinstance(payload, dict):
        raise BrandError("品牌包配置必须是对象")
    brand_id = str(payload.get("id") or "").strip()
    items = _load_store()
    existing = next((item for item in items if item.get("id") == brand_id), None) if brand_id else None
    if brand_id and existing is None:
        raise BrandNotFound("品牌预设不存在")
    normalized = normalize_brand(payload, existing=existing)
    now = _now()
    if existing is None:
        if len(items) >= MAX_BRAND_PRESETS:
            raise BrandError(f"品牌预设最多保存 {MAX_BRAND_PRESETS} 个，请先删除不用的预设")
        known_ids = {str(item.get("id")) for item in items}
        new_id = f"br_{uuid.uuid4().hex[:8]}"
        while new_id in known_ids:
            new_id = f"br_{uuid.uuid4().hex[:8]}"
        item = {"id": new_id, **normalized, "created_at": now, "updated_at": now}
        items.append(item)
    else:
        item = {**existing, **normalized, "id": brand_id, "updated_at": now}
        items = [item if row.get("id") == brand_id else row for row in items]
    _write_store(items)
    return item


def delete_brand(brand_id: str) -> dict[str, Any]:
    wanted = str(brand_id or "").strip()
    items = _load_store()
    kept = [item for item in items if item.get("id") != wanted]
    if len(kept) == len(items):
        raise BrandNotFound("品牌预设不存在")
    _write_store(kept)
    return {"ok": True, "id": wanted}
