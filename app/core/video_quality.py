"""视频质量评估：从「能不能投」升级为「拍/剪得好不好」。

在渲染前基于拍摄脚本、分镜节奏、音色/配乐、文案可读性与素材画面做多维质量评分；
渲染后复用素材分析引擎对真实成片做规格 / 画面 / 音频 / 剪辑节奏 / 时长检测，并结合
源分镜的脚本与转化维度给出综合结论、问题清单和可执行改进建议。
"""

from __future__ import annotations

import copy
import io
import logging
import re
import statistics
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter, ImageStat

from app.core import video_render

logger = logging.getLogger(__name__)


class QualityError(ValueError):
    """质量检测参数或素材异常。"""


_FRAME_STATS_CACHE: dict[tuple[Any, ...], dict[str, float]] = {}
_PROBE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_AUDIO_CACHE: dict[tuple[Any, ...], float] = {}
_HOOK_TOKENS = (
    "?",
    "？",
    "!",
    "！",
    "别再",
    "还在",
    "居然",
    "竟然",
    "原来",
    "为什么",
    "怎么",
    "揭秘",
    "实测",
    "测评",
    "避坑",
    "注意",
    "千万",
    "吗",
    "没想到",
)
_CTA_TOKENS = (
    "点击",
    "左下角",
    "下方",
    "链接",
    "领券",
    "关注",
    "下单",
    "购买",
    "带走",
    "了解",
    "私信",
    "主页",
    "购物车",
    "小黄车",
    "评论区",
    "收藏",
    "立即",
)
_OFFER_TOKENS = ("元", "折", "券", "优惠", "立减", "到手", "赠", "活动", "半价", "满减", "包邮")
_BENCHMARKS = {
    "avg_shot": "1.5~4.0 秒",
    "hook_seconds": "≤3.5 秒",
    "duration": "8~35 秒",
    "voiceover_coverage": "≥80%",
    "footage_ratio": "≥60%",
    "voiceover_cps": "2.5~6.0 字/秒",
}


def _round(value: float, digits: int = 1) -> float:
    return round(float(value or 0), digits)


def _grade_for(score: int) -> tuple[str, str]:
    if score >= 88:
        return "A", "优秀"
    if score >= 78:
        return "B", "良好"
    if score >= 66:
        return "C", "一般"
    return "D", "待优化"


def _clamp_score(value: float) -> int:
    return int(round(max(0.0, min(100.0, float(value)))))


def _image_stats(image: Image.Image) -> dict[str, float]:
    rgb = image.convert("RGB")
    gray = rgb.convert("L")
    stat = ImageStat.Stat(gray)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    edge_std = ImageStat.Stat(edges).stddev[0]
    hsv = rgb.convert("HSV")
    sat_mean = ImageStat.Stat(hsv).mean[1]
    return {
        "brightness": round(float(stat.mean[0]), 1),
        "contrast": round(float(stat.stddev[0]), 1),
        "saturation": round(float(sat_mean), 1),
        "sharpness": round(float(edge_std), 1),
    }


def _score_frame_stats(stats: dict[str, float]) -> tuple[float, list[str]]:
    score = 100.0
    notes: list[str] = []
    brightness = float(stats.get("brightness") or 0)
    contrast = float(stats.get("contrast") or 0)
    sharpness = float(stats.get("sharpness") or 0)
    saturation = float(stats.get("saturation") or 0)
    if brightness < 12:
        score -= 45
        notes.append(f"画面接近全黑（亮度 {brightness:.0f}）")
    elif brightness < 28:
        score -= 25
        notes.append(f"画面偏暗（亮度 {brightness:.0f}）")
    elif brightness < 45:
        score -= 10
        notes.append(f"画面略暗（亮度 {brightness:.0f}）")
    elif brightness > 235:
        score -= 20
        notes.append(f"画面过曝（亮度 {brightness:.0f}）")
    elif brightness > 215:
        score -= 8
        notes.append(f"画面偏亮（亮度 {brightness:.0f}）")
    if contrast < 8:
        score -= 28
        notes.append(f"画面发灰、层次弱（对比度 {contrast:.0f}）")
    elif contrast < 16:
        score -= 12
        notes.append(f"画面对比度偏低（{contrast:.0f}）")
    if sharpness < 2.5:
        score -= 25
        notes.append(f"画面模糊或为纯色（清晰度 {sharpness:.1f}）")
    elif sharpness < 5:
        score -= 10
        notes.append(f"画面细节偏少（清晰度 {sharpness:.1f}）")
    if saturation < 10:
        score -= 6
        notes.append(f"画面偏灰（饱和度 {saturation:.0f}）")
    return max(0.0, min(100.0, score)), notes


