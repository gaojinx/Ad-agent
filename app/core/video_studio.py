"""视频工坊：平台规格预检、广告合规扫描、模板变量批量与分镜保存。

在 `video_render`（分镜 JSON → 渲染 → 校验）之上补三件事：
1. 渲染前预检：按投放平台（抖音/巨量千川/腾讯广告/快手）检查画幅、时长、分辨率、音频、
   文字安全区、广告法高风险词与首镜钩子，给出「可直接投放 / 建议优化 / 不建议投放」结论；
2. 模板变量批量：分镜里写 `{{卖点}}`、`{{价格}}` 占位符，配合一张变量表一次生成多版本；
3. 分镜库读写：列出 `config/video_render/storyboards/` 模板，或把可视化编辑器里的分镜保存成 JSON。
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.config import BASE_DIR
from app.core import video_render
from app.core.video_render import VideoRenderError

# 视频工坊素材库：直接落到 config/video_render/assets，渲染时用相对文件名引用
ASSET_LIMITS: dict[str, int] = {
    "image": 20 * 1024 * 1024,
    "video": 120 * 1024 * 1024,
    "audio": 30 * 1024 * 1024,
}
ASSET_LIMIT_LABELS = {"image": "20MB", "video": "120MB", "audio": "30MB"}
_ASSET_KIND_EXT: dict[str, set[str]] = {
    "image": set(video_render.IMAGE_EXTENSIONS),
    "video": set(video_render.VIDEO_EXTENSIONS),
    "audio": set(video_render.AUDIO_EXTENSIONS),
}
_ASSET_MEDIA_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".m4v": "video/x-m4v",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}

# 平台规格为常见信息流投放参考值（具体以各媒体后台最新审核规范为准）
PLATFORM_PRESETS: dict[str, dict[str, Any]] = {
    "douyin": {
        "id": "douyin",
        "label": "抖音信息流 / 巨量引擎",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "min_duration": 5.0,
        "max_duration": 60.0,
        "max_size_mb": 500,
        "fps_min": 24,
        "require_audio": True,
        "safe_area": {"top": 0.10, "bottom": 0.16, "right": 0.14},
        "notes": "竖屏 9:16；正文避开顶部状态区、底部文案区与右侧点赞/评论/分享按钮区。",
    },
    "qianchuan": {
        "id": "qianchuan",
        "label": "巨量千川（带货短视频）",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "min_duration": 5.0,
        "max_duration": 60.0,
        "max_size_mb": 500,
        "fps_min": 24,
        "require_audio": True,
        "safe_area": {"top": 0.10, "bottom": 0.18, "right": 0.14},
        "notes": "竖屏 9:16；商品卖点/价格字幕放在底部安全区以上，避免被购物车组件遮挡。",
    },
    "tencent": {
        "id": "tencent",
        "label": "腾讯广告（视频号 / 朋友圈视频）",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "min_duration": 5.0,
        "max_duration": 60.0,
        "max_size_mb": 200,
        "fps_min": 24,
        "require_audio": True,
        "safe_area": {"top": 0.10, "bottom": 0.15, "right": 0.10},
        "notes": "竖屏 9:16；单文件建议不超过 200MB，保证冷启动加载速度。",
    },
    "kuaishou": {
        "id": "kuaishou",
        "label": "快手磁力引擎",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "min_duration": 5.0,
        "max_duration": 60.0,
        "max_size_mb": 500,
        "fps_min": 24,
        "require_audio": True,
        "safe_area": {"top": 0.10, "bottom": 0.16, "right": 0.13},
        "notes": "竖屏 9:16；老铁风格口播 + 大字幕效果更好，字幕同样避开右侧按钮区。",
    },
    "generic": {
        "id": "generic",
        "label": "通用信息流（不校验平台限制）",
        "aspect": "",
        "width": 0,
        "height": 0,
        "min_duration": 0.0,
        "max_duration": 0.0,
        "max_size_mb": 0,
        "fps_min": 0,
        "require_audio": False,
        "safe_area": {"top": 0.0, "bottom": 0.0, "right": 0.0},
        "notes": "仅做广告合规、安全区与首镜钩子建议，不校验具体平台规格。",
    },
}

# 广告法高风险用语（绝对化 / 虚假承诺 / 诱导性），命中即列为阻断项建议修改
COMPLIANCE_TERMS: list[tuple[str, str]] = [
    ("最佳", "绝对化用语"),
    ("最好", "绝对化用语"),
    ("最低价", "绝对化用语"),
    ("最便宜", "绝对化用语"),
    ("最高级", "绝对化用语"),
    ("最先进", "绝对化用语"),
    ("最强", "绝对化用语"),
    ("最有效", "绝对化用语"),
    ("全网最低", "绝对化用语"),
    ("全网第一", "绝对化用语"),
    ("销量第一", "绝对化用语"),
    ("排名第一", "绝对化用语"),
    ("第一品牌", "绝对化用语"),
    ("国家级", "绝对化用语"),
    ("世界级", "绝对化用语"),
    ("顶级", "绝对化用语"),
    ("顶尖", "绝对化用语"),
    ("极品", "绝对化用语"),
    ("唯一", "绝对化用语"),
    ("独家", "绝对化用语"),
    ("首个", "绝对化用语"),
    ("首选", "绝对化用语"),
    ("万能", "绝对化用语"),
    ("绝对", "绝对化用语"),
    ("永不", "绝对化用语"),
    ("100%", "绝对化用语"),
    ("史无前例", "绝对化用语"),
    ("前所未有", "绝对化用语"),
    ("无与伦比", "绝对化用语"),
    ("根治", "虚假承诺"),
    ("包治", "虚假承诺"),
    ("药到病除", "虚假承诺"),
    ("彻底治愈", "虚假承诺"),
    ("立竿见影", "虚假承诺"),
    ("立刻见效", "虚假承诺"),
    ("无效退款", "虚假承诺"),
    ("零风险", "虚假承诺"),
    ("保本", "虚假承诺"),
    ("稳赚", "虚假承诺"),
    ("稳赚不赔", "虚假承诺"),
    ("躺赚", "虚假承诺"),
    ("一夜暴富", "虚假承诺"),
    ("无副作用", "虚假承诺"),
    ("纯天然", "虚假承诺"),
    ("零添加", "虚假承诺"),
    ("限时秒杀", "诱导性用语"),
    ("最后一天", "诱导性用语"),
    ("仅此一次", "诱导性用语"),
    ("错过不再", "诱导性用语"),
]

_COMPLIANCE_ADVICE = {
    "绝对化用语": "删除或改为可证实的客观描述（如「热销」需有数据依据），避免使用极限词",
    "虚假承诺": "删除效果/收益承诺，改为真实使用体验或注明「效果因人而异」",
    "诱导性用语": "改为客观活动说明，避免制造虚假紧迫感",
}
_FIELD_LABELS = {
    "title": "标题",
    "subtitle": "字幕",
    "voiceover": "口播",
    "name": "分镜名称",
    "watermark_text": "品牌水印",
    "disclaimer": "免责声明",
    "outro_title": "片尾标题",
    "outro_subtitle": "片尾字幕",
    "outro_voiceover": "片尾口播",
}
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]{1,40}?)\s*\}\}")
_UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
MAX_TEMPLATE_NAME = 40
MAX_MATRIX_VARIABLES = 20


def list_platforms() -> list[dict[str, Any]]:
    return [copy.deepcopy(item) for item in PLATFORM_PRESETS.values()]


def get_platform(platform_id: str) -> dict[str, Any]:
    key = str(platform_id or "douyin").strip() or "douyin"
    preset = PLATFORM_PRESETS.get(key)
    if preset is None:
        raise VideoRenderError(f"不支持的投放平台 {key!r}，可选：{'、'.join(PLATFORM_PRESETS)}")
    return copy.deepcopy(preset)


# ---------------------------------------------------------------- 广告合规扫描
def scan_compliance(storyboard: Any) -> list[dict[str, Any]]:
    """扫描标题 / 字幕 / 口播 / 分镜名称中的广告法高风险用语，返回命中明细。"""
    if not isinstance(storyboard, dict):
        return []
    hits: list[dict[str, Any]] = []
    seen: set[tuple[Any, str, str]] = set()

    def scan_text(scene: int | None, field: str, text: Any) -> None:
        content = str(text or "")
        if not content:
            return
        lowered = content.lower()
        for term, category in COMPLIANCE_TERMS:
            if term.lower() not in lowered:
                continue
            key = (scene, field, term)
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                {
                    "scene": scene,
                    "field": field,
                    "field_label": _FIELD_LABELS.get(field, field),
                    "word": term,
                    "category": category,
                    "advice": _COMPLIANCE_ADVICE.get(category, "删除或替换为客观描述"),
                }
            )

    scan_text(None, "name", storyboard.get("name"))
    brand = storyboard.get("brand")
    if isinstance(brand, dict):
        scan_text(None, "watermark_text", brand.get("watermark_text"))
        scan_text(None, "disclaimer", brand.get("disclaimer"))
        outro = brand.get("outro")
        if isinstance(outro, dict):
            scan_text(None, "outro_title", outro.get("title"))
            scan_text(None, "outro_subtitle", outro.get("subtitle"))
            scan_text(None, "outro_voiceover", outro.get("voiceover"))
    scenes = storyboard.get("scenes")
    if isinstance(scenes, list):
        for index, scene in enumerate(scenes):
            if not isinstance(scene, dict):
                continue
            scan_text(index + 1, "title", scene.get("title") or scene.get("text"))
            scan_text(index + 1, "subtitle", scene.get("subtitle") or scene.get("caption"))
            scan_text(index + 1, "voiceover", scene.get("voiceover"))
    return hits


# ---------------------------------------------------------------- 渲染前预检
def _safe_area_overlaps(
    spec: dict[str, Any], preset: dict[str, Any]
) -> list[dict[str, Any]]:
    overlaps: list[dict[str, Any]] = []
    safe = preset.get("safe_area") or {}
    top_ratio = float(safe.get("top") or 0)
    bottom_ratio = float(safe.get("bottom") or 0)
    right_ratio = float(safe.get("right") or 0)
    if not any((top_ratio, bottom_ratio, right_ratio)):
        return overlaps
    width, height = spec["width"], spec["height"]
    for index, scene in enumerate(spec.get("scenes") or []):
        boxes = video_render.estimate_text_boxes(spec, scene)
        for field in ("title", "subtitle"):
            box = boxes.get(field)
            if not box:
                continue
            x0, y0, x1, y1 = box
            zones: list[str] = []
            if top_ratio and y0 < height * top_ratio:
                zones.append("顶部状态区")
            if bottom_ratio and y1 > height * (1 - bottom_ratio):
                zones.append("底部文案/组件区")
            if right_ratio and x1 > width * (1 - right_ratio):
                zones.append("右侧互动按钮区")
            for zone in zones:
                overlaps.append(
                    {
                        "scene": index + 1,
                        "field": field,
                        "field_label": _FIELD_LABELS.get(field, field),
                        "zone": zone,
                        "box": box,
                    }
                )
    return overlaps


def preflight_storyboard(
    storyboard: Any,
    *,
    platform: str = "douyin",
    base_dir: Any = None,
    allowed_roots: Any = None,
) -> dict[str, Any]:
    """渲染前预检：分镜校验 + 平台规格 + 安全区 + 广告合规 + 首镜钩子。"""
    preset = get_platform(platform)
    checked = video_render.validate_storyboard(
        storyboard, base_dir=base_dir, allowed_roots=allowed_roots
    )
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add(key: str, name: str, ok: bool, detail: str, level: str = "error") -> None:
        checks.append(
            {"key": key, "name": name, "ok": bool(ok), "detail": detail, "level": level}
        )
        if ok:
            return
        if level == "error":
            errors.append(detail)
        elif level == "warn":
            warnings.append(detail)

    add(
        "schema",
        "分镜结构",
        bool(checked["ok"]),
        "分镜结构校验通过" if checked["ok"] else "；".join(checked["errors"][:4]),
    )
    hits = scan_compliance(storyboard)
    if not checked["ok"]:
        from app.core import video_quality  # 延迟导入避免循环依赖

        quality = video_quality.evaluate_storyboard(
            storyboard, platform=platform, base_dir=base_dir, allowed_roots=allowed_roots
        )
        return {
            "ok": False,
            "publishable": False,
            "verdict": "分镜校验未通过，无法预检",
            "score": 0,
            "platform": preset,
            "errors": list(checked["errors"]),
            "warnings": list(checked["warnings"]),
            "checks": checks,
            "compliance": {"hits": hits, "total": len(hits)},
            "safe_area": {"ratio": preset["safe_area"], "overlaps": []},
            "suggestions": [f"修复分镜校验错误：{item}" for item in checked["errors"][:4]],
            "quality": quality,
            "storyboard": None,
        }

    spec = checked["storyboard"]
    schema_warnings = [w for w in checked["warnings"] if "未配置口播/音效与 BGM" not in w]
    warnings.extend(schema_warnings)
    width, height = int(spec["width"]), int(spec["height"])
    duration = float(spec["total_duration"])
    scenes = spec["scenes"]
    has_voiceover = any(scene.get("voiceover") for scene in scenes)
    has_voice_audio = any(scene.get("audio_path") or scene.get("voiceover") for scene in scenes)
    has_bgm = bool(spec.get("bgm"))
    has_signal = has_voice_audio or has_bgm
    try:
        actual_ratio = width / height
    except ZeroDivisionError:
        actual_ratio = 0.0

    # 平台规格
    aspect_value = str(preset.get("aspect") or "")
    if aspect_value and aspect_value in video_render.ASPECT_SIZES:
        exp_w, exp_h = video_render.ASPECT_SIZES[aspect_value]
        exp_ratio = exp_w / exp_h
        aspect_ok = abs(actual_ratio - exp_ratio) <= 0.02
        add(
            "aspect",
            "画幅比例",
            aspect_ok,
            f"当前 {width}x{height}，{preset['label']}推荐 {aspect_value}（{exp_w}x{exp_h}）",
        )
        res_ok = width >= exp_w and height >= exp_h
        add(
            "resolution",
            "分辨率",
            res_ok,
            f"当前 {width}x{height}，推荐不低于 {exp_w}x{exp_h}",
            level="warn",
        )
    else:
        add("aspect", "画幅比例", True, f"当前 {width}x{height}（通用预设不限制比例）", level="warn")

    if preset.get("max_duration"):
        duration_ok = float(preset["min_duration"]) <= duration <= float(preset["max_duration"])
        add(
            "duration",
            "视频时长",
            duration_ok,
            f"当前总时长 {duration:.2f}s，{preset['label']}建议 "
            f"{preset['min_duration']:g}~{preset['max_duration']:g}s",
        )
    else:
        add("duration", "视频时长", True, f"当前总时长 {duration:.2f}s", level="warn")

    fps_min = int(preset.get("fps_min") or 0)
    if fps_min:
        add(
            "fps",
            "帧率",
            int(spec["fps"]) >= fps_min,
            f"当前 {spec['fps']}fps，建议 ≥{fps_min}fps 保证画面流畅",
            level="warn",
        )

    audio_parts: list[str] = []
    if has_voiceover:
        audio_parts.append(f"{sum(1 for s in scenes if s.get('voiceover'))} 镜口播配音")
    if any(s.get("audio_path") for s in scenes):
        audio_parts.append("镜头音频")
    if has_bgm:
        audio_parts.append("BGM")
    audio_ok = has_signal or not preset.get("require_audio")
    add(
        "audio",
        "口播 / BGM",
        audio_ok,
        ("含 " + "、".join(audio_parts)) if audio_parts else "未配置口播、音效与 BGM，成片为静音音轨，建议补配音或 BGM",
        level="warn",
    )
    if has_voiceover:
        tts = video_render.tts_status()
        add(
            "tts",
            "TTS 配音可用性",
            bool(tts["available"]),
            f"配音引擎：{tts.get('provider_label') or '未配置'}"
            if tts["available"]
            else (tts.get("error") or "未检测到可用 TTS，口播文案无法合成"),
        )

    # 广告法合规
    if hits:
        words = "、".join(f"「{hit['word']}」" for hit in hits[:5])
        add("compliance", "广告法合规", False, f"发现 {len(hits)} 处高风险用语：{words}", level="error")
    else:
        add("compliance", "广告法合规", True, "未发现常见极限词/虚假承诺用语")

    # 文字安全区
    overlaps = _safe_area_overlaps(spec, preset)
    if overlaps:
        detail = "；".join(
            f"第 {item['scene']} 镜{item['field_label']}进入{item['zone']}" for item in overlaps[:4]
        )
        add("safe_area", "文字安全区", False, f"{detail}，建议调整文案长度或上移字幕", level="warn")
    else:
        add("safe_area", "文字安全区", True, "标题/字幕均在平台安全区内")

    # 首镜钩子
    first = scenes[0]
    first_dur = float(first.get("duration") or 0)
    has_hook_text = bool(first.get("title") or first.get("subtitle") or first.get("voiceover"))
    if not has_hook_text:
        add("hook", "首镜钩子", False, "首镜没有标题/字幕/口播，前几秒缺少吸引点", level="warn")
    elif first_dur > 5.0:
        add(
            "hook",
            "首镜钩子",
            False,
            f"首镜时长 {first_dur:.1f}s 偏长，建议 5 秒内抛出核心卖点",
            level="warn",
        )
    else:
        add("hook", "首镜钩子", True, f"首镜有文案钩子且时长为 {first_dur:.1f}s")

    score = max(0, 100 - 20 * len(errors) - 6 * len(warnings))
    publishable = not errors
    if not publishable:
        verdict = "不建议直接投放：先修复阻断项"
    elif warnings:
        verdict = "基本可投，建议按提示优化"
    else:
        verdict = "可直接投放"
    suggestions = [check["detail"] for check in checks if not check["ok"] and check["key"] != "schema"]
    if schema_warnings:
        suggestions.extend(schema_warnings)
    from app.core import video_quality  # 延迟导入避免循环依赖

    quality = video_quality.evaluate_storyboard(
        spec,
        platform=platform,
        normalized=spec,
        hits=hits,
        preflight_issues={"errors": list(errors), "warnings": list(dict.fromkeys(warnings))},
    )
    return {
        "ok": True,
        "publishable": publishable,
        "verdict": verdict,
        "score": score,
        "platform": preset,
        "errors": errors,
        "warnings": list(dict.fromkeys(warnings)),
        "checks": checks,
        "compliance": {"hits": hits, "total": len(hits)},
        "safe_area": {"ratio": preset["safe_area"], "overlaps": overlaps},
        "suggestions": list(dict.fromkeys(suggestions)),
        "quality": quality,
        "storyboard": video_render.storyboard_summary(spec),
    }


# ---------------------------------------------------------------- 模板 / 占位符
def _collect_placeholders(node: Any, found: set[str]) -> None:
    if isinstance(node, str):
        for match in _PLACEHOLDER_RE.finditer(node):
            name = match.group(1).strip()
            if name:
                found.add(name)
    elif isinstance(node, dict):
        for value in node.values():
            _collect_placeholders(value, found)
    elif isinstance(node, list):
        for value in node:
            _collect_placeholders(value, found)


def find_placeholders(storyboard: Any) -> list[str]:
    found: set[str] = set()
    _collect_placeholders(storyboard, found)
    return sorted(found)


def _replace_placeholders(node: Any, variables: dict[str, Any], missing: set[str]) -> Any:
    if isinstance(node, str):
        def repl(match: re.Match[str]) -> str:
            key = match.group(1).strip()
            if key not in variables:
                missing.add(key)
                return match.group(0)
            value = variables[key]
            return "" if value is None else str(value)

        return _PLACEHOLDER_RE.sub(repl, node)
    if isinstance(node, dict):
        return {key: _replace_placeholders(value, variables, missing) for key, value in node.items()}
    if isinstance(node, list):
        return [_replace_placeholders(value, variables, missing) for value in node]
    return node


def apply_variables(storyboard: dict[str, Any], variables: dict[str, Any]) -> dict[str, Any]:
    """把分镜里的 {{字段}} 替换为变量表当前行；缺字段直接报错，避免生成带占位符的成片。"""
    missing: set[str] = set()
    replaced = _replace_placeholders(copy.deepcopy(storyboard), variables, missing)
    if missing:
        raise VideoRenderError("变量表缺少字段：" + "、".join(sorted(missing)))
    return replaced


def _template_storyboard_from_file(path: Path) -> tuple[list[dict[str, Any]], str]:
    entries = video_render.load_storyboards_file(path)
    if not entries or entries[0].get("error"):
        return [], str(entries[0].get("error") if entries else "分镜文件为空")
    return [entry["storyboard"] for entry in entries if isinstance(entry.get("storyboard"), dict)], ""


def list_templates() -> list[dict[str, Any]]:
    folder = video_render.STORYBOARD_DIR
    if not folder.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        storyboards, error = _template_storyboard_from_file(path)
        if error:
            continue
        for storyboard in storyboards:
            raw_scenes = storyboard.get("scenes") if isinstance(storyboard.get("scenes"), list) else []
            duration = 0.0
            for scene in raw_scenes:
                if isinstance(scene, dict):
                    try:
                        duration += max(0.0, float(scene.get("duration") or 0))
                    except (TypeError, ValueError):
                        continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            items.append(
                {
                    "name": str(storyboard.get("name") or path.stem),
                    "file": path.name,
                    "path": f"config/video_render/storyboards/{path.name}",
                    "scene_count": len(raw_scenes),
                    "duration": round(duration, 2),
                    "width": int(storyboard.get("width") or video_render.DEFAULT_WIDTH),
                    "height": int(storyboard.get("height") or video_render.DEFAULT_HEIGHT),
                    "fps": int(storyboard.get("fps") or video_render.DEFAULT_FPS),
                    "has_bgm": bool(storyboard.get("bgm")),
                    "has_voiceover": any(
                        isinstance(scene, dict) and str(scene.get("voiceover") or "").strip()
                        for scene in raw_scenes
                    ),
                    "placeholders": find_placeholders(storyboard),
                    "updated_at": int(mtime),
                }
            )
    items.sort(key=lambda item: item["updated_at"], reverse=True)
    return items


def load_template(name: str) -> dict[str, Any]:
    """按名称读取分镜模板（只允许 config/video_render/storyboards 下的 .json）。"""
    text = str(name or "").strip()
    if not text or _UNSAFE_NAME_RE.search(text):
        raise VideoRenderError("模板名称不合法")
    stem = Path(text).stem
    folder = video_render.STORYBOARD_DIR.resolve()
    direct = (folder / f"{stem}.json").resolve()
    candidates = [direct] if direct.parent == folder and direct.is_file() else []
    if not candidates:
        for path in sorted(folder.glob("*.json")):
            storyboards, error = _template_storyboard_from_file(path)
            if error:
                continue
            if any(str(item.get("name") or "") == text or path.stem == stem for item in storyboards):
                candidates = [path]
                break
    if not candidates:
        raise VideoRenderError(f"分镜模板不存在：{text}")
    storyboards, error = _template_storyboard_from_file(candidates[0])
    if error or not storyboards:
        raise VideoRenderError(error or "分镜模板为空")
    selected = next(
        (item for item in storyboards if str(item.get("name") or "") == text),
        storyboards[0],
    )
    return copy.deepcopy(selected)


# ---------------------------------------------------------------- 保存分镜 / 变量批量
def save_storyboard_file(storyboard: Any, name: str = "") -> dict[str, Any]:
    """把可视化编辑器里的分镜校验后保存到 config/video_render/storyboards/。"""
    if not isinstance(storyboard, dict):
        raise VideoRenderError("分镜必须是 JSON 对象")
    checked_raw = video_render.validate_storyboard(storyboard)
    if not checked_raw["ok"]:
        raise VideoRenderError("分镜校验失败：" + "；".join(checked_raw["errors"][:4]))
    requested = str(name or "").strip()
    base_source = requested or str(storyboard.get("name") or "video")
    base = _UNSAFE_NAME_RE.sub("_", Path(base_source).stem).strip(" ._")[:MAX_TEMPLATE_NAME]
    base = base or "video"
    if base.upper() in _WINDOWS_RESERVED:
        base = f"_{base}"
    video_render.ensure_dirs()
    folder = video_render.STORYBOARD_DIR.resolve()
    target = (folder / f"{base}.json").resolve()
    if target.parent != folder:
        raise VideoRenderError("分镜名称不合法")
    suffix = 2
    while target.exists():
        target = (folder / f"{base}_{suffix}.json").resolve()
        suffix += 1
    payload = copy.deepcopy(storyboard)
    payload["name"] = target.stem
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "name": target.stem,
        "path": f"config/video_render/storyboards/{target.name}",
        "placeholders": find_placeholders(payload),
        "storyboard": payload,
    }


def render_matrix(
    template_storyboard: dict[str, Any],
    variables: list[dict[str, Any]],
    *,
    aspects: Any = None,
    base_dir: Any = None,
    max_workers: int = 2,
) -> dict[str, Any]:
    """按变量表逐行替换 {{占位符}} 并批量渲染；可同时展开多种画幅。"""
    if not isinstance(template_storyboard, dict):
        raise VideoRenderError("请先提供分镜模板")
    rows = [row for row in (variables or []) if isinstance(row, dict)]
    if not rows:
        raise VideoRenderError("请至少提供 1 行变量数据（JSON 对象数组）")
    aspect_list = video_render.validate_aspects(aspects)
    total = len(rows) * (len(aspect_list) or 1)
    if total > video_render.MAX_BATCH_ITEMS:
        raise VideoRenderError(
            f"单次最多渲染 {video_render.MAX_BATCH_ITEMS} 条，当前 {len(rows)} 行 × "
            f"{len(aspect_list) or 1} 画幅 = {total} 条，请减少行数或画幅"
        )
    entries: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows):
        filled = apply_variables(template_storyboard, row)
        base_name = str(filled.get("name") or "video").strip() or "video"
        if len(rows) > 1:
            filled["name"] = f"{base_name}_{row_index + 1:02d}"
        if aspect_list:
            for aspect in aspect_list:
                adapted = video_render.adapt_storyboard_aspect(filled, aspect)
                entries.append(
                    {
                        "storyboard": adapted,
                        "base_dir": base_dir,
                        "aspect": aspect,
                        "label": adapted["name"],
                    }
                )
        else:
            entries.append({"storyboard": filled, "base_dir": base_dir, "label": filled["name"]})
    return video_render.render_batch(
        entries, max_workers=max(1, min(int(max_workers or 1), 2)), default_base_dir=base_dir
    )


def preflight_rel_path(path: Path) -> str:
    try:
        return path.relative_to(BASE_DIR).as_posix()
    except ValueError:
        return str(path)


# ---------------------------------------------------------------- 工坊素材库
def asset_kind_for_name(name: str) -> str:
    suffix = Path(str(name or "")).suffix.lower()
    for kind, extensions in _ASSET_KIND_EXT.items():
        if suffix in extensions:
            return kind
    return ""


def _asset_info(path: Path) -> dict[str, Any]:
    kind = asset_kind_for_name(path.name)
    stat = path.stat()
    return {
        "name": path.name,
        "kind": kind,
        "ext": path.suffix.lower().lstrip("."),
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "url": f"/video-render/assets/{quote(path.name)}",
        "limit_bytes": ASSET_LIMITS.get(kind, 0),
    }


def _clean_asset_filename(filename: str, kind: str) -> str:
    raw = str(filename or "").replace("\\", "/").split("/")[-1].strip()
    suffix = Path(raw).suffix.lower()
    if suffix not in _ASSET_KIND_EXT.get(kind, set()):
        allowed = " / ".join(sorted(ext.lstrip(".") for ext in _ASSET_KIND_EXT.get(kind, set())))
        raise VideoRenderError(f"不支持的素材格式 {suffix or '（无扩展名）'}，{kind} 仅支持：{allowed}")
    stem = raw[: -len(suffix)] if suffix else raw
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", stem)
    stem = re.sub(r"\s+", "_", stem).strip(" ._") or "asset"
    return f"{stem[:64]}{suffix}"


def _available_asset_name(directory: Path, filename: str) -> str:
    candidate = filename
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    counter = 2
    while (directory / candidate).exists():
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    return candidate


def list_assets(kind: str = "all", keyword: str = "") -> dict[str, Any]:
    """列出工坊素材库（config/video_render/assets 下的图片 / 视频 / 音频）。"""
    if kind not in {"all", "image", "video", "audio"}:
        raise VideoRenderError("素材类型仅支持 all / image / video / audio")
    asset_dir = video_render.ASSET_DIR
    asset_dir.mkdir(parents=True, exist_ok=True)
    key = str(keyword or "").strip().lower()
    counts = {"all": 0, "image": 0, "video": 0, "audio": 0}
    items: list[dict[str, Any]] = []
    for path in sorted(asset_dir.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file() or path.name.startswith(".") or path.name.endswith(".part"):
            continue
        item_kind = asset_kind_for_name(path.name)
        if not item_kind:
            continue
        counts["all"] += 1
        counts[item_kind] += 1
        if kind != "all" and item_kind != kind:
            continue
        if key and key not in path.name.lower():
            continue
        items.append(_asset_info(path))
    items.sort(key=lambda item: (item["modified_at"], item["name"].lower()), reverse=True)
    return {
        "items": items,
        "counts": counts,
        "limits": {
            key_name: {"bytes": size, "label": ASSET_LIMIT_LABELS[key_name]}
            for key_name, size in ASSET_LIMITS.items()
        },
    }


def save_asset_stream(filename: str, stream: Any) -> dict[str, Any]:
    """保存上传素材到工坊 assets 目录（同名自动追加序号），返回素材信息。"""
    raw_name = str(filename or "asset")
    ext = Path(raw_name).suffix.lower()
    kind = asset_kind_for_name(raw_name)
    if not kind:
        allowed = " / ".join(
            sorted(ext.lstrip(".") for exts in _ASSET_KIND_EXT.values() for ext in exts)
        )
        raise VideoRenderError(f"不支持的素材格式 {ext or '（无扩展名）'}，仅支持：{allowed}")
    clean_name = _clean_asset_filename(raw_name, kind)
    asset_dir = video_render.ASSET_DIR
    asset_dir.mkdir(parents=True, exist_ok=True)
    limit = ASSET_LIMITS[kind]
    target_name = _available_asset_name(asset_dir, clean_name)
    target = asset_dir / target_name
    temp = asset_dir / f".{target_name}.{uuid.uuid4().hex[:8]}.part"
    total = 0
    try:
        with temp.open("wb") as output:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8")
                total += len(chunk)
                if total > limit:
                    raise VideoRenderError(
                        f"素材体积超过上限：{kind} 素材最大 {ASSET_LIMIT_LABELS[kind]}"
                    )
                output.write(chunk)
        if total == 0:
            raise VideoRenderError("上传文件为空")
        temp.replace(target)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return _asset_info(target)


def resolve_asset_file(filename: str) -> tuple[Path, str]:
    """按素材名定位工坊 assets 文件（禁止路径穿越），返回 (路径, MIME)。"""
    name = str(filename or "").strip()
    if not name or name != Path(name).name or "/" in name or "\\" in name or name in {".", ".."}:
        raise VideoRenderError("素材名称不合法")
    asset_dir = video_render.ASSET_DIR
    path = asset_dir / name
    try:
        path.resolve().relative_to(asset_dir.resolve())
    except ValueError as exc:
        raise VideoRenderError("素材名称不合法") from exc
    if not path.is_file():
        raise FileNotFoundError("素材不存在")
    suffix = path.suffix.lower()
    if asset_kind_for_name(name) == "":
        raise VideoRenderError("不支持的素材格式")
    return path, _ASSET_MEDIA_TYPES.get(suffix, "application/octet-stream")


def delete_asset(filename: str) -> dict[str, Any]:
    path, _ = resolve_asset_file(filename)
    path.unlink()
    return {"ok": True, "name": path.name}
