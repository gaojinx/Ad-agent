"""素材分析：投流视频/图片素材的上传、规格体检测评、关键帧、分镜还原与视频渲染联动。

定位：侧边栏「素材分析」页的后端能力，与视频渲染（分镜 JSON → 渲染 → 校验）打通。

核心能力：
1. 素材库：上传视频/图片素材落盘 `config/materials/uploads/`，并自动发现视频渲染
   产物 `config/video_render/output/vr_*/manifest.json` 中的成片，统一列出；
2. 视频体检 analyze_video：ffmpeg 探针 + 完整解码校验 + 音量检测 + 关键帧抽取 +
   镜头切换检测（scene 阈值）→ 五维评分（规格合规 / 画面质量 / 音频 / 剪辑节奏 / 时长适配）、
   问题与优化建议；
3. 图片体检 analyze_image：分辨率/体积、亮度/对比度/饱和度/清晰度（边缘方差）→ 三维评分；
4. 分镜还原：按镜头切点切分场景，抽取每镜画面落到 `config/video_render/assets/materials/`，
   生成可直接提交视频渲染的分镜 JSON 草稿（渲染成片若保留了渲染源分镜则直接复用源分镜）；
5. 保存草稿到 `config/video_render/storyboards/`，便于在「视频渲染」中批量出片。

所有分析结果缓存于 `config/materials/analysis/<id>.json`（按文件 mtime/size 失效），
再次打开不重复跑 ffmpeg。素材库全局共享，渲染成片只读（由视频渲染管理），上传素材可删除。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image, ImageFilter, ImageStat

from app.config import BASE_DIR
from app.core import video_render, video_studio

logger = logging.getLogger(__name__)

ANALYSIS_VERSION = 2  # 结构升级（上传准入判定/合规扫描）后自动失效旧缓存
UPLOAD_PLATFORM_IDS = ("douyin", "qianchuan", "tencent", "kuaishou")
MATERIAL_ROOT = BASE_DIR / "config" / "materials"
UPLOAD_DIR = MATERIAL_ROOT / "uploads"
FRAME_DIR = MATERIAL_ROOT / "frames"
ANALYSIS_DIR = MATERIAL_ROOT / "analysis"
INDEX_FILE = MATERIAL_ROOT / "index.json"

MAX_VIDEO_BYTES = 200 * 1024 * 1024  # 与视频读取/渲染上限对齐：200MB
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_VIDEO_DURATION_SEC = 180.0
MAX_ANALYZE_SCENES = 12
MAX_KEYFRAMES = 6
MAX_STORYBOARD_NAME_CHARS = 40
SCENE_THRESHOLD = 0.30
MIN_SHOT_DURATION = 0.5
MIN_GAP_SEC = 0.6

MATERIAL_VIDEO_EXTENSIONS = set(video_render.VIDEO_EXTENSIONS)
MATERIAL_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

_ID_RE = re.compile(r"^[a-z]_[0-9a-z_]{6,48}$")
_FRAME_NAME_RE = re.compile(r"^(thumb|k\d{1,2}|s\d{1,2})$")
_UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}

_INDEX_LOCK = threading.Lock()
# 素材 ↔ 投放创意绑定（material_id -> {creative_id, title, bound_at}）；
# 渲染成片由磁盘扫描而来无法写入索引，统一放独立绑定文件
BINDINGS_FILE = MATERIAL_ROOT / "creative_bindings.json"
_BINDINGS_LOCK = threading.Lock()


class MaterialError(ValueError):
    """素材操作失败，message 可直接展示给用户。"""


def _load_bindings() -> dict[str, Any]:
    if not BINDINGS_FILE.is_file():
        return {}
    try:
        data = json.loads(BINDINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        logger.warning("创意绑定文件损坏，已忽略：%s", BINDINGS_FILE, exc_info=True)
        return {}


def _save_bindings(data: dict[str, Any]) -> None:
    ensure_dirs()
    temp = BINDINGS_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(BINDINGS_FILE)


def get_creative_binding(material_id: str) -> dict[str, Any] | None:
    with _BINDINGS_LOCK:
        binding = _load_bindings().get(material_id)
    if not isinstance(binding, dict) or not binding.get("creative_id"):
        return None
    return {
        "creative_id": int(binding["creative_id"]),
        "title": str(binding.get("title") or ""),
        "bound_at": str(binding.get("bound_at") or ""),
    }


def set_creative_binding(
    material_id: str, creative_id: int | None, *, title: str = ""
) -> dict[str, Any] | None:
    """绑定/解绑投放创意；creative_id 为空表示解绑。返回最新绑定（解绑返回 None）。"""
    with _BINDINGS_LOCK:
        data = _load_bindings()
        if creative_id is None:
            data.pop(material_id, None)
            _save_bindings(data)
            return None
        data[material_id] = {
            "creative_id": int(creative_id),
            "title": str(title or ""),
            "bound_at": _now_iso(),
        }
        _save_bindings(data)
        return dict(data[material_id])


# ---------------------------------------------------------------- 存储与索引
def ensure_dirs() -> None:
    for folder in (MATERIAL_ROOT, UPLOAD_DIR, FRAME_DIR, ANALYSIS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    video_render.ensure_dirs()
    (video_render.ASSET_DIR / "materials").mkdir(parents=True, exist_ok=True)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load_index() -> dict[str, Any]:
    ensure_dirs()
    if not INDEX_FILE.is_file():
        return {"uploads": []}
    try:
        data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("uploads"), list):
            return {"uploads": []}
        return data
    except (OSError, ValueError):
        logger.warning("素材索引损坏，已重建：%s", INDEX_FILE, exc_info=True)
        return {"uploads": []}


def _save_index(data: dict[str, Any]) -> None:
    ensure_dirs()
    temp = INDEX_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(INDEX_FILE)


def _safe_display_name(raw: str) -> str:
    name = Path(str(raw or "").replace("\\", "/")).name
    name = _UNSAFE_NAME_RE.sub("_", name).strip().strip(".")
    if not name:
        name = "material"
    if len(name) > 100:
        stem, suffix = Path(name).stem[:80], Path(name).suffix[:10]
        name = f"{stem}{suffix}"
    return name


def _new_upload_id() -> str:
    return "u_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + hashlib.sha1(
        f"{time.time_ns()}:{threading.get_ident()}".encode()
    ).hexdigest()[:4]


def _render_id(job_id: str, filename: str) -> str:
    digest = hashlib.sha1(f"{job_id}/{filename}".encode("utf-8")).hexdigest()[:10]
    return f"r_{digest}"


def _serialize_storyboard_source(spec: dict[str, Any]) -> dict[str, Any]:
    """把规范化分镜还原成可再次提交渲染的原始分镜结构（素材用绝对路径，仍在渲染根内）。"""
    scenes: list[dict[str, Any]] = []
    for scene in spec.get("scenes") or []:
        entry: dict[str, Any] = {
            "id": scene.get("id"),
            "duration": scene.get("duration"),
            "title": scene.get("title") or "",
            "subtitle": scene.get("subtitle") or "",
            "transition": scene.get("transition") or "none",
        }
        if scene.get("background") == "image" and scene.get("image_path"):
            entry["image"] = scene["image_path"]
        elif scene.get("background") == "video" and scene.get("video_path"):
            entry["video"] = scene["video_path"]
        elif scene.get("background") == "color":
            entry["color"] = scene.get("color") or "#101828"
        else:
            entry["color"] = "#101828"
        if scene.get("audio_path"):
            entry["audio"] = scene["audio_path"]
        if scene.get("trim_start"):
            entry["trim_start"] = scene["trim_start"]
        if scene.get("speed") not in (None, 1, 1.0):
            entry["speed"] = scene["speed"]
        if scene.get("source_volume"):
            entry["source_volume"] = scene["source_volume"]
        for key in video_render.SCRIPT_SCENE_FIELDS:
            if scene.get(key):
                entry[key] = scene[key]
        scenes.append(entry)
    result: dict[str, Any] = {
        "version": spec.get("version") or video_render.SCHEMA_VERSION,
        "name": spec.get("name") or "material",
        "width": spec.get("width"),
        "height": spec.get("height"),
        "fps": spec.get("fps"),
        "scenes": scenes,
    }
    if spec.get("script"):
        result["script"] = spec["script"]
    bgm = spec.get("bgm")
    if isinstance(bgm, dict) and bgm.get("bgm_path"):
        result["bgm"] = {"path": bgm["bgm_path"], "volume": bgm.get("volume", 0.25)}
    return result


def _scan_render_materials() -> list[dict[str, Any]]:
    """扫描视频渲染输出目录，把成片映射为只读素材。"""
    results: list[dict[str, Any]] = []
    output_dir = video_render.OUTPUT_DIR
    if not output_dir.is_dir():
        return results
    for manifest_path in output_dir.glob("vr_*/manifest.json"):
        job_dir = manifest_path.parent
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        job_id = str(manifest.get("job_id") or job_dir.name)
        created_at = str(manifest.get("created_at") or "")
        for item in manifest.get("items") or []:
            if not isinstance(item, dict):
                continue
            filename = str(item.get("file") or "")
            if not filename:
                continue
            video_path = job_dir / filename
            if not video_path.is_file():
                continue
            try:
                size_bytes = video_path.stat().st_size
                mtime = video_path.stat().st_mtime
            except OSError:
                continue
            sidecar_source: dict[str, Any] | None = None
            sidecar = job_dir / f"{Path(filename).stem}.render.json"
            if sidecar.is_file():
                try:
                    side_data = json.loads(sidecar.read_text(encoding="utf-8"))
                    if isinstance(side_data.get("source"), dict):
                        sidecar_source = side_data["source"]
                except (OSError, ValueError):
                    sidecar_source = None
            results.append(
                {
                    "id": _render_id(job_id, filename),
                    "name": filename,
                    "source": "render",
                    "kind": "video",
                    "ext": video_path.suffix.lower() or ".mp4",
                    "path": video_path,
                    "size_bytes": size_bytes,
                    "created_at": created_at or datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
                    "file_mtime": mtime,
                    "job_id": job_id,
                    "storyboard": item.get("storyboard"),
                    "validation": item.get("validation"),
                    "render_ok": bool(item.get("ok")),
                    "render_error": str(item.get("error") or ""),
                    "render_elapsed": item.get("elapsed_sec"),
                    "source_storyboard": sidecar_source,
                }
            )
    return results


def _resolve_material(material_id: str) -> dict[str, Any] | None:
    """按素材 ID 查找描述信息（上传素材或渲染成片）。"""
    if not isinstance(material_id, str) or not _ID_RE.match(material_id):
        return None
    if material_id.startswith("r_"):
        for item in _scan_render_materials():
            if item["id"] == material_id:
                return item
        return None
    with _INDEX_LOCK:
        index = _load_index()
    record = next((item for item in index["uploads"] if item.get("id") == material_id), None)
    if not record:
        return None
    path = UPLOAD_DIR / str(record.get("stored") or "")
    if not path.is_file() or path.parent.resolve() != UPLOAD_DIR.resolve():
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return {
        "id": record["id"],
        "name": record.get("name") or path.name,
        "source": "upload",
        "kind": record.get("kind") or ("video" if path.suffix.lower() in MATERIAL_VIDEO_EXTENSIONS else "image"),
        "ext": path.suffix.lower(),
        "path": path,
        "size_bytes": stat.st_size,
        "created_at": record.get("created_at") or "",
        "file_mtime": stat.st_mtime,
    }


# ---------------------------------------------------------------- 媒体处理工具
def _run_ffmpeg(args: list[str], timeout: int) -> Any:
    return video_render._run_ffmpeg(["-hide_banner", "-nostdin", *args], timeout=timeout)


def _grab_frame_image(path: Path, timestamp: float, timeout: int = 30) -> Image.Image | None:
    """在指定时间点抽一帧，返回 RGB 图像；失败返回 None。"""
    ts = max(0.0, float(timestamp))
    try:
        result = _run_ffmpeg(
            [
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
            timeout=timeout,
        )
    except video_render.VideoRenderError:
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    try:
        with Image.open(io.BytesIO(result.stdout)) as image:
            return image.convert("RGB")
    except Exception:  # noqa: BLE001 - 单帧解码失败按缺帧处理
        return None


def _save_jpeg_copy(image: Image.Image, target: Path, max_edge: int, quality: int = 84) -> bool:
    try:
        copy = image.copy()
        if max(copy.size) > max_edge:
            ratio = max_edge / max(copy.size)
            copy = copy.resize(
                (max(1, int(copy.width * ratio)), max(1, int(copy.height * ratio))),
                Image.LANCZOS,
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        copy.save(target, "JPEG", quality=quality, optimize=True)
        return True
    except Exception:  # noqa: BLE001 - 缩略图写出失败不影响主流程
        logger.warning("保存素材帧失败：%s", target, exc_info=True)
        return False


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


def _detect_scene_cuts(path: Path, duration: float) -> tuple[list[float], str]:
    """用 ffmpeg scene 检测统计镜头切换时间点。返回 (切点列表, 错误信息)。"""
    if duration <= 1.5:
        return [], ""
    timeout = max(45, min(150, int(duration * 2) + 30))
    try:
        result = _run_ffmpeg(
            [
                "-i",
                str(path),
                "-an",
                "-vf",
                f"scale=160:-2,select='gt(scene,{SCENE_THRESHOLD:.2f})',showinfo",
                "-f",
                "null",
                "-",
            ],
            timeout=timeout,
        )
    except video_render.VideoRenderError as exc:
        return [], f"镜头切换检测失败：{exc}"
    if result.returncode != 0:
        return [], "镜头切换检测失败：ffmpeg 返回异常"
    stderr = (result.stderr or b"").decode("utf-8", errors="replace")
    raw = [float(match) for match in re.findall(r"pts_time:\s*([0-9]+(?:\.[0-9]+)?)", stderr)]
    cuts: list[float] = []
    for value in sorted(raw):
        if value < MIN_SHOT_DURATION or value > duration - MIN_SHOT_DURATION:
            continue
        if cuts and value - cuts[-1] < MIN_GAP_SEC:
            continue
        if value < MIN_GAP_SEC and not cuts:
            continue
        cuts.append(round(value, 2))
    if len(cuts) > 60:
        cuts = cuts[:60]
    return cuts, ""


def _segments_from_cuts(cuts: list[float], duration: float) -> list[tuple[float, float]]:
    points = [0.0, *cuts, round(duration, 3)]
    segments = [(points[i], points[i + 1]) for i in range(len(points) - 1) if points[i + 1] - points[i] > 0.05]
    while len(segments) > MAX_ANALYZE_SCENES:
        merge_at = min(
            range(len(segments) - 1),
            key=lambda idx: segments[idx][1] - segments[idx][0] + segments[idx + 1][1] - segments[idx + 1][0],
        )
        merged = (segments[merge_at][0], segments[merge_at + 1][1])
        segments[merge_at : merge_at + 2] = [merged]
    return segments


def _split_long_segments(segments: list[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    """把超过单镜上限 30s 的段均匀拆开，并守住分镜总时长/镜数上限。"""
    result: list[tuple[float, float]] = []
    for start, end in segments:
        span = end - start
        if span > video_render.MAX_SCENE_DURATION:
            pieces = min(
                int(math.ceil(span / (video_render.MAX_SCENE_DURATION - 0.5))),
                video_render.MAX_SCENES,
            )
            step = span / pieces
            for i in range(pieces):
                result.append((round(start + i * step, 3), round(start + (i + 1) * step, 3)))
        else:
            result.append((round(start, 3), round(end, 3)))
    if len(result) > video_render.MAX_SCENES:
        step = duration / video_render.MAX_SCENES
        result = [(round(i * step, 3), round((i + 1) * step, 3)) for i in range(video_render.MAX_SCENES)]
    # 单镜时长收敛到 [MIN_SCENE_DURATION, MAX_SCENE_DURATION]
    fixed: list[tuple[float, float]] = []
    for start, end in result:
        span = max(video_render.MIN_SCENE_DURATION, min(video_render.MAX_SCENE_DURATION, end - start))
        fixed.append((start, round(start + span, 3)))
    return fixed


def _fit_frame_size(width: int, height: int) -> tuple[int, int]:
    """把素材分辨率收敛到分镜允许的范围（偶数、180~2160）。"""
    if not width or not height:
        return video_render.DEFAULT_WIDTH, video_render.DEFAULT_HEIGHT
    scale = 1.0
    longest = max(width, height)
    shortest = min(width, height)
    if longest > video_render.MAX_SIDE:
        scale = video_render.MAX_SIDE / longest
    elif shortest < video_render.MIN_SIDE:
        scale = video_render.MIN_SIDE / shortest
    new_w = max(video_render.MIN_SIDE, min(video_render.MAX_SIDE, int(round(width * scale))))
    new_h = max(video_render.MIN_SIDE, min(video_render.MAX_SIDE, int(round(height * scale))))
    new_w -= new_w % 2
    new_h -= new_h % 2
    return max(2, new_w), max(2, new_h)


def _fit_fps(fps: float) -> int:
    value = int(round(fps or 0))
    if value <= 0:
        return video_render.DEFAULT_FPS
    return max(video_render.MIN_FPS, min(video_render.MAX_FPS, value))


def _grade_for(score: int) -> str:
    if score >= 90:
        return "优秀"
    if score >= 75:
        return "良好"
    if score >= 60:
        return "一般"
    return "待优化"


def _clamp_score(value: float) -> int:
    return int(max(0, min(100, round(value))))


def _weighted_score(dimensions: list[dict[str, Any]]) -> int:
    total_weight = sum(float(item.get("weight") or 0) for item in dimensions)
    if total_weight <= 0:
        return 0
    weighted = sum(float(item["score"]) * float(item.get("weight") or 0) for item in dimensions)
    return _clamp_score(weighted / total_weight)


# ---------------------------------------------------------------- 评分逻辑
def _score_video(
    probe: dict[str, Any],
    validation: dict[str, Any],
    audio: dict[str, Any],
    keyframes: list[dict[str, Any]],
    shots: dict[str, Any],
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    suggestions: list[str] = []

    width = int(probe.get("width") or 0)
    height = int(probe.get("height") or 0)
    fps = float(probe.get("fps") or 0)
    duration = float(probe.get("duration") or 0)
    vcodec = str(probe.get("video_codec") or "")
    pix_fmt = str(probe.get("pix_fmt") or "")
    acodec = str(probe.get("audio_codec") or "")
    has_audio = bool(probe.get("has_audio"))

    # 1. 规格合规
    spec_score = 100.0
    spec_notes: list[str] = []
    if not (vcodec == "h264" and pix_fmt == "yuv420p"):
        spec_score -= 25
        spec_notes.append(f"编码 {vcodec or '未知'}/{pix_fmt or '未知'}")
        issues.append({"level": "warn", "text": f"视频编码为 {vcodec or '未知'} / {pix_fmt or '未知'}，建议转为 H.264 + yuv420p 以保证各端播放兼容"})
        suggestions.append("使用视频渲染重新出片，或转码为 H.264 / yuv420p / AAC 再投放")
    shortest = min(width, height)
    if shortest and shortest < 480:
        spec_score -= 25
        spec_notes.append(f"分辨率偏低 {width}×{height}")
        issues.append({"level": "error", "text": f"分辨率仅 {width}×{height}，投流素材清晰度不足"})
        suggestions.append("建议使用 1080×1920（竖屏）或至少 720p 以上素材")
    elif shortest and shortest < 720:
        spec_score -= 10
        spec_notes.append(f"{width}×{height}")
        suggestions.append("投流素材建议提升到 1080×1920 竖屏规格")
    if width % 2 != 0 or height % 2 != 0:
        spec_score -= 10
        issues.append({"level": "warn", "text": f"分辨率 {width}×{height} 存在奇数边长，部分编码器/平台会二次压缩"})
    if fps:
        if fps < 15 or fps > 60:
            spec_score -= 15
            issues.append({"level": "warn", "text": f"帧率 {fps:g}fps 不在常见投放范围（15~60fps）"})
        elif fps < 24:
            spec_score -= 8
    if not has_audio:
        spec_score -= 15
        issues.append({"level": "warn", "text": "素材没有音轨，投流视频通常需要 BGM 或口播"})
        suggestions.append("在分镜中配置 BGM/口播音频后重新渲染")
    elif acodec != "aac":
        spec_score -= 8
        issues.append({"level": "info", "text": f"音轨编码为 {acodec or '未知'}，建议使用 AAC"})
    aspect = "竖屏" if height > width else ("横屏" if width > height else "方图")
    spec_notes.append(f"{width}×{height} · {fps:g}fps · {aspect}")
    spec_detail = " · ".join([spec_notes[-1], f"{vcodec or '未知'}/{pix_fmt or '未知'}", f"{acodec or '无音轨'}"])
    if validation.get("errors"):
        spec_score = min(spec_score, 70)

    # 2. 画面质量
    visual_score = 100.0
    if keyframes:
        brightness_values = [item["brightness"] for item in keyframes]
        contrast_values = [item["contrast"] for item in keyframes]
        avg_brightness = sum(brightness_values) / len(brightness_values)
        avg_contrast = sum(contrast_values) / len(contrast_values)
        black_frames = sum(1 for item in keyframes if item["brightness"] < 8 and item["contrast"] < 3)
        flat_frames = sum(1 for item in keyframes if item["contrast"] < 2)
        if avg_brightness < 20:
            visual_score -= 40
            issues.append({"level": "error", "text": f"画面整体过暗（平均亮度 {avg_brightness:.1f}）"})
            suggestions.append("更换更明亮的背景素材或提高画面亮度")
        elif avg_brightness < 40:
            visual_score -= 15
            issues.append({"level": "warn", "text": f"画面偏暗（平均亮度 {avg_brightness:.1f}）"})
        elif avg_brightness > 230:
            visual_score -= 15
            issues.append({"level": "warn", "text": f"画面过亮（平均亮度 {avg_brightness:.1f}），文字可读性可能受影响"})
        if avg_contrast < 10:
            visual_score -= 35
            issues.append({"level": "warn", "text": f"画面层次感弱（平均对比度 {avg_contrast:.1f}）"})
        elif avg_contrast < 20:
            visual_score -= 12
        if black_frames:
            visual_score -= min(30, black_frames * 12)
            issues.append({"level": "warn", "text": f"{black_frames} 个抽检帧接近黑屏"})
            suggestions.append("检查是否存在黑场/空白镜头，替换对应背景或缩短空镜")
        if flat_frames and flat_frames > len(keyframes) / 2:
            visual_score -= 15
            issues.append({"level": "info", "text": "多帧为纯色画面，素材信息密度较低"})
        visual_detail = f"平均亮度 {avg_brightness:.0f} · 对比度 {avg_contrast:.0f} · 抽检 {len(keyframes)} 帧"
    else:
        visual_score = 40
        visual_detail = "无法抽取有效帧"
        issues.append({"level": "error", "text": "无法从视频中抽取画面帧，文件可能损坏"})

    # 3. 音频
    audio_score = 100.0
    if not has_audio:
        audio_score = 45
        audio_detail = "无音轨"
    else:
        mean_db = audio.get("mean_db")
        peak_db = audio.get("peak_db")
        if audio.get("silent"):
            audio_score = 20
            audio_detail = f"检测到静音（峰值 {peak_db if peak_db is not None else '—'} dB）"
            issues.append({"level": "error", "text": "音轨为静音，投流成片建议配置 BGM 或口播"})
            suggestions.append("为视频补充 BGM/口播音频，或检查分镜 bgm 配置")
        else:
            if mean_db is not None and mean_db < -35:
                audio_score -= 25
                issues.append({"level": "warn", "text": f"音量偏低（平均 {mean_db:.1f} dB）"})
                suggestions.append("适当提高音频音量到约 -20 ~ -12 dB")
            elif mean_db is not None and mean_db > -8:
                audio_score -= 15
                issues.append({"level": "info", "text": f"音量偏高（平均 {mean_db:.1f} dB），注意平台响度限制"})
            if peak_db is not None and peak_db > -0.2:
                audio_score -= 15
                issues.append({"level": "warn", "text": f"音频峰值 {peak_db:.1f} dB，存在削波风险"})
            if acodec != "aac":
                audio_score -= 8
            audio_detail = (
                f"{acodec or '未知'} · 平均 {mean_db if mean_db is not None else '—'} dB"
                f" · 峰值 {peak_db if peak_db is not None else '—'} dB"
            )

    # 4. 剪辑节奏
    rhythm_score = 100.0
    shot_count = int(shots.get("count") or 0)
    avg_shot = float(shots.get("avg_duration") or 0)
    if shot_count <= 1:
        rhythm_score = 72.0
        issues.append({"level": "info", "text": "仅检测到 1 个镜头，画面变化较少"})
        suggestions.append("可在视频渲染中拆分 2~4 个分镜，用标题/字幕推进节奏")
    elif shot_count > 14:
        rhythm_score -= 15
        issues.append({"level": "warn", "text": f"镜头数较多（{shot_count} 个），切换偏碎"})
    elif 2 <= shot_count <= 4:
        rhythm_score = 92.0
    if avg_shot:
        if avg_shot < 1.0:
            rhythm_score -= 20
            issues.append({"level": "warn", "text": f"平均镜头时长 {avg_shot:.2f}s 偏短，信息来不及阅读"})
            suggestions.append("将平均单镜时长控制在 1.5~4 秒")
        elif avg_shot < 1.5:
            rhythm_score -= 8
        elif avg_shot > 6.0:
            rhythm_score -= 20
            issues.append({"level": "warn", "text": f"平均镜头时长 {avg_shot:.2f}s 偏长，容易流失观众"})
            suggestions.append("将长镜头拆分为多个分镜，保持 1.5~4 秒的节奏")
        elif avg_shot > 4.0:
            rhythm_score -= 6
        if avg_shot > video_render.MAX_SCENE_DURATION:
            rhythm_score = min(rhythm_score, 55)
    rhythm_detail = f"{shot_count} 个镜头 · 平均 {avg_shot:.2f}s/镜" if shot_count else "未检测到镜头切换"

    # 5. 时长适配（投流短视频黄金区间 6~30s）
    if 6 <= duration <= 30:
        duration_score = 100
        duration_note = "处于 6~30s 投流短视频推荐区间"
    elif 3 <= duration < 6:
        duration_score = 82
        duration_note = "时长偏短（3~6s），适合强曝光但信息有限"
        suggestions.append("可补充卖点到 6~15 秒，提高转化信息量")
    elif 30 < duration <= 60:
        duration_score = 80
        duration_note = "时长 30~60s，偏长，建议压缩到 30s 内"
        suggestions.append("压缩到 15~30 秒并前置核心卖点")
    elif duration < 3:
        duration_score = 55
        duration_note = "时长不足 3s，难以完整表达素材信息"
        issues.append({"level": "warn", "text": f"视频时长仅 {duration:.2f}s，过短"})
        suggestions.append("补充镜头使时长达到 6~30 秒")
    else:
        duration_score = 58
        duration_note = "时长超过 60s，投流素材完播率风险高"
        issues.append({"level": "warn", "text": f"视频时长 {duration:.0f}s，超过 60s"})
        suggestions.append("拆分为多条 15~30 秒的投流素材分别测试")
    duration_detail = f"{duration:.2f}s · {duration_note}"

    dimensions = [
        {"key": "spec", "label": "规格合规", "weight": 0.30, "score": _clamp_score(spec_score), "detail": spec_detail},
        {"key": "visual", "label": "画面质量", "weight": 0.25, "score": _clamp_score(visual_score), "detail": visual_detail},
        {"key": "audio", "label": "音频表现", "weight": 0.20, "score": _clamp_score(audio_score), "detail": audio_detail},
        {"key": "rhythm", "label": "剪辑节奏", "weight": 0.15, "score": _clamp_score(rhythm_score), "detail": rhythm_detail},
        {"key": "duration", "label": "时长适配", "weight": 0.10, "score": _clamp_score(duration_score), "detail": duration_detail},
    ]
    return _weighted_score(dimensions), dimensions, issues, list(dict.fromkeys(suggestions))


def _score_image(
    width: int, height: int, size_bytes: int, stats: dict[str, Any]
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    issues: list[dict[str, Any]] = []
    suggestions: list[str] = []
    spec_score = 100.0
    shortest = min(width, height)
    if shortest < 300:
        spec_score -= 40
        issues.append({"level": "error", "text": f"图片分辨率仅 {width}×{height}，清晰度不足"})
        suggestions.append("建议至少 720×1280 以上，投流主图推荐 1080×1920 竖版")
    elif shortest < 600:
        spec_score -= 15
        issues.append({"level": "warn", "text": f"图片分辨率 {width}×{height} 偏低"})
        suggestions.append("建议至少 720×1280 以上，投流主图推荐 1080×1920 竖版")
    if size_bytes < 20 * 1024:
        spec_score -= 20
        issues.append({"level": "warn", "text": f"图片体积仅 {size_bytes / 1024:.1f}KB，可能经过多次压缩"})
    aspect_text = "竖版" if height > width else ("横版" if width > height else "方图")
    spec_detail = f"{width}×{height}（{aspect_text}） · {size_bytes / 1024:.1f}KB"

    visual_score = 100.0
    brightness = float(stats.get("brightness") or 0)
    contrast = float(stats.get("contrast") or 0)
    sharpness = float(stats.get("sharpness") or 0)
    saturation = float(stats.get("saturation") or 0)
    if brightness < 20:
        visual_score -= 40
        issues.append({"level": "error", "text": f"画面过暗（亮度 {brightness:.0f}）"})
        suggestions.append("更换明亮素材或提高曝光，避免黑底看不清主体")
    elif brightness < 40:
        visual_score -= 15
        issues.append({"level": "warn", "text": f"画面偏暗（亮度 {brightness:.0f}）"})
    elif brightness > 235:
        visual_score -= 15
        issues.append({"level": "warn", "text": f"画面过亮（亮度 {brightness:.0f}），可能过曝"})
    if contrast < 10:
        visual_score -= 35
        issues.append({"level": "warn", "text": f"画面层次感弱（对比度 {contrast:.0f}）"})
        suggestions.append("调整背景与主体对比，避免大面积纯色")
    elif contrast < 20:
        visual_score -= 12
    if sharpness < 3:
        visual_score -= 25
        issues.append({"level": "warn", "text": f"画面边缘细节少（清晰度 {sharpness:.1f}），可能模糊或为纯色图"})
        suggestions.append("替换高清主体图，避免拉伸放大")
    elif sharpness < 6:
        visual_score -= 10
    if saturation < 15:
        visual_score -= 8
        issues.append({"level": "info", "text": "画面偏灰（饱和度较低），吸引点击能力可能较弱"})
    visual_detail = f"亮度 {brightness:.0f} · 对比度 {contrast:.0f} · 清晰度 {sharpness:.1f} · 饱和 {saturation:.0f}"

    dimensions = [
        {"key": "spec", "label": "规格适配", "weight": 0.40, "score": _clamp_score(spec_score), "detail": spec_detail},
        {"key": "visual", "label": "画面质量", "weight": 0.60, "score": _clamp_score(visual_score), "detail": visual_detail},
    ]
    return _weighted_score(dimensions), dimensions, issues, list(dict.fromkeys(suggestions))


# ---------------------------------------------------------------- 上传准入判定与合规扫描
_AI_CATEGORY_LABELS = {
    "ad_law": "广告法极限词",
    "prohibited": "违禁/敏感内容",
    "contact": "站外引流/联系方式",
    "misleading": "虚假或误导宣传",
    "privacy": "肖像/隐私风险",
    "visual": "画面观感风险",
    "other": "其他合规风险",
}


def _storyboard_has_copy(storyboard: Any) -> bool:
    if not isinstance(storyboard, dict):
        return False
    scenes = storyboard.get("scenes")
    if isinstance(scenes, list):
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            if any(str(scene.get(field) or "").strip() for field in ("title", "subtitle", "voiceover")):
                return True
    brand = storyboard.get("brand")
    if isinstance(brand, dict):
        if str(brand.get("watermark_text") or "").strip() or str(brand.get("disclaimer") or "").strip():
            return True
        outro = brand.get("outro")
        if isinstance(outro, dict) and any(
            str(outro.get(field) or "").strip() for field in ("title", "subtitle", "voiceover")
        ):
            return True
    return False


def _compliance_context(storyboard: Any) -> dict[str, Any]:
    if not isinstance(storyboard, dict):
        return {"checked": False, "source": "none", "source_label": "", "hits": []}
    try:
        hits = video_studio.scan_compliance(storyboard)
    except Exception:  # noqa: BLE001 - 合规扫描异常不阻断分析
        logger.warning("分镜广告法合规扫描失败", exc_info=True)
        hits = []
    checked = bool(hits) or _storyboard_has_copy(storyboard)
    return {
        "checked": checked,
        "source": "storyboard" if checked else "none",
        "source_label": "分镜文案" if checked else "",
        "hits": hits if isinstance(hits, list) else [],
    }


def _upload_item(
    code: str,
    category: str,
    title: str,
    detail: str,
    advice: str,
    fix_type: str = "manual",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "code": code,
        "category": category,
        "category_label": "技术规格" if category == "technical" else "内容合规",
        "title": title,
        "detail": detail,
        "advice": advice,
        "fix_type": fix_type,
        **extra,
    }


def _ratio_text(width: int, height: int) -> str:
    if not width or not height:
        return "未知"
    ratio = width / height
    for label, value in (("9:16", 9 / 16), ("16:9", 16 / 9), ("1:1", 1.0), ("4:5", 4 / 5), ("3:4", 3 / 4)):
        if abs(ratio - value) <= 0.03:
            return label
    return f"{width}:{height}"


def build_upload_check(
    probe: dict[str, Any],
    validation: dict[str, Any],
    audio: dict[str, Any],
    *,
    size_bytes: int = 0,
    ext: str = "",
    storyboard: dict[str, Any] | None = None,
    ai_compliance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按平台预设生成上传准入判定：技术规格 + 脚本合规 + AI 视觉合规审查结果。"""
    width = int(probe.get("width") or 0)
    height = int(probe.get("height") or 0)
    fps = float(probe.get("fps") or 0)
    duration = float(probe.get("duration") or 0)
    vcodec = str(probe.get("video_codec") or "")
    pix_fmt = str(probe.get("pix_fmt") or "")
    acodec = str(probe.get("audio_codec") or "")
    has_audio = bool(probe.get("has_audio"))
    size_mb = max(0.0, float(size_bytes or 0) / 1024 / 1024)
    ext = str(ext or "").lower()
    validation_errors = [str(item) for item in (validation.get("errors") or []) if str(item).strip()]
    validation_warnings = [str(item) for item in (validation.get("warnings") or []) if str(item).strip()]
    script_scan = _compliance_context(storyboard)
    script_hits = script_scan.get("hits") or []
    ai = ai_compliance if isinstance(ai_compliance, dict) else None
    ai_reviewed = bool(ai and ai.get("reviewed_at"))
    ai_issues = [item for item in (ai.get("issues") or []) if isinstance(item, dict)] if ai else []
    script_words = {str(hit.get("word") or "") for hit in script_hits if hit.get("word")}

    content_scan_base: dict[str, Any] = {
        "checked": bool(script_scan.get("checked")),
        "source": script_scan.get("source") or "none",
        "source_label": script_scan.get("source_label") or "",
        "hits": script_hits,
        "total": len(script_hits),
        "message": (
            f"已扫描{script_scan.get('source_label') or '脚本文案'}，命中 {len(script_hits)} 处广告法高风险用语"
            if script_hits
            else (
                f"已扫描{script_scan.get('source_label') or '脚本文案'}，未发现广告法高风险用语"
                if script_scan.get("checked")
                else "当前视频没有可扫描的分镜文案；画面内嵌文字、二维码、联系方式等需运行「AI 视觉合规检测」"
            )
        ),
        "ai_review": {
            "reviewed": ai_reviewed,
            "reviewed_at": str((ai or {}).get("reviewed_at") or ""),
            "risk_level": str((ai or {}).get("risk_level") or ""),
            "risk_label": str((ai or {}).get("risk_label") or ""),
            "compliance_score": (ai or {}).get("compliance_score"),
            "issue_count": len(ai_issues),
            "summary": str((ai or {}).get("summary") or ""),
            "pending_rerender": bool((ai or {}).get("pending_rerender")),
        },
    }

    platforms: list[dict[str, Any]] = []
    for platform_id in UPLOAD_PLATFORM_IDS:
        preset = video_studio.PLATFORM_PRESETS.get(platform_id) or video_studio.get_platform(platform_id)
        label = str(preset.get("label") or platform_id)
        req_aspect = str(preset.get("aspect") or "9:16")
        exp_w = int(preset.get("width") or 1080)
        exp_h = int(preset.get("height") or 1920)
        min_duration = float(preset.get("min_duration") or 0)
        max_duration = float(preset.get("max_duration") or 0)
        max_size_mb = float(preset.get("max_size_mb") or 0)
        fps_min = int(preset.get("fps_min") or 0)
        try:
            exp_ratio = float(req_aspect.split(":")[0]) / float(req_aspect.split(":")[1])
        except (ValueError, ZeroDivisionError):
            exp_ratio = 9 / 16

        blockers: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        if validation_errors:
            blockers.append(
                _upload_item(
                    "invalid_file",
                    "technical",
                    "视频校验未通过",
                    "；".join(validation_errors[:3]),
                    "请重新导出或上传可正常解码的视频；也可用分镜重新渲染后再上传",
                    "manual",
                )
            )
        if validation_warnings:
            warnings.append(
                _upload_item(
                    "validation_warning",
                    "technical",
                    "视频校验提示",
                    "；".join(validation_warnings[:3]),
                    "重新导出或重新渲染时注意规避以上提示",
                    "ai_fix_rerender",
                )
            )

        if width and height:
            if abs(width / height - exp_ratio) > 0.03:
                blockers.append(
                    _upload_item(
                        "aspect",
                        "technical",
                        f"画幅不符合{label}要求",
                        f"当前 {width}×{height}（{_ratio_text(width, height)}），平台要求 {req_aspect}（{exp_w}×{exp_h}）",
                        "点击「AI 自动修复」按平台画幅重设分镜并重新渲染；非竖屏素材重新出片会居中裁切画面边缘",
                        "ai_fix_rerender",
                    )
                )
            shortest = min(width, height)
            if shortest < 480:
                blockers.append(
                    _upload_item(
                        "resolution",
                        "technical",
                        "分辨率过低",
                        f"当前 {width}×{height}，最短边 {shortest}px 低于 480px",
                        "点击「AI 自动修复」按平台推荐尺寸重建分镜并重新渲染，或上传高清原片",
                        "ai_fix_rerender",
                    )
                )
            elif width < exp_w or height < exp_h:
                warnings.append(
                    _upload_item(
                        "resolution_low",
                        "technical",
                        "分辨率低于平台推荐",
                        f"当前 {width}×{height}，平台推荐 {exp_w}×{exp_h}",
                        "重新渲染导出 1080×1920 竖屏成片，画面更清晰",
                        "ai_fix_rerender",
                    )
                )

        if duration and min_duration and duration < min_duration:
            blockers.append(
                _upload_item(
                    "duration_short",
                    "technical",
                    "视频时长不足平台下限",
                    f"当前 {duration:.2f}s，{label}要求至少 {min_duration:g}s",
                    "点击「AI 自动修复」按镜头比例拉长总时长并重新渲染，或补充镜头",
                    "ai_fix_rerender",
                )
            )
        elif duration and max_duration and duration > max_duration:
            blockers.append(
                _upload_item(
                    "duration_long",
                    "technical",
                    "视频时长超过平台上限",
                    f"当前 {duration:.2f}s，{label}要求不超过 {max_duration:g}s",
                    "点击「AI 自动修复」按镜头比例压缩总时长并重新渲染，或拆分为多条素材",
                    "ai_fix_rerender",
                )
            )
        elif duration:
            if duration < 6:
                warnings.append(
                    _upload_item(
                        "duration_tip_short",
                        "technical",
                        "时长偏短",
                        f"当前 {duration:.2f}s，投流短视频推荐 6~30s",
                        "点击「AI 自动修复」按比例拉长到 6s 以上，补充卖点信息",
                        "ai_fix_rerender",
                    )
                )
            elif duration > 30:
                warnings.append(
                    _upload_item(
                        "duration_tip_long",
                        "technical",
                        "时长偏长",
                        f"当前 {duration:.2f}s，投流短视频推荐 6~30s",
                        "点击「AI 自动修复」按比例压缩到 30s 内，前置核心卖点",
                        "ai_fix_rerender",
                    )
                )

        if max_size_mb and size_mb > max_size_mb:
            blockers.append(
                _upload_item(
                    "file_size",
                    "technical",
                    "文件体积超过平台上限",
                    f"当前 {size_mb:.1f}MB，{label}上限 {max_size_mb:g}MB",
                    "点击「AI 自动修复」后重新渲染导出更小的 MP4，或压缩原文件",
                    "ai_fix_rerender",
                )
            )
        elif max_size_mb and size_mb > max_size_mb * 0.8:
            warnings.append(
                _upload_item(
                    "file_size_near",
                    "technical",
                    "文件体积接近上限",
                    f"当前 {size_mb:.1f}MB，平台上限 {max_size_mb:g}MB",
                    "重新渲染导出时适当降低码率，避免加载缓慢",
                    "ai_fix_rerender",
                )
            )

        if fps and fps_min and fps < fps_min:
            warnings.append(
                _upload_item(
                    "fps_low",
                    "technical",
                    "帧率低于平台建议",
                    f"当前 {fps:g}fps，平台建议不低于 {fps_min}fps",
                    "点击「AI 自动修复」调整分镜帧率并重新渲染",
                    "ai_fix_rerender",
                )
            )
        if ext and ext not in {".mp4", ".mov"}:
            warnings.append(
                _upload_item(
                    "ext",
                    "technical",
                    "容器格式建议转为 MP4",
                    f"当前格式 {ext}，部分投放后台上传兼容性较差",
                    "重新渲染导出 MP4 后再上传",
                    "ai_fix_rerender",
                )
            )
        if (vcodec and vcodec != "h264") or (pix_fmt and pix_fmt != "yuv420p"):
            warnings.append(
                _upload_item(
                    "codec",
                    "technical",
                    "编码建议转为 H.264 / yuv420p",
                    f"当前 {vcodec or '未知'} / {pix_fmt or '未知'}",
                    "重新渲染或转码为 H.264 + yuv420p + AAC 后再上传",
                    "ai_fix_rerender",
                )
            )
        if has_audio and acodec and acodec != "aac":
            warnings.append(
                _upload_item(
                    "audio_codec",
                    "technical",
                    "音轨编码建议转为 AAC",
                    f"当前音轨编码 {acodec}",
                    "重新渲染导出 AAC 音轨后再上传",
                    "ai_fix_rerender",
                )
            )
        if not has_audio:
            warnings.append(
                _upload_item(
                    "no_audio",
                    "technical",
                    "缺少音轨",
                    f"{label}投流素材通常需要 BGM 或口播",
                    "在分镜中配置 BGM 或口播后重新渲染；原素材无音轨无法靠改写文案修复",
                    "manual",
                )
            )
        elif audio.get("silent"):
            warnings.append(
                _upload_item(
                    "silent_audio",
                    "technical",
                    "音轨为静音",
                    "检测到音轨但峰值低于 -60dB",
                    "更换 BGM/口播后重新渲染，原素材静音无法靠改写文案修复",
                    "manual",
                )
            )

        for hit in script_hits:
            scene = hit.get("scene")
            field_label = str(hit.get("field_label") or "")
            word = str(hit.get("word") or "")
            category = str(hit.get("category") or "广告法风险")
            place = f"第 {scene} 镜{field_label}" if scene else (field_label or "分镜文案")
            blockers.append(
                _upload_item(
                    "compliance_term",
                    "compliance",
                    f"广告法风险：{category}「{word}」",
                    f"{place}命中高风险用语「{word}」（{category}）",
                    str(hit.get("advice") or "删除或替换为客观可证实的表达"),
                    "ai_fix",
                    scene=scene,
                    field=hit.get("field"),
                    field_label=field_label,
                    word=word,
                    category_label=category,
                )
            )

        if ai_reviewed:
            for index, issue in enumerate(ai_issues):
                severity = str(issue.get("severity") or "warn").lower()
                if severity == "info":
                    continue
                word = str(issue.get("word") or "")
                if word and word in script_words:
                    continue  # 已由脚本合规扫描覆盖，避免重复阻断
                fixes = str(issue.get("fix_type") or ("ai_fix" if issue.get("fixable") else "manual"))
                category_key = str(issue.get("category") or "other")
                item = _upload_item(
                    f"ai_{category_key}_{index + 1}",
                    "compliance",
                    str(issue.get("title") or "AI 检测到合规风险"),
                    str(issue.get("evidence") or issue.get("advice") or "画面存在合规风险"),
                    str(issue.get("advice") or "按建议修改后重新检测"),
                    "ai_fix" if fixes == "ai_fix" else "manual",
                    ai_issue_id=str(issue.get("id") or f"ai_{index + 1}"),
                    category_label=str(
                        issue.get("category_label")
                        or _AI_CATEGORY_LABELS.get(category_key, "AI 视觉合规")
                    ),
                    word=word,
                    severity=severity,
                    fixed_in_draft=bool(issue.get("fixed_in_draft")),
                )
                if severity == "error":
                    blockers.append(item)
                elif severity == "warn":
                    warnings.append(item)
        else:
            warnings.append(
                _upload_item(
                    "ai_review_pending",
                    "compliance",
                    "尚未进行画面合规检测",
                    "当前仅完成脚本/规则扫描；上传视频画面内嵌文字、二维码、联系方式、夸大宣传等需视觉模型审查",
                    "点击「AI 视觉合规检测」抽检关键帧（会消耗模型额度）",
                    "ai_review",
                )
            )

        status = "blocked" if blockers else ("warn" if warnings else "pass")
        status_label = {
            "blocked": "暂不能上传",
            "warn": "可上传，建议优化",
            "pass": "可直接上传",
        }[status]
        if blockers:
            titles = "、".join(str(item["title"]) for item in blockers[:2])
            summary = f"存在 {len(blockers)} 个阻断项：{titles}"
            if warnings:
                summary += f"；另有 {len(warnings)} 项建议优化"
        elif warnings:
            titles = "、".join(str(item["title"]) for item in warnings[:2])
            summary = f"无阻断项，{len(warnings)} 项建议优化：{titles}"
        else:
            summary = f"规格与合规检查均通过，可直接上传{label}"

        platforms.append(
            {
                "id": platform_id,
                "label": label,
                "aspect": req_aspect,
                "width": exp_w,
                "height": exp_h,
                "min_duration": min_duration,
                "max_duration": max_duration,
                "max_size_mb": max_size_mb,
                "fps_min": fps_min,
                "require_audio": bool(preset.get("require_audio")),
                "notes": str(preset.get("notes") or ""),
                "status": status,
                "status_label": status_label,
                "can_upload": status != "blocked",
                "summary": summary,
                "blockers": blockers,
                "warnings": warnings,
                "content_scan": content_scan_base,
            }
        )

    default = platforms[0]
    return {
        "platform": default["id"],
        "status": default["status"],
        "status_label": default["status_label"],
        "can_upload": default["can_upload"],
        "summary": default["summary"],
        "content_scan": content_scan_base,
        "platforms": platforms,
        "evaluated_at": _now_iso(),
        "note": "平台规格参考视频渲染平台预设；合规扫描覆盖广告法高风险词与 AI 画面合规审查，最终以平台审核结果为准。",
    }