def _probe_cached(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
    except OSError:
        return {"ok": False, "error": "文件不存在"}
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _PROBE_CACHE:
        _PROBE_CACHE[key] = video_render.probe_video(path)
    return _PROBE_CACHE[key]


def _audio_duration_cached(path: Path) -> float:
    try:
        stat = path.stat()
    except OSError:
        return 0.0
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _AUDIO_CACHE:
        try:
            _AUDIO_CACHE[key] = float(video_render._probe_audio_duration(path))
        except Exception:  # noqa: BLE001
            _AUDIO_CACHE[key] = 0.0
    return _AUDIO_CACHE[key]


def _grab_video_frame(path: Path, timestamp: float) -> tuple[dict[str, float] | None, str]:
    """抽一帧并计算画面指标（带缓存），失败时返回错误原因。"""
    try:
        stat = path.stat()
    except OSError:
        return None, "素材文件不存在"
    ts = round(max(0.0, float(timestamp)), 2)
    key = (str(path), stat.st_mtime_ns, stat.st_size, ts)
    if key in _FRAME_STATS_CACHE:
        cached = _FRAME_STATS_CACHE[key]
        return (cached if cached else None), ("" if cached else "无法读取视频画面帧")
    try:
        result = video_render._run_ffmpeg(
            [
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "-q:v",
                "2",
                "-",
            ],
            timeout=20,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("质量检测抽帧失败 %s：%s", path, exc)
        result = None
    if result is None or result.returncode != 0 or not result.stdout:
        _FRAME_STATS_CACHE[key] = {}
        return None, "无法读取视频画面帧（文件损坏或格式不支持）"
    try:
        with Image.open(io.BytesIO(result.stdout)) as image:
            stats = _image_stats(image)
    except Exception:  # noqa: BLE001
        _FRAME_STATS_CACHE[key] = {}
        return None, "无法解析视频画面帧"
    _FRAME_STATS_CACHE[key] = stats
    return stats, ""


def _image_file_stats(path: Path) -> tuple[dict[str, float] | None, tuple[int, int], str]:
    try:
        stat = path.stat()
    except OSError:
        return None, (0, 0), "素材文件不存在"
    key = (str(path), stat.st_mtime_ns, stat.st_size, "image")
    try:
        with Image.open(path) as image:
            size = image.size
            if key in _FRAME_STATS_CACHE and _FRAME_STATS_CACHE[key]:
                return _FRAME_STATS_CACHE[key], size, ""
            stats = _image_stats(image)
            _FRAME_STATS_CACHE[key] = stats
            return stats, size, ""
    except Exception:  # noqa: BLE001
        return None, (0, 0), "图片素材无法读取或已损坏"


def _dimension(
    key: str,
    label: str,
    weight: float,
    score: float,
    detail: str,
    evidence: list[str] | None = None,
) -> dict[str, Any]:
    value = _clamp_score(score)
    return {
        "key": key,
        "label": label,
        "weight": weight,
        "score": value,
        "detail": detail,
        "evidence": evidence or [],
    }


def _evaluate_visual(
    scenes: list[dict[str, Any]],
    width: int,
    height: int,
) -> tuple[float, str, list[str], list[dict[str, Any]], list[str], float]:
    """逐镜检查画面素材质量（真实感、清晰度、亮度、构图空间、是否循环）。"""
    issues: list[dict[str, Any]] = []
    evidence: list[str] = []
    strengths: list[str] = []
    scene_scores: list[float] = []
    footage_scenes = 0
    base_scenes = [scene for scene in scenes if not scene.get("generated_outro")] or scenes

    def add_issue(severity: str, text: str, advice: str, scene_no: int | None = None) -> None:
        issues.append(
            {
                "dimension": "visual",
                "severity": severity,
                "text": text,
                "advice": advice,
                "scene": scene_no,
            }
        )

    for index, scene in enumerate(base_scenes):
        scene_no = index + 1
        background = scene.get("background")
        if background == "image":
            footage_scenes += 1
            path = Path(str(scene.get("image_path") or ""))
            stats, size, error = _image_file_stats(path)
            if stats is None:
                scene_scores.append(0.0)
                add_issue("error", f"第 {scene_no} 镜背景图无法读取：{error}", "重新上传可用图片或替换素材", scene_no)
                continue
            score, notes = _score_frame_stats(stats)
            w, h = size
            shortest = min(w, h)
            if shortest < 540:
                score -= 25
                notes.append(f"分辨率仅 {w}×{h}，放大到成片会发糊")
            elif shortest < 720:
                score -= 10
                notes.append(f"分辨率 {w}×{h} 偏低")
            # 横图强行铺满竖屏会裁掉大部分主体
            src_ratio = (w / h) if h else 0
            dst_ratio = width / max(height, 1)
            if dst_ratio > 1.1 and src_ratio < 0.8:
                score -= 12
                notes.append("横图素材铺竖屏会大幅裁切")
            elif dst_ratio < 0.9 and src_ratio > 1.3:
                score -= 12
                notes.append("横图素材铺竖屏会大幅裁切")
            scene_scores.append(max(0.0, min(100.0, score)))
            if notes:
                add_issue(
                    "warn" if score < 65 else "info",
                    f"第 {scene_no} 镜图片素材：" + "；".join(notes),
                    "优先换用主体清晰、光线充足的实拍素材；低分辨率图先压缩尺寸再上传",
                    scene_no,
                )
            else:
                evidence.append(f"第 {scene_no} 镜图片 {w}×{h}，画面清晰")
        elif background == "video":
            footage_scenes += 1
            path = Path(str(scene.get("video_path") or ""))
            probe = _probe_cached(path)
            if not probe.get("ok"):
                scene_scores.append(0.0)
                add_issue(
                    "error",
                    f"第 {scene_no} 镜视频素材无法解析：{probe.get('error') or '文件损坏'}",
                    "重新导入可正常播放的 MP4/MOV 素材",
                    scene_no,
                )
                continue
            trim_start = float(scene.get("trim_start") or 0.0)
            speed = float(scene.get("speed") or 1.0)
            duration = float(scene.get("duration") or 0.0)
            source_duration = float(probe.get("duration") or 0.0)
            coverage = 1.0
            if source_duration > 0:
                coverage = max(0.0, source_duration - trim_start) * speed / max(duration, 0.1)
            sample_ts = trim_start + min(duration * speed * 0.5, max(source_duration - 0.05, 0.05))
            stats, frame_error = _grab_video_frame(path, sample_ts)
            if stats is None:
                scene_scores.append(0.0)
                add_issue(
                    "error",
                    f"第 {scene_no} 镜视频无法抽帧：{frame_error}",
                    "检查视频编码或重新导出素材",
                    scene_no,
                )
                continue
            score, notes = _score_frame_stats(stats)
            vw, vh = int(probe.get("width") or 0), int(probe.get("height") or 0)
            if min(vw, vh) < 540:
                score -= 25
                notes.append(f"分辨率仅 {vw}×{vh}，投流清晰度不足")
            elif min(vw, vh) < 720:
                score -= 8
                notes.append(f"分辨率 {vw}×{vh} 偏低")
            if float(probe.get("fps") or 0) and float(probe.get("fps") or 0) < 24:
                score -= 8
                notes.append(f"帧率 {float(probe.get('fps') or 0):g}fps 偏低")
            if coverage < 0.98:
                score -= 22
                add_issue(
                    "warn",
                    f"第 {scene_no} 镜素材可用长度不足（覆盖 {min(coverage, 9.99) * 100:.0f}%），成片会循环播放同一段画面",
                    "换用更长的原始镜头，或在编辑器把素材起点前移 / 调慢倍速",
                    scene_no,
                )
            elif coverage > 2.4:
                score -= 6
                add_issue(
                    "info",
                    f"第 {scene_no} 镜只用了素材前一小段（约 {duration / max(source_duration - trim_start, 0.1) * 100:.0f}%），其余素材被浪费",
                    "可从同一素材的其他时间段多切几个镜头，提高素材利用率",
                    scene_no,
                )
            scene_scores.append(max(0.0, min(100.0, score)))
            if notes:
                add_issue(
                    "warn" if score < 65 else "info",
                    f"第 {scene_no} 镜视频素材：" + "；".join(notes),
                    "优先保留光线稳定、主体清晰的镜头，删除模糊/过暗/抖动片段",
                    scene_no,
                )
            else:
                evidence.append(
                    f"第 {scene_no} 镜视频 {vw}×{vh}，素材起点 {trim_start:g}s，{speed:g}×，画面清晰"
                )
        else:
            has_text = bool(scene.get("title") or scene.get("subtitle"))
            color_code = str(scene.get("color") or "#101828").upper()
            # 深色纯色模板配文字尚可，但真实感明显不如实拍素材
            scene_scores.append(62.0 if has_text else 42.0)
            if not has_text:
                add_issue(
                    "warn",
                    f"第 {scene_no} 镜是纯色空镜且没有文案",
                    "换成实拍素材，或补上标题/字幕形成有效信息镜头",
                    scene_no,
                )
            if color_code in {"#FFFFFF", "#FFF", "#F5F5F5"}:
                add_issue(
                    "info",
                    f"第 {scene_no} 镜使用浅色纯色背景（{color_code}）",
                    "浅色底请确认标题/字幕使用深色文字，否则可读性差",
                    scene_no,
                )

    footage_ratio = footage_scenes / max(len(base_scenes), 1)
    if scene_scores:
        average = sum(scene_scores) / len(scene_scores)
    else:
        average = 0.0
    if footage_ratio == 0:
        detail = "全部为纯色模板画面，缺少公司自拍/实拍素材"
        add_issue(
            "warn",
            "所有镜头都是纯色模板，没有实拍素材，真实感与转化力有限",
            "上传自拍视频到素材库，用「按脚本粗剪」把实拍镜头匹配到脚本，再重新检测",
        )
        add_issue(
            "info",
            "纯色模板适合做活动通知/字幕卡，投流种草更建议用真实使用画面",
            "至少为前 3 秒和卖点镜头配置实拍视频，其余可保留纯色卡片",
        )
        average = min(average, 58.0)
    elif footage_ratio < 0.6:
        add_issue(
            "info",
            f"实拍素材占比约 {footage_ratio * 100:.0f}%，仍有较多纯色画面",
            "把纯色镜头替换为对应的产品/使用场景实拍镜头",
        )
    elif average >= 82:
        strengths.append(f"实拍素材占比 {footage_ratio * 100:.0f}%，画面整体清晰、亮度稳定")
    detail = f"实拍素材占比 {footage_ratio * 100:.0f}% · 画面均分 {average:.0f}"
    return average, detail, evidence[:4], issues, strengths, footage_ratio


def _evaluate_script(
    meta: dict[str, Any], scenes: list[dict[str, Any]]
) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    meta_keys = [key for key in video_render.SCRIPT_META_FIELDS if str(meta.get(key) or "").strip()]
    meta_ratio = len(meta_keys) / len(video_render.SCRIPT_META_FIELDS)
    base_scenes = [scene for scene in scenes if not scene.get("generated_outro")] or scenes
    field_counts = {key: 0 for key in video_render.SCRIPT_SCENE_FIELDS}
    for scene in base_scenes:
        for key in field_counts:
            if str(scene.get(key) or "").strip():
                field_counts[key] += 1
    scene_ratio = sum(field_counts.values()) / max(
        len(base_scenes) * len(video_render.SCRIPT_SCENE_FIELDS), 1
    )
    score = 40.0 + 35.0 * meta_ratio + 25.0 * scene_ratio
    missing_meta = [
        label
        for key, label in (
            ("theme", "主题"),
            ("goal", "目标"),
            ("audience", "人群"),
            ("selling_points", "核心卖点"),
            ("hook", "开头钩子"),
            ("cta", "行动引导"),
            ("shooting_notes", "拍摄注意"),
        )
        if not str(meta.get(key) or "").strip()
    ]
    if missing_meta:
        issues.append(
            {
                "dimension": "script",
                "severity": "warn" if not meta else "info",
                "text": "拍摄脚本信息不完整，缺少：" + "、".join(missing_meta),
                "advice": "在「拍摄脚本」区域补全策划信息，方便摄影师/剪辑师按同一目标执行",
            }
        )
    missing_fields = [label for key, label in (
        ("shot_type", "景别"),
        ("camera_move", "运镜"),
        ("visual", "画面内容"),
        ("action", "动作"),
        ("material_hint", "素材建议"),
    ) if field_counts[key] < len(base_scenes)]
    if missing_fields:
        issues.append(
            {
                "dimension": "script",
                "severity": "warn" if field_counts["visual"] == 0 else "info",
                "text": "部分镜头缺少分镜执行信息：" + "、".join(missing_fields),
                "advice": "给每镜补齐景别、运镜、画面内容、动作与素材建议，素材团队才能照着拍/找素材",
            }
        )
    detail = f"策划信息 {len(meta_keys)}/{len(video_render.SCRIPT_META_FIELDS)} 项 · 分镜执行字段覆盖 {scene_ratio * 100:.0f}%"
    strengths = ["拍摄脚本结构完整，可直接指导拍摄与剪辑"] if score >= 90 else []
    return score, detail, issues, strengths


def _evaluate_hook(scenes: list[dict[str, Any]], meta: dict[str, Any]) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    strengths: list[str] = []
    first = scenes[0]
    first_dur = float(first.get("duration") or 0)
    hook_text = " ".join(
        str(first.get(key) or "") for key in ("title", "subtitle", "voiceover")
    ).strip()
    hook_meta = str(meta.get("hook") or "").strip()
    has_text = bool(hook_text or hook_meta)
    has_question = any(token in (hook_text + " " + hook_meta) for token in _HOOK_TOKENS)
    has_number = bool(re.search(r"\d", hook_text + " " + hook_meta))
    score = 45.0
    if has_text:
        score += 18
    else:
        issues.append(
            {
                "dimension": "hook",
                "severity": "error",
                "text": "首镜没有任何标题/字幕/口播钩子，前 3 秒抓不住人",
                "advice": "首镜加一句痛点问句或结果前置文案（如「下午 T 区反光？」）",
                "scene": 1,
            }
        )
    if has_question:
        score += 17
    if has_number:
        score += 5
    if first_dur <= 3.5:
        score += 20
    elif first_dur <= 5.0:
        score += 8
        issues.append(
            {
                "dimension": "hook",
                "severity": "info",
                "text": f"首镜 {first_dur:.1f}s 略长，前 3 秒黄金窗口不够紧凑",
                "advice": "把首镜压到 2.5~3.5 秒，把核心卖点前置",
                "scene": 1,
            }
        )
    else:
        score -= 8
        issues.append(
            {
                "dimension": "hook",
                "severity": "warn",
                "text": f"首镜 {first_dur:.1f}s 偏长，观众可能在钩子出现前划走",
                "advice": "首镜缩短到 3 秒左右，先抛冲突/痛点再展开",
                "scene": 1,
            }
        )
    if first.get("background") == "color" and float(first.get("duration") or 0) > 3:
        score -= 5
        issues.append(
            {
                "dimension": "hook",
                "severity": "info",
                "text": "开头使用纯色背景，视觉刺激偏弱",
                "advice": "首镜优先用真实使用画面/产品特写，配合大字钩子",
                "scene": 1,
            }
        )
    score = max(0.0, min(100.0, score))
    if score >= 85 and has_text:
        strengths.append(f"开头钩子明确（{first_dur:.1f}s 内抛出核心信息）")
    detail = f"首镜 {first_dur:.1f}s · {'有钩子文案' if has_text else '无钩子文案'}"
    return score, detail, issues, strengths


def _evaluate_pacing(scenes: list[dict[str, Any]]) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    strengths: list[str] = []
    durations = [float(scene.get("duration") or 0) for scene in scenes]
    count = len(durations)
    total = sum(durations)
    avg = total / max(count, 1)
    max_d = max(durations) if durations else 0.0
    min_d = min(durations) if durations else 0.0
    cv = statistics.pstdev(durations) / avg if count > 1 and avg > 0 else 0.0
    ideal_ratio = sum(1 for value in durations if 1.5 <= value <= 4.5) / max(count, 1)
    score = 100.0
    if avg < 1.2:
        score -= 24
        issues.append(
            {
                "dimension": "pacing",
                "severity": "warn",
                "text": f"平均镜头仅 {avg:.1f}s，切得过碎，信息来不及看清",
                "advice": "把相似短镜头合并，平均单镜控制在 1.5~4 秒",
            }
        )
    elif avg < 1.8:
        score -= 8
    elif avg > 6.0:
        score -= 28
        issues.append(
            {
                "dimension": "pacing",
                "severity": "warn",
                "text": f"平均镜头 {avg:.1f}s 偏长，容易流失观众",
                "advice": "长镜头拆成 2~3 个镜头，用景别/机位变化保持节奏",
            }
        )
    elif avg > 4.2:
        score -= 12
        issues.append(
            {
                "dimension": "pacing",
                "severity": "info",
                "text": f"平均镜头 {avg:.1f}s 偏舒缓，种草节奏可以更紧凑",
                "advice": "把总时长压到 15~25 秒，或插入产品特写/对比镜头",
            }
        )
    if max_d > 6.0:
        score -= 10
        issues.append(
            {
                "dimension": "pacing",
                "severity": "warn",
                "text": f"存在 {max_d:.1f}s 的长镜头，画面变化少",
                "advice": "超过 5 秒的镜头建议拆分或加入推近/字幕节奏点",
            }
        )
    if min_d < 0.8:
        score -= 8
        issues.append(
            {
                "dimension": "pacing",
                "severity": "info",
                "text": f"存在 {min_d:.1f}s 的极短镜头，观众看不清",
                "advice": "极短镜头合并到相邻镜头或延长到 1.2 秒以上",
            }
        )
    if count < 3:
        score -= 10
        issues.append(
            {
                "dimension": "pacing",
                "severity": "info",
                "text": f"只有 {count} 个镜头，画面层次偏少",
                "advice": "建议 4~6 镜，按「钩子 → 痛点 → 卖点 → 对比 → CTA」组织",
            }
        )
    elif count > 10:
        score -= 6
    if count > 1 and cv < 0.1:
        score -= 6
        issues.append(
            {
                "dimension": "pacing",
                "severity": "info",
                "text": "各镜时长几乎一样，节奏缺少快慢变化",
                "advice": "钩子和卖点镜头短一些（2~3 秒），展示/证明镜头可 3~4 秒",
            }
        )
    if 8 <= total <= 35:
        pass
    elif 5 <= total < 8:
        score -= 6
        issues.append(
            {
                "dimension": "pacing",
                "severity": "info",
                "text": f"总时长 {total:.1f}s 偏短，卖点信息量有限",
                "advice": "可扩展到 12~20 秒，补一个卖点/使用场景镜头",
            }
        )
    elif total > 35:
        score -= 12
        issues.append(
            {
                "dimension": "pacing",
                "severity": "warn",
                "text": f"总时长 {total:.1f}s 偏长，完播率风险高",
                "advice": "压缩到 15~30 秒，删除重复信息，保留强钩子与核心卖点",
            }
        )
    elif total < 5:
        score -= 18
    if ideal_ratio >= 0.75 and score >= 85:
        strengths.append(f"剪辑节奏紧凑（{count} 镜，平均 {avg:.1f}s/镜）")
    score = max(0.0, min(100.0, score))
    detail = f"{count} 镜 · 平均 {avg:.1f}s · 最短 {min_d:.1f}s / 最长 {max_d:.1f}s"
    return score, detail, issues, strengths


def _evaluate_audio(
    spec: dict[str, Any],
    scenes: list[dict[str, Any]],
) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    strengths: list[str] = []
    base_scenes = [scene for scene in scenes if not scene.get("generated_outro")] or scenes
    voice_scenes = [scene for scene in base_scenes if str(scene.get("voiceover") or "").strip()]
    coverage = len(voice_scenes) / max(len(base_scenes), 1)
    bgm = spec.get("bgm") if isinstance(spec.get("bgm"), dict) else None
    outro = (spec.get("brand") or {}).get("outro") if isinstance(spec.get("brand"), dict) else {}
    has_outro_vo = bool(str((outro or {}).get("voiceover") or "").strip())
    scene_audio = [scene for scene in base_scenes if scene.get("audio_path")]
    tts = video_render.tts_status() if voice_scenes else {"available": False}
    cps_values: list[float] = []
    too_fast = 0
    too_slow = 0
    for index, scene in enumerate(voice_scenes):
        text = re.sub(r"\s+", "", str(scene.get("voiceover") or ""))
        duration = max(0.5, float(scene.get("duration") or 0) - 0.2)
        chars = len(text)
        if chars < 6:
            continue
        cps = chars / duration
        cps_values.append(cps)
        scene_no = base_scenes.index(scene) + 1 if scene in base_scenes else index + 1
        if cps > 7.0:
            too_fast += 1
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "warn",
                    "text": f"第 {scene_no} 镜口播语速约 {cps:.1f} 字/秒，偏快听不清",
                    "advice": "精简口播到 40 字内，或把该镜延长 0.5~1 秒",
                    "scene": scene_no,
                }
            )
        elif cps < 1.6:
            too_slow += 1
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "info",
                    "text": f"第 {scene_no} 镜口播约 {cps:.1f} 字/秒，留白偏多",
                    "advice": "可补充一句利益点或缩短镜头时长，让信息更紧凑",
                    "scene": scene_no,
                }
            )
    avg_cps = sum(cps_values) / len(cps_values) if cps_values else 0.0
    score = 25.0 if not (voice_scenes or bgm or scene_audio or has_outro_vo) else 55.0
    if voice_scenes:
        score += 12
        if coverage >= 0.8:
            score += 15
        elif coverage >= 0.5:
            score += 6
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "info",
                    "text": f"口播只覆盖 {coverage * 100:.0f}% 的镜头，部分镜头信息靠看字",
                    "advice": "给核心卖点镜头补口播，或确认无口播镜头用原声/字幕承接",
                }
            )
        if tts.get("available"):
            score += 4
        else:
            score -= 28
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "error",
                    "text": "配置了口播文案但当前没有可用 TTS，渲染会失败",
                    "advice": "到设置页配置在线语音接口，或把口播改成已有录音文件",
                }
            )
    if bgm:
        score += 12
        volume = float(bgm.get("volume", 0.25) or 0)
        if volume <= 0.02:
            score -= 10
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "info",
                    "text": "BGM 音量接近 0，实际起不到配乐作用",
                    "advice": "把 BGM 音量调到 0.10~0.22（口播场景 0.10~0.16）",
                }
            )
        elif volume > 0.35:
            score -= 8
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "warn",
                    "text": f"BGM 音量 {volume:.2f} 偏大，可能压住口播",
                    "advice": "口播场景把 BGM 调到 0.10~0.18，纯音乐镜头可 0.2 左右",
                }
            )
        bgm_path = Path(str(bgm.get("bgm_path") or ""))
        if str(bgm.get("bgm_path") or "") and _audio_duration_cached(bgm_path) <= 0.05:
            score -= 30
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "error",
                    "text": "BGM 音频无法读取或为空，渲染混音会失败",
                    "advice": "在素材库替换为可正常播放的 MP3/WAV",
                }
            )
    elif voice_scenes:
        issues.append(
            {
                "dimension": "audio",
                "severity": "info",
                "text": "没有配 BGM，口播会显得干，缺少氛围感",
                "advice": "加一首轻背景音乐（音量 0.10~0.16），不要抢口播",
            }
        )
    for scene in scene_audio:
        path = Path(str(scene.get("audio_path") or ""))
        if path.name.startswith("vo_") or not path.is_file():
            continue
        if _audio_duration_cached(path) <= 0.05:
            score -= 20
            issues.append(
                {
                    "dimension": "audio",
                    "severity": "error",
                    "text": f"镜头音轨 {path.name} 无法读取或为空",
                    "advice": "重新上传可播放的音频，或改回口播合成",
                }
            )
    if too_fast or too_slow:
        score -= min(14, (too_fast + too_slow) * 4)
    if not (voice_scenes or bgm or scene_audio or has_outro_vo):
        issues.append(
            {
                "dimension": "audio",
                "severity": "warn",
                "text": "整条视频没有口播、BGM 或镜头音频，投流基本没有声音",
                "advice": "至少配置口播配音或一首 BGM",
            }
        )
    elif voice_scenes and bgm and not too_fast and not too_slow and tts.get("available"):
        strengths.append(f"口播覆盖 {coverage * 100:.0f}%，并配置了 BGM，声音层次完整")
    score = max(0.0, min(100.0, score))
    detail = (
        f"口播 {len(voice_scenes)}/{len(base_scenes)} 镜"
        + (f" · 约 {avg_cps:.1f} 字/秒" if avg_cps else "")
        + (" · 有 BGM" if bgm else " · 无 BGM")
    )
    return score, detail, issues, strengths


