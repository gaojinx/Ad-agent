"""视频工坊 AI 分镜生成：商品简报 → 大模型 → 可编辑、可直接渲染的分镜 JSON。"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
from typing import Any

from app.core import credits, video_render, video_studio
from app.core.llm import extract_json, llm_client, render_prompt

logger = logging.getLogger(__name__)

MAX_PRODUCT_CHARS = 80
MAX_SELLING_POINTS_CHARS = 400
MAX_AUDIENCE_CHARS = 80
MAX_OFFER_CHARS = 120
MAX_CTA_CHARS = 60
MAX_EXTRA_CHARS = 200
MIN_SCENES = 3
MAX_SCENES = 8
MIN_DURATION = 5
MAX_DURATION = 60
DEFAULT_DURATION = 30
DEFAULT_SCENES = 5
COLOR_PALETTE = (
    "#101828",
    "#0F766E",
    "#1D4ED8",
    "#B42318",
    "#7C3AED",
    "#111827",
    "#0E7490",
)
_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
TONE_OPTIONS = ["高能种草", "专业测评", "剧情反转", "痛点共情", "限时促销", "知识科普"]
# 广告法高风险词的确定性兜底替换（AI 改写后仍残留时使用；替换结果本身不再包含任何禁用词）
COMPLIANCE_REPLACEMENTS: dict[str, str] = {
    "最佳": "更合适",
    "最好": "更好",
    "最低价": "更优惠",
    "最便宜": "更实惠",
    "最高级": "高品质",
    "最先进": "更先进",
    "最强": "更强",
    "最有效": "更有效",
    "全网最低": "优惠力度大",
    "全网第一": "人气高",
    "销量第一": "人气热销",
    "排名第一": "热门推荐",
    "第一品牌": "热门品牌",
    "国家级": "专业级",
    "世界级": "高标准",
    "顶级": "优质",
    "顶尖": "出色",
    "极品": "优质",
    "唯一": "少有",
    "独家": "专享",
    "首个": "新款",
    "首选": "推荐",
    "万能": "多场景适用",
    "绝对": "确实",
    "永不": "不易",
    "100%": "多数情况下",
    "史无前例": "全新",
    "前所未有": "全新",
    "无与伦比": "表现出色",
    "根治": "改善",
    "包治": "帮助改善",
    "药到病除": "舒缓不适",
    "彻底治愈": "改善体验",
    "立竿见影": "快速感受",
    "立刻见效": "快速感受",
    "无效退款": "售后保障",
    "零风险": "低门槛",
    "保本": "稳健",
    "稳赚": "稳健经营",
    "稳赚不赔": "稳健经营",
    "躺赚": "轻松经营",
    "一夜暴富": "快速成长",
    "无副作用": "温和配方",
    "纯天然": "自然成分",
    "零添加": "精简配方",
    "限时秒杀": "限时活动",
    "最后一天": "活动进行中",
    "仅此一次": "限时活动",
    "错过不再": "欢迎了解",
}
_REPLACEMENTS_SORTED = sorted(COMPLIANCE_REPLACEMENTS.items(), key=lambda item: len(item[0]), reverse=True)


class VideoScriptError(ValueError):
    """AI 分镜生成错误。"""


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _selling_points_text(raw: Any) -> str:
    if isinstance(raw, (list, tuple)):
        parts = [str(item or "").strip() for item in raw]
        return "；".join(part for part in parts if part)[:MAX_SELLING_POINTS_CHARS]
    return str(raw or "").strip()[:MAX_SELLING_POINTS_CHARS]


def _normalize_color(raw: Any, fallback: str) -> str:
    match = _HEX_RE.match(str(raw or "").strip())
    if not match:
        return fallback
    value = match.group(1)
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return f"#{value.upper()}"


def _clip_field(value: Any, limit: int) -> str:
    text = str(value or "").replace("{{", "").replace("}}", "").strip()
    return text[:limit]


def _fit_durations(scenes: list[dict[str, Any]], target: float) -> None:
    """把每镜时长按比例缩放到目标总时长，同时保持 1.5~8 秒约束。"""
    count = len(scenes)
    if count == 0:
        return
    lo, hi = 1.5, 8.0
    desired = [lo] * count
    for index, scene in enumerate(scenes):
        try:
            value = float(scene.get("duration") or 0)
        except (TypeError, ValueError):
            value = target / count
        desired[index] = max(lo, min(hi, value if value > 0 else target / count))
    total = sum(desired)
    if total > 0:
        factor = target / total
        desired = [max(lo, min(hi, value * factor)) for value in desired]
    # 先按一位小数收敛，再逐 0.1 秒补齐舍入误差，保证总分镜时长精确等于目标时长
    desired = [round(max(lo, min(hi, value)), 1) for value in desired]
    diff = round(target - sum(desired), 1)
    guard = 0
    while abs(diff) >= 0.05 and guard < 400:
        guard += 1
        step = 0.1 if diff > 0 else -0.1
        # 优先调整离边界最远、且调整后仍在约束内的镜头
        candidates = [
            idx
            for idx, value in enumerate(desired)
            if lo - 1e-6 <= value + step <= hi + 1e-6
        ]
        if not candidates:
            break
        idx = max(candidates, key=lambda i: min(desired[i] - lo, hi - desired[i]))
        desired[idx] = round(desired[idx] + step, 1)
        diff = round(target - sum(desired), 1)
    for scene, value in zip(scenes, desired):
        scene["duration"] = round(value, 2)


_SHOT_TYPE_DEFAULTS = ("特写", "近景", "中景", "近景")
_CAMERA_MOVE_DEFAULTS = ("推近", "固定", "横移", "固定")


def _clean_storyboard(
    raw: Any,
    *,
    product: str,
    scene_count: int,
    target_duration: float,
    aspect: str,
    selling_points: str = "",
    audience: str = "",
    cta: str = "",
    tone: str = "",
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise VideoScriptError("AI 返回格式不是 JSON 对象，请重试")
    data = raw.get("storyboard") if isinstance(raw.get("storyboard"), dict) else raw
    raw_scenes = data.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise VideoScriptError("AI 返回的分镜为空，请重试")
    scenes: list[dict[str, Any]] = []
    for index, item in enumerate(raw_scenes[:scene_count]):
        if not isinstance(item, dict):
            continue
        fallback_color = COLOR_PALETTE[index % len(COLOR_PALETTE)]
        title = _clip_field(
            item.get("title") or item.get("text"), video_render.MAX_TITLE_CHARS
        )
        subtitle = _clip_field(
            item.get("subtitle") or item.get("caption"), video_render.MAX_SUBTITLE_CHARS
        )
        voiceover = _clip_field(item.get("voiceover"), video_render.MAX_VOICEOVER_CHARS)
        visual = _clip_field(item.get("visual"), 120) or "，".join(
            part for part in (title, subtitle) if part
        ) or f"{product}展示画面"
        action = _clip_field(item.get("action"), 120) or "人物自然展示产品，动作简洁清晰"
        scenes.append(
            {
                "duration": 3.0,
                "color": _normalize_color(item.get("color"), fallback_color),
                "title": title,
                "subtitle": subtitle,
                "voiceover": voiceover,
                "shot_type": _clip_field(item.get("shot_type"), 12)
                or _SHOT_TYPE_DEFAULTS[index % len(_SHOT_TYPE_DEFAULTS)],
                "camera_move": _clip_field(item.get("camera_move"), 12)
                or _CAMERA_MOVE_DEFAULTS[index % len(_CAMERA_MOVE_DEFAULTS)],
                "visual": visual,
                "action": action,
                "material_hint": _clip_field(item.get("material_hint"), 24)
                or f"{product}相关实拍镜头",
            }
        )
        try:
            scenes[-1]["duration"] = float(item.get("duration") or 3.0)
        except (TypeError, ValueError):
            scenes[-1]["duration"] = 3.0
    if len(scenes) < 2:
        raise VideoScriptError("AI 返回的有效镜头不足 2 个，请重试")
    _fit_durations(scenes, float(target_duration))
    width, height = video_render.ASPECT_SIZES[aspect]
    name = _clip_field(data.get("name") or f"{product}_AI投流脚本", video_render.MAX_NAME_CHARS)
    if not name:
        name = f"{product}_AI投流脚本"[: video_render.MAX_NAME_CHARS]
    raw_script = data.get("script") if isinstance(data.get("script"), dict) else {}
    first = scenes[0]
    last = scenes[-1]
    script_meta = {
        "theme": _clip_field(raw_script.get("theme"), 40) or product,
        "goal": _clip_field(raw_script.get("goal"), 60)
        or f"围绕{product}做{(tone or '高能种草')}投流短视频，促成点击与转化",
        "audience": _clip_field(raw_script.get("audience"), 60) or audience or "目标消费人群",
        "selling_points": _clip_field(raw_script.get("selling_points"), 180)
        or selling_points
        or product,
        "hook": _clip_field(raw_script.get("hook"), 80)
        or _clip_field(first.get("title") or first.get("voiceover"), 80),
        "cta": _clip_field(raw_script.get("cta"), 60)
        or cta
        or _clip_field(last.get("voiceover") or last.get("subtitle") or last.get("title"), 60),
        "shooting_notes": _clip_field(raw_script.get("shooting_notes"), 240)
        or "竖屏拍摄，主体居中；字幕避开顶部状态区、底部文案区和右侧互动按钮区；优先用真实自拍素材",
    }
    storyboard = {
        "name": name,
        "width": width,
        "height": height,
        "fps": 30,
        "script": script_meta,
        "scenes": scenes,
    }
    checked = video_render.validate_storyboard(storyboard)
    if not checked["ok"]:
        raise VideoScriptError("AI 生成的分镜未通过校验：" + "；".join(checked["errors"][:4]))
    return storyboard


def _bill_usage(owner: str, note: str) -> None:
    if not owner:
        return
    try:
        credits.bill_ai_usage(
            owner,
            getattr(llm_client, "last_usage", None),
            model_info=getattr(llm_client, "last_call_model", None),
            note=note,
        )
    except Exception as exc:  # noqa: BLE001 - 计费失败不打断已生成的分镜
        logger.warning("%s计费失败 user=%s：%s", note, owner, exc)


def _bill(owner: str) -> None:
    _bill_usage(owner, "AI 生成视频分镜")


def _bill_note(owner: str, note: str) -> None:
    _bill_usage(owner, note)


def _call_json(
    system: str,
    prompt: str,
    *,
    owner: str,
    note: str,
    failure_message: str,
    invalid_message: str,
    temperature: float = 0.5,
    max_tokens: int = 3000,
) -> tuple[Any, dict[str, Any], str]:
    """调用当前模型并解析 JSON：统一处理不可用、异常、计费与非法 JSON。"""
    if not llm_client.available:
        raise VideoScriptError("尚未配置可用模型，无法使用 AI 生成分镜")
    try:
        raw_text = llm_client.chat(
            system,
            prompt,
            json_mode=True,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except Exception as exc:  # noqa: BLE001 - 模型异常转为用户可读提示
        logger.warning("%s调用模型失败：%s", note, exc)
        raise VideoScriptError(failure_message) from exc
    _bill_note(owner, note)
    try:
        parsed = extract_json(raw_text)
    except Exception as exc:  # noqa: BLE001 - 输出不是合法 JSON
        logger.warning("%s输出非 JSON：%s", note, str(raw_text)[:300])
        raise VideoScriptError(invalid_message) from exc
    usage = copy.deepcopy(getattr(llm_client, "last_usage", None) or {})
    model_info = getattr(llm_client, "last_call_model", None) or {}
    model_name = str(model_info.get("name") or model_info.get("model") or "")
    return parsed, usage, model_name


def _voice_catalog_text(max_items: int = 24) -> str:
    try:
        catalog = video_render.tts_status()
    except Exception:  # noqa: BLE001 - 音色枚举失败不影响文本规划
        return "默认音色"
    lines: list[str] = []
    for voice in (catalog.get("voices") or [])[:max_items]:
        vid = str(voice.get("id") or voice.get("name") or "").strip()
        if not vid:
            continue
        label = str(voice.get("label") or voice.get("name") or vid)
        desc = str(voice.get("desc") or voice.get("style") or "")
        lines.append(f"{vid} | {label} | {desc}".rstrip(" |"))
    return "\n".join(lines) or str(catalog.get("default_voice") or "默认音色")


def generate_storyboard(payload: Any, *, owner: str = "") -> dict[str, Any]:
    """按商品简报调用当前模型生成分镜，返回可直接载入编辑器的 storyboard。"""
    if not isinstance(payload, dict):
        raise VideoScriptError("请求参数必须是对象")
    product = _text(payload.get("product"), MAX_PRODUCT_CHARS)
    if not product:
        raise VideoScriptError("请填写商品 / 项目名称")
    selling_points = _selling_points_text(payload.get("selling_points"))
    if not selling_points:
        raise VideoScriptError("请至少填写 1 条核心卖点")
    audience = _text(payload.get("audience"), MAX_AUDIENCE_CHARS)
    brand_name = _text(payload.get("brand_name"), MAX_PRODUCT_CHARS)
    offer = _text(payload.get("offer"), MAX_OFFER_CHARS)
    cta = _text(payload.get("cta"), MAX_CTA_CHARS)
    extra = _text(payload.get("extra"), MAX_EXTRA_CHARS)
    tone = _text(payload.get("tone"), 20) or "高能种草"

    platform_id = _text(payload.get("platform"), 24) or "douyin"
    try:
        platform = video_studio.get_platform(platform_id)
    except video_render.VideoRenderError as exc:
        raise VideoScriptError(str(exc)) from exc

    aspect = _text(payload.get("aspect"), 8) or str(platform.get("aspect") or "9:16")
    if aspect not in video_render.ASPECT_SIZES:
        raise VideoScriptError(
            f"不支持画幅 {aspect!r}，可选：{'、'.join(video_render.ASPECT_SIZES)}"
        )
    try:
        scene_count = int(payload.get("scene_count") or DEFAULT_SCENES)
    except (TypeError, ValueError) as exc:
        raise VideoScriptError("镜头数量必须是整数") from exc
    if scene_count < MIN_SCENES or scene_count > MAX_SCENES:
        raise VideoScriptError(f"镜头数量需在 {MIN_SCENES}~{MAX_SCENES} 之间")
    try:
        duration = int(float(payload.get("duration") or DEFAULT_DURATION))
    except (TypeError, ValueError) as exc:
        raise VideoScriptError("目标时长必须是数字") from exc
    if duration < MIN_DURATION or duration > MAX_DURATION:
        raise VideoScriptError(f"目标时长需在 {MIN_DURATION}~{MAX_DURATION} 秒之间")
    min_possible = round(scene_count * 1.5, 1)
    max_possible = scene_count * 8
    if duration < min_possible or duration > max_possible:
        raise VideoScriptError(
            f"目标时长与镜头数不匹配：{scene_count} 镜建议 {min_possible:g}~{max_possible} 秒"
        )
    if not llm_client.available:
        raise VideoScriptError("尚未配置可用模型，无法使用 AI 生成分镜")

    width, height = video_render.ASPECT_SIZES[aspect]
    compliance_terms = "、".join(term for term, _ in video_studio.COMPLIANCE_TERMS)
    prompt = render_prompt(
        "video_storyboard",
        product_name=product,
        brand_name=brand_name or "未提供",
        selling_points=selling_points,
        audience=audience or "通用兴趣人群",
        platform_label=platform.get("label") or platform_id,
        platform_notes=platform.get("notes") or "",
        duration=duration,
        scene_count=scene_count,
        aspect=aspect,
        resolution=f"{width}x{height}",
        tone=tone,
        offer=offer or "未提供",
        cta=cta or "点击左下角查看详情",
        extra=extra or "无",
        compliance_terms=compliance_terms,
    )
    try:
        raw_text = llm_client.chat(
            "你是短视频投流编导，只输出符合要求的 JSON。",
            prompt,
            json_mode=True,
            temperature=0.6,
            max_tokens=3000,
        )
    except Exception as exc:  # noqa: BLE001 - 模型异常转为用户可读提示
        logger.warning("AI 生成视频分镜调用模型失败：%s", exc)
        raise VideoScriptError("AI 生成分镜失败，模型暂时不可用，请稍后重试") from exc
    _bill(owner)
    try:
        parsed = extract_json(raw_text)
    except Exception as exc:  # noqa: BLE001 - 输出不是合法 JSON
        logger.warning("AI 生成视频分镜输出非 JSON：%s", str(raw_text)[:300])
        raise VideoScriptError("AI 返回内容不是合法 JSON，请重新生成") from exc

    storyboard = _clean_storyboard(
        parsed,
        product=product,
        scene_count=scene_count,
        target_duration=duration,
        aspect=aspect,
        selling_points=selling_points,
        audience=audience,
        cta=cta,
        tone=tone,
    )
    hits = video_studio.scan_compliance(storyboard)
    suggestions: list[str] = []
    if hits:
        words = "、".join(f"「{hit['word']}」" for hit in hits[:5])
        suggestions.append(f"检测到 {len(hits)} 处广告法高风险词（{words}），建议渲染前修改或先跑投放预检")
    first_dur = float(storyboard["scenes"][0]["duration"])
    if first_dur > 5.0:
        suggestions.append(f"首镜时长 {first_dur:g}s 偏长，建议缩短到 5 秒内抛出卖点")
    suggestions.append("生成结果已载入编辑器，可按实际商品调整文案，并运行「投放预检」后再渲染")

    usage = copy.deepcopy(getattr(llm_client, "last_usage", None) or {})
    model_info = getattr(llm_client, "last_call_model", None) or {}
    return {
        "ok": True,
        "storyboard": storyboard,
        "scene_count": len(storyboard["scenes"]),
        "total_duration": round(sum(float(s["duration"]) for s in storyboard["scenes"]), 2),
        "aspect": aspect,
        "platform": {"id": platform_id, "label": platform.get("label") or platform_id},
        "tone": tone,
        "compliance": {"hits": hits, "total": len(hits)},
        "suggestions": suggestions,
        "model": str(model_info.get("name") or model_info.get("model") or ""),
        "usage": usage,
    }


# ---------------------------------------------------------------- 自然语言简报规划
def plan_brief(prompt: Any, *, platform: str = "douyin", owner: str = "") -> dict[str, Any]:
    """把用户的一句话需求规划成可交给 generate_storyboard 的结构化简报。"""
    text = str(prompt or "").strip()
    if len(text) < 2:
        raise VideoScriptError("请用一句话描述商品和核心卖点")
    text = text[:600]
    platform_id = _text(platform, 24) or "douyin"
    try:
        video_studio.get_platform(platform_id)
    except video_render.VideoRenderError as exc:
        raise VideoScriptError(str(exc)) from exc
    platform_ids = [str(item.get("id")) for item in video_studio.list_platforms() if item.get("id")]
    plan_prompt = render_prompt(
        "video_storyboard_plan",
        request=text,
        default_platform=platform_id,
        platform_options=" / ".join(platform_ids) or "douyin",
        aspect_options=" / ".join(video_render.ASPECT_SIZES.keys()),
        tone_options=" / ".join(TONE_OPTIONS),
        voice_catalog=_voice_catalog_text(),
    )
    parsed, usage, model_name = _call_json(
        "你是短视频投流策划，只输出符合要求的 JSON。",
        plan_prompt,
        owner=owner,
        note="AI 规划视频简报",
        failure_message="AI 理解需求失败，模型暂时不可用，请稍后重试",
        invalid_message="AI 规划结果不是合法 JSON，请重试",
        temperature=0.4,
        max_tokens=1200,
    )
    data = parsed.get("brief") if isinstance(parsed, dict) and isinstance(parsed.get("brief"), dict) else parsed
    if not isinstance(data, dict):
        raise VideoScriptError("AI 规划结果格式异常，请重试")

    product = _text(data.get("product"), MAX_PRODUCT_CHARS) or text[: min(24, len(text))]
    selling_points = _selling_points_text(data.get("selling_points")) or text[:MAX_SELLING_POINTS_CHARS]
    if not product or not selling_points:
        raise VideoScriptError("AI 未能从描述中识别商品和卖点，请补充后重试")

    planned_platform = _text(data.get("platform"), 24).lower()
    if planned_platform not in platform_ids:
        planned_platform = platform_id
    platform_preset = video_studio.get_platform(planned_platform)
    aspect = _text(data.get("aspect"), 8)
    if aspect not in video_render.ASPECT_SIZES:
        aspect = str(platform_preset.get("aspect") or "9:16")
        if aspect not in video_render.ASPECT_SIZES:
            aspect = "9:16"

    try:
        scene_count = int(data.get("scene_count") or DEFAULT_SCENES)
    except (TypeError, ValueError):
        scene_count = DEFAULT_SCENES
    scene_count = max(MIN_SCENES, min(MAX_SCENES, scene_count))
    duration_lo = max(MIN_DURATION, math.ceil(scene_count * 1.5 - 1e-9))
    duration_hi = min(MAX_DURATION, scene_count * 8)
    try:
        duration = int(round(float(data.get("duration") or (15 if scene_count <= 5 else 24))))
    except (TypeError, ValueError):
        duration = 15 if scene_count <= 5 else 24
    duration = max(duration_lo, min(duration_hi, duration))

    tone = _text(data.get("tone"), 20) or "高能种草"
    if tone not in TONE_OPTIONS:
        tone = "高能种草"
    return {
        "product": product,
        "brand_name": _text(data.get("brand_name"), MAX_PRODUCT_CHARS),
        "selling_points": selling_points,
        "audience": _text(data.get("audience"), MAX_AUDIENCE_CHARS),
        "platform": planned_platform,
        "aspect": aspect,
        "duration": duration,
        "scene_count": scene_count,
        "tone": tone,
        "offer": _text(data.get("offer"), MAX_OFFER_CHARS),
        "cta": _text(data.get("cta"), MAX_CTA_CHARS) or "点击左下角查看详情",
        "extra": _text(data.get("extra"), MAX_EXTRA_CHARS),
        "suggested_voice": _text(data.get("suggested_voice"), 60),
        "suggested_bgm_keyword": _text(data.get("suggested_bgm_keyword"), 20),
        "planned": True,
        "model": model_name,
        "usage": usage,
    }


# ---------------------------------------------------------------- AI 改写 / 优化 / 合规修复
def _replace_compliance_terms(text: Any, fixes: set[str]) -> Any:
    if not isinstance(text, str) or not text:
        return text
    for _ in range(3):
        changed = False
        for term, replacement in _REPLACEMENTS_SORTED:
            if term in text:
                text = text.replace(term, replacement)
                fixes.add(f"「{term}」→「{replacement}」")
                changed = True
        if not changed:
            break
    return text


def sanitize_storyboard_compliance(
    storyboard: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """确定性替换分镜文案 / 品牌文案中残留的广告法高风险词，返回 (新分镜, 替换记录)。"""
    cleaned = copy.deepcopy(storyboard)
    fixes: set[str] = set()
    cleaned["name"] = _replace_compliance_terms(cleaned.get("name"), fixes)
    scenes = cleaned.get("scenes")
    if isinstance(scenes, list):
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            for field in ("title", "subtitle", "voiceover"):
                if isinstance(scene.get(field), str):
                    scene[field] = _replace_compliance_terms(scene[field], fixes)
    brand = cleaned.get("brand")
    if isinstance(brand, dict):
        for field in ("watermark_text", "disclaimer"):
            if isinstance(brand.get(field), str):
                brand[field] = _replace_compliance_terms(brand[field], fixes)
        outro = brand.get("outro")
        if isinstance(outro, dict):
            for field in ("title", "subtitle", "voiceover"):
                if isinstance(outro.get(field), str):
                    outro[field] = _replace_compliance_terms(outro[field], fixes)
    return cleaned, sorted(fixes)


def _describe_copy_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    changes: list[str] = []
    labels = (("title", "标题"), ("subtitle", "字幕"), ("voiceover", "口播"))
    before_scenes = before.get("scenes") if isinstance(before.get("scenes"), list) else []
    after_scenes = after.get("scenes") if isinstance(after.get("scenes"), list) else []
    for index, (old_scene, new_scene) in enumerate(zip(before_scenes, after_scenes)):
        if not isinstance(old_scene, dict) or not isinstance(new_scene, dict):
            continue
        for field, label in labels:
            old_value = str(old_scene.get(field) or "")
            new_value = str(new_scene.get(field) or "")
            if old_value != new_value:
                old_short = old_value if len(old_value) <= 22 else old_value[:22] + "…"
                new_short = new_value if len(new_value) <= 22 else new_value[:22] + "…"
                changes.append(f"第 {index + 1} 镜{label}：「{old_short}」→「{new_short}」")
        if abs(float(old_scene.get("duration") or 0) - float(new_scene.get("duration") or 0)) >= 0.05:
            changes.append(
                f"第 {index + 1} 镜时长：{float(old_scene.get('duration') or 0):g}s → {float(new_scene.get('duration') or 0):g}s"
            )
    if before.get("name") != after.get("name"):
        changes.append(f"分镜名称：「{before.get('name') or ''}」→「{after.get('name') or ''}」")
    return changes[:16]


def _merge_ai_copy(
    raw_storyboard: dict[str, Any],
    parsed: Any,
    *,
    target_duration: float,
) -> dict[str, Any]:
    data = parsed.get("storyboard") if isinstance(parsed, dict) and isinstance(parsed.get("storyboard"), dict) else parsed
    if not isinstance(data, dict):
        raise VideoScriptError("AI 改写结果格式异常，请重试")
    edited_scenes = data.get("scenes")
    if not isinstance(edited_scenes, list) or not edited_scenes:
        raise VideoScriptError("AI 改写结果缺少 scenes，请重试")
    merged = copy.deepcopy(raw_storyboard)
    merged_scenes = merged.get("scenes") if isinstance(merged.get("scenes"), list) else []
    for index, original_scene in enumerate(merged_scenes):
        if not isinstance(original_scene, dict):
            continue
        edited = edited_scenes[index] if index < len(edited_scenes) and isinstance(edited_scenes[index], dict) else {}
        for field, limit, alias in (
            ("title", video_render.MAX_TITLE_CHARS, "text"),
            ("subtitle", video_render.MAX_SUBTITLE_CHARS, "caption"),
            ("voiceover", video_render.MAX_VOICEOVER_CHARS, None),
        ):
            candidate = edited.get(field) if field in edited else (edited.get(alias) if alias else None)
            if isinstance(candidate, str):
                cleaned = _clip_field(candidate, limit)
                if cleaned:
                    original_scene[field] = cleaned
        if edited.get("duration") not in (None, ""):
            try:
                original_scene["duration"] = float(edited.get("duration"))
            except (TypeError, ValueError):
                pass
        if "color" in edited and not (original_scene.get("image") or original_scene.get("video")):
            original_scene["color"] = _normalize_color(
                edited.get("color"),
                str(original_scene.get("color") or COLOR_PALETTE[index % len(COLOR_PALETTE)]),
            )
    _fit_durations(merged_scenes, float(target_duration))
    return merged


def optimize_storyboard(payload: Any, *, owner: str = "") -> dict[str, Any]:
    """AI 优化文案 / 广合规修复：保留镜头数、总时长、背景素材、品牌/配音/BGM 配置。"""
    if not isinstance(payload, dict):
        raise VideoScriptError("请求参数必须是对象")
    raw_storyboard = payload.get("storyboard")
    if not isinstance(raw_storyboard, dict):
        raise VideoScriptError("请提供需要改写的分镜 storyboard")
    mode_raw = str(payload.get("mode") or "optimize").strip().lower()
    mode = "fix" if mode_raw in {"fix", "repair", "auto-fix", "autofix"} else "optimize"
    instruction = _text(payload.get("instruction"), 300)
    if not instruction:
        instruction = (
            "只改写命中广告法高风险词的标题、字幕、口播文案，把它们替换为客观可证实的表达；"
            "未命中的文案尽量保持不变，保留全部原意与结构。"
            if mode == "fix"
            else "增强前 3 秒钩子、精简字幕、让卖点和行动引导更有节奏感，保持商品事实与活动信息不变。"
        )
    checked = video_render.validate_storyboard(raw_storyboard)
    if not checked["ok"]:
        raise VideoScriptError("当前分镜校验未通过，无法 AI 优化：" + "；".join(checked["errors"][:4]))
    base_scenes = [
        scene for scene in checked["storyboard"]["scenes"] if not scene.get("generated_outro")
    ]
    if not base_scenes:
        raise VideoScriptError("当前分镜没有可改写的镜头")
    target_duration = round(sum(float(scene["duration"]) for scene in base_scenes), 2)
    scene_count = len(base_scenes)
    hits = video_studio.scan_compliance(raw_storyboard)
    issues = json.dumps(
        [
            {
                "scene": hit.get("scene"),
                "field": hit.get("field_label"),
                "word": hit.get("word"),
                "advice": hit.get("advice"),
            }
            for hit in hits[:15]
        ],
        ensure_ascii=False,
    )
    storyboard_json = json.dumps(
        {
            "name": raw_storyboard.get("name") or "",
            "scenes": [
                {
                    "title": scene.get("title") or "",
                    "subtitle": scene.get("subtitle") or "",
                    "voiceover": scene.get("voiceover") or "",
                    "duration": scene.get("duration"),
                }
                for scene in base_scenes
            ],
        },
        ensure_ascii=False,
    )
    edit_prompt = render_prompt(
        "video_storyboard_edit",
        mode_label="合规修复（只改命中高风险词与文案问题）" if mode == "fix" else "优化润色（强化钩子 / 精简字幕 / 提升口播节奏）",
        instruction=instruction,
        issues=issues if hits else "无",
        scene_count=scene_count,
        target_duration=target_duration,
        compliance_terms="、".join(term for term, _ in video_studio.COMPLIANCE_TERMS),
        storyboard_json=storyboard_json,
    )
    failure_message = (
        "AI 合规修复失败，模型暂时不可用，请稍后重试"
        if mode == "fix"
        else "AI 优化失败，模型暂时不可用，请稍后重试"
    )
    invalid_message = (
        "AI 合规修复结果不是合法 JSON，请重试" if mode == "fix" else "AI 优化结果不是合法 JSON，请重试"
    )
    parsed, usage, model_name = _call_json(
        "你是短视频投流编导和广告法合规编辑，只输出符合要求的 JSON。",
        edit_prompt,
        owner=owner,
        note="AI 合规修复视频分镜" if mode == "fix" else "AI 优化视频分镜",
        failure_message=failure_message,
        invalid_message=invalid_message,
        temperature=0.4 if mode == "fix" else 0.65,
        max_tokens=2600,
    )
    merged = _merge_ai_copy(raw_storyboard, parsed, target_duration=target_duration)
    merged, auto_fixes = sanitize_storyboard_compliance(merged)
    final_checked = video_render.validate_storyboard(merged)
    if not final_checked["ok"]:
        raise VideoScriptError("AI 改写后的分镜未通过校验：" + "；".join(final_checked["errors"][:4]))
    data = parsed.get("storyboard") if isinstance(parsed, dict) and isinstance(parsed.get("storyboard"), dict) else parsed
    summary = _text(
        data.get("summary") if isinstance(data, dict) else "",
        120,
    ) or ("已自动修复合规与文案问题" if mode == "fix" else "已完成分镜文案优化")
    changes = _describe_copy_changes(raw_storyboard, merged)
    if auto_fixes:
        changes.extend(f"合规自动替换：{item}" for item in auto_fixes[:8])
    after_hits = video_studio.scan_compliance(merged)
    return {
        "ok": True,
        "storyboard": merged,
        "summary": summary,
        "changes": changes[:16],
        "mode": mode,
        "compliance_before": len(hits),
        "compliance_after": len(after_hits),
        "compliance": {"hits": after_hits, "total": len(after_hits)},
        "model": model_name,
        "usage": usage,
    }