def refresh_upload_check(desc: dict[str, Any], analysis: dict[str, Any]) -> dict[str, Any] | None:
    """根据实际视频（源分镜/探针/校验）与 AI 审查结果重算上传准入判定并写回 analysis。

    注意：修改分镜草稿并不会改变磁盘上的原视频，因此渲染成片优先扫描渲染当时的
    `source_storyboard`，仅在没有源分镜时回落到草稿。
    """
    if analysis.get("kind") != "video":
        return None
    if desc.get("source") == "render" and isinstance(desc.get("source_storyboard"), dict):
        storyboard = desc.get("source_storyboard")
    else:
        storyboard = analysis.get("storyboard_draft")
    check = build_upload_check(
        analysis.get("probe") or {},
        analysis.get("validation") or {},
        analysis.get("audio") or {},
        size_bytes=int(desc.get("size_bytes") or 0),
        ext=str(desc.get("ext") or ""),
        storyboard=storyboard if isinstance(storyboard, dict) else None,
        ai_compliance=analysis.get("ai_compliance") if isinstance(analysis.get("ai_compliance"), dict) else None,
    )
    analysis["upload_check"] = check
    return check


# ---------------------------------------------------------------- 分析主体
def _analysis_signature(desc: dict[str, Any]) -> dict[str, Any]:
    sig: dict[str, Any] = {
        "analysis_version": ANALYSIS_VERSION,
        "file_mtime": round(float(desc.get("file_mtime") or 0), 3),
        "file_size": int(desc.get("size_bytes") or 0),
    }
    if desc.get("source") == "render":
        validation = desc.get("validation") or {}
        sig["render_ok"] = bool(desc.get("render_ok"))
        sig["render_checks"] = len(validation.get("checks") or [])
        sig["render_valid"] = bool(validation.get("ok"))
    return sig