def _evaluate_copy(scenes: list[dict[str, Any]]) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    strengths: list[str] = []
    base_scenes = [scene for scene in scenes if not scene.get("generated_outro")] or scenes
    scores: list[float] = []
    for index, scene in enumerate(base_scenes):
        scene_no = index + 1
        title = str(scene.get("title") or "").strip()
        subtitle = str(scene.get("subtitle") or "").strip()
        voiceover = str(scene.get("voiceover") or "").strip()
        score = 100.0
        combined = len(title) + len(subtitle)
        if not (title or subtitle or voiceover):
            score -= 55
            issues.append(
                {
                    "dimension": "copy",
                    "severity": "warn",
                    "text": f"第 {scene_no} 镜没有任何文案，画面信息缺失",
                    "advice": "至少给该镜补标题或字幕，说明这一镜在讲什么",
                    "scene": scene_no,
                }
            )
        if len(title) > 18:
            score -= min(24, (len(title) - 18) * 2)
            issues.append(
                {
                    "dimension": "copy",
                    "severity": "warn" if len(title) > 26 else "info",
                    "text": f"第 {scene_no} 镜标题 {len(title)} 字偏长，3 秒内读不完",
                    "advice": "标题压到 12~18 字以内，只保留一个信息点",
                    "scene": scene_no,
                }
            )
        if len(subtitle) > 24:
            score -= min(20, (len(subtitle) - 24) * 2)
            issues.append(
                {
                    "dimension": "copy",
                    "severity": "info",
                    "text": f"第 {scene_no} 镜字幕 {len(subtitle)} 字偏多",
                    "advice": "字幕压到 24 字内（最多两行），口语化、短句更好读",
                    "scene": scene_no,
                }
            )
        if combined > 42:
            score -= 10
        if title and subtitle and title == subtitle:
            score -= 12
            issues.append(
                {
                    "dimension": "copy",
                    "severity": "info",
                    "text": f"第 {scene_no} 镜标题和字幕完全重复，浪费画面信息位",
                    "advice": "标题抛冲突/结论，字幕补卖点/利益点，互补不重复",
                    "scene": scene_no,
                }
            )
        if len(voiceover) > 60:
            score -= min(18, (len(voiceover) - 60) * 0.5)
            issues.append(
                {
                    "dimension": "copy",
                    "severity": "info",
                    "text": f"第 {scene_no} 镜口播 {len(voiceover)} 字偏长",
                    "advice": "单镜口播控制在 60 字内（约 10 秒内读完）",
                    "scene": scene_no,
                }
            )
        scores.append(max(0.0, min(100.0, score)))
    average = sum(scores) / max(len(scores), 1)
    if average >= 90:
        strengths.append("文案长度与信息密度控制得当，标题/字幕/口播分工清晰")
    detail = f"{len(base_scenes)} 镜文案 · 平均可读性 {average:.0f}"
    return average, detail, issues, strengths


