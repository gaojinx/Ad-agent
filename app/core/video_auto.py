"""视频工坊 AI 自动化：一句话需求 → 自动规划 → 生成/润色分镜 → 套品牌/配音/BGM → 合规修复/预检 → 可选自动渲染。"""

from __future__ import annotations

import copy
import logging
import math
import shutil
from typing import Any
from urllib.parse import quote

from app.core import video_brand, video_render, video_script, video_studio
from app.core.video_script import VideoScriptError

logger = logging.getLogger(__name__)

_VOICE_TONE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "高能种草": ("活泼", "活力", "清亮", "种草", "带货", "明亮"),
    "专业测评": ("清朗", "沉稳", "磁性", "测评", "科技", "知性"),
    "剧情反转": ("活泼", "抑扬", "叙事", "清晰", "青春"),
    "痛点共情": ("温柔", "亲和", "沉稳", "舒缓", "知性"),
    "限时促销": ("活力", "活泼", "促销", "有冲击力", "明亮"),
    "知识科普": ("沉稳", "清朗", "知性", "叙事", "标准"),
}
_BGM_TOKENS = ("bgm", "music", "配乐", "伴奏", "背景", "轻快", "舒缓", "动感")
_NON_BGM_TOKENS = ("口播", "voice", "配音", "vocals", "旁白", "voiceover")


def _step(steps: list[dict[str, Any]], key: str, name: str, status: str, detail: str) -> None:
    steps.append({"key": key, "name": name, "status": status, "detail": detail})


def _set_step(steps: list[dict[str, Any]], key: str, status: str, detail: str) -> None:
    for step in reversed(steps):
        if step.get("key") == key:
            step["status"] = status
            step["detail"] = detail
            return
    _step(steps, key, key, status, detail)


def _discard_failed_job(job_id: str) -> None:
    """清理自动重试前那次失败的渲染任务目录。"""
    if not job_id or "/" in job_id or "\\" in job_id or ".." in job_id:
        return
    try:
        base = video_render.OUTPUT_DIR.resolve()
        target = (video_render.OUTPUT_DIR / job_id).resolve()
        target.relative_to(base)
        if target != base and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    except Exception:  # noqa: BLE001 - 清理失败不影响主流程
        pass


def _voice_label(voice: dict[str, Any]) -> str:
    return str(voice.get("label") or voice.get("name") or voice.get("id") or "")


def _find_voice(voices: list[dict[str, Any]], value: str) -> dict[str, Any] | None:
    wanted = str(value or "").strip()
    if not wanted:
        return None
    wanted_lower = wanted.lower()
    for voice in voices:
        fields = (
            str(voice.get("id") or ""),
            str(voice.get("name") or ""),
            str(voice.get("label") or ""),
            str(voice.get("base_voice") or ""),
        )
        if wanted in fields or wanted_lower in {item.lower() for item in fields if item}:
            return voice
    return None


def _pick_voice(
    catalog: dict[str, Any],
    *,
    tone: str,
    platform: str,
    requested: str = "",
    suggested: str = "",
) -> tuple[dict[str, Any] | None, str]:
    """按手动指定 → AI 推荐 → 风格评分 的顺序选择配音音色。"""
    voices = [voice for voice in (catalog.get("voices") or []) if isinstance(voice, dict)]
    if not voices:
        return None, ""
    if requested and requested.lower() not in {"auto", "none", "off"}:
        found = _find_voice(voices, requested)
        if found:
            return found, "手动指定音色"
    if suggested:
        found = _find_voice(voices, suggested)
        if found:
            return found, "AI 规划推荐音色"
    keywords = _VOICE_TONE_KEYWORDS.get(tone) or ("标准", "清晰", "自然")

    def score(voice: dict[str, Any]) -> int:
        blob = " ".join(
            str(voice.get(field) or "")
            for field in ("label", "style", "desc", "group_label", "variant")
        )
        value = 0
        for keyword in keywords:
            if keyword in blob:
                value += 3
        if str(voice.get("variant") or "") == "standard":
            value += 1
        if platform == "kuaishou" and any(k in blob for k in ("活泼", "高能", "热情")):
            value += 2
        if platform in {"tencent", "qianchuan"} and any(k in blob for k in ("沉稳", "清朗", "温柔")):
            value += 1
        return value

    ranked = sorted(enumerate(voices), key=lambda item: (-score(item[1]), item[0]))
    return ranked[0][1], f"按「{tone}」风格自动匹配"


