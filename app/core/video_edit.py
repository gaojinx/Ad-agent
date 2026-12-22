"""按拍摄脚本从公司自拍素材粗剪：自动切分镜头、选段、裁剪起点/倍速/原声，并套品牌/配音/BGM。"""

from __future__ import annotations

import copy
import logging
import math
import re
from pathlib import Path
from typing import Any

from app.core import material_analysis, video_auto, video_brand, video_quality, video_render, video_studio
from app.core.video_render import VideoRenderError

logger = logging.getLogger(__name__)

_MATERIAL_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_HINT_SPLIT_RE = re.compile(r"[，,。；;、/|｜\s]+")
_MAX_WINDOW_SECONDS = 5.0
_MIN_WINDOW_SECONDS = 0.9
_SHOT_DEFAULT = ("特写", "近景", "中景", "近景")
_MOVE_DEFAULT = ("推近", "固定", "横移", "固定")


class VideoEditError(ValueError):
    """粗剪参数或素材错误。"""


def _step(steps: list[dict[str, Any]], key: str, name: str, status: str, detail: str) -> None:
    steps.append({"key": key, "name": name, "status": status, "detail": detail})


def _safe_material_name(raw: Any) -> str:
    name = str(raw or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        raise VideoEditError(f"非法素材文件名：{raw!r}")
    return name


def _resolve_material_names(payload: dict[str, Any], storyboard: dict[str, Any]) -> list[str]:
    raw_list = payload.get("materials")
    names: list[str] = []
    if isinstance(raw_list, list) and raw_list:
        names = [_safe_material_name(item) for item in raw_list if str(item or "").strip()]
    if not names:
        seen: set[str] = set()
        for scene in storyboard.get("scenes") or []:
            if isinstance(scene, dict) and scene.get("video"):
                value = _safe_material_name(scene.get("video"))
                if value not in seen:
                    seen.add(value)
                    names.append(value)
    if not names:
        try:
            listing = video_studio.list_assets("video")
        except Exception as exc:  # noqa: BLE001
            raise VideoEditError(f"读取素材库失败：{exc}") from exc
        names = [str(item.get("name") or "") for item in listing.get("items") or [] if item.get("name")]
    if not names:
        raise VideoEditError("素材库还没有视频素材，请先上传公司自拍的视频素材，再按脚本粗剪")
    validated: list[str] = []
    for name in names:
        path = video_render.ASSET_DIR / name
        if path.suffix.lower() not in video_render.VIDEO_EXTENSIONS:
            raise VideoEditError(f"「{name}」不是视频素材，粗剪只接受 MP4/MOV/WEBM/MKV/M4V")
        if not path.is_file():
            raise VideoEditError(f"素材库中找不到视频素材「{name}」")
        if name not in validated:
            validated.append(name)
    return validated


def _split_windows(start: float, end: float) -> list[tuple[float, float]]:
    span = max(0.0, end - start)
    if span < _MIN_WINDOW_SECONDS:
        return []
    if span <= _MAX_WINDOW_SECONDS + 1.0:
        return [(round(start, 3), round(end, 3))]
    pieces = max(1, int(math.ceil(span / _MAX_WINDOW_SECONDS)))
    step = span / pieces
    return [
        (round(start + i * step, 3), round(min(end, start + (i + 1) * step), 3))
        for i in range(pieces)
        if step >= _MIN_WINDOW_SECONDS
    ]


def analyze_material(name: str, *, order: int = 0) -> dict[str, Any]:
    """分析一条素材：切点、可用镜头窗口与每段画面质量。结果按文件 mtime/size 缓存。"""
    path = video_render.ASSET_DIR / name
    try:
        stat = path.stat()
    except OSError as exc:
        raise VideoEditError(f"素材不存在：{name}") from exc
    key = (name, stat.st_mtime_ns, stat.st_size)
    cached = _MATERIAL_CACHE.get(key)
    if cached is not None:
        result = copy.deepcopy(cached)
        result["order"] = order
        return result
    probe = video_render.probe_video(path)
    if not probe.get("ok"):
        raise VideoEditError(f"视频素材「{name}」无法解析：{probe.get('error') or '文件损坏'}")
    duration = float(probe.get("duration") or 0)
    cuts, cut_error = material_analysis._detect_scene_cuts(path, duration)
    segments = material_analysis._segments_from_cuts(cuts, duration)
    if not segments:
        segments = [(0.0, round(duration, 3))]
    windows: list[dict[str, Any]] = []
    for seg_start, seg_end in segments:
        for start, end in _split_windows(seg_start, seg_end):
            span = round(end - start, 3)
            if span < _MIN_WINDOW_SECONDS:
                continue
            mid = start + span * 0.5
            stats, frame_error = video_quality._grab_video_frame(path, mid)
            if stats is None:
                score = 35.0
                notes = [frame_error or "无法抽帧"]
            else:
                score, notes = video_quality._score_frame_stats(stats)
                # 镜头边界附近画面常更稳定；质量分过高时稍微平衡，避免永远只选同一段
                score += min(6.0, span * 0.8)
            windows.append(
                {
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "span": span,
                    "score": round(max(0.0, min(100.0, score)), 1),
                    "stats": stats or {},
                    "notes": notes,
                    "material": name,
                }
            )
    if not windows:
        # 极短素材兜底：整段作为一个窗口
        windows.append(
            {
                "start": 0.0,
                "end": round(max(duration, 0.5), 2),
                "span": round(max(duration, 0.5), 2),
                "score": 45.0,
                "stats": {},
                "notes": ["素材过短，将按倍速或循环补足镜头时长"],
                "material": name,
            }
        )
    result = {
        "name": name,
        "order": order,
        "duration": round(duration, 2),
        "width": int(probe.get("width") or 0),
        "height": int(probe.get("height") or 0),
        "fps": round(float(probe.get("fps") or 0), 2),
        "has_audio": bool(probe.get("has_audio")),
        "cuts": cuts,
        "cut_error": cut_error,
        "windows": windows,
        "avg_score": round(sum(item["score"] for item in windows) / len(windows), 1),
    }
    _MATERIAL_CACHE[key] = copy.deepcopy(result)
    return result


def _hint_tokens(scene: dict[str, Any]) -> list[str]:
    text = " ".join(
        str(scene.get(key) or "")
        for key in ("material_hint", "visual", "shot_type", "title", "action")
    )
    tokens: list[str] = []
    for part in _HINT_SPLIT_RE.split(text):
        part = part.strip().lower()
        if len(part) >= 2 and part not in tokens:
            tokens.append(part)
    return tokens


def _match_bonus(window: dict[str, Any], scene: dict[str, Any], tokens: list[str]) -> float:
    name = str(window.get("material") or "")
    stem = Path(name).stem.lower()
    blob = f"{name.lower()} {stem}"
    bonus = 0.0
    for token in tokens:
        if token in blob or (len(stem) >= 2 and stem in token):
            bonus += 12.0
            break
    for label in _SHOT_DEFAULT:
        if label in str(scene.get("shot_type") or "") and label in blob:
            bonus += 6.0
            break
    hint = str(scene.get("material_hint") or "").strip().lower()
    if hint and len(hint) >= 2 and hint in blob:
        bonus += 8.0
    return bonus


def _pick_window(
    scene: dict[str, Any],
    materials: list[dict[str, Any]],
    used: dict[tuple[str, float], int],
    previous_material: str,
) -> tuple[dict[str, Any], float, bool]:
    """为一个脚本镜头挑选最合适的素材窗口，返回 (window, speed, reused)。"""
    duration = max(float(scene.get("duration") or 2.0), 0.4)
    tokens = _hint_tokens(scene)
    candidates: list[tuple[float, dict[str, Any], float, bool]] = []
    fallback: list[tuple[float, dict[str, Any], float, bool]] = []
    for material in materials:
        for window in material["windows"]:
            ratio = window["span"] / duration
            reused = (window["material"], window["start"]) in used
            if ratio >= 1.0:
                speed = 1.0
                quality_penalty = 0.0
            elif ratio >= 0.55:
                speed = max(0.5, math.floor((ratio / 0.05)) * 0.05)
                speed = min(1.0, round(speed, 2))
                quality_penalty = 7.0 if speed < 0.8 else 3.0
            else:
                speed = 0.5
                quality_penalty = 16.0
            score = (
                float(window["score"])
                + _match_bonus(window, scene, tokens)
                - quality_penalty
                - (8.0 if reused else 0.0)
                - material.get("order", 0) * 0.15
            )
            if previous_material and window["material"] == previous_material and not reused:
                score += 2.0
            entry = (score, window, speed, reused)
            if ratio >= 0.55 and not reused:
                candidates.append(entry)
            fallback.append(entry)
    pool = candidates or fallback
    if not pool:
        # 所有素材都被用过后允许复用最佳窗口
        for material in materials:
            for window in material["windows"]:
                ratio = window["span"] / duration
                speed = 1.0 if ratio >= 1.0 else max(0.5, min(1.0, round(ratio, 2)))
                pool.append((float(window["score"]) - 10.0, window, speed, True))
    pool.sort(key=lambda item: item[0], reverse=True)
    best_score, best_window, best_speed, best_reused = pool[0]
    return best_window, best_speed, best_reused


def _default_script(storyboard: dict[str, Any], scenes: list[dict[str, Any]]) -> dict[str, str]:
    raw = storyboard.get("script") if isinstance(storyboard.get("script"), dict) else {}
    first, last = scenes[0], scenes[-1]
    name = str(storyboard.get("name") or "投流短视频")

    def _pick(source: dict[str, Any], keys: tuple[str, ...]) -> str:
        for key in keys:
            value = str(source.get(key) or "").strip()
            if value:
                return value[:120]
        return ""

    visual_points = "；".join(
        _pick(scene, ("subtitle", "title", "visual")) for scene in scenes[:4] if scene
    )
    return {
        "theme": str(raw.get("theme") or name)[:60],
        "goal": str(raw.get("goal") or "围绕当前主题做投流短视频，突出核心卖点并引导转化")[:80],
        "audience": str(raw.get("audience") or "目标消费人群")[:80],
        "selling_points": str(raw.get("selling_points") or visual_points or name)[:240],
        "hook": str(raw.get("hook") or _pick(first, ("title", "voiceover", "subtitle")) or name)[:100],
        "cta": str(
            raw.get("cta")
            or _pick(last, ("voiceover", "title", "subtitle"))
            or "点击下方了解更多"
        )[:80],
        "shooting_notes": str(
            raw.get("shooting_notes")
            or "按脚本从自拍素材粗剪：每镜保留真实画面，字幕避开底部与右侧安全区"
        )[:300],
    }


def _apply_voice_brand_bgm(
    storyboard: dict[str, Any],
    payload: dict[str, Any],
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    automation: dict[str, Any] = {"brand": None, "voice": None, "bgm": None}
    # 品牌包
    brand_id = str(payload.get("brand_id") or "auto").strip()
    if brand_id.lower() not in {"none", "off", "false", "0"}:
        preset: dict[str, Any] | None = None
        if brand_id.lower() in {"auto", "default", ""}:
            presets = video_brand.list_brands()
            preset = presets[0] if presets else None
        else:
            preset = video_brand.get_brand(brand_id)
        if preset:
            brand_payload, notes = video_auto._brand_from_preset(preset)
            candidate = copy.deepcopy(storyboard)
            candidate["brand"] = brand_payload
            checked = video_render.validate_storyboard(candidate)
            if checked["ok"]:
                storyboard["brand"] = brand_payload
                automation["brand"] = {"id": preset.get("id"), "name": preset.get("name")}
                _step(
                    steps,
                    "brand",
                    "套用品牌包",
                    "done",
                    f"品牌预设「{preset.get('name')}」" + (f"；{'；'.join(notes)}" if notes else ""),
                )
            else:
                _step(steps, "brand", "套用品牌包", "failed", "品牌配置未通过校验，已跳过")
        else:
            _step(steps, "brand", "套用品牌包", "skipped", "未找到可用品牌包，已跳过")
    else:
        _step(steps, "brand", "套用品牌包", "skipped", "已关闭品牌包")

    # 配音音色
    voice_req = str(payload.get("voice") or "auto").strip()
    has_voiceover = any(str(scene.get("voiceover") or "").strip() for scene in storyboard["scenes"])
    if has_voiceover and voice_req.lower() not in {"none", "off", "false", "0"}:
        try:
            catalog = video_render.tts_status()
        except Exception as exc:  # noqa: BLE001
            catalog = {"available": False, "voices": [], "error": str(exc)}
        if catalog.get("available") and catalog.get("voices"):
            voice, reason = video_auto._pick_voice(
                catalog,
                tone=str(payload.get("tone") or "高能种草"),
                platform=str(payload.get("platform") or "douyin"),
                requested=voice_req,
            )
            if voice:
                storyboard["tts"] = {"voice": str(voice.get("id") or ""), "rate": 0}
                automation["voice"] = {
                    "id": voice.get("id"),
                    "label": video_auto._voice_label(voice),
                    "reason": reason,
                }
                _step(steps, "voice", "匹配配音音色", "done", f"{video_auto._voice_label(voice)}（{reason}）")
        else:
            _step(steps, "voice", "匹配配音音色", "skipped", "当前没有可用 TTS")
    elif has_voiceover:
        _step(steps, "voice", "匹配配音音色", "skipped", "未指定音色，渲染时沿用默认音色")
    else:
        _step(steps, "voice", "匹配配音音色", "skipped", "镜头没有口播文案")

    # BGM
    bgm_req = str(payload.get("bgm") or "auto").strip()
    if bgm_req.lower() not in {"none", "off", "false", "0"}:
        bgm_name = ""
        if bgm_req.lower() in {"auto", "default", ""}:
            picked = video_auto._pick_bgm(str(payload.get("bgm_keyword") or ""))
            bgm_name = str((picked or {}).get("name") or "")
        elif video_auto._audio_readable(bgm_req):
            bgm_name = bgm_req
        if bgm_name:
            storyboard["bgm"] = {"path": bgm_name, "volume": 0.14}
            automation["bgm"] = {"name": bgm_name}
            _step(steps, "bgm", "匹配 BGM", "done", f"使用素材库音频「{bgm_name}」，音量 0.14")
        else:
            _step(steps, "bgm", "匹配 BGM", "skipped", "素材库暂无可用 BGM")
    else:
        _step(steps, "bgm", "匹配 BGM", "skipped", "已关闭 BGM")
    return automation


def auto_edit(payload: Any) -> dict[str, Any]:
    """按脚本用自拍素材自动粗剪：切分素材、匹配镜头、设置起点/倍速/原声，可选自动渲染。"""
    if not isinstance(payload, dict):
        raise VideoEditError("请求参数必须是对象")
    storyboard = payload.get("storyboard")
    if not isinstance(storyboard, dict):
        raise VideoEditError("请先在编辑器中准备拍摄脚本/分镜，再按脚本粗剪")
    raw_scenes = storyboard.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise VideoEditError("分镜里没有镜头，无法粗剪")
    try:
        checked = video_render.validate_storyboard(storyboard)
    except VideoRenderError as exc:
        raise VideoEditError(str(exc)) from exc
    if not checked["ok"]:
        raise VideoEditError("当前分镜未通过校验，无法粗剪：" + "；".join(checked["errors"][:4]))
    base_scenes = [s for s in checked["storyboard"]["scenes"] if not s.get("generated_outro")]
    if not base_scenes:
        raise VideoEditError("分镜里没有可剪辑的镜头")
    names = _resolve_material_names(payload, storyboard)
    steps: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    for order, name in enumerate(names):
        try:
            materials.append(analyze_material(name, order=order))
        except VideoEditError as exc:
            raise VideoEditError(str(exc)) from exc
    total_windows = sum(len(item["windows"]) for item in materials)
    _step(
        steps,
        "analyze",
        "分析自拍素材",
        "done",
        f"{len(materials)} 条视频，切出 {total_windows} 个可用镜头窗口（"
        + "、".join(f"{item['name']} {item['duration']:g}s" for item in materials[:4])
        + ("…" if len(materials) > 4 else "")
        + "）",
    )

    # 使用原始分镜结构（保留 script / 字段 / 样式）进行改写
    result_storyboard = copy.deepcopy(storyboard)
    raw_scene_map = [s for s in result_storyboard.get("scenes") or [] if isinstance(s, dict)]
    if len(raw_scene_map) != len(base_scenes):
        raw_scene_map = [copy.deepcopy(s) for s in base_scenes]
    transition_default = str(payload.get("transition") or "fade").strip().lower()
    if transition_default not in {"none", "fade"}:
        transition_default = "fade"
    source_volume_raw = payload.get("source_volume")
    used: dict[tuple[str, float], int] = {}
    plan: list[dict[str, Any]] = []
    edited_scenes: list[dict[str, Any]] = []
    reused_count = 0
    previous_material = ""
    material_by_name = {item["name"]: item for item in materials}
    for index, scene in enumerate(base_scenes):
        duration = float(scene.get("duration") or 2.0)
        window, speed, reused = _pick_window(scene, materials, used, previous_material)
        used[(window["material"], window["start"])] = used.get((window["material"], window["start"]), 0) + 1
        if reused:
            reused_count += 1
        previous_material = str(window["material"])
        material_info = material_by_name.get(previous_material) or {}
        has_voiceover = bool(str(scene.get("voiceover") or "").strip())
        if source_volume_raw not in (None, ""):
            try:
                source_volume = max(0.0, min(1.0, float(source_volume_raw)))
            except (TypeError, ValueError) as exc:
                raise VideoEditError("原声音量必须是 0~1 的数字") from exc
        else:
            source_volume = 0.25 if (material_info.get("has_audio") and not has_voiceover) else 0.0
        if not material_info.get("has_audio"):
            source_volume = 0.0
        new_scene: dict[str, Any] = copy.deepcopy(raw_scene_map[index]) if index < len(raw_scene_map) else copy.deepcopy(scene)
        new_scene.pop("image", None)
        new_scene.pop("color", None)
        new_scene["video"] = previous_material
        new_scene["trim_start"] = round(float(window["start"]), 2)
        new_scene["speed"] = round(float(speed), 2)
        new_scene["source_volume"] = round(source_volume, 2)
        new_scene["transition"] = str(new_scene.get("transition") or transition_default)
        if new_scene["transition"] not in {"none", "fade"}:
            new_scene["transition"] = transition_default
        # 保留标题/字幕/口播；补齐镜头执行字段
        if not str(new_scene.get("shot_type") or "").strip():
            new_scene["shot_type"] = _SHOT_DEFAULT[index % len(_SHOT_DEFAULT)]
        if not str(new_scene.get("camera_move") or "").strip():
            new_scene["camera_move"] = _MOVE_DEFAULT[index % len(_MOVE_DEFAULT)]
        if not str(new_scene.get("visual") or "").strip():
            new_scene["visual"] = (
                str(new_scene.get("title") or "") + ("，" + str(new_scene.get("subtitle") or "") if new_scene.get("subtitle") else "")
            ) or str(scene.get("visual") or f"第 {index + 1} 镜实拍画面")
        if not str(new_scene.get("material_hint") or "").strip():
            new_scene["material_hint"] = previous_material
        if not str(new_scene.get("action") or "").strip():
            new_scene["action"] = "保留真实动作，突出产品主体"
        edited_scenes.append(new_scene)
        effective = round(window["span"] / max(float(speed), 0.1), 2)
        plan.append(
            {
                "scene": index + 1,
                "duration": round(duration, 2),
                "material": previous_material,
                "trim_start": round(float(window["start"]), 2),
                "source_end": round(float(window["end"]), 2),
                "speed": round(float(speed), 2),
                "effective_duration": effective,
                "source_volume": round(source_volume, 2),
                "score": window["score"],
                "reused": reused,
                "notes": list(window.get("notes") or []),
            }
        )
    result_storyboard["scenes"] = edited_scenes
    result_storyboard["script"] = _default_script(result_storyboard, base_scenes)
    _step(
        steps,
        "cut",
        "按脚本匹配镜头",
        "done",
        f"{len(edited_scenes)} 个脚本镜头匹配完成，使用 {len({p['material'] for p in plan})} 条素材"
        + (f"，{reused_count} 个镜头素材复用" if reused_count else "，无素材重复使用"),
    )

    automation = _apply_voice_brand_bgm(result_storyboard, payload, steps)

    # 校验 + 预检
    final_checked = video_render.validate_storyboard(result_storyboard)
    if not final_checked["ok"]:
        raise VideoEditError("粗剪后的分镜未通过校验：" + "；".join(final_checked["errors"][:4]))
    platform = str(payload.get("platform") or "douyin").strip() or "douyin"
    if platform in {"", "auto"}:
        platform = "douyin"
    try:
        preflight = video_studio.preflight_storyboard(result_storyboard, platform=platform)
        video_studio.get_platform(platform)
    except VideoRenderError as exc:
        raise VideoEditError(str(exc)) from exc
    quality = preflight.get("quality") or {}
    _step(
        steps,
        "quality",
        "粗剪质量评估",
        "done",
        f"{preflight.get('verdict', '')} · 综合 {quality.get('score', 0)} 分（{quality.get('grade_label', '')}）"
        + (f"；实拍占比 {quality.get('metrics', {}).get('footage_ratio', 0) * 100:.0f}%" if quality else ""),
    )
    suggestions: list[str] = []
    for issue in (quality.get("issues") or [])[:4]:
        advice = str(issue.get("advice") or issue.get("text") or "")
        if advice and advice not in suggestions:
            suggestions.append(advice)
    if reused_count:
        suggestions.append("有镜头复用了同一素材片段，建议补拍或上传更多自拍镜头替换")
    if not suggestions:
        suggestions.append("粗剪完成，可在时间轴继续微调素材起点/倍速/原声后再渲染")

    # 可选自动渲染
    job: dict[str, Any] | None = None
    error = ""
    render_enabled = bool(payload.get("auto_render"))
    if render_enabled:
        try:
            manifest = video_render.render_single(result_storyboard)
            job = video_auto._public_job(manifest)
            if job.get("ok"):
                item = (job.get("items") or [{}])[0]
                render_info = item.get("render") or {}
                _step(
                    steps,
                    "render",
                    "粗剪渲染",
                    "done",
                    f"任务 {job.get('job_id')} · {render_info.get('scenes', len(edited_scenes))} 镜 · "
                    f"{render_info.get('target_duration', 0):g}s · 成片校验通过",
                )
            else:
                item = (job.get("items") or [{}])[0]
                error = str(item.get("error") or "成片校验未通过")
                _step(steps, "render", "粗剪渲染", "failed", error)
        except Exception as exc:  # noqa: BLE001 - 保留粗剪结果
            error = str(exc)
            _step(steps, "render", "粗剪渲染", "failed", error)
    else:
        _step(steps, "render", "粗剪渲染", "skipped", "已关闭自动渲染，粗剪结果已载入编辑器")

    return {
        "ok": not (render_enabled and not (job and job.get("ok"))),
        "storyboard": result_storyboard,
        "plan": plan,
        "materials": [
            {
                "name": item["name"],
                "duration": item["duration"],
                "width": item["width"],
                "height": item["height"],
                "fps": item["fps"],
                "has_audio": item["has_audio"],
                "cuts": item["cuts"],
                "window_count": len(item["windows"]),
                "avg_score": item["avg_score"],
            }
            for item in materials
        ],
        "steps": steps,
        "automation": automation,
        "preflight": preflight,
        "quality": quality,
        "job": job,
        "suggestions": suggestions,
        "error": error,
    }