def _evaluate_conversion(
    meta: dict[str, Any],
    spec: dict[str, Any],
    scenes: list[dict[str, Any]],
) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    strengths: list[str] = []
    base_scenes = [scene for scene in scenes if not scene.get("generated_outro")] or scenes
    tail_scenes = scenes[-2:] if len(scenes) >= 2 else scenes
    tail_text = " ".join(
        str(scene.get(key) or "")
        for scene in tail_scenes
        for key in ("title", "subtitle", "voiceover")
    )
    outro = (spec.get("brand") or {}).get("outro") if isinstance(spec.get("brand"), dict) else {}
    outro_text = " ".join(str((outro or {}).get(key) or "") for key in ("title", "subtitle", "voiceover"))
    meta_cta = str(meta.get("cta") or "")
    if not meta_cta and isinstance(spec.get("script"), dict):
        meta_cta = str(spec["script"].get("cta") or "")
    cta_text = f"{tail_text} {outro_text}"
    has_cta = any(token in cta_text for token in _CTA_TOKENS) or bool(meta_cta.strip())
    all_text = " ".join(
        str(scene.get(key) or "")
        for scene in base_scenes
        for key in ("title", "subtitle", "voiceover")
    )
    has_offer = any(token in all_text for token in _OFFER_TOKENS)
    brand = spec.get("brand") if isinstance(spec.get("brand"), dict) else {}
    has_brand = bool(
        brand.get("logo_path")
        or brand.get("watermark_text")
        or outro_text.strip()
        or meta.get("theme")
    )
    selling_text = str(meta.get("selling_points") or "")
    raw_script = spec.get("script") if isinstance(spec.get("script"), dict) else {}
    if not selling_text:
        selling_text = str(raw_script.get("selling_points") or "")
    selling_points = [item.strip() for item in re.split(r"[;；\n,，、]", selling_text) if item.strip()]
    mentioned = sum(1 for point in selling_points if len(point) >= 2 and point[:2] in all_text)
    score = 55.0
    if has_cta:
        score += 25
    else:
        issues.append(
            {
                "dimension": "conversion",
                "severity": "warn",
                "text": "结尾缺少明确的行动引导（CTA）",
                "advice": "最后一镜/片尾加上「点击左下角看详情」「领券下单」等具体动作",
                "scene": len(scenes),
            }
        )
    if has_offer:
        score += 8
    elif selling_points:
        issues.append(
            {
                "dimension": "conversion",
                "severity": "info",
                "text": "没有出现价格/优惠/赠品等利益点，临门一脚偏弱",
                "advice": "在倒数第二镜或片尾字幕补上到手价、第二件半价、赠品等活动信息（需真实可兑现）",
            }
        )
    if has_brand:
        score += 6
    else:
        issues.append(
            {
                "dimension": "conversion",
                "severity": "info",
                "text": "没有品牌水印、Logo 或片尾，品牌记忆点弱",
                "advice": "套用品牌包，加品牌水印/片尾强化信任与记忆",
            }
        )
    if selling_points and mentioned == 0:
        score -= 6
        issues.append(
            {
                "dimension": "conversion",
                "severity": "info",
                "text": "脚本写了核心卖点，但镜头文案里没有明显体现",
                "advice": "至少让 2 个核心卖点出现在标题/口播中，保持脚本与成片一致",
            }
        )
    score = max(0.0, min(100.0, score))
    if has_cta and has_offer and has_brand:
        strengths.append("结尾 CTA、利益点与品牌露出齐全，转化路径清晰")
    detail = f"{'有' if has_cta else '缺少'} CTA · {'有' if has_offer else '无'} 利益点 · {'有' if has_brand else '无'} 品牌露出"
    return score, detail, issues, strengths