def _cache_path(material_id: str) -> Path:
    return ANALYSIS_DIR / f"{material_id}.json"


def _load_cached_analysis(desc: dict[str, Any]) -> dict[str, Any] | None:
    path = _cache_path(desc["id"])
    if not path.is_file():
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cached, dict) or cached.get("signature") != _analysis_signature(desc):
        return None
    analysis = cached.get("analysis")
    return analysis if isinstance(analysis, dict) else None


def _store_cached_analysis(material_id: str, desc: dict[str, Any], analysis: dict[str, Any]) -> None:
    try:
        ensure_dirs()
        _cache_path(material_id).write_text(
            json.dumps(
                {"signature": _analysis_signature(desc), "analysis": analysis},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        logger.warning("写入素材分析缓存失败：%s", material_id, exc_info=True)


def _video_storyboard_draft(
    desc: dict[str, Any],
    probe: dict[str, Any],
    cuts: list[float],
) -> tuple[dict[str, Any] | None, list[str], list[dict[str, Any]]]:
    """还原分镜：渲染成片优先复用渲染源分镜；否则按镜头切点抽取画面生成可渲染草稿。"""
    material_id = desc["id"]
    width, height = _fit_frame_size(int(probe.get("width") or 0), int(probe.get("height") or 0))
    fps = _fit_fps(float(probe.get("fps") or 0))
    duration = float(probe.get("duration") or 0)

    source = desc.get("source_storyboard")
    if isinstance(source, dict):
        draft = {
            "version": video_render.SCHEMA_VERSION,
            "name": source.get("name") or Path(desc["name"]).stem,
            "width": source.get("width") or width,
            "height": source.get("height") or height,
            "fps": source.get("fps") or fps,
            "scenes": source.get("scenes") or [],
        }
        if source.get("bgm"):
            draft["bgm"] = source["bgm"]
        checked = video_render.validate_storyboard(draft)
        if checked["ok"]:
            return draft, [], []
        # 源分镜素材失效等情况：回落到按画面还原

    segments = _split_long_segments(_segments_from_cuts(cuts, duration), duration)
    asset_dir = video_render.ASSET_DIR / "materials"
    frames_dir = FRAME_DIR / material_id
    scenes_raw: list[dict[str, Any]] = []
    scene_items: list[dict[str, Any]] = []
    for index, (start, end) in enumerate(segments):
        mid = (start + end) / 2
        image = _grab_frame_image(desc["path"], mid, timeout=30)
        frame_url = ""
        if image is not None:
            asset_name = f"{material_id}_s{index + 1}.jpg"
            asset_path = asset_dir / asset_name
            if _save_jpeg_copy(image, asset_path, max_edge=1920, quality=86):
                scenes_raw.append(
                    {
                        "id": f"s{index + 1}",
                        "duration": round(max(video_render.MIN_SCENE_DURATION, end - start), 2),
                        "image": f"materials/{asset_name}",
                        "title": "",
                        "subtitle": "",
                        "transition": "none",
                    }
                )
                preview_path = frames_dir / f"s{index}.jpg"
                if _save_jpeg_copy(image, preview_path, max_edge=640, quality=82):
                    frame_url = f"/materials/{material_id}/frames/s{index}"
        scene_items.append(
            {
                "index": index + 1,
                "start": round(start, 2),
                "end": round(end, 2),
                "duration": round(end - start, 2),
                "frame_url": frame_url,
            }
        )
    draft = {
        "version": video_render.SCHEMA_VERSION,
        "name": f"素材还原_{Path(desc['name']).stem}"[: video_render.MAX_NAME_CHARS],
        "width": width,
        "height": height,
        "fps": fps,
        "scenes": scenes_raw,
    }
    if not scenes_raw:
        return draft, ["分镜还原失败：无法抽取场景画面，已生成纯色占位分镜"], scene_items
    checked = video_render.validate_storyboard(draft)
    if checked["ok"]:
        return draft, [], scene_items
    return draft, checked["errors"][:6], scene_items


def _analyze_video(desc: dict[str, Any]) -> dict[str, Any]:
    path = desc["path"]
    material_id = desc["id"]
    started = time.perf_counter()
    probe = video_render.probe_video(path)
    if not probe.get("ok"):
        raise MaterialError(probe.get("error") or "视频无法解析")
    duration = float(probe["duration"])
    if duration > MAX_VIDEO_DURATION_SEC:
        raise MaterialError(f"视频时长 {duration:.0f}s 超过素材分析上限 {MAX_VIDEO_DURATION_SEC:.0f}s")

    frames_dir = FRAME_DIR / material_id
    validation = video_render.validate_video(path, {"has_audio": bool(probe.get("has_audio"))})
    checks = validation.get("checks") or []

    has_audio = bool(probe.get("has_audio"))
    audio: dict[str, Any] = {"has_audio": has_audio, "mean_db": None, "peak_db": None, "silent": False}
    if has_audio:
        mean_db, peak_db = video_render._audio_levels(path)
        audio.update(
            {
                "mean_db": round(float(mean_db), 1) if mean_db is not None else None,
                "peak_db": round(float(peak_db), 1) if peak_db is not None else None,
                "silent": peak_db is None or peak_db <= -60.0,
            }
        )

    # 探针/校验/音量都成功后再清理旧抽帧目录，避免重分析中途失败把旧缩略图删没了
    if frames_dir.exists():
        shutil.rmtree(frames_dir, ignore_errors=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    # 关键帧（均匀取 6 帧，优先取一帧作封面）
    keyframes: list[dict[str, Any]] = []
    thumb_saved = False
    for index in range(MAX_KEYFRAMES):
        ts = min(max(duration * (index + 0.5) / MAX_KEYFRAMES, 0.05), max(duration - 0.05, 0.05))
        image = _grab_frame_image(path, ts, timeout=30)
        if image is None:
            continue
        stats = _image_stats(image)
        frame_path = frames_dir / f"k{index}.jpg"
        if not _save_jpeg_copy(image, frame_path, max_edge=640, quality=84):
            continue
        if not thumb_saved:
            thumb_saved = _save_jpeg_copy(image, frames_dir / "thumb.jpg", max_edge=480, quality=82)
        keyframes.append(
            {
                "index": index,
                "t": round(ts, 2),
                "url": f"/materials/{material_id}/frames/k{index}",
                **stats,
            }
        )
    # 统一缩略图命名：优先首帧
    thumb_src = frames_dir / "k0.jpg"
    thumb_dst = frames_dir / "thumb.jpg"
    if (not thumb_dst.is_file() or thumb_dst.stat().st_size == 0) and thumb_src.is_file():
        shutil.copyfile(thumb_src, thumb_dst)
        thumb_saved = True

    cuts, cut_error = _detect_scene_cuts(path, duration)
    boundaries = [0.0, *cuts, round(duration, 3)]
    scene_span_list = _segments_from_cuts(cuts, duration)
    shots = {
        "count": len(scene_span_list),
        "avg_duration": round(
            sum(end - start for start, end in scene_span_list) / max(len(scene_span_list), 1), 2
        ),
        "cut_points": cuts,
        "error": cut_error,
        "boundaries": [round(point, 2) for point in boundaries],
    }

    storyboard_draft, storyboard_errors, scene_items = _video_storyboard_draft(desc, probe, cuts)
    # 复用渲染源分镜时没有切点场景：按源分镜镜长补充镜头列表，保证页面镜头信息完整
    if not scene_items and storyboard_draft and isinstance(storyboard_draft.get("scenes"), list):
        cursor = 0.0
        derived: list[dict[str, Any]] = []
        for idx, scene in enumerate(storyboard_draft["scenes"]):
            if not isinstance(scene, dict):
                continue
            try:
                scene_dur = max(0.0, float(scene.get("duration") or 0))
            except (TypeError, ValueError):
                scene_dur = 0.0
            if scene_dur <= 0:
                continue
            derived.append(
                {
                    "index": len(derived) + 1,
                    "start": round(cursor, 2),
                    "end": round(cursor + scene_dur, 2),
                    "duration": round(scene_dur, 2),
                    "frame_url": "",
                }
            )
            cursor += scene_dur
        if derived:
            # 为每个源分镜镜头抽取中间帧作预览，避免所有镜头共用同一张关键帧
            for item in derived:
                mid = (item["start"] + item["end"]) / 2
                image = _grab_frame_image(path, mid, timeout=30)
                if image is None:
                    continue
                scene_index = item["index"] - 1
                preview_path = frames_dir / f"s{scene_index}.jpg"
                if _save_jpeg_copy(image, preview_path, max_edge=640, quality=82):
                    item["frame_url"] = f"/materials/{material_id}/frames/s{scene_index}"
            scene_items = derived
            scene_span_list = [(item["start"], item["end"]) for item in derived]
            shots["count"] = len(derived)
            shots["avg_duration"] = round(cursor / len(derived), 2)
    # 为镜头列表补上预览帧（与还原出的场景画面一致，失败则回落关键帧）
    fallback_frame = keyframes[0]["url"] if keyframes else ""
    for item in scene_items:
        if not item.get("frame_url"):
            item["frame_url"] = fallback_frame
    shots["scenes"] = scene_items

    score, dimensions, issues, suggestions = _score_video(probe, validation, audio, keyframes, shots)
    if cut_error:
        issues.append({"level": "info", "text": cut_error})
    if desc.get("source") == "render":
        render_validation = desc.get("validation") or {}
        if render_validation and not render_validation.get("ok"):
            issues.insert(
                0,
                {
                    "level": "error",
                    "text": "渲染成片校验未通过：" + "；".join((render_validation.get("errors") or [])[:3]),
                },
            )
        elif not desc.get("render_ok", True):
            issues.insert(0, {"level": "error", "text": desc.get("render_error") or "渲染成片标记为失败"})

    avg_stats = {
        "brightness": round(sum(k["brightness"] for k in keyframes) / len(keyframes), 1) if keyframes else 0.0,
        "contrast": round(sum(k["contrast"] for k in keyframes) / len(keyframes), 1) if keyframes else 0.0,
        "saturation": round(sum(k["saturation"] for k in keyframes) / len(keyframes), 1) if keyframes else 0.0,
        "sharpness": round(sum(k["sharpness"] for k in keyframes) / len(keyframes), 1) if keyframes else 0.0,
    }
    analysis: dict[str, Any] = {
        "source": desc.get("source") or "upload",
        "kind": "video",
        "analyzed_at": _now_iso(),
        "elapsed_sec": round(time.perf_counter() - started, 2),
        "score": score,
        "grade": _grade_for(score),
        "dimensions": dimensions,
        "issues": issues,
        "suggestions": suggestions,
        "probe": probe,
        "validation": {
            "ok": bool(validation.get("ok")),
            "errors": validation.get("errors") or [],
            "warnings": validation.get("warnings") or [],
            "checks": checks,
        },
        "audio": audio,
        "visual": {"keyframes": keyframes, "average": avg_stats},
        "shots": shots,
        "storyboard_draft": storyboard_draft,
        "storyboard_errors": storyboard_errors,
        "storyboard_renderable": bool(storyboard_draft) and not storyboard_errors,
        "has_thumbnail": thumb_saved,
        "upload_check": build_upload_check(
            probe,
            validation,
            audio,
            size_bytes=int(desc.get("size_bytes") or 0),
            ext=str(desc.get("ext") or ""),
            storyboard=storyboard_draft if isinstance(storyboard_draft, dict) else None,
        ),
    }
    if desc.get("source") == "render":
        analysis["render"] = {
            "job_id": desc.get("job_id") or "",
            "storyboard_name": str((desc.get("storyboard") or {}).get("name") or ""),
            "ok": bool(desc.get("render_ok")),
            "error": desc.get("render_error") or "",
        }
    return analysis


def _analyze_image(desc: dict[str, Any]) -> dict[str, Any]:
    path = desc["path"]
    material_id = desc["id"]
    started = time.perf_counter()
    frames_dir = FRAME_DIR / material_id
    try:
        with Image.open(path) as raw:
            image = raw.convert("RGB")
            fmt = (raw.format or "").upper()
            mode = raw.mode
    except Exception as exc:  # noqa: BLE001
        raise MaterialError("图片无法解析，文件可能已损坏或格式不受支持") from exc

    width, height = image.size
    if width < 16 or height < 16:
        raise MaterialError("图片尺寸过小，无法分析")
    if frames_dir.exists():
        shutil.rmtree(frames_dir, ignore_errors=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    size_bytes = path.stat().st_size
    stats = _image_stats(image)
    _save_jpeg_copy(image, frames_dir / "thumb.jpg", max_edge=720, quality=86)
    _save_jpeg_copy(image, frames_dir / "k0.jpg", max_edge=1280, quality=86)

    # 生成可渲染分镜草稿：把素材图落到渲染 assets 目录
    asset_ext = desc["ext"] if desc["ext"] in MATERIAL_IMAGE_EXTENSIONS else ".jpg"
    asset_name = f"{material_id}{asset_ext}"
    asset_path = video_render.ASSET_DIR / "materials" / asset_name
    draft_errors: list[str] = []
    try:
        asset_path.parent.mkdir(parents=True, exist_ok=True)
        if asset_ext == desc["ext"]:
            shutil.copyfile(path, asset_path)
        else:
            image.save(asset_path, "JPEG", quality=90)
    except Exception:  # noqa: BLE001
        logger.warning("复制图片素材到渲染素材目录失败：%s", material_id, exc_info=True)
        draft_errors.append("无法写入渲染素材目录，分镜草稿不可直接渲染")
    fit_w, fit_h = _fit_frame_size(width, height)
    storyboard_draft = {
        "version": video_render.SCHEMA_VERSION,
        "name": f"素材图_{Path(desc['name']).stem}"[: video_render.MAX_NAME_CHARS],
        "width": fit_w,
        "height": fit_h,
        "fps": video_render.DEFAULT_FPS,
        "scenes": [
            {
                "id": "s1",
                "duration": 2.5,
                "image": f"materials/{asset_name}",
                "title": "",
                "subtitle": "",
                "transition": "fade",
            }
        ],
    }
    if not draft_errors:
        checked = video_render.validate_storyboard(storyboard_draft)
        if not checked["ok"]:
            draft_errors = checked["errors"][:6]

    score, dimensions, issues, suggestions = _score_image(width, height, size_bytes, stats)
    checks = [
        {"name": "文件可读", "ok": True, "detail": f"{fmt or desc['ext']} · {mode} · {size_bytes / 1024:.1f}KB", "level": "error"},
        {"name": "分辨率", "ok": min(width, height) >= 600, "detail": f"{width}×{height}", "level": "warning"},
        {"name": "画面内容", "ok": not (stats["brightness"] < 8 and stats["contrast"] < 3), "detail": f"亮度 {stats['brightness']:.0f} · 对比度 {stats['contrast']:.0f}", "level": "error"},
    ]
    analysis: dict[str, Any] = {
        "source": desc.get("source") or "upload",
        "kind": "image",
        "analyzed_at": _now_iso(),
        "elapsed_sec": round(time.perf_counter() - started, 2),
        "score": score,
        "grade": _grade_for(score),
        "dimensions": dimensions,
        "issues": issues,
        "suggestions": suggestions,
        "probe": {
            "ok": True,
            "kind": "image",
            "format": fmt,
            "mode": mode,
            "width": width,
            "height": height,
            "duration": 0.0,
            "fps": 0.0,
        },
        "validation": {
            "ok": all(item["ok"] for item in checks if item["level"] == "error"),
            "errors": [],
            "warnings": [],
            "checks": checks,
        },
        "audio": {"has_audio": False, "mean_db": None, "peak_db": None, "silent": False},
        "visual": {
            "keyframes": [
                {
                    "index": 0,
                    "t": 0,
                    "url": f"/materials/{material_id}/frames/k0",
                    **stats,
                }
            ],
            "average": {key: stats[key] for key in ("brightness", "contrast", "saturation", "sharpness")},
        },
        "shots": {"count": 0, "avg_duration": 0.0, "cut_points": [], "error": "", "scenes": []},
        "storyboard_draft": storyboard_draft,
        "storyboard_errors": draft_errors,
        "storyboard_renderable": not draft_errors,
        "has_thumbnail": (frames_dir / "thumb.jpg").is_file(),
    }
    return analysis


def get_material(material_id: str) -> dict[str, Any]:
    """读取素材基础信息与已缓存的分析结果（不触发重新分析）。"""
    desc = _resolve_material(material_id)
    if desc is None:
        raise MaterialError("素材不存在或已删除")
    analysis = _load_cached_analysis(desc)
    return {"material": _public_basic(desc, analysis), "analysis": analysis}


def analyze_material(material_id: str, *, force: bool = False) -> dict[str, Any]:
    """分析素材（带缓存）。返回 {material, analysis}。"""
    desc = _resolve_material(material_id)
    if desc is None:
        raise MaterialError("素材不存在或已删除")
    analysis: dict[str, Any] | None = None
    if not force:
        analysis = _load_cached_analysis(desc)
    if analysis is None:
        analysis = _analyze_video(desc) if desc["kind"] == "video" else _analyze_image(desc)
        _store_cached_analysis(desc["id"], desc, analysis)
    return {"material": _public_basic(desc, analysis), "analysis": analysis}


def _public_basic(
    desc: dict[str, Any],
    analysis: dict[str, Any] | None = None,
    binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    material_id = desc["id"]
    binding = binding if binding is not None else get_creative_binding(material_id)
    probe = (analysis or {}).get("probe") or {}
    frames_dir = FRAME_DIR / material_id
    has_thumb = (frames_dir / "thumb.jpg").is_file() or bool((analysis or {}).get("has_thumbnail"))
    upload_check = (analysis or {}).get("upload_check") if isinstance(analysis, dict) else None
    upload_check = upload_check if isinstance(upload_check, dict) else {}
    payload: dict[str, Any] = {
        "id": material_id,
        "name": desc.get("name") or "",
        "source": desc.get("source") or "upload",
        "kind": desc.get("kind") or "video",
        "ext": desc.get("ext") or "",
        "size_bytes": int(desc.get("size_bytes") or 0),
        "created_at": desc.get("created_at") or "",
        "width": int(probe.get("width") or 0),
        "height": int(probe.get("height") or 0),
        "duration": round(float(probe.get("duration") or 0), 2),
        "fps": round(float(probe.get("fps") or 0), 2),
        "analyzed": analysis is not None,
        "score": int(analysis["score"]) if analysis else None,
        "grade": str(analysis.get("grade") or "") if analysis else "",
        "content_score": int((analysis.get("ai_quality") or {}).get("content_score"))
        if analysis and isinstance(analysis.get("ai_quality"), dict)
        else None,
        "content_grade": str((analysis.get("ai_quality") or {}).get("grade") or "")
        if analysis and isinstance(analysis.get("ai_quality"), dict)
        else "",
        "download_url": f"/materials/{material_id}/file",
        "thumbnail_url": f"/materials/{material_id}/frames/thumb" if has_thumb else "",
        "job_id": desc.get("job_id") or "",
        "storyboard_name": str((desc.get("storyboard") or {}).get("name") or "") if desc.get("source") == "render" else "",
        "creative_id": int(binding["creative_id"]) if binding else None,
        "creative_title": str((binding or {}).get("title") or ""),
        "readonly": desc.get("source") != "upload",
        "upload_status": str(upload_check.get("status") or ""),
        "upload_label": str(upload_check.get("status_label") or ""),
        "upload_can_upload": upload_check.get("can_upload") if upload_check else None,
        "upload_summary": str(upload_check.get("summary") or ""),
    }
    if desc.get("source") == "render":
        payload["render_ok"] = bool(desc.get("render_ok"))
    return payload


def list_materials(
    *, keyword: str = "", source: str = "all", kind: str = "all", limit: int = 200
) -> dict[str, Any]:
    """列出素材库（渲染成片 + 上传素材），附带已缓存的分析结果摘要。"""
    ensure_dirs()
    descriptors: list[dict[str, Any]] = [*_scan_render_materials()]
    with _INDEX_LOCK:
        index = _load_index()
    for record in index["uploads"]:
        desc = _resolve_material(str(record.get("id") or ""))
        if desc is not None:
            descriptors.append(desc)

    kw = keyword.strip().lower()
    with _BINDINGS_LOCK:
        bindings = _load_bindings()
    items: list[dict[str, Any]] = []
    for desc in descriptors:
        if source in {"render", "upload"} and desc["source"] != source:
            continue
        if kind in {"video", "image"} and desc["kind"] != kind:
            continue
        if kw and kw not in desc["name"].lower():
            continue
        analysis = _load_cached_analysis(desc)
        item = _public_basic(desc, analysis, binding=bindings.get(desc["id"]))
        items.append(item)

    items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    summary = {
        "total": len(items),
        "render": sum(1 for item in items if item["source"] == "render"),
        "upload": sum(1 for item in items if item["source"] == "upload"),
        "video": sum(1 for item in items if item["kind"] == "video"),
        "image": sum(1 for item in items if item["kind"] == "image"),
        "analyzed": sum(1 for item in items if item["analyzed"]),
        "avg_score": round(
            sum(int(item["score"]) for item in items if item["score"] is not None)
            / max(sum(1 for item in items if item["score"] is not None), 1)
        )
        if any(item["score"] is not None for item in items)
        else None,
    }
    return {
        "items": items[: max(1, min(limit, 500))],
        "summary": summary,
        "limits": {
            "max_video_bytes": MAX_VIDEO_BYTES,
            "max_image_bytes": MAX_IMAGE_BYTES,
            "max_video_duration_sec": MAX_VIDEO_DURATION_SEC,
            "video_extensions": sorted(MATERIAL_VIDEO_EXTENSIONS),
            "image_extensions": sorted(MATERIAL_IMAGE_EXTENSIONS),
        },
    }


def upload_material(filename: str, stream: BinaryIO) -> dict[str, Any]:
    """保存上传素材并立即分析。视频限 200MB / 180s，图片限 20MB。"""
    ensure_dirs()
    display_name = _safe_display_name(filename)
    suffix = Path(display_name).suffix.lower()
    if suffix in MATERIAL_VIDEO_EXTENSIONS:
        kind, limit = "video", MAX_VIDEO_BYTES
    elif suffix in MATERIAL_IMAGE_EXTENSIONS:
        kind, limit = "image", MAX_IMAGE_BYTES
    else:
        allowed = "、".join(sorted(MATERIAL_VIDEO_EXTENSIONS | MATERIAL_IMAGE_EXTENSIONS))
        raise MaterialError(f"不支持的素材格式 {suffix or '（无后缀）'}，仅支持：{allowed}")

    material_id = _new_upload_id()
    stored_name = f"{material_id}{suffix}"
    target = (UPLOAD_DIR / stored_name).resolve()
    if target.parent != UPLOAD_DIR.resolve():
        raise MaterialError("素材文件名不合法")

    size = 0
    try:
        with target.open("wb") as handle:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise MaterialError(
                        f"{'视频' if kind == 'video' else '图片'}超过 {limit // (1024 * 1024)}MB 限制"
                    )
                handle.write(chunk)
        if size <= 0:
            raise MaterialError("上传文件为空")
    except MaterialError:
        target.unlink(missing_ok=True)
        raise
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise MaterialError("素材保存失败，请稍后重试") from exc

    try:
        if kind == "video":
            probe = video_render.probe_video(target)
            if not probe.get("ok"):
                raise MaterialError(probe.get("error") or "视频无法解析，请确认文件可正常播放")
            duration = float(probe.get("duration") or 0)
            if duration > MAX_VIDEO_DURATION_SEC:
                raise MaterialError(f"视频时长 {duration:.0f}s 超过上限 {MAX_VIDEO_DURATION_SEC:.0f}s")
        else:
            try:
                with Image.open(target) as image:
                    image.verify()
            except Exception as exc:  # noqa: BLE001
                raise MaterialError("图片无法解析，文件可能已损坏") from exc
    except MaterialError:
        target.unlink(missing_ok=True)
        raise

    record = {
        "id": material_id,
        "name": display_name,
        "stored": stored_name,
        "ext": suffix,
        "kind": kind,
        "size_bytes": size,
        "created_at": _now_iso(),
    }
    with _INDEX_LOCK:
        index = _load_index()
        index["uploads"].insert(0, record)
        index["uploads"] = index["uploads"][:500]
        _save_index(index)

    try:
        result = analyze_material(material_id)
    except Exception as exc:  # noqa: BLE001 - 分析失败保留素材，允许稍后重试
        logger.warning("上传素材分析失败：%s", material_id, exc_info=True)
        desc = _resolve_material(material_id)
        if desc is None:
            target.unlink(missing_ok=True)
            raise MaterialError("素材分析失败") from exc
        message = str(exc) if isinstance(exc, MaterialError) else "素材分析失败，请稍后重试"
        result = {
            "material": _public_basic(desc, None),
            "analysis": None,
            "warning": message,
        }
    return result


def _storyboard_asset_refs() -> set[str]:
    """收集分镜库里引用到的 materials/ 资产文件名，删除素材时据此保留仍在使用的背景帧。"""
    names: set[str] = set()
    folder = video_render.STORYBOARD_DIR
    if not folder.is_dir():
        return names
    for path in folder.glob("*.json"):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "materials" not in text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for value in node.values():
                    if isinstance(value, str):
                        normalized = value.replace("\\", "/")
                        if "materials/" in normalized:
                            names.add(Path(normalized).name)
                    elif isinstance(value, (dict, list)):
                        stack.append(value)
            elif isinstance(node, list):
                for value in node:
                    if isinstance(value, (dict, list)):
                        stack.append(value)
                    elif isinstance(value, str) and "materials/" in value.replace("\\", "/"):
                        names.add(Path(value.replace("\\", "/")).name)
    return names


def delete_material(material_id: str) -> dict[str, Any]:
    """删除上传素材（原文件/抽帧/缓存）；仍被已保存分镜引用的背景帧会保留，渲染成片只读。"""
    desc = _resolve_material(material_id)
    if desc is None:
        raise MaterialError("素材不存在或已删除")
    if desc["source"] != "upload":
        raise MaterialError("渲染成片由「视频渲染」管理，素材分析中不可删除")
    with _INDEX_LOCK:
        index = _load_index()
        index["uploads"] = [item for item in index["uploads"] if item.get("id") != material_id]
        _save_index(index)
    set_creative_binding(material_id, None)
    path: Path = desc["path"]
    path.unlink(missing_ok=True)
    shutil.rmtree(FRAME_DIR / material_id, ignore_errors=True)
    _cache_path(material_id).unlink(missing_ok=True)
    assets_dir = video_render.ASSET_DIR / "materials"
    referenced = _storyboard_asset_refs()
    kept_assets: list[str] = []
    for asset in assets_dir.glob(f"{material_id}*"):
        # 素材仍被保存过的分镜引用时保留画面资产，保证分镜库里的分镜还能正常渲染
        if asset.name in referenced:
            kept_assets.append(asset.name)
            continue
        try:
            asset.unlink()
        except OSError:
            logger.warning("清理素材渲染资产失败：%s", asset)
    return {"ok": True, "deleted": material_id, "assets_kept": kept_assets}


def material_file_path(material_id: str) -> tuple[Path, str] | None:
    desc = _resolve_material(material_id)
    if desc is None or not desc["path"].is_file():
        return None
    return desc["path"], MEDIA_TYPES.get(desc["ext"], "application/octet-stream")


def material_frame_path(material_id: str, name: str) -> Path | None:
    if not _FRAME_NAME_RE.match(name or ""):
        return None
    desc = _resolve_material(material_id)
    if desc is None:
        return None
    folder = (FRAME_DIR / desc["id"]).resolve()
    target = (folder / f"{name}.jpg").resolve()
    if target.parent != folder or not target.is_file():
        return None
    return target


def save_storyboard(
    material_id: str, name: str = "", storyboard: dict[str, Any] | None = None
) -> dict[str, Any]:
    """把素材还原出的分镜草稿（或前端编辑后的分镜）保存到 video_render/storyboards/。"""
    result = analyze_material(material_id)
    analysis = result.get("analysis") or {}
    draft = storyboard if isinstance(storyboard, dict) else analysis.get("storyboard_draft")
    if not isinstance(draft, dict):
        raise MaterialError("当前素材没有可保存的分镜草稿")
    if not isinstance(storyboard, dict) and analysis.get("storyboard_errors"):
        raise MaterialError("分镜草稿校验未通过：" + "；".join(analysis["storyboard_errors"][:3]))
    checked = video_render.validate_storyboard(draft)
    if not checked["ok"]:
        raise MaterialError("分镜校验未通过：" + "；".join(checked["errors"][:3]))

    requested = _safe_display_name(name) if str(name or "").strip() else ""
    base = requested or _safe_display_name(str(draft.get("name") or f"素材还原_{material_id}"))
    base = Path(base).stem[:MAX_STORYBOARD_NAME_CHARS]
    base = _UNSAFE_NAME_RE.sub("_", base).strip() or f"素材还原_{material_id}"
    if base.upper() in _WINDOWS_RESERVED_NAMES:
        base = f"_{base}"
    video_render.ensure_dirs()
    target = video_render.STORYBOARD_DIR / f"{base}.json"
    suffix = 2
    while target.exists():
        target = video_render.STORYBOARD_DIR / f"{base}_{suffix}.json"
        suffix += 1
    payload = dict(draft)
    payload["name"] = target.stem
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "name": target.stem,
        "path": f"config/video_render/storyboards/{target.name}",
        "storyboard": payload,
    }


def status() -> dict[str, Any]:
    """素材分析能力状态（供页面顶部提示与排查）。"""
    ensure_dirs()
    ffmpeg = video_render.ffmpeg_status()
    try:
        material_dir = MATERIAL_ROOT.relative_to(BASE_DIR).as_posix()
    except ValueError:
        material_dir = str(MATERIAL_ROOT)
    return {
        "ready": bool(ffmpeg.get("available")),
        "ffmpeg": ffmpeg,
        "material_dir": material_dir,
        "limits": {
            "max_video_bytes": MAX_VIDEO_BYTES,
            "max_image_bytes": MAX_IMAGE_BYTES,
            "max_video_duration_sec": MAX_VIDEO_DURATION_SEC,
        },
    }