def _audio_readable(filename: str) -> bool:
    """确认素材库里的音频能被 ffmpeg 正常读取，避免自动选到损坏 / 伪装音频导致渲染失败。"""
    path = video_render.ASSET_DIR / str(filename or "")
    try:
        return bool(path.is_file()) and float(video_render._probe_audio_duration(path)) > 0.05
    except Exception:  # noqa: BLE001 - 探测失败视为不可用
        return False


def _pick_bgm(keyword: str = "") -> dict[str, Any] | None:
    """从工坊素材库的音频素材里优先挑选 BGM / 配乐类音频，并跳过损坏音频。"""
    try:
        listing = video_studio.list_assets("audio")
    except Exception:  # noqa: BLE001 - 素材库异常不影响主流程
        return None
    items = [item for item in (listing.get("items") or []) if isinstance(item, dict) and item.get("name")]
    usable = [
        item
        for item in items
        if not any(token in str(item.get("name") or "").lower() for token in _NON_BGM_TOKENS)
    ]
    if not usable:
        return None
    wanted = str(keyword or "").strip().lower()

    def score(item: dict[str, Any]) -> int:
        name = str(item.get("name") or "").lower()
        value = 0
        if wanted and wanted in name:
            value += 6
        for token in _BGM_TOKENS:
            if token in name:
                value += 3
                break
        return value

    ranked = sorted(enumerate(usable), key=lambda pair: (-score(pair[1]), pair[0]))
    for _, item in ranked:
        if _audio_readable(str(item.get("name") or "")):
            return item
    return None