def _evaluate_compliance(
    hits: list[dict[str, Any]],
    preflight_issues: dict[str, Any] | None,
) -> tuple[float, str, list[dict[str, Any]]]:
    issues: list[dict[str, Any]] = []
    preflight_issues = preflight_issues or {}
    errors = [item for item in preflight_issues.get("errors") or [] if isinstance(item, str)]
    warnings = [item for item in preflight_issues.get("warnings") or [] if isinstance(item, str)]
    for hit in hits[:10]:
        scene = hit.get("scene")
        location = f"第 {scene} 镜" if scene else "全局"
        issues.append(
            {
                "dimension": "compliance",
                "severity": "error",
                "text": f"{location}{hit.get('field_label') or '文案'}命中高风险词「{hit.get('word')}」（{hit.get('category') or '广告法'}）",
                "advice": hit.get("advice") or "改为客观可证实的描述，或使用 AI 一键修复",
                "scene": scene,
            }
        )
    for text in errors[:4]:
        if "高风险用语" in text or "广告法" in text:
            continue
        issues.append(
            {
                "dimension": "compliance",
                "severity": "error",
                "text": text,
                "advice": "按平台规格调整画幅/时长/分辨率后再投放",
            }
        )
    for text in warnings[:4]:
        if "未配置口播/音效与 BGM" in text and any(
            str(scene.get("voiceover") or "").strip() for scene in []
        ):
            continue
        issues.append(
            {
                "dimension": "compliance",
                "severity": "warn",
                "text": text,
                "advice": "常见的可读性/规格提醒，建议在渲染前顺手修正",
            }
        )
    score = 100.0 - 42.0 * len(hits) - 22.0 * max(0, len(errors) - (1 if hits else 0)) - 5.0 * len(warnings)
    score = max(0.0, min(100.0, score))
    detail = f"高风险词 {len(hits)} 处 · 平台阻断 {len(errors)} 项 · 提醒 {len(warnings)} 项"
    return score, detail, issues


