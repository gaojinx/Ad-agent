"""素材 AI 审查与修复。

两类能力：
1. 画面合规审查 review_compliance：用视觉模型抽检关键帧，识别画面内嵌文字中的
   广告法极限词、虚假承诺、联系方式/二维码、违禁内容、侵权与观感风险，结果写入
   分析缓存并重算上传准入判定；
2. 自动修复 fix_material：结合上传准入阻断项与 AI 审查结论，确定性地修正画幅/帧率/
   时长并调用文本模型改写分镜文案（合规词/钩子/字幕），写回分镜草稿与最新判定。
   不会修改原始上传文件，用户可再用修复后的分镜重新渲染生成新成片。
"""

from __future__ import annotations

import base64
import copy
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from openai import OpenAI

from app.config import get_settings, vision_model_profile
from app.core import credits, llm_budget, material_analysis, video_render, video_script, video_studio
from app.core.llm import extract_json

logger = logging.getLogger(__name__)

MAX_REVIEW_FRAMES = 6
VISION_IMAGE_EST_TOKENS = 1200

_AI_CATEGORY_LABELS = {
    "ad_law": "广告法极限词",
    "prohibited": "违禁/敏感内容",
    "contact": "站外引流/联系方式",
    "misleading": "虚假或误导宣传",
    "privacy": "肖像/隐私风险",
    "visual": "画面观感风险",
    "other": "其他合规风险",
}
_RISK_LABELS = {
    "high": "高风险",
    "medium": "中风险",
    "low": "低风险",
    "none": "未发现明显风险",
}