def _brand_from_preset(preset: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """把保存的品牌预设转成 storyboard.brand 对象；缺失的 Logo 素材会自动跳过并给出提示。"""
    notes: list[str] = []
    brand: dict[str, Any] = {
        "preset_id": str(preset.get("id") or ""),
        "logo": str(preset.get("logo") or ""),
        "logo_position": preset.get("logo_position") or "top-left",
        "logo_scale": preset.get("logo_scale", 0.12),
        "logo_opacity": preset.get("logo_opacity", 1.0),
        "watermark_text": preset.get("watermark_text") or "",
        "watermark_opacity": preset.get("watermark_opacity", 0.22),
        "brand_color": preset.get("brand_color") or "#2563EB",
        "disclaimer": preset.get("disclaimer") or "",
        "outro": copy.deepcopy(preset.get("outro") or {}),
    }
    logo = brand["logo"]
    if logo and not (video_render.ASSET_DIR / logo).is_file():
        brand["logo"] = ""
        notes.append(f"Logo 素材 {logo} 不存在，已跳过 Logo")
    return brand, notes


def _resolve_brief(
    payload: dict[str, Any],
    *,
    owner: str,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    prompt = str(payload.get("prompt") or "").strip()
    raw_platform = str(payload.get("platform") or "").strip().lower()
    explicit_platform = raw_platform not in {"", "auto", "默认", "自动"}
    default_platform = raw_platform if explicit_platform else "douyin"
    try:
        video_studio.get_platform(default_platform)
    except video_render.VideoRenderError as exc:
        raise VideoScriptError(str(exc)) from exc

    if prompt:
        planned = video_script.plan_brief(prompt, platform=default_platform, owner=owner)
        brief = {
            key: planned.get(key)
            for key in (
                "product",
                "brand_name",
                "selling_points",
                "audience",
                "platform",
                "aspect",
                "duration",
                "scene_count",
                "tone",
                "offer",
                "cta",
                "extra",
            )
        }
        brief["suggested_voice"] = planned.get("suggested_voice") or ""
        brief["suggested_bgm_keyword"] = planned.get("suggested_bgm_keyword") or ""
        _step(
            steps,
            "plan",
            "AI 理解需求",
            "done",
            f"商品「{brief['product']}」 · {brief['scene_count']} 镜 / {brief['duration']} 秒 · {brief['tone']}",
        )
    elif str(payload.get("product") or "").strip() and str(payload.get("selling_points") or "").strip():
        brief = {
            "product": payload.get("product"),
            "brand_name": payload.get("brand_name") or "",
            "selling_points": payload.get("selling_points"),
            "audience": payload.get("audience") or "",
            "platform": default_platform,
            "aspect": payload.get("aspect") or "",
            "duration": payload.get("duration") or video_script.DEFAULT_DURATION,
            "scene_count": payload.get("scene_count") or video_script.DEFAULT_SCENES,
            "tone": payload.get("tone") or "高能种草",
            "offer": payload.get("offer") or "",
            "cta": payload.get("cta") or "",
            "extra": payload.get("extra") or "",
            "suggested_voice": "",
            "suggested_bgm_keyword": "",
        }
        _step(steps, "plan", "AI 理解需求", "skipped", "已使用填写好的结构化简报，无需 AI 解析")
    else:
        raise VideoScriptError("请先描述你的商品和卖点，或填写商品与核心卖点")

    if explicit_platform:
        brief["platform"] = default_platform
    aspect_override = str(payload.get("aspect") or "").strip()
    if aspect_override:
        if aspect_override not in video_render.ASPECT_SIZES:
            raise VideoScriptError(
                f"不支持画幅 {aspect_override!r}，可选：{'、'.join(video_render.ASPECT_SIZES)}"
            )
        brief["aspect"] = aspect_override
    if payload.get("tone"):
        brief["tone"] = str(payload.get("tone") or "").strip()[:20] or brief.get("tone") or "高能种草"
    try:
        scene_count = int(payload.get("scene_count") or brief.get("scene_count") or video_script.DEFAULT_SCENES)
    except (TypeError, ValueError) as exc:
        raise VideoScriptError("镜头数量必须是整数") from exc
    scene_count = max(video_script.MIN_SCENES, min(video_script.MAX_SCENES, scene_count))
    brief["scene_count"] = scene_count
    lo = max(video_script.MIN_DURATION, math.ceil(scene_count * 1.5 - 1e-9))
    hi = min(video_script.MAX_DURATION, scene_count * 8)
    try:
        duration = int(round(float(payload.get("duration") or brief.get("duration") or video_script.DEFAULT_DURATION)))
    except (TypeError, ValueError) as exc:
        raise VideoScriptError("目标时长必须是数字") from exc
    brief["duration"] = max(lo, min(hi, duration))
    if not len(str(brief.get("selling_points") or "").strip()):
        brief["selling_points"] = brief.get("product") or prompt
    return brief


def _public_job(manifest: dict[str, Any]) -> dict[str, Any]:
    job_id = str(manifest.get("job_id") or "")
    output_dir = str(manifest.get("output_dir") or job_id)
    items: list[dict[str, Any]] = []
    for item in manifest.get("items") or []:
        if not isinstance(item, dict):
            continue
        payload = dict(item)
        file_name = str(item.get("file") or "")
        payload["download_url"] = (
            f"/video-render/jobs/{job_id}/videos/{quote(file_name)}" if file_name else ""
        )
        items.append(payload)
    return {
        "ok": bool(items) and all(bool(item.get("ok")) for item in items),
        "job_id": job_id,
        "created_at": manifest.get("created_at", ""),
        "schema_version": manifest.get("schema_version", video_render.SCHEMA_VERSION),
        "summary": manifest.get("summary") or {"total": 0, "ok": 0, "failed": 0},
        "output_dir": f"config/video_render/output/{output_dir}",
        "items": items,
    }


def auto_produce(payload: Any, *, owner: str = "") -> dict[str, Any]:
    """AI 一键成片流水线：尽量自动完成每一步，润色 / 修复等增强步骤失败时降级继续。"""
    if not isinstance(payload, dict):
        raise VideoScriptError("请求参数必须是对象")
    steps: list[dict[str, Any]] = []
    brief = _resolve_brief(payload, owner=owner, steps=steps)

    # 1) 生成分镜
    generated = video_script.generate_storyboard(brief, owner=owner)
    storyboard: dict[str, Any] = copy.deepcopy(generated["storyboard"])
    _step(
        steps,
        "storyboard",
        "生成分镜",
        "done",
        f"生成 {generated['scene_count']} 镜 / {generated['total_duration']:g} 秒，模型 {generated.get('model') or '当前模型'}",
    )
    automation: dict[str, Any] = {
        "brand": None,
        "voice": None,
        "bgm": None,
        "polished": False,
        "fixed": [],
    }

    # 2) 可选 AI 润色（失败降级保留原分镜）
    polish = payload.get("polish")
    polish_enabled = True if polish is None else bool(polish)
    if polish_enabled:
        try:
            polished = video_script.optimize_storyboard(
                {"storyboard": storyboard, "mode": "optimize"}, owner=owner
            )
            storyboard = polished["storyboard"]
            automation["polished"] = True
            detail = str(polished.get("summary") or "已完成文案润色")
            if polished.get("changes"):
                detail += f"（调整 {len(polished['changes'])} 处）"
            _step(steps, "polish", "AI 润色文案", "done", detail)
        except VideoScriptError as exc:
            _step(steps, "polish", "AI 润色文案", "failed", f"已跳过润色：{exc}")
    else:
        _step(steps, "polish", "AI 润色文案", "skipped", "已关闭 AI 润色")

    # 3) 自动套用品牌预设（指定 id / 自动选最近更新 / 关闭）
    use_brand = payload.get("use_brand")
    brand_id = str(payload.get("brand_id") or "").strip()
    if use_brand is False or brand_id.lower() in {"none", "off", "false", "0"}:
        _step(steps, "brand", "套用品牌包", "skipped", "已关闭品牌包套用")
    else:
        presets = video_brand.list_brands()
        preset: dict[str, Any] | None = None
        if brand_id and brand_id.lower() not in {"auto", "default"}:
            preset = video_brand.get_brand(brand_id)
            if preset is None:
                _step(steps, "brand", "套用品牌包", "failed", f"未找到品牌预设 {brand_id}，已跳过")
            else:
                automation["brand"] = {"id": preset.get("id"), "name": preset.get("name")}
        elif presets:
            preset = presets[0]
            automation["brand"] = {"id": preset.get("id"), "name": preset.get("name")}
        if preset is not None:
            brand_payload, notes = _brand_from_preset(preset)
            candidate = copy.deepcopy(storyboard)
            candidate["brand"] = brand_payload
            checked = video_render.validate_storyboard(candidate)
            if checked["ok"]:
                storyboard = candidate
                outro_text = str((brand_payload.get("outro") or {}).get("title") or "")
                detail = f"品牌预设「{preset.get('name')}」" + ("，含片尾" if outro_text else "")
                if notes:
                    detail += "；" + "；".join(notes)
                _step(steps, "brand", "套用品牌包", "done", detail)
            else:
                _step(
                    steps,
                    "brand",
                    "套用品牌包",
                    "failed",
                    "品牌配置未通过校验，已跳过：" + "；".join(checked["errors"][:3]),
                )
                automation["brand"] = None
        elif not brand_id or brand_id.lower() in {"auto", "default"}:
            _step(steps, "brand", "套用品牌包", "skipped", "还没有保存品牌预设，已跳过")

    # 4) 自动配音
    try:
        catalog = video_render.tts_status()
    except Exception as exc:  # noqa: BLE001
        catalog = {"available": False, "voices": [], "error": str(exc)}
    if catalog.get("available") and (catalog.get("voices") or []):
        voice, voice_reason = _pick_voice(
            catalog,
            tone=str(brief.get("tone") or "高能种草"),
            platform=str(brief.get("platform") or "douyin"),
            requested=str(payload.get("voice") or ""),
            suggested=str(brief.get("suggested_voice") or ""),
        )
        if voice:
            storyboard["tts"] = {"voice": str(voice.get("id") or ""), "rate": 0}
            automation["voice"] = {
                "id": voice.get("id"),
                "label": _voice_label(voice),
                "reason": voice_reason,
            }
            _step(steps, "voice", "自动配音", "done", f"{_voice_label(voice)}（{voice_reason}）")
        else:
            _step(steps, "voice", "自动配音", "skipped", "音色列表为空，已跳过配音")
    else:
        _step(
            steps,
            "voice",
            "自动配音",
            "skipped",
            str(catalog.get("error") or "当前环境没有可用 TTS，已跳过配音"),
        )

    # 5) 自动 BGM（从素材库音频中挑选）
    bgm = _pick_bgm(str(brief.get("suggested_bgm_keyword") or ""))
    if bgm:
        storyboard["bgm"] = {"path": str(bgm.get("name") or ""), "volume": 0.16}
        automation["bgm"] = {"name": bgm.get("name")}
        _step(steps, "bgm", "自动配乐", "done", f"使用素材库音频「{bgm.get('name')}」，音量 0.16")
    else:
        _step(steps, "bgm", "自动配乐", "skipped", "素材库暂无音频素材，已跳过 BGM")

    # 6) 合规检查 + 预检，阻断时尝试 AI 自动修复
    storyboard, fixed_terms = video_script.sanitize_storyboard_compliance(storyboard)
    try:
        preflight = video_studio.preflight_storyboard(
            storyboard, platform=str(brief.get("platform") or "douyin")
        )
    except video_render.VideoRenderError as exc:
        raise VideoScriptError(str(exc)) from exc
    if fixed_terms:
        automation["fixed"].extend(fixed_terms)
        _step(
            steps,
            "compliance",
            "合规自检",
            "done",
            f"自动替换 {len(fixed_terms)} 处高风险用语：" + "；".join(fixed_terms[:4]),
        )
    else:
        _step(
            steps,
            "compliance",
            "合规自检",
            "done",
            "未发现广告法高风险词" if not preflight["compliance"]["total"] else f"仍有 {preflight['compliance']['total']} 处命中",
        )

    if not preflight.get("publishable"):
        fix_summary = ""
        fix_applied = False
        try:
            fixed = video_script.optimize_storyboard(
                {"storyboard": storyboard, "mode": "fix"}, owner=owner
            )
            storyboard = fixed["storyboard"]
            storyboard, extra_fixes = video_script.sanitize_storyboard_compliance(storyboard)
            if extra_fixes:
                automation["fixed"].extend(extra_fixes)
            preflight = video_studio.preflight_storyboard(
                storyboard, platform=str(brief.get("platform") or "douyin")
            )
            fix_summary = str(fixed.get("summary") or "已完成 AI 合规修复")
            fix_applied = True
        except VideoScriptError as exc:
            fix_summary = str(exc)
        if preflight.get("publishable"):
            _step(steps, "autofix", "AI 自动修复", "done", fix_summary)
        elif fix_applied:
            reasons = "；".join((preflight.get("errors") or [])[:3]) or "预检未通过"
            _step(steps, "autofix", "AI 自动修复", "failed", f"已改写文案，但预检仍有阻断项：{reasons}")
        else:
            _step(steps, "autofix", "AI 自动修复", "failed", f"未能自动修复：{fix_summary}")
    else:
        _step(steps, "autofix", "AI 自动修复", "skipped", "预检已通过，无需修复")

    # 7) 自动渲染
    auto_render = payload.get("auto_render")
    render_enabled = True if auto_render is None else bool(auto_render)
    job: dict[str, Any] | None = None
    error = ""
    if render_enabled:
        checked = video_render.validate_storyboard(storyboard)
        if not checked["ok"]:
            error = "分镜校验失败，无法渲染：" + "；".join(checked["errors"][:4])
            _step(steps, "render", "自动渲染", "failed", error)
        else:

            def try_render(candidate: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
                try:
                    manifest = video_render.render_single(candidate)
                    payload = _public_job(manifest)
                    if payload.get("ok"):
                        return payload, ""
                    item = (payload.get("items") or [{}])[0]
                    return payload, str(item.get("error") or "成片校验未通过")
                except Exception as exc:  # noqa: BLE001 - 渲染失败保留已生成的分镜
                    return None, str(exc)

            job, error = try_render(storyboard)
            retry_note = ""
            bgm_name = str((storyboard.get("bgm") or {}).get("path") or "")
            if (not job or not job.get("ok")) and bgm_name:
                failed_job_id = (job or {}).get("job_id") or ""
                retry_storyboard = copy.deepcopy(storyboard)
                retry_storyboard.pop("bgm", None)
                retry_job, retry_error = try_render(retry_storyboard)
                if retry_job and retry_job.get("ok"):
                    _discard_failed_job(failed_job_id)
                    storyboard = retry_storyboard
                    automation["bgm"] = None
                    _set_step(
                        steps,
                        "bgm",
                        "failed",
                        f"素材库音频「{bgm_name}」无法正常混音，已自动去除 BGM 继续出片",
                    )
                    job = retry_job
                    error = ""
                    retry_note = "；已自动去除不可用 BGM 重试成功"
                else:
                    _discard_failed_job(failed_job_id)
                    job = retry_job or job
                    error = retry_error or error
            if job and job.get("ok"):
                item = (job.get("items") or [{}])[0]
                render_info = item.get("render") or {}
                _step(
                    steps,
                    "render",
                    "自动渲染",
                    "done",
                    f"任务 {job.get('job_id')} · {render_info.get('scenes', len(storyboard.get('scenes') or []))} 镜 · "
                    f"{render_info.get('target_duration', 0):g}s · 已通过成片校验{retry_note}",
                )
            else:
                if not error:
                    item = ((job or {}).get("items") or [{}])[0]
                    error = str(item.get("error") or "成片校验未通过")
                _step(steps, "render", "自动渲染", "failed", error)
    else:
        _step(steps, "render", "自动渲染", "skipped", "已关闭自动渲染，分镜已载入编辑器")

    suggestions: list[str] = list(generated.get("suggestions") or [])
    if not automation["voice"]:
        suggestions.append("当前没有可用配音音色，成片可能缺少口播音频")
    if not preflight.get("publishable"):
        suggestions.append("投放预检仍有阻断项：" + "；".join((preflight.get("errors") or [])[:3]))
    if job and job.get("ok"):
        suggestions.append("成片已生成，可直接在下方预览、审片分享或下载交付包")
    return {
        "ok": not (render_enabled and not (job and job.get("ok"))),
        "brief": {key: value for key, value in brief.items() if not key.startswith("suggested_")},
        "storyboard": storyboard,
        "steps": steps,
        "automation": automation,
        "preflight": preflight,
        "job": job,
        "suggestions": suggestions,
        "error": error,
        "model": generated.get("model") or "",
        "usage": generated.get("usage") or {},
    }