def evaluate_storyboard(
    storyboard: Any,
    *,
    platform: str = "douyin",
    base_dir: Any = None,
    allowed_roots: Any = None,
    normalized: dict[str, Any] | None = None,
    hits: list[dict[str, Any]] | None = None,
    preflight_issues: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """对分镜做「好不好」评估；normalized/hits/preflight_issues 可由预检传入避免重复计算。"""
    checked = video_render.validate_storyboard(
        storyboard, base_dir=base_dir, allowed_roots=allowed_roots
    )
    if normalized is None:
        if not checked["ok"]:
            return {
                "ok": False,
                "score": 0,
                "grade": "D",
                "grade_label": "待优化",
                "summary": "分镜结构校验未通过，无法评估质量",
                "dimensions": [],
                "issues": [
                    {
                        "dimension": "schema",
                        "severity": "error",
                        "text": error,
                        "advice": "先修复分镜结构或素材路径错误",
                    }
                    for error in (checked.get("errors") or [])[:4]
                ],
                "strengths": [],
                "top_actions": ["先修复分镜结构校验错误：" + "；".join((checked.get("errors") or [])[:3])],
                "metrics": {},
                "benchmark": dict(_BENCHMARKS),
            }
        normalized = checked["storyboard"]
    spec = normalized
    if hits is None:
        from app.core import video_studio  # 延迟导入避免循环依赖

        hits = video_studio.scan_compliance(spec)
    scenes = list(spec.get("scenes") or [])
    meta = copy.deepcopy(spec.get("script") or {})
    width, height = int(spec.get("width") or video_render.DEFAULT_WIDTH), int(spec.get("height") or video_render.DEFAULT_HEIGHT)

    visual_score, visual_detail, visual_ev, visual_issues, visual_strengths, footage_ratio = _evaluate_visual(
        scenes, width, height
    )
    script_score, script_detail, script_issues, script_strengths = _evaluate_script(meta, scenes)
    hook_score, hook_detail, hook_issues, hook_strengths = _evaluate_hook(scenes, meta)
    pacing_score, pacing_detail, pacing_issues, pacing_strengths = _evaluate_pacing(scenes)
    audio_score, audio_detail, audio_issues, audio_strengths = _evaluate_audio(spec, scenes)
    copy_score, copy_detail, copy_issues, copy_strengths = _evaluate_copy(scenes)
    conv_score, conv_detail, conv_issues, conv_strengths = _evaluate_conversion(meta, spec, scenes)
    comp_score, comp_detail, comp_issues = _evaluate_compliance(list(hits or []), preflight_issues)

    dims = [
        _dimension("script", "脚本策略", 0.12, script_score, script_detail),
        _dimension("hook", "开头钩子", 0.15, hook_score, hook_detail),
        _dimension("pacing", "剪辑节奏", 0.14, pacing_score, pacing_detail),
        _dimension("visual", "画面素材", 0.15, visual_score, visual_detail, visual_ev),
        _dimension("audio", "声音配音", 0.14, audio_score, audio_detail),
        _dimension("copy", "文案可读性", 0.10, copy_score, copy_detail),
        _dimension("conversion", "转化引导", 0.10, conv_score, conv_detail),
        _dimension("compliance", "合规与平台适配", 0.10, comp_score, comp_detail),
    ]
    total_weight = sum(item["weight"] for item in dims)
    score = int(round(sum(item["score"] * item["weight"] for item in dims) / max(total_weight, 1e-6)))
    issues = [
        *script_issues,
        *hook_issues,
        *pacing_issues,
        *visual_issues,
        *audio_issues,
        *copy_issues,
        *conv_issues,
        *comp_issues,
    ]
    strengths = [*script_strengths, *hook_strengths, *pacing_strengths, *visual_strengths, *audio_strengths, *copy_strengths, *conv_strengths]
    # 合规阻断/平台错误不可用高分掩盖；纯纯色模板也限制在一般档
    if hits or any(
        item.get("dimension") == "compliance" and item.get("severity") == "error" for item in issues
    ):
        score = min(score, 59)
    if footage_ratio == 0:
        score = min(score, 72)
    score = max(0, min(100, score))
    grade, grade_label = _grade_for(score)

    base_scenes = [scene for scene in scenes if not scene.get("generated_outro")] or scenes
    durations = [float(scene.get("duration") or 0) for scene in scenes]
    voice_scenes = [scene for scene in base_scenes if str(scene.get("voiceover") or "").strip()]
    avg_shot = sum(float(scene.get("duration") or 0) for scene in base_scenes) / max(len(base_scenes), 1)
    metrics = {
        "scenes": len(base_scenes),
        "total_duration": round(sum(durations), 2),
        "avg_shot": round(avg_shot, 2),
        "hook_seconds": round(float(scenes[0].get("duration") or 0), 2) if scenes else 0.0,
        "voiceover_coverage": round(len(voice_scenes) / max(len(base_scenes), 1), 2),
        "footage_ratio": round(footage_ratio, 2),
        "compliance_hits": len(hits or []),
        "pure_color_scenes": sum(1 for s in base_scenes if s.get("background") == "color"),
    }
    severity_rank = {"error": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda item: severity_rank.get(str(item.get("severity")), 3))
    top_actions: list[str] = []
    for issue in issues:
        advice = str(issue.get("advice") or "").strip()
        if advice and advice not in top_actions:
            top_actions.append(advice)
        if len(top_actions) >= 5:
            break
    if not top_actions:
        top_actions = ["当前质量较好，可直接渲染并在成片页做一次实测检测"]
    ranked = sorted(dims, key=lambda item: item["score"], reverse=True)
    best = "、".join(item["label"] for item in ranked[:2] if item["score"] >= 78)
    weak = "、".join(item["label"] for item in ranked[-2:] if item["score"] < 78)
    if weak:
        summary = f"综合 {score} 分（{grade_label}，{grade} 级）：{best or '基础合规'}较好；主要扣分在{weak}。"
    else:
        summary = f"综合 {score} 分（{grade_label}，{grade} 级）：脚本、节奏、画面与转化各项均衡，可直接进入渲染。"
    if hits:
        summary += f" 但仍有 {len(hits)} 处广告法高风险词，必须先修复。"
    return {
        "ok": True,
        "mode": "storyboard",
        "score": score,
        "grade": grade,
        "grade_label": grade_label,
        "summary": summary,
        "dimensions": dims,
        "issues": issues,
        "strengths": strengths[:4],
        "top_actions": top_actions,
        "metrics": metrics,
        "benchmark": dict(_BENCHMARKS),
    }


def evaluate_rendered_job(job_id: str, *, file: str = "", platform: str = "douyin") -> dict[str, Any]:
    """对已渲染成片做实测检测（复用素材分析），再结合源分镜的脚本/转化质量给出综合结论。"""
    from app.core import material_analysis  # 延迟导入避免循环依赖

    job_id = str(job_id or "").strip()
    if not job_id:
        raise QualityError("请提供渲染任务 job_id")
    materials = [item for item in material_analysis._scan_render_materials() if item.get("job_id") == job_id]
    if not materials:
        raise QualityError("渲染任务不存在，或该任务还没有生成成片")
    target = None
    if file:
        target = next((item for item in materials if item.get("name") == file), None)
        if target is None:
            raise QualityError(f"任务 {job_id} 中未找到成片 {file}")
    else:
        target = materials[0]
    try:
        analysis_data = material_analysis.analyze_material(str(target["id"]))
    except material_analysis.MaterialError as exc:
        raise QualityError(f"成片检测失败：{exc}") from exc
    analysis = analysis_data["analysis"]
    actual_score = int(analysis.get("score") or 0)
    actual_dims = [
        {
            "key": f"actual_{item.get('key')}",
            "label": f"成片实测·{item.get('label')}",
            "weight": round(float(item.get("weight") or 0) * 0.65, 4),
            "score": int(item.get("score") or 0),
            "detail": str(item.get("detail") or ""),
            "evidence": [],
        }
        for item in analysis.get("dimensions") or []
    ]
    actual_issues = [
        {
            "dimension": "actual",
            "severity": str(item.get("level") or "info"),
            "text": str(item.get("text") or ""),
            "advice": "",
        }
        for item in analysis.get("issues") or []
    ]
    story_quality: dict[str, Any] | None = None
    source = target.get("source_storyboard")
    if isinstance(source, dict):
        try:
            story_quality = evaluate_storyboard(source, platform=platform)
        except Exception as exc:  # noqa: BLE001 - 无源分镜不影响成片实测
            logger.info("成片 %s 源分镜质量评估失败：%s", job_id, exc)
            story_quality = None
    if story_quality and story_quality.get("ok"):
        story_score = int(story_quality["score"])
        overall = int(round(actual_score * 0.65 + story_score * 0.35))
        dims = actual_dims + [
            {
                "key": item["key"],
                "label": f"脚本评估·{item['label']}",
                "weight": round(float(item["weight"]) * 0.35, 4),
                "score": item["score"],
                "detail": item["detail"],
                "evidence": item.get("evidence") or [],
            }
            for item in story_quality.get("dimensions") or []
        ]
        issues = [*actual_issues, *list(story_quality.get("issues") or [])]
        top_actions = list(analysis.get("suggestions") or []) + list(story_quality.get("top_actions") or [])
        summary_prefix = (
            f"成片实测 {actual_score} 分（{analysis.get('grade') or ''}），"
            f"脚本评估 {story_score} 分（{story_quality.get('grade_label')}）"
        )
    else:
        overall = actual_score
        dims = actual_dims
        issues = list(actual_issues)
        top_actions = list(analysis.get("suggestions") or [])
        summary_prefix = f"成片实测 {actual_score} 分（{analysis.get('grade') or ''}），无源分镜仅看实测结果"
    if any(item.get("severity") == "error" for item in actual_issues):
        overall = min(overall, 62)
    overall = max(0, min(100, overall))
    grade, grade_label = _grade_for(overall)
    dedup_actions: list[str] = []
    for action in top_actions:
        action = str(action or "").strip()
        if action and action not in dedup_actions:
            dedup_actions.append(action)
        if len(dedup_actions) >= 6:
            break
    severity_rank = {"error": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda item: severity_rank.get(str(item.get("severity")), 3))
    probe = analysis.get("probe") or {}
    shots = analysis.get("shots") or {}
    audio = analysis.get("audio") or {}
    return {
        "ok": True,
        "mode": "rendered",
        "job_id": job_id,
        "file": target.get("name") or "",
        "score": overall,
        "grade": grade,
        "grade_label": grade_label,
        "summary": (
            f"综合 {overall} 分（{grade_label}，{grade} 级）：{summary_prefix}；"
            + (f"优先改进：{dedup_actions[0]}" if dedup_actions else "可直接投放并持续小步测试")
        ),
        "dimensions": dims,
        "issues": issues,
        "strengths": [
            f"成片实测：{item.get('label')} {item.get('score')} 分"
            for item in analysis.get("dimensions") or []
            if int(item.get("score") or 0) >= 85
        ][:4],
        "top_actions": dedup_actions or ["成片整体质量良好，可直接投放测试"],
        "metrics": {
            "width": int(probe.get("width") or 0),
            "height": int(probe.get("height") or 0),
            "duration": round(float(probe.get("duration") or 0), 2),
            "fps": round(float(probe.get("fps") or 0), 2),
            "shot_count": int(shots.get("count") or 0),
            "avg_shot": round(float(shots.get("avg_duration") or 0), 2),
            "audio_mean_db": audio.get("mean_db"),
            "audio_peak_db": audio.get("peak_db"),
        },
        "benchmark": dict(_BENCHMARKS),
        "actual": {
            "score": actual_score,
            "grade": analysis.get("grade") or "",
            "dimensions": analysis.get("dimensions") or [],
            "issues": analysis.get("issues") or [],
            "suggestions": analysis.get("suggestions") or [],
            "probe": probe,
            "audio": audio,
            "shots": {
                "count": shots.get("count"),
                "avg_duration": shots.get("avg_duration"),
                "cut_points": shots.get("cut_points") or [],
            },
        },
        "storyboard_quality": story_quality,
    }