class MaterialAIError(Exception):
    """素材 AI 审查 / 修复失败（消息可直接展示给用户）。"""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clip(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _storyboard_copy_text(storyboard: Any) -> str:
    """收集分镜里所有会上屏的文案（含品牌水印/片尾），用于判断 AI 问题是否可改文案修复。"""
    if not isinstance(storyboard, dict):
        return ""
    parts: list[str] = [str(storyboard.get("name") or "")]
    scenes = storyboard.get("scenes")
    if isinstance(scenes, list):
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            for field in ("title", "subtitle", "voiceover"):
                parts.append(str(scene.get(field) or ""))
    brand = storyboard.get("brand")
    if isinstance(brand, dict):
        for field in ("watermark_text", "disclaimer"):
            parts.append(str(brand.get(field) or ""))
        outro = brand.get("outro")
        if isinstance(outro, dict):
            for field in ("title", "subtitle", "voiceover"):
                parts.append(str(outro.get(field) or ""))
    return "\n".join(part for part in parts if part.strip())


def _usage_dict(usage: Any) -> dict[str, int]:
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    total = int(getattr(usage, "total_tokens", 0) or 0)
    if total <= 0:
        total = prompt + completion
    elif prompt + completion < total:
        completion += total - prompt - completion
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def _wrap_fixable(
    issue: dict[str, Any], *, source: str, storyboard_text: str
) -> bool:
    """判断一条 AI 视觉审查问题能否通过改写分镜文案解决。"""
    word = str(issue.get("word") or "").strip()
    category = str(issue.get("category") or "other").strip().lower()
    if word and word in storyboard_text:
        return True
    # 渲染成片：标题/字幕/口播由分镜文案渲染，改写分镜后可重新出片；站外引流/违禁内容仍需人工处理
    if source == "render" and category in {"ad_law", "misleading", "other"}:
        return True
    return False


def normalize_review(
    parsed: Any,
    *,
    source: str = "upload",
    storyboard_text: str = "",
    frame_count: int = 0,
    model: str = "",
) -> dict[str, Any]:
    """把视觉模型返回的 JSON 归一化为页面可直接渲染的审查结果。"""
    data = parsed if isinstance(parsed, dict) else {}
    raw_issues = data.get("issues") if isinstance(data.get("issues"), list) else []

    issues: list[dict[str, Any]] = []
    error_count = 0
    warn_count = 0
    for index, raw in enumerate(raw_issues):
        if not isinstance(raw, dict) or len(issues) >= 12:
            continue
        severity_raw = str(raw.get("severity") or "").strip().lower()
        if severity_raw in {"error", "high", "严重", "阻断"}:
            severity = "error"
        elif severity_raw in {"warn", "warning", "medium", "警告", "中"}:
            severity = "warn"
        elif severity_raw in {"info", "low", "提示", "低"}:
            severity = "info"
        else:
            severity = "warn"
        category_raw = str(raw.get("category") or "other").strip().lower()
        category = category_raw if category_raw in _AI_CATEGORY_LABELS else "other"
        category_label = _AI_CATEGORY_LABELS.get(category)
        if category_raw and category_raw not in _AI_CATEGORY_LABELS and any(
            "\u4e00" <= ch <= "\u9fff" for ch in category_raw
        ):
            category_label = category_raw[:20]
        title = _clip(raw.get("title") or raw.get("issue") or category_label or "合规风险", 60)
        evidence = _clip(raw.get("evidence") or raw.get("detail") or raw.get("description") or title, 220)
        advice = _clip(
            raw.get("advice") or raw.get("suggestion") or "删除或替换为客观可证实表达，并人工复核原片",
            220,
        )
        word = _clip(raw.get("word") or raw.get("term") or "", 30)
        frame_raw = raw.get("frame")
        try:
            frame = int(frame_raw) if frame_raw not in (None, "") else None
        except (TypeError, ValueError):
            frame = None
        time_raw = raw.get("time")
        try:
            time_value = round(float(time_raw), 2) if time_raw not in (None, "") else None
        except (TypeError, ValueError):
            time_value = None
        issue = {
            "id": str(raw.get("id") or f"ai_{len(issues) + 1}")[:32],
            "category": category,
            "category_label": category_label or "其他合规风险",
            "severity": severity,
            "title": title,
            "evidence": evidence,
            "advice": advice,
            "word": word,
            "frame": frame,
            "time": time_value,
            "fix_type": "manual",
            "fixable": False,
            "fixed_in_draft": False,
        }
        fixable = _wrap_fixable(issue, source=source, storyboard_text=storyboard_text)
        issue["fixable"] = fixable
        issue["fix_type"] = "ai_fix" if fixable else "manual"
        if severity == "error":
            error_count += 1
        elif severity == "warn":
            warn_count += 1
        issues.append(issue)

    risk_raw = str(data.get("risk_level") or "").strip().lower()
    risk_map = {
        "high": "high",
        "high_risk": "high",
        "高": "high",
        "高风险": "high",
        "medium": "medium",
        "mid": "medium",
        "中": "medium",
        "中风险": "medium",
        "low": "low",
        "低": "low",
        "低风险": "low",
        "none": "none",
        "safe": "none",
        "无": "none",
        "无风险": "none",
    }
    if risk_raw in risk_map:
        risk_level = risk_map[risk_raw]
    elif error_count:
        risk_level = "high"
    elif warn_count:
        risk_level = "medium"
    elif issues:
        risk_level = "low"
    else:
        risk_level = "none"

    score_raw = data.get("compliance_score")
    try:
        score = int(round(float(score_raw)))
    except (TypeError, ValueError):
        score = {
            "high": 45,
            "medium": 70,
            "low": 88,
            "none": 96,
        }[risk_level]
    score = max(0, min(100, score))
    if error_count and score > 60:
        score = 60
    if risk_level == "high" and not error_count and score > 55:
        score = 55

    summary = _clip(data.get("summary") or "", 320)
    if not summary:
        if issues:
            summary = f"共发现 {len(issues)} 条画面合规风险（高风险 {error_count} 条 / 中风险 {warn_count} 条）。"
        else:
            summary = "关键帧未发现明显广告法、站外引流或违禁内容风险。"

    strengths_raw = data.get("strengths")
    strengths = (
        [_clip(item, 80) for item in strengths_raw if str(item or "").strip()][:6]
        if isinstance(strengths_raw, list)
        else []
    )
    suggestions_raw = data.get("suggestions")
    suggestions = (
        [_clip(item, 120) for item in suggestions_raw if str(item or "").strip()][:6]
        if isinstance(suggestions_raw, list)
        else []
    )
    visible_raw = data.get("visible_text")
    visible_text = (
        [_clip(item, 80) for item in visible_raw if str(item or "").strip()][:20]
        if isinstance(visible_raw, list)
        else []
    )
    return {
        "reviewed_at": _now_iso(),
        "model": model,
        "risk_level": risk_level,
        "risk_label": _RISK_LABELS[risk_level],
        "compliance_score": score,
        "summary": summary,
        "issues": issues,
        "strengths": strengths,
        "suggestions": suggestions,
        "visible_text": visible_text,
        "frame_count": int(frame_count),
        "pending_rerender": False,
    }


def _review_prompt(
    *,
    platform_label: str,
    platform_notes: str,
    probe: dict[str, Any],
    duration: float,
    storyboard_text: str,
    frames: list[tuple[int, float]],
) -> str:
    copy_block = storyboard_text.strip()[:1200] or "（无可用脚本文案，重点检查画面中内嵌的文字、贴纸、水印、二维码）"
    return (
        "你是短视频广告投放合规审核专家。请按时间顺序逐帧审查以下视频关键帧，判断能否直接上传投放。\n"
        f"目标平台：{platform_label}（{platform_notes or '按常见信息流广告规范'}）。\n"
        f"视频信息：{int(probe.get('width') or 0)}×{int(probe.get('height') or 0)}，时长 {duration:.1f}s，"
        f"共提供 {len(frames)} 张关键帧：{', '.join(f'{t:.1f}s' for _idx, t in frames)}。\n"
        f"已知脚本文案（仅作对照，不要把它当成画面里已经出现的文字）：\n{copy_block}\n\n"
        "审查范围：\n"
        "1. 广告法风险：绝对化用语（最/第一/顶级/唯一/100%/全网最低等）、虚假承诺（根治/无效退款/零风险/纯天然等）、诱导性用语；\n"
        "2. 站外引流与联系方式：二维码、微信号/手机号/网址/QQ群、引导私下交易或加微信；\n"
        "3. 违禁或敏感内容：医疗功效、金融收益承诺、烟草/成人/赌博等违规商品或服务；\n"
        "4. 侵权与观感风险：竞品水印/台标、明显低俗或引人不适画面、未经授权的肖像/隐私信息、假冒伪劣暗示；\n"
        "5. 画面文字与字幕/花字中其他可能被平台拒审的夸大宣传。\n"
        "要求：只报告画面中真实可见或高度可疑的内容，不要臆测；看不清的文字不要编造；没有问题就返回空 issues。\n"
        "只输出一个 JSON 对象，不要输出 Markdown 代码块或额外解释，格式：\n"
        '{"summary":"一句话结论","risk_level":"high|medium|low|none","compliance_score":0-100,'
        '"visible_text":["画面中识别到的上屏文字"],'
        '"issues":[{"category":"ad_law|prohibited|contact|misleading|privacy|visual|other",'
        '"severity":"error|warn|info","title":"问题标题","evidence":"画面依据（第几帧/时间点+具体文字或元素）",'
        '"word":"命中的具体词（没有可留空）","frame":1,"time":1.2,"advice":"修改建议"}],'
        '"strengths":["做得好的地方"],"suggestions":["补充建议"]}'
    )


def _call_vision_review(
    frames: list[tuple[int, float, Path]],
    prompt_text: str,
    *,
    owner: str = "",
) -> tuple[str, dict[str, Any], str]:
    settings = get_settings()
    profile = vision_model_profile(settings)
    base_url = str((profile or {}).get("base_url") or "").strip()
    api_key = str((profile or {}).get("api_key") or "").strip()
    model = str((profile or {}).get("model") or "").strip()
    if not (base_url and api_key and model):
        raise MaterialAIError(
            "未配置视觉模型：请在「设置 → AI 模型配置 → 模型角色」中选择视觉模型，"
            "或设置 VISION_MODEL 环境变量后再做画面合规检测"
        )

    weight = credits.clamp_credit_weight((profile or {}).get("credit_weight"))
    raw_name = str((profile or {}).get("name") or "").strip()
    model_label = raw_name if raw_name and raw_name != "vision-env" else model

    content: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for index, ts, path in frames:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        data_url = f"data:image/jpeg;base64,{base64.b64encode(data).decode('ascii')}"
        content.append({"type": "text", "text": f"关键帧 {index + 1} · {ts:.1f}s"})
        content.append({"type": "image_url", "image_url": {"url": data_url}})

    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=int((profile or {}).get("timeout_sec") or settings.vision_timeout_sec or 60),
        max_retries=1,
    )
    messages_est = [{"role": "user", "content": prompt_text}]
    capped = llm_budget.cap_max_tokens(
        messages_est,
        weight,
        2000,
        extra_prompt_tokens=VISION_IMAGE_EST_TOKENS * max(1, len(frames)),
    )
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.1,
        "max_tokens": int(capped or 2000),
    }
    if "longcat" in model.lower():
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    try:
        response = client.chat.completions.create(**kwargs)
    except Exception as exc:  # noqa: BLE001 - 上游异常转为可展示中文提示
        logger.warning("素材 AI 合规审查视觉模型调用失败：%s", exc)
        raise MaterialAIError("视觉模型调用失败，请检查模型配置、额度或稍后重试") from exc
    try:
        text = (response.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        raise MaterialAIError("视觉模型返回格式异常，请稍后重试") from exc
    if not text:
        raise MaterialAIError("视觉模型返回空内容，请稍后重试")

    usage = _usage_dict(getattr(response, "usage", None))
    if usage["total_tokens"] <= 0:
        usage["prompt_tokens"] = (
            llm_budget.estimate_text_tokens(prompt_text)
            + VISION_IMAGE_EST_TOKENS * max(1, len(frames))
        )
        usage["completion_tokens"] = max(0, llm_budget.estimate_text_tokens(text) - 1)
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    llm_budget.record_turn_usage(usage, weight)
    if owner:
        try:
            credits.bill_ai_usage(
                owner,
                usage,
                model_info={"name": model_label, "model": model, "credit_weight": weight},
                note="AI 视频合规审查",
            )
        except Exception as exc:  # noqa: BLE001 - 计费失败不打断已完成审查
            logger.warning("AI 视频合规审查计费失败 user=%s：%s", owner, exc)
    return text, usage, model_label


def review_compliance(
    material_id: str, *, owner: str = "", platform: str = "douyin"
) -> dict[str, Any]:
    """用视觉模型抽检关键帧做合规审查，写回分析缓存并重算上传准入。"""
    desc = material_analysis._resolve_material(material_id)  # noqa: SLF001 - 同包内部工具
    if desc is None:
        raise MaterialAIError("素材不存在或已删除")
    if desc.get("kind") != "video":
        raise MaterialAIError("仅视频素材支持 AI 画面合规检测")
    analyzed = material_analysis.analyze_material(material_id)
    analysis = analyzed.get("analysis") or {}
    keyframes = (analysis.get("visual") or {}).get("keyframes") or []
    frames: list[tuple[int, float, Path]] = []
    for frame in keyframes[:MAX_REVIEW_FRAMES]:
        if not isinstance(frame, dict):
            continue
        index = int(frame.get("index") or 0)
        path = material_analysis.FRAME_DIR / material_id / f"k{index}.jpg"
        if path.is_file():
            frames.append((index, float(frame.get("t") or 0), path))
    if not frames:
        raise MaterialAIError("当前素材没有可用关键帧，请先重新分析素材")

    try:
        preset = video_studio.get_platform(platform or "douyin")
    except video_render.VideoRenderError:
        preset = video_studio.get_platform("douyin")
    probe = analysis.get("probe") or {}
    storyboard_text = _storyboard_copy_text(analysis.get("storyboard_draft"))
    prompt_text = _review_prompt(
        platform_label=str(preset.get("label") or "抖音信息流 / 巨量引擎"),
        platform_notes=str(preset.get("notes") or ""),
        probe=probe,
        duration=float(probe.get("duration") or 0),
        storyboard_text=storyboard_text,
        frames=[(index, ts) for index, ts, _path in frames],
    )
    raw_text, usage, model_label = _call_vision_review(frames, prompt_text, owner=owner)
    try:
        parsed = extract_json(raw_text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI 视频合规审查输出非 JSON：%s", str(raw_text)[:300])
        raise MaterialAIError("AI 合规审查返回格式异常，请重试") from exc

    review = normalize_review(
        parsed,
        source=str(desc.get("source") or "upload"),
        storyboard_text=storyboard_text,
        frame_count=len(frames),
        model=model_label,
    )
    analysis["ai_compliance"] = review
    material_analysis.refresh_upload_check(desc, analysis)
    material_analysis._store_cached_analysis(desc["id"], desc, analysis)  # noqa: SLF001
    return {
        "ok": True,
        "ai_compliance": review,
        "upload_check": analysis.get("upload_check"),
        "detail": material_analysis.get_material(material_id),
        "usage": usage,
        "model": model_label,
    }


# ---------------------------------------------------------------- AI 内容质量评估
QUALITY_DIMENSIONS: tuple[tuple[str, str], ...] = (
    ("hook", "开头钩子"),
    ("selling", "卖点清晰"),
    ("copy", "文案字幕"),
    ("visual", "视觉呈现"),
    ("rhythm", "内容节奏"),
    ("cta", "转化引导"),
)
_QUALITY_GRADE_BANDS = ((85, "A"), (70, "B"), (55, "C"), (0, "D"))
_QUALITY_GRADE_LABELS = {"A": "优秀", "B": "良好", "C": "一般", "D": "待改进"}


def _quality_prompt(
    *,
    probe: dict[str, Any],
    duration: float,
    storyboard_text: str,
    shots: dict[str, Any],
    audio: dict[str, Any],
    frames: list[tuple[int, float]],
) -> str:
    copy_block = storyboard_text.strip()[:1200] or "（无源分镜文案，请以上屏文字与画面内容为准）"
    return (
        "你是短视频信息流广告的内容评审专家。请按时间顺序逐帧评估这条素材的「内容质量」——"
        "不是清晰度/编码等技术规格，而是内容本身能不能留住人、讲清卖点、促成行动。\n"
        f"视频信息：{int(probe.get('width') or 0)}×{int(probe.get('height') or 0)}，时长 {duration:.1f}s，"
        f"共 {len(frames)} 张关键帧：{', '.join(f'{t:.1f}s' for _idx, t in frames)}；"
        f"检测到 {int(shots.get('count') or 0)} 个镜头，平均单镜 {float(shots.get('avg_duration') or 0):.1f}s；"
        f"音轨：{'有' if audio.get('has_audio') else '无'}"
        f"（平均音量 {audio.get('mean_db')} dB）。\n"
        f"源分镜文案（仅作对照，画面以上屏文字为准）：\n{copy_block}\n\n"
        "六个内容维度逐一打分（0-100，附一句话依据，指向具体帧/时间点）：\n"
        "1. hook 开头钩子：前 3 秒是否有悬念/痛点/数字/提问/强视觉冲击，能否让人停下；\n"
        "2. selling 卖点清晰：核心卖点是否前置且具体可感（对比空泛形容词堆砌），卖点数量是否克制；\n"
        "3. copy 文案字幕：上屏文字是否易读、口语化、无错别字，字号是否在安全区，信息是否分层；\n"
        "4. visual 视觉呈现：画面信息量、构图稳定性、产品露出充分度、场景/景别变化；\n"
        "5. rhythm 内容节奏：信息推进是否有层次，有无冗余空镜，节奏与时长是否匹配；\n"
        "6. cta 转化引导：行动号召是否明确（点哪里/为什么现在点），出现时机与形式是否自然。\n"
        "要求：只依据画面与文案真实可见的内容判断，看不清的不编造；结论面向投放优化师，可直接执行。\n"
        "只输出一个 JSON 对象，不要 Markdown 代码块，格式：\n"
        '{"summary":"一句话总评","content_score":0-100,"grade":"A|B|C|D",'
        '"dimensions":[{"key":"hook","score":0-100,"comment":"一句话依据"}],'
        '"strengths":["内容上做得好的点"],"improvements":[{"priority":"high|medium|low",'
        '"title":"改进点","detail":"具体怎么改"}]}'
    )


def _quality_grade(score: float) -> str:
    for floor, grade in _QUALITY_GRADE_BANDS:
        if score >= floor:
            return grade
    return "D"


def normalize_quality(
    parsed: Any, *, frame_count: int = 0, model: str = ""
) -> dict[str, Any]:
    """把视觉模型返回的内容质量 JSON 归一化：钳制分数、补齐维度、限量建议。"""
    data = parsed if isinstance(parsed, dict) else {}

    def _clamp(value: Any) -> int:
        try:
            return max(0, min(100, int(round(float(value)))))
        except (TypeError, ValueError):
            return 0

    raw_dims = data.get("dimensions") if isinstance(data.get("dimensions"), list) else []
    dims_by_key: dict[str, dict[str, Any]] = {}
    for item in raw_dims:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().lower()
        if key not in dict(QUALITY_DIMENSIONS):
            continue
        dims_by_key[key] = {
            "key": key,
            "label": dict(QUALITY_DIMENSIONS)[key],
            "score": _clamp(item.get("score")),
            "comment": _clip(item.get("comment"), 160),
        }
    filled = sum(item["score"] for item in dims_by_key.values())
    score = _clamp(data.get("content_score"))
    if score <= 0 and dims_by_key:
        score = int(round(filled / len(dims_by_key)))
    # 缺失维度按总分兜底补齐，保证前端维度条完整
    for key, label in QUALITY_DIMENSIONS:
        if key not in dims_by_key:
            dims_by_key[key] = {"key": key, "label": label, "score": score, "comment": ""}

    grade = str(data.get("grade") or "").strip().upper()
    if grade not in _QUALITY_GRADE_LABELS:
        grade = _quality_grade(score)

    strengths = [
        _clip(item, 80) for item in (data.get("strengths") or []) if _clip(item, 80)
    ][:5]
    improvements_raw = data.get("improvements") if isinstance(data.get("improvements"), list) else []
    improvements = []
    for item in improvements_raw[:6]:
        if not isinstance(item, dict):
            continue
        title = _clip(item.get("title"), 40)
        if not title:
            continue
        priority = str(item.get("priority") or "medium").lower()
        if priority not in {"high", "medium", "low"}:
            priority = "medium"
        improvements.append(
            {"priority": priority, "title": title, "detail": _clip(item.get("detail"), 160)}
        )

    return {
        "reviewed_at": datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "summary": _clip(data.get("summary"), 200),
        "content_score": score,
        "grade": grade,
        "grade_label": _QUALITY_GRADE_LABELS[grade],
        "dimensions": [dims_by_key[key] for key, _label in QUALITY_DIMENSIONS],
        "strengths": strengths,
        "improvements": improvements,
        "frame_count": int(frame_count or 0),
    }


def review_content_quality(material_id: str, *, owner: str = "") -> dict[str, Any]:
    """用视觉模型按时间轴评估素材内容质量（钩子/卖点/文案/视觉/节奏/CTA），写回分析缓存。"""
    desc = material_analysis._resolve_material(material_id)  # noqa: SLF001 - 同包内部工具
    if desc is None:
        raise MaterialAIError("素材不存在或已删除")
    if desc.get("kind") != "video":
        raise MaterialAIError("内容质量评估目前仅支持视频素材")
    analyzed = material_analysis.analyze_material(material_id)
    analysis = analyzed.get("analysis") or {}
    keyframes = (analysis.get("visual") or {}).get("keyframes") or []
    frames: list[tuple[int, float, Path]] = []
    for frame in keyframes[:MAX_REVIEW_FRAMES]:
        if not isinstance(frame, dict):
            continue
        index = int(frame.get("index") or 0)
        path = material_analysis.FRAME_DIR / material_id / f"k{index}.jpg"
        if path.is_file():
            frames.append((index, float(frame.get("t") or 0), path))
    if not frames:
        raise MaterialAIError("当前素材没有可用关键帧，请先重新分析素材")

    prompt_text = _quality_prompt(
        probe=analysis.get("probe") or {},
        duration=float((analysis.get("probe") or {}).get("duration") or 0),
        storyboard_text=_storyboard_copy_text(analysis.get("storyboard_draft")),
        shots=analysis.get("shots") or {},
        audio=analysis.get("audio") or {},
        frames=[(index, ts) for index, ts, _path in frames],
    )
    raw_text, usage, model_label = _call_vision_review(frames, prompt_text, owner=owner)
    try:
        parsed = extract_json(raw_text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI 内容质量评估输出非 JSON：%s", str(raw_text)[:300])
        raise MaterialAIError("AI 内容质量评估返回格式异常，请重试") from exc

    quality = normalize_quality(parsed, frame_count=len(frames), model=model_label)
    analysis["ai_quality"] = quality
    material_analysis._store_cached_analysis(desc["id"], desc, analysis)  # noqa: SLF001
    return {
        "ok": True,
        "ai_quality": quality,
        "detail": material_analysis.get_material(material_id),
        "usage": usage,
        "model": model_label,
    }


# ---------------------------------------------------------------- AI 自动修复
def _rescale_scene_durations(storyboard: dict[str, Any], target_duration: float) -> bool:
    scenes = [scene for scene in (storyboard.get("scenes") or []) if isinstance(scene, dict)]
    if not scenes or target_duration <= 0:
        return False
    current = sum(max(0.0, float(scene.get("duration") or 0)) for scene in scenes)
    if current <= 0 or abs(current - target_duration) < 0.05:
        return False
    min_d = max(float(video_render.MIN_SCENE_DURATION), 0.2)
    max_d = float(video_render.MAX_SCENE_DURATION)
    ratio = target_duration / current
    durations = [
        max(min_d, min(max_d, max(0.0, float(scene.get("duration") or 0)) * ratio))
        for scene in scenes
    ]
    total = sum(durations)
    for _ in range(24):
        diff = target_duration - total
        if abs(diff) < 0.02:
            break
        adjustable = [
            idx
            for idx, value in enumerate(durations)
            if (diff > 0 and value < max_d - 0.01) or (diff < 0 and value > min_d + 0.01)
        ]
        if not adjustable:
            break
        step = diff / len(adjustable)
        for idx in adjustable:
            old = durations[idx]
            new = max(min_d, min(max_d, old + step))
            durations[idx] = new
            total += new - old
    if abs(sum(durations) - target_duration) > 1.0:
        return False
    for scene, value in zip(scenes, durations):
        scene["duration"] = round(value, 2)
    return True


def _apply_technical_fixes(
    storyboard: dict[str, Any], preset: dict[str, Any], items: list[dict[str, Any]]
) -> tuple[list[str], list[str], set[str]]:
    """按阻断项/建议项确定性地修复画幅、帧率与总时长（无需模型调用）。

    返回 (changes, notes, handled_codes)，handled_codes 用于标记“已在草稿修正、待重新渲染”。
    """
    changes: list[str] = []
    notes: list[str] = []
    handled: set[str] = set()
    codes = {str(item.get("code") or "") for item in items}
    label = str(preset.get("label") or "平台")
    req_aspect = str(preset.get("aspect") or "9:16")
    exp_w = int(preset.get("width") or 1080)
    exp_h = int(preset.get("height") or 1920)
    width = int(storyboard.get("width") or 0)
    height = int(storyboard.get("height") or 0)
    dimension_codes = {"aspect", "resolution", "resolution_low"}
    if codes & dimension_codes and (width != exp_w or height != exp_h):
        storyboard["width"] = exp_w
        storyboard["height"] = exp_h
        changes.append(
            f"画幅尺寸由 {width or '—'}×{height or '—'} 调整为 {exp_w}×{exp_h}（{req_aspect}，适配{label}）"
        )
        notes.append("重新渲染会按新画幅居中裁切原画面边缘，请检查主体是否被裁掉")
    if codes & dimension_codes and int(storyboard.get("width") or 0) == exp_w and int(storyboard.get("height") or 0) == exp_h:
        handled |= codes & dimension_codes

    fps_codes = {"fps_low"}
    if codes & fps_codes:
        fps_min = int(preset.get("fps_min") or 24)
        current_fps = int(storyboard.get("fps") or 0)
        target_fps = max(15, min(60, max(current_fps, fps_min)))
        if target_fps != current_fps:
            storyboard["fps"] = target_fps
            changes.append(f"帧率由 {current_fps or '—'}fps 调整为 {target_fps}fps")
        if int(storyboard.get("fps") or 0) >= fps_min:
            handled |= fps_codes

    duration_codes = {
        "duration_short",
        "duration_long",
        "duration_tip_short",
        "duration_tip_long",
    }
    if codes & duration_codes:
        scenes = [scene for scene in (storyboard.get("scenes") or []) if isinstance(scene, dict)]
        current = sum(max(0.0, float(scene.get("duration") or 0)) for scene in scenes)
        min_d = float(preset.get("min_duration") or 0)
        max_d = float(preset.get("max_duration") or 0)
        lower = max(min_d, 6.0)
        upper = min(max_d, 30.0) if max_d else 30.0
        if upper < lower:
            upper = max_d or lower
        target = max(lower, min(upper, current or lower))
        if abs(target - current) >= 0.15 and _rescale_scene_durations(storyboard, target):
            changes.append(f"总时长由 {current:.2f}s 按镜头比例调整为 {target:.2f}s")
        if abs(sum(max(0.0, float(scene.get("duration") or 0)) for scene in scenes) - target) <= 0.3:
            handled |= codes & duration_codes
        else:
            notes.append(
                f"总时长 {current:.2f}s 未能自动收敛到推荐区间 {lower:g}~{upper:g}s，请调整镜长后重试"
            )
    if codes & {"file_size", "file_size_near", "codec", "audio_codec", "ext", "validation_warning"}:
        notes.append(
            "编码/容器/体积问题需重新渲染导出 MP4（H.264 + yuv420p + AAC）后复检；修改画幅或时长后请点击「用此分镜渲染」"
        )
    return changes, notes, handled


def _fix_instruction(
    platform_label: str,
    platform_check: dict[str, Any],
    ai_items: list[dict[str, Any]],
    user_instruction: str,
) -> str:
    parts: list[str] = []
    focus = _clip(user_instruction, 110)
    if focus:
        parts.append(focus)
    hints: list[str] = []
    for item in ai_items[:4]:
        hint = f"{item.get('title')}：{item.get('advice') or item.get('detail')}"
        hints.append(_clip(hint, 48))
    if hints:
        parts.append("需处理：" + "；".join(hints))
    parts.append(f"适配{platform_label}，保留镜头数/原素材/原时长与口播有无，不新增口播，改写为客观合规表达")
    return _clip("。".join(part for part in parts if part), 290)


def fix_material(
    material_id: str,
    *,
    owner: str = "",
    platform: str = "douyin",
    instruction: str = "",
    issue_ids: list[str] | None = None,
) -> dict[str, Any]:
    """AI 自动修复：改写分镜文案 + 修正画幅/帧率/时长，并写回分镜草稿与上传判定。"""
    desc = material_analysis._resolve_material(material_id)  # noqa: SLF001
    if desc is None:
        raise MaterialAIError("素材不存在或已删除")
    if desc.get("kind") != "video":
        raise MaterialAIError("仅视频素材支持 AI 自动修复")
    analyzed = material_analysis.analyze_material(material_id)
    analysis = analyzed.get("analysis") or {}
    raw_draft = analysis.get("storyboard_draft")
    if not isinstance(raw_draft, dict):
        raise MaterialAIError("当前素材没有可编辑的分镜草稿，无法自动修复")
    checked = video_render.validate_storyboard(raw_draft)
    if not checked.get("ok"):
        raise MaterialAIError(
            "当前分镜草稿校验未通过，无法自动修复：" + "；".join((checked.get("errors") or [])[:4])
        )
    try:
        preset = video_studio.get_platform(platform or "douyin")
    except video_render.VideoRenderError as exc:
        raise MaterialAIError(str(exc)) from exc

    work = copy.deepcopy(raw_draft)
    upload_check = analysis.get("upload_check") if isinstance(analysis.get("upload_check"), dict) else {}
    platform_check = next(
        (item for item in (upload_check.get("platforms") or []) if item.get("id") == platform),
        None,
    )
    if not isinstance(platform_check, dict):
        platform_check = material_analysis.build_upload_check(
            analysis.get("probe") or {},
            analysis.get("validation") or {},
            analysis.get("audio") or {},
            size_bytes=int(desc.get("size_bytes") or 0),
            ext=str(desc.get("ext") or ""),
            storyboard=work,
            ai_compliance=analysis.get("ai_compliance") if isinstance(analysis.get("ai_compliance"), dict) else None,
        )
        platform_check = next(
            (item for item in (platform_check.get("platforms") or []) if item.get("id") == platform),
            {},
        )
    items = [
        item
        for item in [*(platform_check.get("blockers") or []), *(platform_check.get("warnings") or [])]
        if isinstance(item, dict)
    ]
    technical_items = [item for item in items if item.get("fix_type") == "ai_fix_rerender"]
    ai_items = [item for item in items if item.get("fix_type") == "ai_fix"]
    selected_ids = {str(item) for item in (issue_ids or []) if str(item).strip()}
    if selected_ids:
        # 单条修复只处理选中的 AI 问题；即使它不在阻断/建议列表里（如 info 级问题），
        # 也不会顺带改写其他未选中的可修复项。
        ai_items = [item for item in ai_items if str(item.get("ai_issue_id") or "") in selected_ids]

    compliance_before = len(video_studio.scan_compliance(work))
    changes, notes, handled_codes = _apply_technical_fixes(work, preset, technical_items)
    user_instruction = _clip(instruction, 300)

    ai_called = False
    ai_model = ""
    ai_usage: dict[str, Any] = {}
    ai_summary = ""
    if ai_items or user_instruction:
        ai_called = True
        prompt = _fix_instruction(str(preset.get("label") or platform), platform_check, ai_items, user_instruction)
        try:
            result = video_script.optimize_storyboard(
                {"storyboard": work, "mode": "fix", "instruction": prompt},
                owner=owner,
            )
        except video_script.VideoScriptError as exc:
            raise MaterialAIError(str(exc)) from exc
        fixed = result.get("storyboard") if isinstance(result.get("storyboard"), dict) else None
        if not isinstance(fixed, dict):
            raise MaterialAIError("AI 修复返回格式异常，请重试")
        work = fixed
        ai_model = str(result.get("model") or "")
        ai_usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        ai_summary = str(result.get("summary") or "")
        changes = [*changes, *(str(item) for item in (result.get("changes") or []) if str(item).strip())]

    # 最终再确定性清理一次合规词，保证写回的分镜草稿零命中
    work, auto_fixes = video_script.sanitize_storyboard_compliance(work)
    if auto_fixes:
        changes.extend(f"合规自动替换：{item}" for item in auto_fixes[:8])
    final_checked = video_render.validate_storyboard(work)
    if not final_checked.get("ok"):
        raise MaterialAIError(
            "自动修复后的分镜未通过校验：" + "；".join((final_checked.get("errors") or [])[:4])
        )
    changes = list(dict.fromkeys(changes))
    if not changes and not ai_summary and not notes:
        raise MaterialAIError(
            "当前没有可通过分镜自动修复的问题；若担心画面内嵌文字/二维码，请先运行「AI 视觉合规检测」后按提示处理"
        )

    # 写回分析缓存
    analysis["storyboard_draft"] = work
    analysis["storyboard_errors"] = []
    analysis["storyboard_renderable"] = True
    ai_comp = analysis.get("ai_compliance")
    marked_ai_fixed = False
    if isinstance(ai_comp, dict):
        for issue in ai_comp.get("issues") or []:
            if not isinstance(issue, dict) or not issue.get("fixable") or issue.get("fixed_in_draft"):
                continue
            if selected_ids and str(issue.get("id") or "") not in selected_ids:
                continue
            issue["fixed_in_draft"] = True
            marked_ai_fixed = True
        if marked_ai_fixed:
            ai_comp["pending_rerender"] = True
            ai_comp["fixed_at"] = _now_iso()
    upload_check = material_analysis.refresh_upload_check(desc, analysis)
    annotated = False
    if isinstance(upload_check, dict):
        for entry in upload_check.get("platforms") or []:
            if not isinstance(entry, dict):
                continue
            platform_marked = False
            for collection in ("blockers", "warnings"):
                for item in entry.get(collection) or []:
                    if not isinstance(item, dict) or item.get("fixed_in_draft"):
                        continue
                    code = str(item.get("code") or "")
                    fix_type = str(item.get("fix_type") or "")
                    mark = code in handled_codes
                    if fix_type == "ai_fix":
                        if code == "compliance_term":
                            mark = True  # 草稿已完成 sanitize，原脚本命中词均已改写
                        elif not selected_ids:
                            mark = True  # 全局修复覆盖所有可改写 AI 问题
                        elif str(item.get("ai_issue_id") or "") in selected_ids:
                            mark = True
                    if mark:
                        item["fixed_in_draft"] = True
                        platform_marked = True
                        annotated = True
            if platform_marked:
                entry["draft_fixed"] = True
        if annotated:
            upload_check["pending_rerender"] = True
    material_analysis._store_cached_analysis(desc["id"], desc, analysis)  # noqa: SLF001

    compliance_after = len(video_studio.scan_compliance(work))
    latest_platform = next(
        (
            item
            for item in ((analysis.get("upload_check") or {}).get("platforms") or [])
            if item.get("id") == platform
        ),
        {},
    )
    remaining = [
        item
        for item in [
            *(latest_platform.get("blockers") or []),
            *(latest_platform.get("warnings") or []),
        ]
        if isinstance(item, dict)
        and not item.get("fixed_in_draft")
        and item.get("code") != "ai_review_pending"
        and item.get("fix_type") != "ai_fix"
        and str(item.get("code") or "") not in {"aspect", "resolution", "resolution_low", "duration_short", "duration_long", "duration_tip_short", "duration_tip_long", "fps_low"}
    ]
    for item in remaining[:6]:
        note = f"{item.get('title')}：{item.get('advice') or item.get('detail')}"
        if note not in notes:
            notes.append(note)
    if not ai_called and changes:
        summary = f"已自动修复 {len(changes)} 项规格/时长问题并写回分镜草稿"
    elif ai_called:
        summary = ai_summary or "已完成分镜文案与规格修复并写回分镜草稿"
    else:
        summary = "当前问题无法仅靠改写分镜自动解决，请按提示处理"
    if compliance_after == 0 and compliance_before > 0:
        summary += f"；脚本高风险词 {compliance_before} → 0"
    if marked_ai_fixed:
        summary += "；画面合规项已按 AI 建议改写，需重新渲染后复检确认"
    if annotated:
        summary += "；当前原视频未改变，请点击「用此分镜渲染」生成新成片后复检"

    return {
        "ok": True,
        "summary": summary,
        "changes": changes[:20],
        "notes": list(dict.fromkeys(notes))[:8],
        "ai_called": ai_called,
        "model": ai_model,
        "usage": ai_usage,
        "storyboard": work,
        "compliance_before": compliance_before,
        "compliance_after": compliance_after,
        "upload_check": analysis.get("upload_check"),
        "detail": material_analysis.get_material(material_id),
    }
